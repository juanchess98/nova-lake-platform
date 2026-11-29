"""Transform bronze orders into validated silver orders."""

from typing import List

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.spark import create_spark_session, get_logger, table_identifier
from transformations.bronze_to_silver.common import (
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

VALID_STATUSES = ["completed", "pending", "cancelled"]
VALID_PAYMENT_METHODS = ["credit_card", "debit_card", "paypal", "bank_transfer", "wallet"]


def quality_rules() -> List[QualityRule]:
    return [
        QualityRule("invalid_order_id", F.col("order_id").rlike(r"^ORD\d{8}$")),
        QualityRule("invalid_customer_id", F.col("customer_id").rlike(r"^CUST\d{6}$")),
        QualityRule("missing_order_timestamp", F.col("order_timestamp").isNotNull()),
        QualityRule("invalid_order_status", F.col("order_status").isin(VALID_STATUSES)),
        QualityRule("unsupported_currency", F.col("currency") == F.lit("USD")),
        QualityRule("negative_subtotal_amount", F.col("subtotal_amount") >= 0),
        QualityRule("negative_tax_amount", F.col("tax_amount") >= 0),
        QualityRule("negative_shipping_amount", F.col("shipping_amount") >= 0),
        QualityRule("invalid_payment_method", F.col("payment_method").isin(VALID_PAYMENT_METHODS)),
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
        .withColumn("subtotal_amount", F.round(F.col("subtotal_amount").cast("decimal(12,2)"), 2))
        .withColumn("tax_amount", F.round(F.col("tax_amount").cast("decimal(12,2)"), 2))
        .withColumn("shipping_amount", F.round(F.col("shipping_amount").cast("decimal(12,2)"), 2))
        .withColumn("total_amount", F.round(F.col("total_amount").cast("decimal(12,2)"), 2))
        .withColumn("payment_method", F.lower(F.trim(F.col("payment_method"))))
    )


def transform_orders(bronze_df: DataFrame, silver_customers_df: DataFrame) -> SilverResult:
    standardized_df = standardize_orders(capture_raw_record(bronze_df))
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
    spark = create_spark_session("novalake_orders_bronze_to_silver")
    logger.info("Starting transform job: bronze.orders -> silver.orders")

    try:
        result = transform_orders(
            spark.table(table_identifier("bronze", "orders")),
            spark.table(table_identifier("silver", "customers")),
        )
        publish_silver(spark, "orders", result, logger)
        logger.info("Completed transform job: wrote table novalake.silver.orders")
    finally:
        spark.stop()
        logger.info("Spark session stopped")


if __name__ == "__main__":
    main()
