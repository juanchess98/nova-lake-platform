"""Shared helpers for Bronze to Silver transformation jobs.

Silver jobs evaluate named quality rules instead of silently filtering rows.
Records that fail any rule are routed to ``novalake.quarantine.<entity>`` with the
list of failed rule names and the original Bronze record, so humans and agents can
see exactly what was rejected and why.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, NamedTuple, Optional, Sequence

from pyspark.sql import Column, DataFrame
from pyspark.sql import functions as F
from pyspark.sql.window import Window

from core import contracts
from core.config import QUARANTINE_NAMESPACE
from core.jobs import JobRun

# Monetary columns in the contract. Cast directly: rounding a decimal widens its precision (decimal(13,2)).
CONTRACT_DECIMAL = "decimal(12,2)"
RAW_RECORD_COLUMN = "_raw_record"
REJECTION_REASONS_COLUMN = "_rejection_reasons"
REJECTED_AT_COLUMN = "_rejected_at"
REFERENCE_PREFIX = "_ref_"


@dataclass(frozen=True)
class QualityRule:
    """A named check. ``condition`` evaluates to True when a record passes.

    A NULL condition counts as a failure.
    """

    name: str
    condition: Column


def _rule_condition(rule: contracts.ColumnRule) -> Column:
    column = F.col(rule.column)
    if rule.kind == contracts.PATTERN:
        return column.rlike(rule.params["pattern"])
    if rule.kind == contracts.ALLOWED_VALUES:
        return column.isin(rule.params["values"])
    if rule.kind == contracts.NOT_NULL:
        return column.isNotNull()
    if rule.kind == contracts.RANGE:
        condition = column.isNotNull()
        if "minimum" in rule.params:
            condition = condition & (column >= rule.params["minimum"])
        if "exclusive_minimum" in rule.params:
            condition = condition & (column > rule.params["exclusive_minimum"])
        if "maximum" in rule.params:
            condition = condition & (column <= rule.params["maximum"])
        return condition
    raise ValueError(f"Unknown contract rule kind '{rule.kind}' for {rule.name}")


def contract_rules(entity: str) -> List[QualityRule]:
    """Baseline record rules generated from the column constraints in metadata/datasets.yaml.

    Jobs add the rules the contract cannot express (cross-column arithmetic, reference checks).
    Call it inside the job, as Columns need an active Spark session.
    """
    return [
        QualityRule(rule.name, _rule_condition(rule))
        for rule in contracts.load_contract().entities[entity].column_rules()
    ]


class SilverResult(NamedTuple):
    valid: DataFrame
    rejected: DataFrame


def dedupe_latest(df: DataFrame, key_columns: List[str]) -> DataFrame:
    """Keep the latest record per business key based on ingestion metadata."""
    row_number_window = Window.partitionBy(*key_columns).orderBy(
        F.col("_ingestion_timestamp").desc_nulls_last(),
        F.col("_source_file").desc_nulls_last(),
    )
    return (
        df.withColumn("_row_num", F.row_number().over(row_number_window))
        .filter(F.col("_row_num") == 1)
        .drop("_row_num")
    )


def parse_boolean(column_name: str) -> Column:
    """Parse truthy/falsy textual values from CSV into Spark booleans."""
    normalized = F.lower(F.trim(F.col(column_name)))
    return (
        F.when(normalized.isin("true", "1", "yes", "y"), F.lit(True))
        .when(normalized.isin("false", "0", "no", "n"), F.lit(False))
        .otherwise(F.lit(None).cast("boolean"))
    )


def capture_raw_record(df: DataFrame, entity: str) -> DataFrame:
    """Store the original business columns as JSON before standardization, then keep the contract columns.

    A source column the contract does not declare is flagged in Bronze (``no_unexpected_columns``, WARN):
    the table stays usable, so Silver must not pass the column on (it would fail ``matches_contract_schema``).
    The column stays visible in ``_raw_record``, which quarantine keeps for rejected rows.
    """
    business_columns = [column for column in df.columns if not column.startswith("_")]
    captured = df.withColumn(RAW_RECORD_COLUMN, F.to_json(F.struct(*business_columns)))
    declared = set(contracts.load_contract().entities[entity].column_names)
    return captured.drop(*[column for column in business_columns if column not in declared])


def split_by_rules(df: DataFrame, rules: Sequence[QualityRule]) -> SilverResult:
    """Split records into those passing every rule and those failing at least one."""
    failed_rule_names = [
        F.when(~F.coalesce(rule.condition, F.lit(False)), F.lit(rule.name)) for rule in rules
    ]
    flagged = df.withColumn(
        REJECTION_REASONS_COLUMN,
        F.filter(F.array(*failed_rule_names), lambda reason: reason.isNotNull()),
    )
    valid = flagged.filter(F.size(REJECTION_REASONS_COLUMN) == 0).drop(REJECTION_REASONS_COLUMN)
    rejected = flagged.filter(F.size(REJECTION_REASONS_COLUMN) > 0)
    return SilverResult(valid=valid, rejected=_drop_reference_columns(rejected))


def with_reference_flag(df: DataFrame, reference_df: DataFrame, key: str, flag_name: str) -> DataFrame:
    """Add a boolean ``_ref_<flag_name>`` column telling whether ``key`` exists in ``reference_df``."""
    flag_column = f"{REFERENCE_PREFIX}{flag_name}"
    keys = reference_df.select(key).distinct().withColumn(flag_column, F.lit(True))
    return df.join(keys, on=key, how="left").withColumn(
        flag_column, F.coalesce(F.col(flag_column), F.lit(False))
    )


def reference(flag_name: str) -> Column:
    """Column helper for a reference flag or attribute added by a ``_ref_`` join."""
    return F.col(f"{REFERENCE_PREFIX}{flag_name}")


def combine(*results: SilverResult) -> DataFrame:
    """Union the rejected records from several validation stages."""
    rejected = [result.rejected for result in results]
    combined = rejected[0]
    for other in rejected[1:]:
        combined = combined.unionByName(other, allowMissingColumns=True)
    return combined


def finalize_valid(df: DataFrame, columns: Optional[Sequence[str]] = None) -> DataFrame:
    """Remove technical helper columns from valid records, optionally fixing column order."""
    cleaned = _drop_reference_columns(df).drop(RAW_RECORD_COLUMN)
    if columns is None:
        return cleaned
    return cleaned.select(*[column for column in columns if column != RAW_RECORD_COLUMN])


def to_quarantine(rejected_df: DataFrame) -> DataFrame:
    """Shape rejected records for the quarantine table."""
    return _drop_reference_columns(rejected_df).withColumn(REJECTED_AT_COLUMN, F.current_timestamp())


def rejection_summary(quarantine_df: DataFrame) -> Dict[str, Any]:
    """Rejected-row counts per rule name, for logs and Dagster materialization metadata."""
    rows = (
        quarantine_df.select(F.explode(REJECTION_REASONS_COLUMN).alias("reason"))
        .groupBy("reason")
        .count()
        .orderBy(F.col("count").desc())
        .collect()
    )
    return {"rejections_by_reason": {row["reason"]: row["count"] for row in rows}}


def publish_silver(job: JobRun, entity: str, result: SilverResult) -> None:
    """Publish valid records to Silver and rejected records to quarantine, with checks for both."""
    valid_df = job.publish("silver", entity, result.valid)
    quarantine_df = job.publish(QUARANTINE_NAMESPACE, entity, to_quarantine(result.rejected), rejection_summary)

    rejected_count = quarantine_df.count()
    job.logger.info(
        "Silver %s: %d valid rows, %d rejected rows (novalake.%s.%s)",
        entity,
        valid_df.count(),
        rejected_count,
        QUARANTINE_NAMESPACE,
        entity,
    )
    if rejected_count:
        for reason, count in rejection_summary(quarantine_df)["rejections_by_reason"].items():
            job.logger.warning("Silver %s rejection reason %s: %d rows", entity, reason, count)


def _drop_reference_columns(df: DataFrame) -> DataFrame:
    helper_columns = [column for column in df.columns if column.startswith(REFERENCE_PREFIX)]
    return df.drop(*helper_columns)
