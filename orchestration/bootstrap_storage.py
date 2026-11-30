"""Create service databases (Dagster, Marquez) in the NovaLake Postgres service if they do not exist.

Postgres init scripts only run on an empty volume, so this runs when the services start instead.
That way upgrading from an earlier module does not require ``run_job reset``.

    python -m orchestration.bootstrap_storage            # dagster
    python -m orchestration.bootstrap_storage marquez    # Module 6 lineage store
"""

import os
import sys
import time
from typing import List, Optional

import psycopg2
from psycopg2 import errors, sql

DAGSTER_DATABASE = "dagster"


def connect(retries: int = 30, delay_seconds: float = 2.0):
    for attempt in range(1, retries + 1):
        try:
            return psycopg2.connect(
                host=os.getenv("NOVALAKE_POSTGRES_HOST", "postgres"),
                port=int(os.getenv("NOVALAKE_POSTGRES_PORT", "5432")),
                user=os.environ["POSTGRES_USER"],
                password=os.environ["POSTGRES_PASSWORD"],
                dbname=os.environ["POSTGRES_DB"],
            )
        except psycopg2.OperationalError:
            if attempt == retries:
                raise
            time.sleep(delay_seconds)


def ensure_database(cursor, name: str) -> None:
    cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
    if cursor.fetchone() is not None:
        return
    try:
        cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        print(f"Created database {name}")
    except errors.DuplicateDatabase:
        pass  # services that share a database (webserver and daemon) start concurrently


def main(argv: Optional[List[str]] = None) -> None:
    databases = (sys.argv[1:] if argv is None else argv) or [DAGSTER_DATABASE]
    connection = connect()
    connection.autocommit = True
    try:
        with connection.cursor() as cursor:
            for name in databases:
                ensure_database(cursor, name)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
