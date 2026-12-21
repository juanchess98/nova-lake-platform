"""Backups of the platform's data (Module 12, ADR-025), run on the host with the Docker CLI.

``python -m platform_ops.backup create|verify|restore|list|count`` (``run_job backup``, ``verify-backup``,
``restore-backup``; the daily job ``novalake_backup`` of the ``novalake_ops`` location creates, verifies, and prunes).

A backup is one dated folder in ``NOVALAKE_BACKUP_DIR`` (default ``~/novalake-backups``, never inside the project:
the project lives in OneDrive, and the dumps hold customer emails and service accounts):

- ``postgres/<database>.dump``: ``pg_dump -Fc`` of every database (operational ``ops``, Nessie's catalog,
  Dagster, Marquez, Superset);
- ``minio.tar``: the object store's volume (the Iceberg files);
- ``manifest.json``: when, the Nessie branches and their hashes, the row count of every Gold and model table on
  ``main``, and each file's size and SHA-256. ``verify`` adds its result.

Order: Postgres first, then the files. Iceberg files never change once written and nothing deletes them today, so
every file the dumped catalog points to is in the later copy; the module that adds file cleanup must keep this
true. A backup refuses while a pipeline run is active. Kafka is not copied: after a restore the connector takes a
new snapshot of ``ops`` into new topics, and Bronze rebuilds because their ids changed (phase 12.3).

``verify`` restores into temporary Postgres, MinIO, and Nessie containers on their own Docker network, counts the
rows of every Gold and model table on ``main`` there, and compares them with the manifest. It never touches the
platform's volumes. ``restore`` does, after a confirmation: it replaces the Postgres, MinIO, and Kafka volumes.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any, Callable, Dict, List, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKUP_DIR_ENV_VAR = "NOVALAKE_BACKUP_DIR"
KEEP = 7
MANIFEST = "manifest.json"
PARTIAL_SUFFIX = ".partial"
BACKUP_JOB = "novalake_backup"

POSTGRES_CONTAINER = "novalake-postgres"
MINIO_CONTAINER = "novalake-minio"
READER_CONTAINER = "novalake-mcp"  # has DuckDB and the project: counts rows on main
TOOL_IMAGE = "postgres:16"  # already on the machine; has tar and the Postgres client
NESSIE_IMAGE = "ghcr.io/projectnessie/nessie:0.110.1"
DAGSTER_GRAPHQL = os.getenv("NOVALAKE_HOST_DAGSTER_URL", "http://localhost:3000/graphql")
NESSIE_API = os.getenv("NOVALAKE_HOST_NESSIE_API_URI", "http://localhost:19120/api/v2")
DATA_JOBS = ("novalake_pipeline", "novalake_eval")
ACTIVE_STATUSES = ("QUEUED", "NOT_STARTED", "STARTING", "STARTED")
COMPOSE = ["docker", "compose", "--env-file", str(PROJECT_ROOT / ".env"), "-f", str(PROJECT_ROOT / "infra" / "docker-compose.yml")]
# The volumes a restore replaces (Compose's project is the directory of its file: infra).
RESTORED_VOLUMES = ("infra_postgres_data", "infra_minio_data", "infra_kafka_data")
WAIT_SECONDS = 120


class BackupError(RuntimeError):
    pass


Runner = Callable[..., Any]


def run(command: Sequence[str], stdout: Optional[IO[bytes]] = None, check: bool = True) -> str:
    """Run a command; its output as text, or written to ``stdout``."""
    result = subprocess.run(list(command), stdout=stdout or subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if check and result.returncode != 0:
        raise BackupError(f"{' '.join(command[:4])} failed: {result.stderr.decode(errors='replace').strip()[:400]}")
    return "" if stdout else result.stdout.decode(errors="replace")


def backup_dir(environ: Optional[Dict[str, str]] = None) -> Path:
    environ = dict(os.environ if environ is None else environ)
    configured = environ.get(BACKUP_DIR_ENV_VAR, "").strip()
    path = Path(configured).expanduser() if configured else Path.home() / "novalake-backups"
    path = path.resolve()
    if path == PROJECT_ROOT or PROJECT_ROOT in path.parents:
        raise BackupError(f"{BACKUP_DIR_ENV_VAR} is inside the project ({path}): backups hold customer data and the "
                          "project folder is synchronized. Choose a folder outside it.")
    return path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _graphql(url: str, query: str) -> Dict[str, Any]:
    request = urllib.request.Request(url, data=json.dumps({"query": query}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read())["data"]


def active_runs(url: str = DAGSTER_GRAPHQL) -> List[Dict[str, str]]:
    """Pipeline and evaluation runs that are queued or running: a backup during one could copy half a publish."""
    statuses = ", ".join(ACTIVE_STATUSES)
    data = _graphql(url, f"{{ runsOrError(filter: {{statuses: [{statuses}]}}) {{ ... on Runs {{ results {{ runId jobName }} }} }} }}")
    return [{"run_id": r["runId"], "job": r["jobName"]} for r in data["runsOrError"]["results"] if r["jobName"] in DATA_JOBS]


def nessie_branches(api: str = NESSIE_API) -> Dict[str, str]:
    with urllib.request.urlopen(f"{api}/trees", timeout=15) as response:
        return {ref["name"]: ref["hash"] for ref in json.loads(response.read())["references"]}


def volume_of(container: str, destination: str, runner: Runner = run) -> str:
    mounts = json.loads(runner(["docker", "inspect", "-f", "{{json .Mounts}}", container]))
    for mount in mounts:
        if mount.get("Destination") == destination:
            return mount.get("Name") or mount["Source"]
    raise BackupError(f"{container} mounts nothing at {destination}")


# --- Row counts (run inside a container that has DuckDB and the project) ------------------------------------


def table_names() -> List[str]:
    from core.contracts import load_contract

    contract = load_contract()
    return [*(f"gold.{n}" for n in contract.data_products), *(f"model.{n}" for n in contract.model)]


def count_rows(ref: str = "main", wait_seconds: float = 0) -> Dict[str, int]:
    """Row counts of every Gold and model table at ``ref``; retries until the catalog answers or the wait ends."""
    from core.duck import connect

    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            connection = connect(ref)
            break
        except Exception:  # noqa: BLE001 - a catalog still starting
            if time.monotonic() >= deadline:
                raise
            time.sleep(3)
    try:
        return {name: connection.execute(f"SELECT count(*) FROM novalake.{name}").fetchone()[0] for name in table_names()}
    finally:
        connection.close()


# --- Create ---------------------------------------------------------------------------------------------------


def stamp(now: Optional[datetime] = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")


def databases(runner: Runner = run) -> List[str]:
    sql = "select datname from pg_database where not datistemplate and datname <> 'postgres' order by 1"
    output = runner(["docker", "exec", POSTGRES_CONTAINER, "sh", "-c",
                     f'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "{sql}"'])
    return [line.strip() for line in output.splitlines() if line.strip()]


def create(root: Optional[Path] = None, runner: Runner = run, active: Callable[[], List[Dict[str, str]]] = active_runs,
           branches: Callable[[], Dict[str, str]] = nessie_branches, now: Optional[datetime] = None) -> Path:
    """Write one backup folder and return it. Refuses while a pipeline run is active."""
    busy = active()
    if busy:
        names = ", ".join(f"{r['job']} {r['run_id'][:8]}" for r in busy)
        raise BackupError(f"A pipeline run is active ({names}). Back up when it ends: a copy now could hold half a publish.")
    root = root or backup_dir()
    started = time.monotonic()
    folder = root / stamp(now)
    partial = folder.with_name(folder.name + PARTIAL_SUFFIX)
    (partial / "postgres").mkdir(parents=True, exist_ok=False)
    manifest: Dict[str, Any] = {"created_at": (now or datetime.now(timezone.utc)).isoformat(), "nessie": branches(),
                                "row_counts": json.loads(runner(["docker", "exec", READER_CONTAINER, "python", "-m",
                                                                 "platform_ops.backup", "count", "--ref", "main"])),
                                "files": {}}
    for database in databases(runner):  # Postgres first: the catalog before the files it points to
        target = partial / "postgres" / f"{database}.dump"
        with target.open("wb") as handle:
            runner(["docker", "exec", POSTGRES_CONTAINER, "sh", "-c", f'pg_dump -U "$POSTGRES_USER" -Fc "{database}"'],
                   stdout=handle)
    volume = volume_of(MINIO_CONTAINER, "/data", runner)
    with (partial / "minio.tar").open("wb") as handle:
        runner(["docker", "run", "--rm", "-v", f"{volume}:/data:ro", TOOL_IMAGE, "tar", "-C", "/data", "-cf", "-", "."],
               stdout=handle)
    for path in sorted(p for p in partial.rglob("*") if p.is_file()):
        manifest["files"][path.relative_to(partial).as_posix()] = {"bytes": path.stat().st_size, "sha256": sha256(path)}
    manifest["seconds"] = round(time.monotonic() - started, 1)
    (partial / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    partial.rename(folder)
    return folder


# --- List and prune ------------------------------------------------------------------------------------------


@dataclass
class Backup:
    path: Path
    manifest: Dict[str, Any]

    @property
    def verified(self) -> bool:
        return bool((self.manifest.get("verification") or {}).get("passed"))


def backups(root: Optional[Path] = None) -> List[Backup]:
    """Complete backups, oldest first (an interrupted one stays ``.partial`` and is ignored)."""
    root = root or backup_dir()
    found = []
    for path in sorted(root.glob("*")) if root.is_dir() else []:
        manifest = path / MANIFEST
        if path.is_dir() and not path.name.endswith(PARTIAL_SUFFIX) and manifest.is_file():
            found.append(Backup(path, json.loads(manifest.read_text(encoding="utf-8"))))
    return found


def to_prune(found: Sequence[Backup], keep: int = KEEP) -> List[Backup]:
    """What retention deletes: all but the newest ``keep``, never the newest verified backup."""
    newest = set(id(b) for b in list(found)[-keep:]) if keep > 0 else set()
    verified = [b for b in found if b.verified]
    if verified:
        newest.add(id(verified[-1]))
    return [b for b in found if id(b) not in newest]


def prune(root: Optional[Path] = None, keep: int = KEEP) -> List[str]:
    removed = []
    for backup in to_prune(backups(root), keep):
        shutil.rmtree(backup.path)
        removed.append(backup.path.name)
    return removed


# --- Verify --------------------------------------------------------------------------------------------------


def check_files(folder: Path, manifest: Dict[str, Any]) -> List[str]:
    """Files missing, or whose size or SHA-256 differs from the manifest."""
    problems = []
    for name, expected in manifest.get("files", {}).items():
        path = folder / name
        if not path.is_file():
            problems.append(f"{name} is missing")
        elif path.stat().st_size != expected["bytes"] or sha256(path) != expected["sha256"]:
            problems.append(f"{name} does not match its checksum")
    return problems


def compare_counts(expected: Dict[str, int], found: Dict[str, int]) -> List[str]:
    return [f"{name}: {expected[name]} rows in the manifest, {found.get(name)} restored"
            for name in expected if found.get(name) != expected[name]]


def _env_of(container: str, runner: Runner) -> Dict[str, str]:
    values = json.loads(runner(["docker", "inspect", "-f", "{{json .Config.Env}}", container]))
    return dict(item.split("=", 1) for item in values if "=" in item)


def verify(folder: Path, runner: Runner = run, wait_seconds: float = WAIT_SECONDS) -> Dict[str, Any]:
    """Restore ``folder`` into temporary containers, compare its row counts with the manifest, and record it."""
    manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    started = time.monotonic()
    problems = check_files(folder, manifest)
    found: Dict[str, int] = {}
    if not problems:
        name = f"novalake-verify-{folder.name.lower()}"
        network, pg, minio, nessie, data = name, f"{name}-pg", f"{name}-minio", f"{name}-nessie", f"{name}-data"
        minio_env = _env_of(MINIO_CONTAINER, runner)
        reader_env = _env_of(READER_CONTAINER, runner)
        image = runner(["docker", "inspect", "-f", "{{.Config.Image}}", READER_CONTAINER]).strip()
        project = volume_of(READER_CONTAINER, "/opt/novalake", runner)
        user, password = minio_env.get("MINIO_ROOT_USER", ""), minio_env.get("MINIO_ROOT_PASSWORD", "")
        mount = f"{folder}:/backup:ro"
        try:
            runner(["docker", "network", "create", network])
            runner(["docker", "volume", "create", data])
            runner(["docker", "run", "--rm", "-v", f"{data}:/data", "-v", mount, TOOL_IMAGE, "tar", "-C", "/data", "-xf",
                    "/backup/minio.tar"])
            runner(["docker", "run", "-d", "--name", minio, "--network", network, "-e", f"MINIO_ROOT_USER={user}",
                    "-e", f"MINIO_ROOT_PASSWORD={password}", "-v", f"{data}:/data",
                    runner(["docker", "inspect", "-f", "{{.Config.Image}}", MINIO_CONTAINER]).strip(), "server", "/data"])
            runner(["docker", "run", "-d", "--name", pg, "--network", network, "-e", "POSTGRES_USER=verify",
                    "-e", "POSTGRES_PASSWORD=verify", "-e", "POSTGRES_DB=verify", "-v", mount, TOOL_IMAGE])
            runner(["docker", "exec", pg, "sh", "-c", f"for i in $(seq 1 {int(wait_seconds)}); do "
                    "pg_isready -U verify -d verify -h localhost >/dev/null && psql -U verify -d verify -c 'select 1' "
                    ">/dev/null 2>&1 && exit 0; sleep 1; done; exit 1"])
            for dump in manifest["files"]:
                if dump.startswith("postgres/"):
                    runner(["docker", "exec", pg, "pg_restore", "-U", "verify", "-d", "verify", "--create", "--no-owner",
                            "--no-privileges", f"/backup/{dump}"], check=False)  # existing roles' grants may warn
            runner(["docker", "run", "-d", "--name", nessie, "--network", network,
                    "-e", "nessie.version.store.type=JDBC2",
                    "-e", "nessie.version.store.persist.jdbc.datasource=postgresql",
                    "-e", f"quarkus.datasource.postgresql.jdbc.url=jdbc:postgresql://{pg}:5432/nessie",
                    "-e", "quarkus.datasource.postgresql.username=verify", "-e", "quarkus.datasource.postgresql.password=verify",
                    "-e", "nessie.catalog.default-warehouse=novalake",
                    "-e", f"nessie.catalog.warehouses.novalake.location=s3://{reader_env.get('NOVALAKE_S3_BUCKET', 'novalake-lakehouse')}/"
                          f"{reader_env.get('NOVALAKE_S3_WAREHOUSE_PREFIX', 'warehouse')}",
                    "-e", f"nessie.catalog.service.s3.default-options.endpoint=http://{minio}:9000",
                    "-e", "nessie.catalog.service.s3.default-options.path-style-access=true",
                    "-e", "nessie.catalog.service.s3.default-options.auth-type=STATIC",
                    "-e", "nessie.catalog.service.s3.default-options.access-key=urn:nessie-secret:quarkus:minio-credentials",
                    "-e", "nessie.catalog.service.s3.default-options.request-signing-enabled=false",
                    "-e", f"minio-credentials.name={user}", "-e", f"minio-credentials.secret={password}", NESSIE_IMAGE])
            passed_env = [arg for key in ("DUCKDB_EXTENSION_DIRECTORY", "NOVALAKE_S3_BUCKET", "NOVALAKE_S3_REGION")
                          if key in reader_env for arg in ("-e", f"{key}={reader_env[key]}")]
            output = runner(["docker", "run", "--rm", "--network", network, "-v", f"{project}:/opt/novalake", "-w", "/opt/novalake",
                             "-e", "PYTHONPATH=/opt/novalake", "-e", f"NOVALAKE_CATALOG_URI=http://{nessie}:19120/iceberg",
                             "-e", f"NOVALAKE_S3_ENDPOINT=http://{minio}:9000", "-e", f"NOVALAKE_S3_ACCESS_KEY={user}",
                             "-e", f"NOVALAKE_S3_SECRET_KEY={password}", *passed_env, image,
                             "python", "-m", "platform_ops.backup", "count", "--ref", "main", "--wait", str(int(wait_seconds))])
            found = json.loads(output.strip().splitlines()[-1])
            problems = compare_counts(manifest.get("row_counts", {}), found)
        except BackupError as error:
            problems.append(str(error))
        finally:
            for container in (nessie, pg, minio):
                runner(["docker", "rm", "-f", container], check=False)
            runner(["docker", "volume", "rm", "-f", data], check=False)
            runner(["docker", "network", "rm", network], check=False)
    result = {"verified_at": datetime.now(timezone.utc).isoformat(), "passed": not problems, "problems": problems,
              "tables": len(found), "seconds": round(time.monotonic() - started, 1)}
    manifest["verification"] = result
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return result


# --- Restore -------------------------------------------------------------------------------------------------


def restore(folder: Path, confirmed: bool, runner: Runner = run, active: Callable[[], List[Dict[str, str]]] = active_runs) -> List[str]:
    """Replace the platform's Postgres, MinIO, and Kafka volumes with ``folder``. Returns the steps done."""
    if not confirmed:
        raise BackupError("A restore replaces every table, the catalog, Dagster's history, and the change feed's "
                          "topics. Run it again with --yes (run_job restore-backup -Backup <name> -Yes).")
    manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    problems = check_files(folder, manifest)
    if problems:
        raise BackupError(f"The backup is damaged: {'; '.join(problems)}")
    try:
        busy = active()
    except OSError:
        busy = []  # Dagster is down: nothing runs
    if busy:
        raise BackupError(f"A pipeline run is active ({', '.join(r['run_id'][:8] for r in busy)}): let it end first.")
    steps = []
    runner([*COMPOSE, "--profile", "lab", "down", "--remove-orphans"])
    steps.append("stopped the stack")
    for volume in RESTORED_VOLUMES:
        runner(["docker", "volume", "rm", "-f", volume])
    steps.append(f"removed {', '.join(RESTORED_VOLUMES)}")
    runner([*COMPOSE, "up", "-d", "postgres", "minio"])
    runner(["docker", "exec", POSTGRES_CONTAINER, "sh", "-c", f"for i in $(seq 1 {WAIT_SECONDS}); do "
            'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null && exit 0; sleep 1; done; exit 1'])
    mount = f"{folder}:/backup:ro"
    runner(["docker", "run", "--rm", "-v", f"{RESTORED_VOLUMES[1]}:/data", "-v", mount, TOOL_IMAGE, "tar", "-C", "/data",
            "-xf", "/backup/minio.tar"])
    steps.append("restored the object store")
    runner(["docker", "cp", f"{folder / 'postgres'}/.", f"{POSTGRES_CONTAINER}:/tmp/novalake-restore"])
    for dump in sorted(name for name in manifest["files"] if name.startswith("postgres/")):
        database = Path(dump).stem
        runner(["docker", "exec", POSTGRES_CONTAINER, "sh", "-c",
                f'psql -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE IF EXISTS \\"{database}\\" WITH (FORCE)" && '
                f'pg_restore -U "$POSTGRES_USER" -d postgres --create /tmp/novalake-restore/{database}.dump'])
    runner(["docker", "exec", POSTGRES_CONTAINER, "rm", "-rf", "/tmp/novalake-restore"])
    steps.append(f"restored {len([f for f in manifest['files'] if f.startswith('postgres/')])} databases")
    steps.append("next: run_job up (the connector snapshots ops into new topics; Bronze rebuilds)")
    return steps


# --- Command line --------------------------------------------------------------------------------------------


def find(name: str, root: Optional[Path] = None) -> Path:
    found = backups(root)
    if not found:
        raise BackupError(f"No backup in {root or backup_dir()}")
    if not name or name == "latest":
        return found[-1].path
    for backup in found:
        if backup.path.name == name:
            return backup.path
    raise BackupError(f"No backup named {name}: {', '.join(b.path.name for b in found)}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m platform_ops.backup", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("create", "verify", "restore", "list", "prune", "count"))
    parser.add_argument("name", nargs="?", default="", help="the backup folder's name (default: the latest)")
    parser.add_argument("--yes", action="store_true", help="confirm a restore")
    parser.add_argument("--ref", default="main")
    parser.add_argument("--wait", type=float, default=0)
    args = parser.parse_args(argv)
    try:
        if args.command == "count":
            print(json.dumps(count_rows(args.ref, args.wait)))
        elif args.command == "create":
            folder = create()
            print(f"Backup {folder.name} written to {folder.parent} in {json.loads((folder / MANIFEST).read_text())['seconds']} s.")
        elif args.command == "verify":
            result = verify(find(args.name))
            print(("Verified: " if result["passed"] else "Verification failed: ") + json.dumps(result))
            return 0 if result["passed"] else 1
        elif args.command == "restore":
            for step in restore(find(args.name), args.yes):
                print(step)
        elif args.command == "prune":
            print(f"Removed: {', '.join(prune()) or 'nothing'}")
        else:
            for backup in backups():
                state = "verified" if backup.verified else "not verified"
                print(f"{backup.path.name}  {state}  {backup.manifest.get('seconds')} s")
    except BackupError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
