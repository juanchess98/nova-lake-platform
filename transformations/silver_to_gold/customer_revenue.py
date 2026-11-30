"""Build customer revenue gold mart from silver orders and customers."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier

CUSTOMER_COLUMNS = ["customer_id", "email", "first_name", "last_name", "country", "customer_segment", "is_active"]


def build_customer_revenue(silver_orders_df: DataFrame, silver_customers_df: DataFrame) -> DataFrame:
    orders_df = silver_orders_df.filter(F.col("order_status") == "completed")
    customers_df = silver_customers_df.select(*CUSTOMER_COLUMNS)

    return (
        orders_df.join(customers_df, on="customer_id", how="inner")
        .groupBy(*CUSTOMER_COLUMNS, "currency")
        .agg(
            F.countDistinct("order_id").alias("completed_orders"),
            F.round(F.sum("total_amount"), 2).alias("lifetime_revenue"),
            F.round(F.avg("total_amount"), 2).alias("avg_order_value"),
            F.max("order_timestamp").alias("last_order_timestamp"),
        )
        .withColumn("_processed_timestamp", F.current_timestamp())
    )


def main() -> None:
    logger = get_logger("novalake.jobs.transform.customer_revenue_gold")

    with spark_job("novalake_customer_revenue_gold", logger) as job:
        customer_revenue_df = build_customer_revenue(
            job.spark.table(table_identifier("silver", "orders")),
            job.spark.table(table_identifier("silver", "customers")),
        )
        job.publish("gold", "customer_revenue", customer_revenue_df)


if __name__ == "__main__":
    main()
