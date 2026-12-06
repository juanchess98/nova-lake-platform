"""Build the product dimension (novalake.model.dim_product) from Silver products."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier


def build_dim_product(silver_products_df: DataFrame) -> DataFrame:
    return silver_products_df.select(
        "product_id",
        "product_name",
        "category",
        "subcategory",
        "brand",
        "unit_price",
        "cost",
        "created_at",
        "is_active",
    ).withColumn("_processed_timestamp", F.current_timestamp())


def main() -> None:
    logger = get_logger("novalake.jobs.model.dim_product")

    with spark_job("novalake_dim_product_model", logger) as job:
        dim_product_df = build_dim_product(job.spark.table(table_identifier("silver", "products")))
        job.publish("model", "dim_product", dim_product_df)


if __name__ == "__main__":
    main()
