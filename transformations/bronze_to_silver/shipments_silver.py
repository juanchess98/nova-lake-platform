"""Transform bronze shipments into validated silver shipments."""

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

VALID_STATUSES = ["shipped", "delivered", "delayed"]
VALID_CARRIERS = ["DHL", "FedEx", "UPS", "USPS", "Servientrega", "Correos"]
VALID_COUNTRIES = ["US", "CA", "MX", "CO", "ES", "BR", "AR", "CL"]

SILVER_COLUMNS = [
    "shipment_id",
    "order_id",
    "shipment_timestamp",
    "delivery_timestamp",
    "shipment_status",
    "carrier",
    "shipping_country",
    "_ingestion_timestamp",
    "_source_file",
]


def quality_rules() -> List[QualityRule]:
    return [
        QualityRule("invalid_shipment_id", F.col("shipment_id").rlike(r"^SHP\d{8}$")),
        QualityRule("invalid_order_id", F.col("order_id").rlike(r"^ORD\d{8}$")),
        QualityRule("missing_shipment_timestamp", F.col("shipment_timestamp").isNotNull()),
        QualityRule("invalid_shipment_status", F.col("shipment_status").isin(VALID_STATUSES)),
        QualityRule("invalid_carrier", F.col("carrier").isin(VALID_CARRIERS)),
        QualityRule("invalid_shipping_country", F.col("shipping_country").isin(VALID_COUNTRIES)),
        QualityRule(
            "delivery_before_shipment",
            F.col("delivery_timestamp").isNull() | (F.col("delivery_timestamp") >= F.col("shipment_timestamp")),
        ),
    ]


def reference_rules() -> List[QualityRule]:
    order_exists = reference("order_exists")
    return [
        QualityRule("unknown_order", order_exists),
        QualityRule("shipment_for_cancelled_order", ~order_exists | (reference("order_status") != F.lit("cancelled"))),
        QualityRule(
            "shipment_before_order",
            ~order_exists | (F.col("shipment_timestamp") >= reference("order_timestamp")),
        ),
    ]


def standardize_shipments(df: DataFrame) -> DataFrame:
    return (
        df.withColumn("shipment_id", F.upper(F.trim(F.col("shipment_id"))))
        .withColumn("order_id", F.upper(F.trim(F.col("order_id"))))
        .withColumn("shipment_timestamp", F.to_timestamp("shipment_timestamp"))
        .withColumn("delivery_timestamp", F.to_timestamp("delivery_timestamp"))
        .withColumn("shipment_status", F.lower(F.trim(F.col("shipment_status"))))
        .withColumn("carrier", F.trim(F.col("carrier")))
        .withColumn("shipping_country", F.upper(F.trim(F.col("shipping_country"))))
    )


def transform_shipments(bronze_df: DataFrame, silver_orders_df: DataFrame) -> SilverResult:
    standardized_df = standardize_shipments(capture_raw_record(bronze_df))
    checked = split_by_rules(standardized_df, quality_rules())
    deduped_df = dedupe_latest(checked.valid, ["shipment_id"])

    order_attributes = silver_orders_df.select(
        "order_id",
        F.col("order_timestamp").alias(f"{REFERENCE_PREFIX}order_timestamp"),
        F.col("order_status").alias(f"{REFERENCE_PREFIX}order_status"),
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
    logger = get_logger("novalake.jobs.transform.shipments_silver")
    spark = create_spark_session("novalake_shipments_bronze_to_silver")
    logger.info("Starting transform job: bronze.shipments -> silver.shipments")

    try:
        result = transform_shipments(
            spark.table(table_identifier("bronze", "shipments")),
            spark.table(table_identifier("silver", "orders")),
        )
        publish_silver(spark, "shipments", result, logger)
        logger.info("Completed transform job: wrote table novalake.silver.shipments")
    finally:
        spark.stop()
        logger.info("Spark session stopped")


if __name__ == "__main__":
    main()
