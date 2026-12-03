"""Transform bronze shipments into validated silver shipments."""

from typing import List

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier
from transformations.bronze_to_silver.common import (
    REFERENCE_PREFIX,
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
    """Contract rules (metadata/datasets.yaml) plus the cross-column rules the contract cannot express."""
    return contract_rules("shipments") + [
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
    standardized_df = standardize_shipments(capture_raw_record(bronze_df, "shipments"))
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

    with spark_job("novalake_shipments_bronze_to_silver", logger) as job:
        parents = (
            job.spark.table(table_identifier("silver", "orders")),
        )
        publish_silver_incremental(
            job,
            "shipments",
            job.spark.table(table_identifier("bronze", "shipments")),
            lambda bronze: transform_shipments(bronze, *parents),
            scope_column="shipment_id",
        )


if __name__ == "__main__":
    main()
