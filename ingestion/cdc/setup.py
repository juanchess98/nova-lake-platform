"""Prepare the CDC source (Module 8, ADR-019): the ``cdc-setup`` Compose service runs it at every start.

1. Create the ``ops`` schema if it is missing (``sql/postgres_init/001_init_ops_schema.sql``, idempotent).
2. Seed ``ops`` from ``data/raw`` when it is empty, in foreign-key order.
3. Register the Debezium connector, or update its configuration, and wait until it runs.

Every step is idempotent: a seeded database and a registered connector are left as they are.
"""

import csv
import sys
import time
from pathlib import Path
from typing import Callable, Iterable, List

from core import cdc
from core.config import PROJECT_ROOT, RAW_DATA_DIR, postgres_dsn
from core.contracts import load_contract

SCHEMA_SQL = PROJECT_ROOT / "sql" / "postgres_init" / "001_init_ops_schema.sql"
# Parents before children, so the foreign keys of ops hold while loading.
LOAD_ORDER = ("customers", "products", "orders", "order_items", "payments", "shipments")
WAIT_SECONDS = 180


def log(message: str) -> None:
    print(f"[cdc-setup] {message}", flush=True)


def wait_for(what: str, ready: Callable[[], bool], timeout: float = WAIT_SECONDS) -> None:
    deadline = time.monotonic() + timeout
    while not ready():
        if time.monotonic() > deadline:
            raise TimeoutError(f"{what} was not ready after {timeout:.0f}s")
        time.sleep(3)


def _postgres_ready() -> bool:
    import psycopg2

    try:
        psycopg2.connect(postgres_dsn(), connect_timeout=5).close()
        return True
    except psycopg2.OperationalError:
        return False


def csv_header(path: Path) -> List[str]:
    with path.open(newline="", encoding="utf-8") as handle:
        return next(csv.reader(handle))


def seed_ops(entities: Iterable[str] = LOAD_ORDER, raw_dir: Path = RAW_DATA_DIR) -> bool:
    """Load the raw CSV files into ops when ops.customers is empty. Returns whether it loaded anything."""
    import psycopg2

    with psycopg2.connect(postgres_dsn()) as connection, connection.cursor() as cursor:
        cursor.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
        cursor.execute("SELECT count(*) FROM ops.customers")
        if cursor.fetchone()[0]:
            log("ops already has data: not seeding")
            return False
        for entity in entities:
            path = raw_dir / Path(load_contract().entities[entity].file_path).name
            columns = ", ".join(csv_header(path))
            with path.open(encoding="utf-8") as handle:
                cursor.copy_expert(f"COPY ops.{entity} ({columns}) FROM STDIN WITH (FORMAT csv, HEADER true)", handle)
            log(f"seeded ops.{entity}: {cursor.rowcount} rows from {path.relative_to(PROJECT_ROOT).as_posix()}")
    return True


def register_connector(client: cdc.ConnectClient) -> cdc.ConnectorStatus:
    client.put_config(cdc.connector_config(LOAD_ORDER))
    log(f"connector {cdc.CONNECTOR_NAME} registered")
    if client.status().state == "PAUSED":  # left paused, for example by an interrupted evaluation
        client.resume()
        log("connector was paused: resumed")
    deadline = time.monotonic() + WAIT_SECONDS
    status = client.status()
    while not status.running and time.monotonic() < deadline:
        if status.state == "FAILED" or any(task.get("state") == "FAILED" for task in status.tasks):
            break
        time.sleep(3)
        status = client.status()
    return status


def main() -> int:
    wait_for("Postgres", _postgres_ready)
    seed_ops()
    client = cdc.ConnectClient()
    wait_for("Kafka Connect", client.ready)
    status = register_connector(client)
    log(f"connector state: {status.summary()}")
    # ADR-024: topics created before the connector set the delete retention keep Kafka's 24-hour default.
    try:
        changed = cdc.ensure_topic_settings([cdc.topic(entity) for entity in LOAD_ORDER])
        log(f"topic settings {cdc.topic_settings()} applied to {len(changed)} topics")
    except Exception as error:  # noqa: BLE001 - reported; the connector still runs
        log(f"topic settings not applied: {error}")
    return 0 if status.running else 1


if __name__ == "__main__":
    sys.exit(main())
