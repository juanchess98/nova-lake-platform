"""Table-level data checks evaluated after a table is published.

Silver ``QualityRule``s decide which records are valid. ``DataCheck``s run on the published
table and decide whether the table as a whole can be trusted by downstream products:
an empty table, a duplicated primary key, or an out-of-range KPI. Each check has a severity:

- ``ERROR``: downstream assets must not use the table. In Dagster the check is blocking.
- ``WARN``: the table is usable, but someone should look at it.

Checks are plain data, so the orchestrator can declare them without a Spark session, and
the job that writes the table evaluates them.
"""

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Sequence, Tuple

from pyspark.sql import Column, DataFrame
from pyspark.sql import functions as F

ERROR = "ERROR"
WARN = "WARN"

Evaluation = Tuple[bool, Dict[str, Any]]


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    severity: str
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DataCheck:
    """A named table check. ``evaluate`` returns (passed, metadata)."""

    name: str
    description: str
    evaluate: Callable[[DataFrame], Evaluation]
    severity: str = ERROR
    # Other tables (``layer.table``) the check reads: they must be built before the checked table.
    reads: Tuple[str, ...] = ()

    def run(self, df: DataFrame) -> CheckResult:
        passed, metadata = self.evaluate(df)
        return CheckResult(self.name, bool(passed), self.severity, metadata)


def not_empty() -> DataCheck:
    def evaluate(df: DataFrame) -> Evaluation:
        row_count = df.count()
        return row_count > 0, {"row_count": row_count}

    return DataCheck("not_empty", "The table has at least one row.", evaluate)


def is_empty(name: str, description: str, severity: str = WARN) -> DataCheck:
    def evaluate(df: DataFrame) -> Evaluation:
        row_count = df.count()
        return row_count == 0, {"row_count": row_count}

    return DataCheck(name, description, evaluate, severity)


def unique(*columns: str) -> DataCheck:
    key = list(columns)

    def evaluate(df: DataFrame) -> Evaluation:
        duplicated_keys = df.groupBy(*key).count().filter(F.col("count") > 1).count()
        return duplicated_keys == 0, {"duplicated_keys": duplicated_keys, "key": ", ".join(key)}

    return DataCheck(f"unique_{'_'.join(key)}", f"Each ({', '.join(key)}) appears once.", evaluate)


def references(column: str, table: str, ref_column: str) -> DataCheck:
    """Every non-NULL ``column`` value has a row in ``table`` (``layer.table``) with that ``ref_column``.

    The dimensional model's relationships (ADR-022): a fact row whose key is missing from its dimension would
    drop out of, or be miscounted by, every measure grouped by that dimension.
    """
    layer, name = table.split(".")

    def evaluate(df: DataFrame) -> Evaluation:
        from core.spark import table_identifier  # core.spark imports the contract; keep this module light

        referenced = df.sparkSession.table(table_identifier(layer, name)).select(F.col(ref_column).alias("_referenced"))
        values = df.select(column).filter(F.col(column).isNotNull()).distinct()
        missing = values.join(referenced.distinct(), F.col(column) == F.col("_referenced"), "left_anti")
        missing_count = missing.count()
        sample = sorted(str(row[column]) for row in missing.limit(5).collect())
        return missing_count == 0, {
            "missing_values": missing_count,
            "sample": ", ".join(sample),
            "references": f"{table}.{ref_column}",
        }

    return DataCheck(
        f"{column}_in_{name}", f"Every {column} has a row in {table} ({ref_column}).", evaluate, reads=(table,)
    )


def single_value(column: str, description: str = "") -> DataCheck:
    """All rows share one value of ``column`` (an empty table passes). NULL counts as a value."""

    def evaluate(df: DataFrame) -> Evaluation:
        values = [row[column] for row in df.select(column).distinct().limit(10).collect()]
        return len(values) <= 1, {"distinct_values": len(values), "values": ", ".join(sorted(str(v) for v in values))}

    return DataCheck(f"single_{column}", description or f"Every row has the same {column}.", evaluate)


CDC_SOURCE_COLUMNS = "_cdc_columns"  # ingestion/cdc/bronze.py: the columns each source row had


def _cdc_rows(df: DataFrame) -> DataFrame:
    """CDC rows whose source columns are known (NULL for deletes and for rows loaded before the column existed)."""
    return df.filter(F.col(CDC_SOURCE_COLUMNS).isNotNull())


def has_columns(columns: Sequence[str]) -> DataCheck:
    """Every contract column is in the table and, for CDC loads, in every source row Debezium sent."""
    expected = list(columns)

    def evaluate(df: DataFrame) -> Evaluation:
        missing = [column for column in expected if column not in df.columns]
        if missing or CDC_SOURCE_COLUMNS not in df.columns:
            return not missing, {"missing_columns": missing}
        # The table always has the contract columns (events are parsed with the contract schema): a column
        # dropped from ops shows up as rows whose source did not send it.
        counts = _cdc_rows(df).agg(
            *[F.sum(F.when(~F.array_contains(CDC_SOURCE_COLUMNS, c), 1).otherwise(0)).alias(c) for c in expected]
        ).first()
        rows = {column: int(counts[column] or 0) for column in expected if counts[column]}
        return not rows, {"missing_columns": sorted(rows), "source": "cdc", "rows_missing_columns": rows}

    return DataCheck("has_contract_columns", "Every column in the dataset contract is present.", evaluate)


def no_unexpected_columns(columns: Sequence[str]) -> DataCheck:
    """WARN when a source adds columns the contract does not know. Technical columns (``_*``) are ignored."""
    expected = set(columns)

    def evaluate(df: DataFrame) -> Evaluation:
        unexpected = [column for column in df.columns if column not in expected and not column.startswith("_")]
        if CDC_SOURCE_COLUMNS not in df.columns:
            return not unexpected, {"unexpected_columns": unexpected}
        # CDC: the source columns are in each row's _cdc_columns, not in the table schema.
        per_column = (
            _cdc_rows(df)
            .select(F.explode(CDC_SOURCE_COLUMNS).alias("column"))
            .filter(~F.col("column").isin(list(expected)))
            .groupBy("column")
            .count()
            .collect()
        )
        rows = {row["column"]: int(row["count"]) for row in per_column}
        unexpected = sorted(set(unexpected) | set(rows))
        return not unexpected, {"unexpected_columns": unexpected, "source": "cdc", "rows_with_unexpected_columns": rows}

    return DataCheck(
        "no_unexpected_columns",
        "The source has no columns beyond the dataset contract (new columns need a contract change).",
        evaluate,
        WARN,
    )


def replication_slot_wal_in_range() -> DataCheck:
    """WARN when Postgres retains more than half of its WAL limit for the change feed (Module 12, ADR-025).

    Past the limit (``max_slot_wal_keep_size``) Postgres drops the replication slot, and the connector must take a
    new snapshot. The table stays usable. Tables loaded from CSV files (no ``_cdc_op`` column) pass.
    """

    def evaluate(df: DataFrame) -> Evaluation:
        if "_cdc_op" not in df.columns:
            return True, {"source": "csv"}
        from core import cdc

        threshold = cdc.wal_warn_bytes()
        try:
            slot = cdc.replication_slot()
        except Exception as error:  # noqa: BLE001 - an unreadable slot is reported, not raised
            return False, {"error": f"{type(error).__name__}: {str(error)[:200]}", "warn_above_bytes": threshold}
        if slot is None:
            return False, {"slot": cdc.SLOT_NAME, "exists": False, "warn_above_bytes": threshold}
        retained = int(slot.get("retained_wal_bytes") or 0)
        metadata = {"retained_wal_bytes": retained, "warn_above_bytes": threshold,
                    "limit_bytes": cdc.WAL_LIMIT_BYTES, "wal_status": slot.get("wal_status"), "active": slot.get("active")}
        return retained <= threshold and slot.get("wal_status") != "lost", metadata

    return DataCheck(
        "replication_slot_wal_in_range",
        "Postgres retains less than half of its WAL limit for the change feed (CDC loads only).",
        evaluate,
        WARN,
    )


def cdc_connector_running() -> DataCheck:
    """WARN when the Debezium connector feeding a CDC-loaded table is not running (Module 8, ADR-019).

    The table stays usable: it holds every change Kafka captured, but changes made in Postgres since the
    connector stopped are missing. Tables loaded from CSV files (no ``_cdc_op`` column) pass.
    """

    def evaluate(df: DataFrame) -> Evaluation:
        if "_cdc_op" not in df.columns:
            return True, {"source": "csv"}
        from core.cdc import CdcError, ConnectClient

        try:
            status = ConnectClient().status()
        except CdcError as error:
            return False, {"state": "UNREACHABLE", "error": str(error)}
        return status.running, status.summary()

    return DataCheck(
        "cdc_connector_running",
        "The Debezium connector that captures this table's changes is running (CDC loads only).",
        evaluate,
        WARN,
    )


def matches_schema(schema: Dict[str, str]) -> DataCheck:
    """Every contract column exists with the contract type. Technical columns (``_*``) may be added."""
    expected = dict(schema)

    def evaluate(df: DataFrame) -> Evaluation:
        actual = {field.name: field.dataType.simpleString() for field in df.schema.fields}
        missing = [column for column in expected if column not in actual]
        mismatched = {
            column: f"expected {kind}, got {actual[column]}"
            for column, kind in expected.items()
            if column in actual and actual[column] != kind
        }
        unexpected = [column for column in actual if column not in expected and not column.startswith("_")]
        passed = not missing and not mismatched and not unexpected
        return passed, {"missing_columns": missing, "type_mismatches": mismatched, "unexpected_columns": unexpected}

    return DataCheck(
        "matches_contract_schema",
        "Columns and types match metadata/datasets.yaml (technical _ columns allowed).",
        evaluate,
    )


def rows_satisfy(name: str, description: str, condition: Callable[[], Column], severity: str = ERROR) -> DataCheck:
    """Every row must satisfy ``condition``. NULL counts as a failure.

    ``condition`` is a function because Columns need an active Spark session.
    """

    def evaluate(df: DataFrame) -> Evaluation:
        # Count with an aggregate instead of filter(): Spark 3.5 tries to push a NOT(coalesce(...)) filter down to
        # Iceberg (DSv2) scans and fails with an internal assertion in PushablePredicate.
        failing = F.when(condition(), F.lit(0)).otherwise(F.lit(1))  # NULL condition -> otherwise -> failure
        failed_rows = df.agg(F.coalesce(F.sum(failing), F.lit(0)).alias("failed")).collect()[0]["failed"]
        return failed_rows == 0, {"failed_rows": int(failed_rows)}

    return DataCheck(name, description, evaluate, severity)


def between(column: str, low: float, high: float) -> Callable[[], Column]:
    return lambda: F.col(column).between(low, high)


def at_least(column: str, minimum: float) -> Callable[[], Column]:
    return lambda: F.col(column) >= minimum
