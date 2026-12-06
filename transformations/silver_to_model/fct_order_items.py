"""Build the order line fact (novalake.model.fct_order_items) from Silver order items and orders."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier


def build_fct_order_items(silver_order_items_df: DataFrame, silver_orders_df: DataFrame) -> DataFrame:
    """One row per order line, with its order's customer, date, status, and currency.

    Silver rejects lines of unknown orders (unknown_order), so the inner join keeps every line.
    """
    items = silver_order_items_df.alias("item")
    orders = silver_orders_df.alias("order")
    return (
        items.join(orders, F.col("item.order_id") == F.col("order.order_id"), "inner")
        .select(
            F.col("item.order_item_id").alias("order_item_id"),
            F.col("item.order_id").alias("order_id"),
            F.col("item.product_id").alias("product_id"),
            F.col("order.customer_id").alias("customer_id"),
            F.to_date(F.col("order.order_timestamp")).alias("order_date"),
            F.col("order.order_status").alias("order_status"),
            F.col("order.currency").alias("currency"),
            F.col("item.quantity").alias("quantity"),
            F.col("item.unit_price").alias("unit_price"),
            F.col("item.discount_amount").alias("discount_amount"),
            F.col("item.line_total").alias("line_total"),
        )
        .withColumn("_processed_timestamp", F.current_timestamp())
    )


def main() -> None:
    logger = get_logger("novalake.jobs.model.fct_order_items")

    with spark_job("novalake_fct_order_items_model", logger) as job:
        fct_order_items_df = build_fct_order_items(
            job.spark.table(table_identifier("silver", "order_items")),
            job.spark.table(table_identifier("silver", "orders")),
        )
        job.publish("model", "fct_order_items", fct_order_items_df)


if __name__ == "__main__":
    main()
