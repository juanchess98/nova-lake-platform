"""Create Dagster's storage database in the NovaLake Postgres service if it does not exist.

Postgres init scripts only run on an empty volume, so this runs at Dagster startup instead.
That way upgrading from Module 3.5 does not require ``run_job reset``.
"""

import os
import time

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


def main() -> None:
    connection = connect()
    connection.autocommit = True
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DAGSTER_DATABASE,))
            if cursor.fetchone() is None:
                try:
                    cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DAGSTER_DATABASE)))
                    print(f"Created database {DAGSTER_DATABASE}")
                except errors.DuplicateDatabase:
                    pass  # the webserver and the daemon start concurrently
    finally:
        connection.close()


if __name__ == "__main__":
    main()
