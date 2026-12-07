"""Read-only SQL for agents over DuckDB (ADR-018).

Defense in depth, in this order:

1. The catalog is attached READ_ONLY (``core.duck``), so tables cannot change.
2. Only one statement, and only SELECT statements (``SELECT``, ``WITH``, ``DESCRIBE``, ``SHOW``,
   ``SUMMARIZE``). ``COPY``, ``ATTACH``, ``INSTALL``, ``SET``, ``PRAGMA`` and the rest are refused.
3. The local and HTTP file systems are disabled and the configuration is locked, so a query cannot
   read container files (``read_csv('/etc/...')``) or reach the network. Iceberg tables on MinIO
   (S3) stay readable. The MinIO secret is redacted by DuckDB.
4. Results are capped in rows and the query is interrupted after a timeout.
"""

import threading
from dataclasses import dataclass
from typing import Any, Callable, List, Optional

from core.duck import connect

DISABLED_FILESYSTEMS = "LocalFileSystem,HTTPFileSystem"
MAX_ROWS = 500
DEFAULT_ROWS = 100
TIMEOUT_SECONDS = 60.0
CELL_TEXT_LIMIT = 500


class QueryRefused(ValueError):
    """The SQL is not a single read-only SELECT statement."""


@dataclass(frozen=True)
class QueryResult:
    columns: List[str]
    rows: List[List[Any]]
    truncated: bool


def harden(connection: Any) -> Any:
    """Close the file and network escape hatches, then lock the configuration."""
    connection.execute(f"SET disabled_filesystems='{DISABLED_FILESYSTEMS}'")
    connection.execute("SET autoinstall_known_extensions=false")
    connection.execute("SET autoload_known_extensions=false")
    connection.execute("SET lock_configuration=true")
    return connection


def validate(connection: Any, sql: str) -> None:
    if not sql or not sql.strip():
        raise QueryRefused("Empty query.")
    try:
        statements = connection.extract_statements(sql)
    except Exception as error:  # duckdb.ParserException and friends
        raise QueryRefused(f"The query does not parse: {error}") from error
    if len(statements) != 1:
        raise QueryRefused(f"Send exactly one statement (got {len(statements)}).")
    kind = str(statements[0].type)
    if not kind.endswith(".SELECT"):
        raise QueryRefused(f"Only read-only SELECT statements are allowed (got {kind.split('.')[-1]}).")


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (list, tuple)):  # arrays such as _rejection_reasons stay lists, not their repr
        return [_jsonable(item) for item in value]
    text = str(value)
    return text if len(text) <= CELL_TEXT_LIMIT else text[:CELL_TEXT_LIMIT] + "..."


def run_query(
    sql: str,
    ref: str = "main",
    limit: int = DEFAULT_ROWS,
    timeout: float = TIMEOUT_SECONDS,
    connect_fn: Optional[Callable[[str], Any]] = None,
) -> QueryResult:
    """Run one read-only SELECT on the catalog at ``ref`` and return at most ``limit`` rows."""
    limit = max(1, min(int(limit), MAX_ROWS))
    connection = harden((connect_fn or connect)(ref))
    try:
        validate(connection, sql)
        timer = threading.Timer(timeout, connection.interrupt)
        timer.start()
        try:
            cursor = connection.execute(sql)
            columns = [column[0] for column in cursor.description or []]
            rows = cursor.fetchmany(limit + 1)
        finally:
            timer.cancel()
    finally:
        connection.close()
    return QueryResult(columns, [[_jsonable(v) for v in row] for row in rows[:limit]], len(rows) > limit)
