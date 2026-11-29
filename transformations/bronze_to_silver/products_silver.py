"""Transform bronze products into validated silver products."""

from typing import List

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.spark import create_spark_session, get_logger, table_identifier
from transformations.bronze_to_silver.common import (
    QualityRule,
    SilverResult,
    capture_raw_record,
    dedupe_latest,
    finalize_valid,
    parse_boolean,
    publish_silver,
    split_by_rules,
)

VALID_CATEGORIES = ["Electronics", "Home", "Fashion", "Sports", "Beauty", "Books", "Toys"]


def quality_rules() -> List[QualityRule]:
    return [
        QualityRule("invalid_product_id", F.col("product_id").rlike(r"^PROD\d{6}$")),
        QualityRule("missing_product_name", F.col("product_name").isNotNull()),
        QualityRule("invalid_category", F.col("category").isin(VALID_CATEGORIES)),
        QualityRule("non_positive_unit_price", F.col("unit_price") > 0),
        QualityRule("non_positive_cost", F.col("cost") > 0),
        QualityRule("cost_above_unit_price", F.col("cost") <= F.col("unit_price")),
        QualityRule(
            "cost_margin_out_of_range",
            (F.col("cost") >= F.round(F.col("unit_price") * F.lit(0.45), 2))
            & (F.col("cost") <= F.round(F.col("unit_price") * F.lit(0.75), 2)),
        ),
        QualityRule("missing_created_at", F.col("created_at").isNotNull()),
    ]


def standardize_products(df: DataFrame) -> DataFrame:
    return (
        df.withColumn("product_id", F.upper(F.trim(F.col("product_id"))))
        .withColumn("product_name", F.trim(F.col("product_name")))
        .withColumn("category", F.initcap(F.trim(F.col("category"))))
        .withColumn("subcategory", F.initcap(F.trim(F.col("subcategory"))))
        .withColumn("brand", F.trim(F.col("brand")))
        .withColumn("unit_price", F.round(F.col("unit_price").cast("decimal(12,2)"), 2))
        .withColumn("cost", F.round(F.col("cost").cast("decimal(12,2)"), 2))
        .withColumn("created_at", F.to_timestamp("created_at"))
        .withColumn("is_active", parse_boolean("is_active"))
    )


def transform_products(bronze_df: DataFrame) -> SilverResult:
    standardized_df = standardize_products(capture_raw_record(bronze_df))
    checked = split_by_rules(standardized_df, quality_rules())
    valid_df = dedupe_latest(checked.valid, ["product_id"])
    return SilverResult(valid=finalize_valid(valid_df), rejected=checked.rejected)


def main() -> None:
    logger = get_logger("novalake.jobs.transform.products_silver")
    spark = create_spark_session("novalake_products_bronze_to_silver")
    logger.info("Starting transform job: bronze.products -> silver.products")

    try:
        result = transform_products(spark.table(table_identifier("bronze", "products")))
        publish_silver(spark, "products", result, logger)
        logger.info("Completed transform job: wrote table novalake.silver.products")
    finally:
        spark.stop()
        logger.info("Spark session stopped")


if __name__ == "__main__":
    main()
