"""Build the shipment fact (novalake.model.fct_shipments) from Silver shipments."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier


def build_fct_shipments(silver_shipments_df: DataFrame) -> DataFrame:
    """One row per shipment. delivery_hours is the time from shipment to delivery, NULL until delivered."""
    return silver_shipments_df.select(
        "shipment_id",
        "order_id",
        F.to_date("shipment_timestamp").alias("shipment_date"),
        "shipment_timestamp",
        "delivery_timestamp",
        F.when(
            F.col("delivery_timestamp").isNotNull(),
            (F.unix_timestamp("delivery_timestamp") - F.unix_timestamp("shipment_timestamp")) / 3600.0,
        ).alias("delivery_hours"),
        "shipment_status",
        "carrier",
        "shipping_country",
    ).withColumn("_processed_timestamp", F.current_timestamp())


def main() -> None:
    logger = get_logger("novalake.jobs.model.fct_shipments")

    with spark_job("novalake_fct_shipments_model", logger) as job:
        fct_shipments_df = build_fct_shipments(job.spark.table(table_identifier("silver", "shipments")))
        job.publish("model", "fct_shipments", fct_shipments_df)


if __name__ == "__main__":
    main()
