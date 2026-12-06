"""Start Superset for NovaLake (Module 10, ADR-022), or export its dashboards.

    python novalake_bootstrap.py start           # the image's entrypoint
    python novalake_bootstrap.py export [dir]    # writes the dashboards as YAML, default /tmp/novalake-dashboards
    python novalake_bootstrap.py check           # every chart of every dashboard returns data

``start`` makes a fresh or upgraded Superset ready, then runs the web server:

1. creates the ``superset`` database in the NovaLake Postgres if it does not exist (Postgres init scripts only
   run on an empty volume, as for Dagster and Marquez);
2. upgrades Superset's metadata schema, creates the admin user, and syncs roles and permissions;
3. imports the reference dashboards from ``/opt/novalake-bi/dashboards`` (``bi/dashboards`` in the repository),
   with the Cube connection, its datasets, and their charts, overwriting what an earlier import created. The
   repository is the source of truth for reference dashboards; dashboards users build themselves are untouched.

``export`` writes every dashboard, with its charts, datasets, and database, as the YAML files of an import bundle.
The ``scripts/export_dashboards`` wrappers copy them out of the container into ``bi/dashboards`` so a change is
reviewed like code.
"""

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psycopg2
from psycopg2 import errors, sql

BUNDLE_DIR = Path(os.getenv("NOVALAKE_BI_DASHBOARDS", "/opt/novalake-bi/dashboards"))
DATABASE_FILE = "databases/Cube.yaml"
RUN_SERVER = "/app/docker/entrypoints/run-server.sh"
EXPORT_DIR = "/tmp/novalake-dashboards"
BUNDLE_METADATA = "version: 1.0.0\ntype: Dashboard\ntimestamp: '2026-01-01T00:00:00+00:00'\n"


def ensure_metadata_database(retries: int = 30, delay_seconds: float = 2.0) -> None:
    name = os.getenv("NOVALAKE_SUPERSET_DATABASE", "superset")
    for attempt in range(1, retries + 1):
        try:
            connection = psycopg2.connect(
                host=os.getenv("NOVALAKE_POSTGRES_HOST", "postgres"),
                port=int(os.getenv("NOVALAKE_POSTGRES_PORT", "5432")),
                user=os.environ["POSTGRES_USER"],
                password=os.environ["POSTGRES_PASSWORD"],
                dbname=os.environ["POSTGRES_DB"],
            )
            break
        except psycopg2.OperationalError:
            if attempt == retries:
                raise
            time.sleep(delay_seconds)
    connection.autocommit = True
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
            if cursor.fetchone() is None:
                try:
                    cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                    print(f"Created database {name}", flush=True)
                except errors.DuplicateDatabase:
                    pass
    finally:
        connection.close()


def superset(*args: str, check: bool = True) -> None:
    subprocess.run(["superset", *args], check=check)


def bundle_contents(directory: Path = BUNDLE_DIR) -> dict:
    """The bundle as the import command expects it: paths relative to the bundle root, plus ``metadata.yaml``."""
    contents = {
        path.relative_to(directory).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(directory.rglob("*.yaml"))
    }
    if contents:
        contents["metadata.yaml"] = BUNDLE_METADATA
    return contents


def as_admin() -> None:
    """Superset commands check permissions against ``g.user``, set by a web request otherwise."""
    from flask import g
    from superset import security_manager

    g.user = security_manager.find_user(username=os.getenv("NOVALAKE_SUPERSET_ADMIN_USER", "admin"))


def import_dashboards() -> None:
    contents = bundle_contents()
    if not contents:
        print(f"No dashboards to import in {BUNDLE_DIR}", flush=True)
        return
    from superset.app import create_app

    app = create_app()
    with app.app_context():
        from superset.commands.dashboard.importers.v1 import ImportDashboardsCommand

        as_admin()
        # The bundle has no password (exports mask it): the Cube SQL API password comes from .env.
        passwords = {DATABASE_FILE: os.getenv("NOVALAKE_CUBE_SQL_PASSWORD", "novalake_local_cube_password")}
        ImportDashboardsCommand(contents, passwords=passwords, overwrite=True).run()
    print(f"Imported {sum(1 for p in contents if p.startswith('dashboards/'))} dashboards from {BUNDLE_DIR}", flush=True)


def start() -> None:
    ensure_metadata_database()
    superset("db", "upgrade")
    # Fails harmlessly ("already exists") after the first start.
    superset(
        "fab", "create-admin",
        "--username", os.getenv("NOVALAKE_SUPERSET_ADMIN_USER", "admin"),
        "--firstname", "NovaLake", "--lastname", "Admin",
        "--email", "admin@novalake.localhost",
        "--password", os.getenv("NOVALAKE_SUPERSET_ADMIN_PASSWORD", "novalake_local_superset_password"),
        check=False,
    )
    superset("init")
    import_dashboards()
    os.execv("/bin/bash", ["/bin/bash", RUN_SERVER])


def export(directory: str = EXPORT_DIR) -> None:
    """Write every dashboard, with its charts, datasets, and database, as YAML files under ``directory``.

    File names drop the ``_<id>`` suffix Superset adds, and ``metadata.yaml`` (an export timestamp) is left out and
    rebuilt at import, so exporting unchanged dashboards from a fresh Superset produces no diff.
    """
    from superset.app import create_app

    app = create_app()
    with app.app_context():
        from superset import db
        from superset.commands.dashboard.export import ExportDashboardsCommand
        from superset.models.dashboard import Dashboard

        as_admin()
        ids = [dashboard_id for (dashboard_id,) in db.session.query(Dashboard.id).all()]
        target = Path(directory)
        shutil.rmtree(target, ignore_errors=True)
        for name, content in ExportDashboardsCommand(ids).run():
            if name == "metadata.yaml":
                continue
            path = target / re.sub(r"_\d+\.yaml$", ".yaml", name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content() if callable(content) else content, encoding="utf-8")
    print(f"Exported {len(ids)} dashboards to {directory}", flush=True)


def check() -> None:
    """Cube and Superset are up and every chart of every dashboard returns rows (exit 1 otherwise).

    Runs inside the container (scripts/bi_health), so it reaches Cube and Superset over the Docker network.
    """
    import requests

    cube = os.getenv("NOVALAKE_CUBE_URL", "http://cube:4000").rstrip("/")
    checks = {"Cube": f"{cube}/readyz", "Superset": f"http://localhost:{os.getenv('SUPERSET_PORT', '8088')}/health"}
    for name, url in checks.items():
        try:
            ready = requests.get(url, timeout=10).ok
        except requests.RequestException:
            ready = False
        print(f"{'OK' if ready else 'FAIL'}: {name} at {url}", flush=True)
        if not ready:
            sys.exit(1)

    api = f"http://localhost:{os.getenv('SUPERSET_PORT', '8088')}/api/v1"
    session = requests.Session()
    login = session.post(f"{api}/security/login", json={
        "username": os.getenv("NOVALAKE_SUPERSET_ADMIN_USER", "admin"),
        "password": os.getenv("NOVALAKE_SUPERSET_ADMIN_PASSWORD", "novalake_local_superset_password"),
        "provider": "db",
    })
    login.raise_for_status()
    session.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
    dashboards = session.get(f"{api}/dashboard/", params={"q": "(page_size:100)"}).json()["result"]
    failures = []
    for dashboard in dashboards:
        charts = session.get(f"{api}/dashboard/{dashboard['id']}/charts").json()["result"]
        for chart in charts:
            response = session.get(f"{api}/chart/{chart['id']}/data/")
            rows = response.json().get("result", [{}])[0].get("rowcount", 0) if response.ok else 0
            status = "OK" if response.ok and rows else "FAIL"
            print(f"{status}: {dashboard['dashboard_title']} / {chart['slice_name']}: {rows} rows", flush=True)
            if status == "FAIL":
                failures.append(chart["slice_name"])
    if not dashboards or failures:
        print(f"FAIL: {len(dashboards)} dashboards, charts without data: {failures}", flush=True)
        sys.exit(1)
    print(f"OK: {len(dashboards)} dashboards, every chart returns data from Cube", flush=True)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "start"
    {"start": start, "export": export, "check": check}[command](*sys.argv[2:])
