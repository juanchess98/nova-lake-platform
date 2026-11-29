"""Build top products gold mart from silver order_items, orders, and products."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.window import Window

from core.spark import create_spark_session, ensure_namespace, get_logger, table_identifier, write_iceberg_table

TOP_N = 100
PRODUCT_COLUMNS = ["product_id", "product_name", "category", "subcategory", "brand"]


def build_top_products(
    silver_order_items_df: DataFrame,
    silver_orders_df: DataFrame,
    silver_products_df: DataFrame,
) -> DataFrame:
    orders_df = silver_orders_df.filter(F.col("order_status") == "completed").select("order_id", "currency")
    products_df = silver_products_df.select(*PRODUCT_COLUMNS)

    return (
        silver_order_items_df.join(orders_df, on="order_id", how="inner")
        .join(products_df, on="product_id", how="inner")
        .groupBy(*PRODUCT_COLUMNS, "currency")
        .agg(
            F.sum("quantity").alias("units_sold"),
            F.round(F.sum("line_total"), 2).alias("product_revenue"),
            F.countDistinct("order_id").alias("orders_count"),
        )
        .withColumn("revenue_rank", F.dense_rank().over(Window.orderBy(F.col("product_revenue").desc())))
        .filter(F.col("revenue_rank") <= TOP_N)
        .withColumn("_processed_timestamp", F.current_timestamp())
    )


def main() -> None:
    logger = get_logger("novalake.jobs.transform.top_products_gold")
    spark = create_spark_session("novalake_top_products_gold")
    logger.info("Starting transform job: silver order_items+orders+products -> gold.top_products")

    try:
        product_sales_df = build_top_products(
            spark.table(table_identifier("silver", "order_items")),
            spark.table(table_identifier("silver", "orders")),
            spark.table(table_identifier("silver", "products")),
        )

        ensure_namespace(spark, "gold")
        write_iceberg_table(product_sales_df, "gold", "top_products")
        logger.info("Completed transform job: wrote table novalake.gold.top_products")
    finally:
        spark.stop()
        logger.info("Spark session stopped")


if __name__ == "__main__":
    main()
