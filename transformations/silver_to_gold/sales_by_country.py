"""Build sales by country gold mart from silver orders and customers."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier


def build_sales_by_country(silver_orders_df: DataFrame, silver_customers_df: DataFrame) -> DataFrame:
    orders_df = silver_orders_df.filter(F.col("order_status") == "completed")
    customers_df = silver_customers_df.select("customer_id", "country")

    return (
        orders_df.join(customers_df, on="customer_id", how="inner")
        .withColumn("order_date", F.to_date("order_timestamp"))
        .groupBy("order_date", "country", "currency")
        .agg(
            F.countDistinct("order_id").alias("order_count"),
            F.round(F.sum("total_amount"), 2).alias("gross_revenue"),
            F.round(F.avg("total_amount"), 2).alias("avg_order_value"),
        )
        .withColumn("_processed_timestamp", F.current_timestamp())
    )


def main() -> None:
    logger = get_logger("novalake.jobs.transform.sales_by_country_gold")

    with spark_job("novalake_sales_by_country_gold", logger) as job:
        sales_df = build_sales_by_country(
            job.spark.table(table_identifier("silver", "orders")),
            job.spark.table(table_identifier("silver", "customers")),
        )
        job.publish("gold", "sales_by_country", sales_df)


if __name__ == "__main__":
    main()
