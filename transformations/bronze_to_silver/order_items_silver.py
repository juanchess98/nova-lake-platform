"""Transform bronze order_items into validated silver order_items."""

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


def quality_rules() -> List[QualityRule]:
    return [
        QualityRule("invalid_order_item_id", F.col("order_item_id").rlike(r"^ITEM\d{8}$")),
        QualityRule("invalid_order_id", F.col("order_id").rlike(r"^ORD\d{8}$")),
        QualityRule("invalid_product_id", F.col("product_id").rlike(r"^PROD\d{6}$")),
        QualityRule("quantity_out_of_range", F.col("quantity").between(1, 5)),
        QualityRule("non_positive_unit_price", F.col("unit_price") > 0),
        QualityRule("negative_discount_amount", F.col("discount_amount") >= 0),
        QualityRule(
            "line_total_mismatch",
            F.round((F.col("quantity") * F.col("unit_price")) - F.col("discount_amount"), 2)
            == F.col("line_total"),
        ),
    ]


def reference_rules() -> List[QualityRule]:
    return [
        QualityRule("unknown_order", reference("order_exists")),
        QualityRule("unknown_product", reference("product_exists")),
    ]


def subtotal_rules() -> List[QualityRule]:
    return [
        QualityRule("order_subtotal_mismatch", reference("subtotal_matches")),
    ]


def standardize_order_items(df: DataFrame) -> DataFrame:
    return (
        df.withColumn("order_item_id", F.upper(F.trim(F.col("order_item_id"))))
        .withColumn("order_id", F.upper(F.trim(F.col("order_id"))))
        .withColumn("product_id", F.upper(F.trim(F.col("product_id"))))
        .withColumn("quantity", F.col("quantity").cast("int"))
        .withColumn("unit_price", F.round(F.col("unit_price").cast("decimal(12,2)"), 2))
        .withColumn("discount_amount", F.round(F.col("discount_amount").cast("decimal(12,2)"), 2))
        .withColumn("line_total", F.round(F.col("line_total").cast("decimal(12,2)"), 2))
    )


def with_subtotal_flag(order_items_df: DataFrame, orders_df: DataFrame) -> DataFrame:
    """Flag items whose order subtotal equals the sum of its line totals."""
    flag_column = f"{REFERENCE_PREFIX}subtotal_matches"
    item_subtotals = order_items_df.groupBy("order_id").agg(
        F.round(F.sum("line_total"), 2).alias("_calc_subtotal")
    )
    order_checks = (
        orders_df.select("order_id", F.col("subtotal_amount").alias("_order_subtotal"))
        .join(item_subtotals, on="order_id", how="inner")
        .select("order_id", (F.col("_order_subtotal") == F.col("_calc_subtotal")).alias(flag_column))
    )
    return order_items_df.join(order_checks, on="order_id", how="left")


def transform_order_items(
    bronze_df: DataFrame,
    silver_orders_df: DataFrame,
    silver_products_df: DataFrame,
) -> SilverResult:
    standardized_df = standardize_order_items(capture_raw_record(bronze_df))
    checked = split_by_rules(standardized_df, quality_rules())
    deduped_df = dedupe_latest(checked.valid, ["order_item_id"])

    flagged_df = with_reference_flag(deduped_df, silver_orders_df, "order_id", "order_exists")
    flagged_df = with_reference_flag(flagged_df, silver_products_df, "product_id", "product_exists")
    referenced = split_by_rules(flagged_df, reference_rules())

    # Keep _raw_record here so items rejected by the subtotal check still carry the original record.
    subtotal_checked = split_by_rules(with_subtotal_flag(referenced.valid, silver_orders_df), subtotal_rules())

    return SilverResult(
        valid=finalize_valid(subtotal_checked.valid, standardized_df.columns),
        rejected=combine(checked, referenced, subtotal_checked),
    )


def main() -> None:
    logger = get_logger("novalake.jobs.transform.order_items_silver")
    spark = create_spark_session("novalake_order_items_bronze_to_silver")
    logger.info("Starting transform job: bronze.order_items -> silver.order_items")

    try:
        result = transform_order_items(
            spark.table(table_identifier("bronze", "order_items")),
            spark.table(table_identifier("silver", "orders")),
            spark.table(table_identifier("silver", "products")),
        )
        publish_silver(spark, "order_items", result, logger)
        logger.info("Completed transform job: wrote table novalake.silver.order_items")
    finally:
        spark.stop()
        logger.info("Spark session stopped")


if __name__ == "__main__":
    main()
