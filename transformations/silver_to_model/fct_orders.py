"""Build the order fact (novalake.model.fct_orders) from Silver orders."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier


def build_fct_orders(silver_orders_df: DataFrame) -> DataFrame:
    """One row per order in every status: measures, not this table, decide which statuses count."""
    return silver_orders_df.select(
        "order_id",
        "customer_id",
        F.to_date("order_timestamp").alias("order_date"),
        "order_timestamp",
        "order_status",
        "currency",
        "payment_method",
        "subtotal_amount",
        "tax_amount",
        "shipping_amount",
        "total_amount",
    ).withColumn("_processed_timestamp", F.current_timestamp())


def main() -> None:
    logger = get_logger("novalake.jobs.model.fct_orders")

    with spark_job("novalake_fct_orders_model", logger) as job:
        fct_orders_df = build_fct_orders(job.spark.table(table_identifier("silver", "orders")))
        job.publish("model", "fct_orders", fct_orders_df)


if __name__ == "__main__":
    main()
