"""Shared helpers for Bronze to Silver transformation jobs.

Silver jobs evaluate named quality rules instead of silently filtering rows.
Records that fail any rule are routed to ``novalake.quarantine.<entity>`` with the
list of failed rule names and the original Bronze record, so humans and agents can
see exactly what was rejected and why.
"""

from dataclasses import dataclass
from logging import Logger
from typing import List, NamedTuple, Optional, Sequence

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.window import Window

from core.spark import QUARANTINE_NAMESPACE, ensure_namespace, table_identifier, write_iceberg_table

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


def capture_raw_record(df: DataFrame) -> DataFrame:
    """Store the original business columns as JSON before standardization."""
    business_columns = [column for column in df.columns if not column.startswith("_")]
    return df.withColumn(RAW_RECORD_COLUMN, F.to_json(F.struct(*business_columns)))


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


def publish_silver(
    spark: SparkSession,
    entity: str,
    result: SilverResult,
    logger: Logger,
) -> None:
    """Write valid records to Silver and rejected records to quarantine, then log a summary."""
    ensure_namespace(spark, "silver")
    write_iceberg_table(result.valid, "silver", entity)

    ensure_namespace(spark, QUARANTINE_NAMESPACE)
    write_iceberg_table(to_quarantine(result.rejected), QUARANTINE_NAMESPACE, entity)

    valid_count = spark.table(table_identifier("silver", entity)).count()
    quarantine_df = spark.table(table_identifier(QUARANTINE_NAMESPACE, entity))
    rejected_count = quarantine_df.count()
    logger.info(
        "Silver %s: %d valid rows, %d rejected rows (novalake.%s.%s)",
        entity,
        valid_count,
        rejected_count,
        QUARANTINE_NAMESPACE,
        entity,
    )
    if rejected_count:
        reason_counts = (
            quarantine_df.select(F.explode(REJECTION_REASONS_COLUMN).alias("reason"))
            .groupBy("reason")
            .count()
            .orderBy(F.col("count").desc())
            .collect()
        )
        for row in reason_counts:
            logger.warning("Silver %s rejection reason %s: %d rows", entity, row["reason"], row["count"])


def _drop_reference_columns(df: DataFrame) -> DataFrame:
    helper_columns = [column for column in df.columns if column.startswith(REFERENCE_PREFIX)]
    return df.drop(*helper_columns)
