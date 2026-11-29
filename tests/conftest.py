"""Shared pytest fixtures for NovaLake.

Spark-based tests use a plain local SparkSession (no Iceberg, Nessie, or MinIO), so they
only exercise transformation logic. Spark 3.5 Python workers do not run on Python 3.13+,
so those tests are skipped there unless ``NOVALAKE_REQUIRE_SPARK_TESTS=1`` is set (as in CI),
in which case an unusable Spark runtime fails the run instead of skipping silently.

Run the full suite inside the Spark container with ``./scripts/run_job.ps1 test``.
"""

import os
import sys
from datetime import datetime
from typing import Dict, Iterator, List

import pytest

REQUIRE_SPARK = os.getenv("NOVALAKE_REQUIRE_SPARK_TESTS") == "1"
INGESTED_AT = datetime(2024, 1, 1, 12, 0, 0)


def _spark_unavailable(reason: str) -> None:
    if REQUIRE_SPARK:
        pytest.fail(f"Spark tests are required but Spark is unavailable: {reason}")
    pytest.skip(f"{reason}. Run the suite in the Spark container: ./scripts/run_job.ps1 test")


@pytest.fixture(scope="session")
def spark() -> Iterator["SparkSession"]:  # noqa: F821
    if sys.version_info >= (3, 13):
        _spark_unavailable(f"Spark 3.5 Python workers do not support Python {sys.version.split()[0]}")

    try:
        from pyspark.sql import SparkSession

        session = (
            SparkSession.builder.master("local[1]")
            .appName("novalake-tests")
            .config("spark.ui.enabled", "false")
            .config("spark.sql.shuffle.partitions", "1")
            .config("spark.sql.session.timeZone", "UTC")
            .getOrCreate()
        )
        session.createDataFrame([(1,)], ["probe"]).collect()
    except Exception as exc:  # pragma: no cover - environment dependent
        _spark_unavailable(f"local Spark failed to start ({exc.__class__.__name__})")

    yield session
    session.stop()


@pytest.fixture
def bronze(spark):
    """Build a Bronze-shaped DataFrame: string business columns plus ingestion metadata."""

    def _build(columns: List[str], rows: List[Dict[str, str]]):
        from pyspark.sql import types as T

        schema = T.StructType(
            [T.StructField(column, T.StringType(), True) for column in columns]
            + [
                T.StructField("_ingestion_timestamp", T.TimestampType(), True),
                T.StructField("_source_file", T.StringType(), True),
            ]
        )
        data = [tuple(row.get(column) for column in columns) + (INGESTED_AT, "test.csv") for row in rows]
        return spark.createDataFrame(data, schema)

    return _build
