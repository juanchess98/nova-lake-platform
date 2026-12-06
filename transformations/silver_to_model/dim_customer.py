"""Build the customer dimension (novalake.model.dim_customer) from Silver customers."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from core.jobs import spark_job
from core.spark import get_logger, table_identifier


def build_dim_customer(silver_customers_df: DataFrame) -> DataFrame:
    return silver_customers_df.select(
        "customer_id",
        "email",
        "first_name",
        "last_name",
        "country",
        "city",
        "signup_date",
        "customer_segment",
        "is_active",
    ).withColumn("_processed_timestamp", F.current_timestamp())


def main() -> None:
    logger = get_logger("novalake.jobs.model.dim_customer")

    with spark_job("novalake_dim_customer_model", logger) as job:
        dim_customer_df = build_dim_customer(job.spark.table(table_identifier("silver", "customers")))
        job.publish("model", "dim_customer", dim_customer_df)


if __name__ == "__main__":
    main()
