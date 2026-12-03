"""Transform bronze orders into validated silver orders."""

from typing import List

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier
from transformations.bronze_to_silver.common import (
    CONTRACT_DECIMAL,
    QualityRule,
    SilverResult,
    capture_raw_record,
    combine,
    contract_rules,
    dedupe_latest,
    finalize_valid,
    publish_silver_incremental,
    reference,
    split_by_rules,
    with_reference_flag,
)


def quality_rules() -> List[QualityRule]:
    """Contract rules (metadata/datasets.yaml) plus the cross-column rules the contract cannot express."""
    return contract_rules("orders") + [
        QualityRule(
            "total_amount_mismatch",
            F.round(F.col("subtotal_amount") + F.col("tax_amount") + F.col("shipping_amount"), 2)
            == F.col("total_amount"),
        ),
    ]


def reference_rules() -> List[QualityRule]:
    return [
        QualityRule("unknown_customer", reference("customer_exists")),
    ]


def standardize_orders(df: DataFrame) -> DataFrame:
    return (
        df.withColumn("order_id", F.upper(F.trim(F.col("order_id"))))
        .withColumn("customer_id", F.upper(F.trim(F.col("customer_id"))))
        .withColumn("order_timestamp", F.to_timestamp("order_timestamp"))
        .withColumn("order_status", F.lower(F.trim(F.col("order_status"))))
        .withColumn("currency", F.upper(F.trim(F.col("currency"))))
        .withColumn("subtotal_amount", F.col("subtotal_amount").cast(CONTRACT_DECIMAL))
        .withColumn("tax_amount", F.col("tax_amount").cast(CONTRACT_DECIMAL))
        .withColumn("shipping_amount", F.col("shipping_amount").cast(CONTRACT_DECIMAL))
        .withColumn("total_amount", F.col("total_amount").cast(CONTRACT_DECIMAL))
        .withColumn("payment_method", F.lower(F.trim(F.col("payment_method"))))
    )


def transform_orders(bronze_df: DataFrame, silver_customers_df: DataFrame) -> SilverResult:
    standardized_df = standardize_orders(capture_raw_record(bronze_df, "orders"))
    checked = split_by_rules(standardized_df, quality_rules())
    deduped_df = dedupe_latest(checked.valid, ["order_id"])

    flagged_df = with_reference_flag(deduped_df, silver_customers_df, "customer_id", "customer_exists")
    referenced = split_by_rules(flagged_df, reference_rules())

    return SilverResult(
        valid=finalize_valid(referenced.valid, standardized_df.columns),
        rejected=combine(checked, referenced),
    )


def main() -> None:
    logger = get_logger("novalake.jobs.transform.orders_silver")

    with spark_job("novalake_orders_bronze_to_silver", logger) as job:
        parents = (
            job.spark.table(table_identifier("silver", "customers")),
        )
        publish_silver_incremental(
            job,
            "orders",
            job.spark.table(table_identifier("bronze", "orders")),
            lambda bronze: transform_orders(bronze, *parents),
            scope_column="order_id",
        )


if __name__ == "__main__":
    main()
