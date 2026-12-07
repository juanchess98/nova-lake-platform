"""The ``novalake_ops`` code location, served from the host (ADR-024).

The console's actions run here as runs of the Dagster job ``novalake_ops`` (``platform_ops.definitions``):
git, worktrees, pushes, and pull requests need the host's git and the person's own credentials, and no token
goes into a container. Dagster's webserver and daemon load this location as a gRPC server at
``host.docker.internal:4266`` (``orchestration/workspace.yaml``); when it is not running, the location shows as
unavailable and the console says how to start it::

    python -m platform_ops.server [--host 127.0.0.1] [--port 4266]

Runs launched here execute on the host and write to Dagster's storage, so this process gets the instance
configuration of the stack (``orchestration/dagster.yaml``, copied into ``.dagster_ops``) with Postgres at the
published port (``NOVALAKE_POSTGRES_HOST_PORT``), and the services at their published ``localhost`` ports. It
runs no Spark and no data job.
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence

from core.config import PROJECT_ROOT

OPS_LOCATION = "novalake_ops"
DEFAULT_PORT = 4266
DEFAULT_BIND = "127.0.0.1"
HOME_DIR = PROJECT_ROOT / ".dagster_ops"
INSTANCE_FILE = PROJECT_ROOT / "orchestration" / "dagster.yaml"
ENV_FILE = PROJECT_ROOT / ".env"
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


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Serve the novalake_ops code location from the host (ADR-024).")
    parser.add_argument("--host", default=os.getenv("NOVALAKE_OPS_BIND", DEFAULT_BIND),
                        help="Address to bind; Docker reaches it as host.docker.internal.")
    parser.add_argument("--port", type=int, default=int(os.getenv("NOVALAKE_OPS_PORT", DEFAULT_PORT)))
    args = parser.parse_args(argv)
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
