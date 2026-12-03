"""Shared ingestion entry point for the Bronze job scripts.

Module 8 (ADR-019): the source depends on the run (``core.config.source_mode``): the CDC change feed of
the operational Postgres for scheduled runs, or the raw CSV files for CLI runs and fault-injection runs.
"""

from core.config import SOURCE_CDC, source_mode
from core.jobs import spark_job
from core.spark import add_ingestion_metadata, get_logger, read_raw_csv


def ingest_raw_dataset_to_bronze(dataset_name: str) -> None:
    """Load one entity into ``novalake.bronze.<entity>`` from the run's source."""
    if source_mode() == SOURCE_CDC:
        from ingestion.cdc.bronze import ingest_cdc_to_bronze

        ingest_cdc_to_bronze(dataset_name)
        return

    logger = get_logger(f"novalake.jobs.ingestion.{dataset_name}_bronze")
    with spark_job(f"novalake_load_{dataset_name}_to_bronze", logger) as job:
        bronze_df = add_ingestion_metadata(read_raw_csv(job.spark, dataset_name))
        job.publish("bronze", dataset_name, bronze_df, lambda _: {"source": "csv", "source_file": f"data/raw/{dataset_name}.csv"})
