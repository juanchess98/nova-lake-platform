"""Transform bronze products into validated silver products."""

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
    contract_rules,
    dedupe_latest,
    finalize_valid,
    parse_boolean,
    publish_silver_incremental,
    split_by_rules,
)


def quality_rules() -> List[QualityRule]:
    """Contract rules (metadata/datasets.yaml) plus the cross-column rules the contract cannot express."""
    return contract_rules("products") + [
        QualityRule("cost_above_unit_price", F.col("cost") <= F.col("unit_price")),
        QualityRule(
            "cost_margin_out_of_range",
            (F.col("cost") >= F.round(F.col("unit_price") * F.lit(0.45), 2))
            & (F.col("cost") <= F.round(F.col("unit_price") * F.lit(0.75), 2)),
        ),
    ]


def standardize_products(df: DataFrame) -> DataFrame:
    return (
        df.withColumn("product_id", F.upper(F.trim(F.col("product_id"))))
        .withColumn("product_name", F.trim(F.col("product_name")))
        .withColumn("category", F.initcap(F.trim(F.col("category"))))
        .withColumn("subcategory", F.initcap(F.trim(F.col("subcategory"))))
        .withColumn("brand", F.trim(F.col("brand")))
        .withColumn("unit_price", F.col("unit_price").cast(CONTRACT_DECIMAL))
        .withColumn("cost", F.col("cost").cast(CONTRACT_DECIMAL))
        .withColumn("created_at", F.to_timestamp("created_at"))
        .withColumn("is_active", parse_boolean("is_active"))
    )


def transform_products(bronze_df: DataFrame) -> SilverResult:
    standardized_df = standardize_products(capture_raw_record(bronze_df, "products"))
    checked = split_by_rules(standardized_df, quality_rules())
    valid_df = dedupe_latest(checked.valid, ["product_id"])
    return SilverResult(valid=finalize_valid(valid_df), rejected=checked.rejected)


def main() -> None:
    logger = get_logger("novalake.jobs.transform.products_silver")

    with spark_job("novalake_products_bronze_to_silver", logger) as job:
        publish_silver_incremental(
            job,
            "products",
            job.spark.table(table_identifier("bronze", "products")),
            transform_products,
            scope_column="product_id",
        )


if __name__ == "__main__":
    main()
