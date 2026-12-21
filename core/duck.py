"""DuckDB: the second engine and the read path for interactive queries and agents (ADR-013).

DuckDB attaches the same Nessie Iceberg REST catalog as Spark, under the same name, so
``novalake.gold.daily_revenue`` means the same table in both engines. The catalog is attached
READ_ONLY: Spark remains the only writer, and every write goes through a pipeline run.

Command line (inside a NovaLake container)::

    python -m core.duck "SELECT * FROM novalake.gold.daily_revenue ORDER BY order_date LIMIT 5"
    python -m core.duck --ref run-1a2b3c4d "SELECT count(*) FROM novalake.silver.orders"
"""

import argparse
import os
import sys
from typing import Any, Dict, List, Optional

from core.config import (
    ICEBERG_CATALOG,
    S3_ACCESS_KEY,
    S3_REGION,
    S3_SECRET_KEY,
    catalog_uri,
    s3_endpoint_authority,
    s3_ssl_enabled,
)

EXTENSIONS = ("httpfs", "iceberg")
EXTENSION_DIRECTORY_ENV_VAR = "DUCKDB_EXTENSION_DIRECTORY"


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def setup_statements(ref: str = "", alias: str = ICEBERG_CATALOG) -> List[str]:
    """SQL that gives a DuckDB connection MinIO access and attaches the catalog at ``ref`` (read-only), as
    ``alias`` (the catalog's own name by default, so table names match Spark's)."""
    endpoint = catalog_uri(ref)
    return [
        "CREATE OR REPLACE SECRET novalake_minio ("
        f"TYPE s3, KEY_ID {_literal(S3_ACCESS_KEY)}, SECRET {_literal(S3_SECRET_KEY)}, "
        f"ENDPOINT {_literal(s3_endpoint_authority())}, URL_STYLE 'path', "
        f"USE_SSL {str(s3_ssl_enabled()).lower()}, REGION {_literal(S3_REGION)})",
        # Nessie does not vend MinIO credentials (no STS locally), so DuckDB uses the secret above.
        f"ATTACH {_literal(ICEBERG_CATALOG)} AS {alias} ("
        f"TYPE iceberg, ENDPOINT {_literal(endpoint)}, AUTHORIZATION_TYPE 'none', "
        "ACCESS_DELEGATION_MODE 'none', READ_ONLY)",
    ]


def connect(ref: str = "") -> Any:
    """Open an in-memory DuckDB connection with the NovaLake catalog attached at ``ref`` (default: current ref)."""
    return connect_refs({ICEBERG_CATALOG: ref})


def connect_refs(refs: Dict[str, str]) -> Any:
    """One connection with the catalog attached once per ``{alias: ref}`` (Module 12: compare two branches, or a
    branch and a past commit ``main@<hash>``, in one query)."""
    import duckdb

    config = {}
    if os.getenv(EXTENSION_DIRECTORY_ENV_VAR):
        # The images install the extensions at build time, so queries never download them.
        config["extension_directory"] = os.environ[EXTENSION_DIRECTORY_ENV_VAR]
    connection = duckdb.connect(config=config)
    for extension in EXTENSIONS:
        connection.load_extension(extension)
    for index, (alias, ref) in enumerate(refs.items()):
        statements = setup_statements(ref, alias)
        for statement in statements if index == 0 else statements[1:]:  # one MinIO secret
            connection.execute(statement)
    return connection


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Query NovaLake Iceberg tables with DuckDB (read-only).")
    parser.add_argument("sql", help="SQL to run, for example: SELECT * FROM novalake.gold.daily_revenue LIMIT 5")
    parser.add_argument("--ref", default="", help="Nessie branch or tag to read (default: main).")
    args = parser.parse_args(argv)

    connection = connect(args.ref)
    connection.sql(args.sql).show(max_rows=100, max_width=200)
    return 0


if __name__ == "__main__":
    sys.exit(main())
