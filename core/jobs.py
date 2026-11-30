"""Runtime shared by every NovaLake Spark job.

``spark_job`` owns the Spark session and the reporting channel. ``JobRun.publish`` writes a
table, evaluates the checks declared for it in ``core/pipeline.py``, and reports the result:

- launched by Dagster (``DAGSTER_PIPES_CONTEXT`` is set): materializations and check results
  are sent through Dagster Pipes, and blocking checks stop downstream assets. Tables are
  written to the run's Nessie branch (``NOVALAKE_CATALOG_REF``) and reach ``main`` only when
  the run publishes (write-audit-publish, ADR-013);
- launched from the CLI: results are logged, and the job exits with an error after publishing
  if an ERROR-severity check failed, so ``run_job`` stops instead of building on a bad table.
"""

import os
from contextlib import contextmanager
from logging import Logger
from typing import Any, Callable, Dict, Iterator, List, Optional

from pyspark.sql import DataFrame, SparkSession

from core.config import catalog_ref
from core.pipeline import table_spec
from core.quality import ERROR, CheckResult
from core.spark import create_spark_session, ensure_namespace, table_identifier, write_iceberg_table

PIPES_CONTEXT_ENV_VAR = "DAGSTER_PIPES_CONTEXT"

Describe = Callable[[DataFrame], Dict[str, Any]]


class DataCheckError(RuntimeError):
    """Raised by CLI runs when an ERROR-severity check fails."""


def asset_key(layer: str, table: str) -> str:
    """Dagster asset key string for a table (``silver/orders``)."""
    return f"{layer}/{table}"


def is_orchestrated() -> bool:
    return PIPES_CONTEXT_ENV_VAR in os.environ


class _LogReporter:
    def materialization(self, key: str, metadata: Dict[str, Any]) -> None:
        pass

    def check(self, key: str, result: CheckResult) -> None:
        pass


def pipes_metadata(metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Pipes reads a dict value as ``{raw_value, type}``, so dicts and lists are sent as typed JSON."""
    return {
        key: {"raw_value": value, "type": "json"} if isinstance(value, (dict, list)) else value
        for key, value in metadata.items()
    }


class _PipesReporter:
    def __init__(self, pipes: Any) -> None:
        self._pipes = pipes

    def materialization(self, key: str, metadata: Dict[str, Any]) -> None:
        self._pipes.report_asset_materialization(metadata=pipes_metadata(metadata), asset_key=key)

    def check(self, key: str, result: CheckResult) -> None:
        self._pipes.report_asset_check(
            check_name=result.name,
            passed=result.passed,
            severity=result.severity,
            metadata=pipes_metadata(result.metadata),
            asset_key=key,
        )


class JobRun:
    def __init__(self, spark: SparkSession, logger: Logger, reporter: Any) -> None:
        self.spark = spark
        self.logger = logger
        self._reporter = reporter
        self.failed_checks: List[str] = []

    def publish(self, layer: str, table: str, df: DataFrame, describe: Optional[Describe] = None) -> DataFrame:
        """Write ``df`` to ``novalake.<layer>.<table>``, then check and report the published table."""
        identifier = table_identifier(layer, table)
        ensure_namespace(self.spark, layer)
        write_iceberg_table(df, layer, table)

        written = self.spark.table(identifier)
        metadata: Dict[str, Any] = {
            "table": identifier,
            "catalog_ref": catalog_ref(),
            "row_count": written.count(),
            "snapshot_id": self._snapshot_id(identifier),
        }
        if describe:
            metadata.update(describe(written))
        key = asset_key(layer, table)
        self._reporter.materialization(key, metadata)
        self.logger.info("Published %s on %s: %d rows", identifier, metadata["catalog_ref"], metadata["row_count"])

        for check in table_spec(layer, table).checks:
            result = check.run(written)
            self._reporter.check(key, result)
            self._log_check(identifier, result)
        return written

    def _snapshot_id(self, identifier: str) -> Optional[str]:
        rows = self.spark.sql(
            f"SELECT snapshot_id FROM {identifier}.snapshots ORDER BY committed_at DESC LIMIT 1"
        ).collect()
        return str(rows[0]["snapshot_id"]) if rows else None

    def _log_check(self, identifier: str, result: CheckResult) -> None:
        if result.passed:
            self.logger.info("Check %s on %s passed %s", result.name, identifier, result.metadata)
            return
        self.logger.warning(
            "Check %s on %s FAILED (%s) %s", result.name, identifier, result.severity, result.metadata
        )
        if result.severity == ERROR:
            self.failed_checks.append(f"{identifier}:{result.name}")


@contextmanager
def _reporter() -> Iterator[Any]:
    if not is_orchestrated():
        yield _LogReporter()
        return
    from dagster_pipes import open_dagster_pipes

    with open_dagster_pipes() as pipes:
        yield _PipesReporter(pipes)


@contextmanager
def spark_job(app_name: str, logger: Logger) -> Iterator[JobRun]:
    """Run a job body with a Spark session and a reporting channel, and clean both up."""
    logger.info("Starting job %s", app_name)
    with _reporter() as reporter:
        run = JobRun(create_spark_session(app_name), logger, reporter)
        try:
            yield run
        finally:
            run.spark.stop()
            logger.info("Spark session stopped")

    if run.failed_checks and not is_orchestrated():
        raise DataCheckError(f"ERROR-severity checks failed: {', '.join(run.failed_checks)}")
    logger.info("Completed job %s", app_name)
