"""Transform bronze payments into validated silver payments."""

from typing import List

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.spark import create_spark_session, get_logger, table_identifier
from transformations.bronze_to_silver.common import (
    REFERENCE_PREFIX,
    QualityRule,
    SilverResult,
    capture_raw_record,
    combine,
    dedupe_latest,
    finalize_valid,
    publish_silver,
    reference,
    split_by_rules,
    with_reference_flag,
)

VALID_STATUSES = ["paid", "pending", "failed"]
VALID_PAYMENT_METHODS = ["credit_card", "debit_card", "paypal", "bank_transfer", "wallet"]

SILVER_COLUMNS = [
    "payment_id",
    "order_id",
    "payment_timestamp",
    "payment_method",
    "payment_status",
    "payment_amount",
    "currency",
    "_ingestion_timestamp",
    "_source_file",
]


def quality_rules() -> List[QualityRule]:
    return [
        QualityRule("invalid_payment_id", F.col("payment_id").rlike(r"^PAY\d{8}$")),
        QualityRule("invalid_order_id", F.col("order_id").rlike(r"^ORD\d{8}$")),
        QualityRule("missing_payment_timestamp", F.col("payment_timestamp").isNotNull()),
        QualityRule("invalid_payment_method", F.col("payment_method").isin(VALID_PAYMENT_METHODS)),
        QualityRule("invalid_payment_status", F.col("payment_status").isin(VALID_STATUSES)),
        QualityRule("negative_payment_amount", F.col("payment_amount") >= 0),
        QualityRule("unsupported_currency", F.col("currency") == F.lit("USD")),
    ]


def reference_rules() -> List[QualityRule]:
    order_exists = reference("order_exists")
    return [
        QualityRule("unknown_order", order_exists),
        QualityRule(
            "payment_before_order",
            ~order_exists | (F.col("payment_timestamp") >= reference("order_timestamp")),
        ),
    ]


def standardize_payments(df: DataFrame) -> DataFrame:
    return (
        df.withColumn("payment_id", F.upper(F.trim(F.col("payment_id"))))
        .withColumn("order_id", F.upper(F.trim(F.col("order_id"))))
        .withColumn("payment_timestamp", F.to_timestamp("payment_timestamp"))
        .withColumn("payment_method", F.lower(F.trim(F.col("payment_method"))))
        .withColumn("payment_status", F.lower(F.trim(F.col("payment_status"))))
        .withColumn("payment_amount", F.round(F.col("payment_amount").cast("decimal(12,2)"), 2))
        .withColumn("currency", F.upper(F.trim(F.col("currency"))))
    )


def transform_payments(bronze_df: DataFrame, silver_orders_df: DataFrame) -> SilverResult:
    standardized_df = standardize_payments(capture_raw_record(bronze_df))
    checked = split_by_rules(standardized_df, quality_rules())
    deduped_df = dedupe_latest(checked.valid, ["payment_id"])

    order_attributes = silver_orders_df.select(
        "order_id", F.col("order_timestamp").alias(f"{REFERENCE_PREFIX}order_timestamp")
    )
    flagged_df = with_reference_flag(deduped_df, silver_orders_df, "order_id", "order_exists").join(
        order_attributes, on="order_id", how="left"
    )
    referenced = split_by_rules(flagged_df, reference_rules())

    return SilverResult(
        valid=finalize_valid(referenced.valid, SILVER_COLUMNS),
        rejected=combine(checked, referenced),
    )


def main() -> None:
    logger = get_logger("novalake.jobs.transform.payments_silver")
    spark = create_spark_session("novalake_payments_bronze_to_silver")
    logger.info("Starting transform job: bronze.payments -> silver.payments")

    try:
        result = transform_payments(
            spark.table(table_identifier("bronze", "payments")),
            spark.table(table_identifier("silver", "orders")),
        )
        publish_silver(spark, "payments", result, logger)
        logger.info("Completed transform job: wrote table novalake.silver.payments")
    finally:
        spark.stop()
        logger.info("Spark session stopped")


if __name__ == "__main__":
    main()
