"""Build the calendar dimension (novalake.model.dim_date): every day from the first to the last fact date."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier


def build_dim_date(silver_orders_df: DataFrame, silver_payments_df: DataFrame, silver_shipments_df: DataFrame) -> DataFrame:
    """One row per day between the earliest and the latest order, payment, or shipment date (none without facts).

    Weeks are ISO weeks: day_of_week 1 is Monday and 7 is Sunday; Saturday and Sunday are the weekend.
    """
    fact_dates = (
        silver_orders_df.select(F.to_date("order_timestamp").alias("fact_date"))
        .unionByName(silver_payments_df.select(F.to_date("payment_timestamp").alias("fact_date")))
        .unionByName(silver_shipments_df.select(F.to_date("shipment_timestamp").alias("fact_date")))
    )
    calendar = (
        fact_dates.agg(F.min("fact_date").alias("first_date"), F.max("fact_date").alias("last_date"))
        .filter(F.col("first_date").isNotNull())
        .select(F.explode(F.sequence("first_date", "last_date", F.expr("INTERVAL 1 DAY"))).alias("calendar_date"))
    )
    # Spark's dayofweek is 1 for Sunday through 7 for Saturday; ISO is 1 for Monday through 7 for Sunday.
    iso_day_of_week = (F.dayofweek("calendar_date") + 5) % 7 + 1
    return (
        calendar.withColumn("year", F.year("calendar_date"))
        .withColumn("quarter", F.quarter("calendar_date"))
        .withColumn("month", F.month("calendar_date"))
        .withColumn("month_name", F.date_format("calendar_date", "MMMM"))
        .withColumn("day_of_month", F.dayofmonth("calendar_date"))
        .withColumn("day_of_week", iso_day_of_week.cast("int"))
        .withColumn("day_name", F.date_format("calendar_date", "EEEE"))
        .withColumn("week_of_year", F.weekofyear("calendar_date"))
        .withColumn("is_weekend", F.col("day_of_week") >= 6)
        .withColumn("_processed_timestamp", F.current_timestamp())
    )


def main() -> None:
    logger = get_logger("novalake.jobs.model.dim_date")

    with spark_job("novalake_dim_date_model", logger) as job:
        dim_date_df = build_dim_date(
            job.spark.table(table_identifier("silver", "orders")),
            job.spark.table(table_identifier("silver", "payments")),
            job.spark.table(table_identifier("silver", "shipments")),
        )
        job.publish("model", "dim_date", dim_date_df)


if __name__ == "__main__":
    main()
