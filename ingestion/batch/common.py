"""Shared ingestion helpers for loading raw CSV datasets into Bronze."""

from core.jobs import spark_job
from core.spark import add_ingestion_metadata, get_logger, read_raw_csv


def ingest_raw_dataset_to_bronze(dataset_name: str) -> None:
    """Load one raw dataset from data/raw into the matching bronze Iceberg table."""
    logger = get_logger(f"novalake.jobs.ingestion.{dataset_name}_bronze")

    with spark_job(f"novalake_load_{dataset_name}_to_bronze", logger) as job:
        bronze_df = add_ingestion_metadata(read_raw_csv(job.spark, dataset_name))
        job.publish("bronze", dataset_name, bronze_df, lambda _: {"source_file": f"data/raw/{dataset_name}.csv"})
