"""Transform bronze customers into validated silver customers."""

from typing import List

from pyspark.sql import Column, DataFrame
from pyspark.sql import functions as F
from pyspark.sql.window import Window

from core.spark import create_spark_session, get_logger, table_identifier
from transformations.bronze_to_silver.common import (
    QualityRule,
    SilverResult,
    capture_raw_record,
    dedupe_latest,
    finalize_valid,
    parse_boolean,
    publish_silver,
    split_by_rules,
)

VALID_COUNTRIES = ["US", "CA", "MX", "CO", "ES", "BR", "AR", "CL"]
VALID_SEGMENTS = ["Standard", "Premium", "VIP"]


def quality_rules() -> List[QualityRule]:
    return [
        QualityRule("invalid_customer_id", F.col("customer_id").rlike(r"^CUST\d{6}$")),
        QualityRule("missing_email", F.col("email").isNotNull()),
        QualityRule("missing_signup_date", F.col("signup_date").isNotNull()),
        QualityRule("invalid_country", F.col("country").isin(VALID_COUNTRIES)),
        QualityRule("invalid_customer_segment", F.col("customer_segment").isin(VALID_SEGMENTS)),
    ]


def canonical_segment(column_name: str) -> Column:
    """Map segments case-insensitively to their canonical spelling.

    ``initcap`` alone turned "VIP" into "Vip", which then failed validation and silently
    dropped every VIP customer (and their orders) until quarantine made it visible.
    Unknown values keep an initcap form so the segment rule can reject them.
    """
    normalized = F.lower(F.trim(F.col(column_name)))
    mapped = [F.when(normalized == F.lit(segment.lower()), F.lit(segment)) for segment in VALID_SEGMENTS]
    return F.coalesce(*mapped, F.initcap(F.trim(F.col(column_name))))


def standardize_customers(df: DataFrame) -> DataFrame:
    return (
        df.withColumn("customer_id", F.upper(F.trim(F.col("customer_id"))))
        .withColumn("email", F.lower(F.trim(F.col("email"))))
        .withColumn("first_name", F.initcap(F.trim(F.col("first_name"))))
        .withColumn("last_name", F.initcap(F.trim(F.col("last_name"))))
        .withColumn("country", F.upper(F.trim(F.col("country"))))
        .withColumn("city", F.initcap(F.trim(F.col("city"))))
        .withColumn("signup_date", F.to_date("signup_date"))
        .withColumn("customer_segment", canonical_segment("customer_segment"))
        .withColumn("is_active", parse_boolean("is_active"))
    )


def keep_unique_email(df: DataFrame) -> DataFrame:
    # Keep one deterministic customer per email to preserve uniqueness in Silver.
    email_rank = F.row_number().over(
        Window.partitionBy("email").orderBy(
            F.col("_ingestion_timestamp").desc_nulls_last(),
            F.col("customer_id"),
        )
    )
    return df.withColumn("_email_rank", email_rank).filter(F.col("_email_rank") == 1).drop("_email_rank")


def transform_customers(bronze_df: DataFrame) -> SilverResult:
    standardized_df = standardize_customers(capture_raw_record(bronze_df))
    checked = split_by_rules(standardized_df, quality_rules())
    valid_df = keep_unique_email(dedupe_latest(checked.valid, ["customer_id"]))
    return SilverResult(valid=finalize_valid(valid_df), rejected=checked.rejected)


def main() -> None:
    logger = get_logger("novalake.jobs.transform.customers_silver")
    spark = create_spark_session("novalake_customers_bronze_to_silver")
    logger.info("Starting transform job: bronze.customers -> silver.customers")

    try:
        result = transform_customers(spark.table(table_identifier("bronze", "customers")))
        publish_silver(spark, "customers", result, logger)
        logger.info("Completed transform job: wrote table novalake.silver.customers")
    finally:
        spark.stop()
        logger.info("Spark session stopped")


if __name__ == "__main__":
    main()
