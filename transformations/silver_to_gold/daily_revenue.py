"""Build daily revenue gold mart from silver orders."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier


def build_daily_revenue(silver_orders_df: DataFrame) -> DataFrame:
    """Revenue of completed orders per day and currency: never converted, so each currency stays its own row.

    The meaning is pinned by metadata/definitions/daily_revenue.yaml.
    """
    return (
        silver_orders_df.filter(F.col("order_status") == F.lit("completed"))
        .withColumn("order_date", F.to_date("order_timestamp"))
        .groupBy("order_date", "currency")
        .agg(
            F.round(F.sum("total_amount"), 2).alias("daily_revenue"),
            F.countDistinct("order_id").alias("order_count"),
            F.round(F.avg("total_amount"), 2).alias("avg_order_value"),
        )
        .withColumn("_processed_timestamp", F.current_timestamp())
    )


def main() -> None:
    logger = get_logger("novalake.jobs.transform.daily_revenue_gold")

    with spark_job("novalake_daily_revenue_gold", logger) as job:
        daily_revenue_df = build_daily_revenue(job.spark.table(table_identifier("silver", "orders")))
        job.publish("gold", "daily_revenue", daily_revenue_df)


if __name__ == "__main__":
    main()
