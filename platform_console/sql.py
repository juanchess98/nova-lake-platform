"""The SQL page (ADR-024, Module 11 phase 6.3): one read-only SELECT on the chosen environment's data.

It runs through the ``query`` read tool, as agents do: DuckDB on the environment's Nessie branch, guarded by
``platform_mcp.readonly_sql`` (one statement, SELECT only). The console adds no SQL of its own: a business number
comes from a governed measure (the metrics pages), not from a query written here.
"""

from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple, Type

try:
    import duckdb

    QUERY_ERRORS: Tuple[Type[BaseException], ...] = (duckdb.Error,)  # a bad table or column name, a type error
except ImportError:  # pragma: no cover - the console image has DuckDB
    QUERY_ERRORS = ()

ROW_LIMIT = 200
MAX_LENGTH = 5000
EXAMPLES = (
    "SELECT * FROM novalake.gold.daily_revenue ORDER BY order_date DESC",
    "SELECT order_status, count(*) AS orders FROM novalake.silver.orders GROUP BY order_status ORDER BY orders DESC",
    "SELECT * FROM novalake.quarantine.orders",
)


@dataclass
class Answer:
    sql: str = ""
    ref: str = ""
    columns: List[str] = field(default_factory=list)
    rows: List[List[Any]] = field(default_factory=list)
    truncated: bool = False
    refused: Optional[str] = None  # the guard or DuckDB said no: the person's query, not a service, is at fault

    @property
    def ran(self) -> bool:
        return bool(self.sql) and self.refused is None


def clean(text: str) -> str:
    return (text or "").strip()[:MAX_LENGTH]


def run(read: Any, sql: str, ref: str) -> Answer:
    """Run the query on ``ref``. A refused or failing query becomes ``refused`` with the reason; a service that
    does not answer raises (the page says which)."""
    sql = clean(sql)
    if not sql:
        return Answer()
    try:
        result = read.query(sql, ref=ref, limit=ROW_LIMIT)
    except ValueError as error:  # readonly_sql.QueryRefused
        return Answer(sql=sql, ref=ref, refused=str(error))
    except QUERY_ERRORS as error:  # DuckDB refused the query itself: say what it said
        return Answer(sql=sql, ref=ref, refused=str(error).strip().splitlines()[0][:500])
    return Answer(
        sql=sql, ref=result.get("ref", ref), columns=list(result.get("columns", [])),
        rows=[list(row) for row in result.get("rows", [])], truncated=bool(result.get("truncated")),
    )
