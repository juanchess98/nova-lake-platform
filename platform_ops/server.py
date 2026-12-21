"""The ``novalake_ops`` code location, served from the host (ADR-024).

The console's actions run here as runs of the Dagster job ``novalake_ops`` (``platform_ops.definitions``):
git, worktrees, pushes, and pull requests need the host's git and the person's own credentials, and no token
goes into a container. Dagster's webserver and daemon load this location as a gRPC server at
``host.docker.internal:4266`` (``orchestration/workspace.yaml``); when it is not running, the location shows as
unavailable and the console says how to start it::

    python -m platform_ops.server [--host 127.0.0.1] [--port 4266]

``run_job up`` and ``down`` start and stop it in the background (ADR-025)::

    python -m platform_ops.server start    # if nothing serves the port: start it, wait, reload it in Dagster
    python -m platform_ops.server stop     # stop the process ``start`` started (its pid file), nothing else
    python -m platform_ops.server status

Runs launched here execute on the host and write to Dagster's storage, so this process gets the instance
configuration of the stack (``orchestration/dagster.yaml``, copied into ``.dagster_ops``) with Postgres at the
published port (``NOVALAKE_POSTGRES_HOST_PORT``), and the services at their published ``localhost`` ports. It
runs no Spark and no data job.
"""

import argparse
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from core.config import PROJECT_ROOT

OPS_LOCATION = "novalake_ops"
DEFAULT_PORT = 4266
DEFAULT_BIND = "127.0.0.1"
HOME_DIR = PROJECT_ROOT / ".dagster_ops"
INSTANCE_FILE = PROJECT_ROOT / "orchestration" / "dagster.yaml"
ENV_FILE = PROJECT_ROOT / ".env"
# ADR-025: the background server that `start` launched, and where it writes its output.
PID_FILE = HOME_DIR / "server.pid"
LOG_FILE = HOME_DIR / "server.log"
START_TIMEOUT_SECONDS = 90
DAGSTER_GRAPHQL = "http://localhost:3000/graphql"
POSTGRES_HOST_PORT_ENV_VAR = "NOVALAKE_POSTGRES_HOST_PORT"
# Read from .env: Dagster's storage credentials and the published Postgres port. Nothing else of .env applies on
# the host (its service URLs name Docker services).
FROM_ENV_FILE = ("POSTGRES_USER", "POSTGRES_PASSWORD", POSTGRES_HOST_PORT_ENV_VAR)
# The services, at the ports Docker publishes on the host. A value already set in the environment wins.
HOST_SERVICES = {
    "NOVALAKE_DAGSTER_URL": "http://localhost:3000/graphql",
    "NOVALAKE_NESSIE_API_URI": "http://localhost:19120/api/v2",
    "NOVALAKE_KAFKA_CONNECT_URL": "http://localhost:8083",
}


def read_env_file(path: Path = ENV_FILE) -> Dict[str, str]:
    """``KEY=value`` lines of a dotenv file (comments and blank lines skipped, quotes removed)."""
    values: Dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    return values


def server_environment(base: Mapping[str, str], env_file: Mapping[str, str], home: Path = HOME_DIR) -> Dict[str, str]:
    """The environment of the code server and of the runs it launches."""
    env = dict(base)
    for key in FROM_ENV_FILE:
        if not env.get(key) and env_file.get(key):
            env[key] = env_file[key]
    missing = [key for key in ("POSTGRES_USER", "POSTGRES_PASSWORD") if not env.get(key)]
    if missing:
        raise ValueError(f"{', '.join(missing)} not set: copy .env.example to .env (or set them) first")
    env["DAGSTER_HOME"] = str(home)
    env["NOVALAKE_DAGSTER_PG_HOST"] = "127.0.0.1"
    env["NOVALAKE_DAGSTER_PG_PORT"] = env.get(POSTGRES_HOST_PORT_ENV_VAR) or "5432"
    for key, value in HOST_SERVICES.items():
        env.setdefault(key, value)
    python_path = [str(PROJECT_ROOT), *[path for path in env.get("PYTHONPATH", "").split(os.pathsep) if path]]
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(python_path))
    env["PYTHONUTF8"] = "1"
    return env


def prepare_home(home: Path = HOME_DIR, instance_file: Path = INSTANCE_FILE) -> Path:
    """The Dagster home of this process: the stack's instance configuration, so runs write the same storage."""
    home.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(instance_file, home / "dagster.yaml")
    return home


def command(bind: str, port: int) -> List[str]:
    return [
        sys.executable, "-m", "dagster", "api", "grpc",
        "-m", "platform_ops.definitions",
        "-d", str(PROJECT_ROOT),
        "-h", bind,
        "-p", str(port),
        "--location-name", OPS_LOCATION,
    ]


def serving(port: int, host: str = DEFAULT_BIND) -> bool:
    """Whether something accepts connections on the port."""
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in listed.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def started_pid(pid_file: Path = PID_FILE) -> Optional[int]:
    """The pid of the server ``start`` launched, while that process lives."""
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return pid if _pid_alive(pid) else None


def reload_in_dagster(url: str = DAGSTER_GRAPHQL) -> bool:
    """Ask Dagster to load the location again, so it stops showing it as unavailable. False when Dagster does not
    answer yet (its daemon also reloads locations on its own, later)."""
    import json
    import urllib.request

    query = ('mutation { reloadRepositoryLocation(repositoryLocationName: "%s") { __typename } }' % OPS_LOCATION)
    request = urllib.request.Request(url, data=json.dumps({"query": query}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return "WorkspaceLocationEntry" in response.read().decode("utf-8")
    except OSError:
        return False


def start(port: int, bind: str, wait: Callable[[float], None] = time.sleep) -> int:
    """Start the server in the background unless the port is already served; then reload it in Dagster."""
    if serving(port):
        print(f"novalake_ops: already serving on port {port}")
        reload_in_dagster()
        return 0
    try:
        env = server_environment(os.environ, read_env_file())
    except ValueError as error:
        print(f"novalake_ops: not started: {error}", file=sys.stderr)
        return 1
    prepare_home()
    detach: Dict[str, Any] = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
        if os.name == "nt" else {"start_new_session": True}
    )
    with open(LOG_FILE, "ab") as log:
        process = subprocess.Popen(command(bind, port), cwd=str(PROJECT_ROOT), env=env, stdout=log,
                                   stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **detach)
    PID_FILE.write_text(str(process.pid), encoding="utf-8")
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while not serving(port):
        if process.poll() is not None or time.monotonic() > deadline:
            print(f"novalake_ops: did not start; see {LOG_FILE}", file=sys.stderr)
            return 1
        wait(1)
    reloaded = reload_in_dagster()
    print(f"novalake_ops: serving on port {port} (pid {process.pid})" + ("" if reloaded else "; Dagster loads it when it starts"))
    return 0


def stop(pid_file: Path = PID_FILE) -> int:
    """Stop the server ``start`` launched. A server started by hand is not this command's to stop."""
    pid = started_pid(pid_file)
    if pid is None:
        print("novalake_ops: no server started by run_job up is running")
        pid_file.unlink(missing_ok=True)
        return 0
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        import signal

        os.killpg(os.getpgid(pid), signal.SIGTERM)
    pid_file.unlink(missing_ok=True)
    print(f"novalake_ops: stopped (pid {pid})")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    action = argv.pop(0) if argv and argv[0] in ("start", "stop", "status") else "serve"
    parser = argparse.ArgumentParser(description="Serve the novalake_ops code location from the host (ADR-024).")
    parser.add_argument("--host", default=os.getenv("NOVALAKE_OPS_BIND", DEFAULT_BIND),
                        help="Address to bind; Docker reaches it as host.docker.internal.")
    parser.add_argument("--port", type=int, default=int(os.getenv("NOVALAKE_OPS_PORT", DEFAULT_PORT)))
    args = parser.parse_args(argv)
    if action == "start":
        return start(args.port, args.host)
    if action == "stop":
        return stop()
    if action == "status":
        pid = started_pid()
        print(f"novalake_ops: {'serving' if serving(args.port) else 'not serving'} on port {args.port}"
              + (f" (started by run_job up, pid {pid})" if pid else ""))
        return 0
    try:
        env = server_environment(os.environ, read_env_file())
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    prepare_home()
    if env["NOVALAKE_DAGSTER_PG_PORT"] == "5432":
        print("note: Dagster's Postgres is reached at 127.0.0.1:5432. If another Postgres holds that port on this "
              f"machine, set {POSTGRES_HOST_PORT_ENV_VAR} in .env (for example 55432) and recreate the stack.")
    print(f"novalake_ops: serving on {args.host}:{args.port} (Dagster loads it as host.docker.internal:{args.port})")
    return subprocess.call(command(args.host, args.port), cwd=str(PROJECT_ROOT), env=env)


if __name__ == "__main__":
    sys.exit(main())
