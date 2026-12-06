"""Build the payment fact (novalake.model.fct_payments) from Silver payments."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier


def build_fct_payments(silver_payments_df: DataFrame) -> DataFrame:
    """One row per payment attempt in every status."""
    return silver_payments_df.select(
        "payment_id",
        "order_id",
        F.to_date("payment_timestamp").alias("payment_date"),
        "payment_timestamp",
        "payment_method",
        "payment_status",
        "currency",
        "payment_amount",
    ).withColumn("_processed_timestamp", F.current_timestamp())


def main() -> None:
    logger = get_logger("novalake.jobs.model.fct_payments")

    with spark_job("novalake_fct_payments_model", logger) as job:
        fct_payments_df = build_fct_payments(job.spark.table(table_identifier("silver", "payments")))
        job.publish("model", "fct_payments", fct_payments_df)


if __name__ == "__main__":
    main()
