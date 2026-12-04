"""Runtime shared by every NovaLake Spark job.

``spark_job`` owns the Spark session and the reporting channel. ``JobRun.publish`` writes a
table, evaluates the checks declared for it in ``core/pipeline.py``, and reports the result:

- launched by Dagster (``DAGSTER_PIPES_CONTEXT`` is set): materializations and check results
  are sent through Dagster Pipes, and blocking checks stop downstream assets. Tables are
  written to the run's Nessie branch (``NOVALAKE_CATALOG_REF``) and reach ``main`` only when
  the run publishes (write-audit-publish, ADR-013);
- launched from the CLI: results are logged, and the job exits with an error after publishing
  if an ERROR-severity check failed, so ``run_job`` stops instead of building on a bad table.

An agent workspace run (Module 9) can add checks to its own registry that Dagster has not declared
(``NOVALAKE_DECLARED_CHECKS``). Those are still evaluated: each result is logged to Dagster as a structured
event (``WORKSPACE_CHECK_LOG_PREFIX``), and a failed ERROR one fails the step, so it blocks like a declared one.

Every job also sends OpenLineage START and COMPLETE/FAIL events (``core/lineage.py``, ADR-015) with
what it read and wrote, the written schemas, row counts, snapshots, and check results.
"""

import json
import os
import sys
from contextlib import contextmanager
from logging import Logger
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from pyspark.sql import DataFrame, SparkSession

from core import lineage
from core.config import PROJECT_ROOT, WORKSPACE_CHECK_LOG_PREFIX, catalog_ref, declared_checks
from core.pipeline import job_for_script, table_spec
from core.quality import ERROR, CheckResult
from core.spark import create_spark_session, ensure_namespace, table_identifier, write_iceberg_table

PIPES_CONTEXT_ENV_VAR = "DAGSTER_PIPES_CONTEXT"

Describe = Callable[[DataFrame], Dict[str, Any]]


class DataCheckError(RuntimeError):
    """Raised when an ERROR-severity check fails that Dagster cannot block on: in CLI runs, and for checks
    a workspace registry adds."""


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

    def workspace_check(self, key: str, result: CheckResult) -> None:
        pass

    def error(self, message: str) -> None:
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

    def workspace_check(self, key: str, result: CheckResult) -> None:
        # Pipes rejects checks Dagster has not declared. A log event survives a failed step (materializations
        # do not), and the read tools turn it back into a check (platform_mcp.clients).
        self._pipes.log.info(WORKSPACE_CHECK_LOG_PREFIX + json.dumps(workspace_check(key, result), default=str))

    def error(self, message: str) -> None:
        # Without this, Dagster only records "external process failed with code 1"; the cause stays in the
        # process output. Logged through Pipes, it is an ERROR event of the step that agents and the UI read.
        self._pipes.log.error(message)


def workspace_check(key: str, result: CheckResult) -> Dict[str, Any]:
    """A check result Dagster has not declared, in the shape the read tools give every check."""
    return {"asset": key, "check": result.name, "passed": result.passed, "severity": result.severity, "metadata": result.metadata}


def failure_message(job_name: str, error: BaseException) -> str:
    return f"Job {job_name} failed: {type(error).__name__}: {error}"


class JobRun:
    def __init__(self, spark: SparkSession, logger: Logger, reporter: Any) -> None:
        self.spark = spark
        self.logger = logger
        self._reporter = reporter
        self.failed_checks: List[str] = []
        self.failed_undeclared_checks: List[str] = []
        self.published: List[lineage.PublishedTable] = []

    def publish(self, layer: str, table: str, df: DataFrame, describe: Optional[Describe] = None) -> DataFrame:
        """Write ``df`` to ``novalake.<layer>.<table>`` (replacing it), then check and report the published table."""
        ensure_namespace(self.spark, layer)
        write_iceberg_table(df, layer, table)
        return self.report(layer, table, describe)

    def report(
        self,
        layer: str,
        table: str,
        describe: Optional[Describe] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DataFrame:
        """Check and report a table the job has already written (Module 8: CDC MERGE and incremental Silver).

        ``metadata`` adds facts about the write itself, such as consumed offsets or the incremental scope.
        """
        identifier = table_identifier(layer, table)
        written = self.spark.table(identifier)
        metadata = {
            "table": identifier,
            "catalog_ref": catalog_ref(),
            "row_count": written.count(),
            "snapshot_id": self._snapshot_id(identifier),
            **(metadata or {}),
        }
        if describe:
            metadata.update(describe(written))
        key = asset_key(layer, table)
        results = [check.run(written) for check in table_spec(layer, table).checks]
        declared = declared_checks()
        undeclared = [] if declared is None else [r for r in results if r.name not in declared.get(key, ())]
        self._reporter.materialization(key, metadata)
        self.logger.info("Published %s on %s: %d rows", identifier, metadata["catalog_ref"], metadata["row_count"])

        for result in results:
            if result in undeclared:
                self._reporter.workspace_check(key, result)
                if not result.passed and result.severity == ERROR:
                    self.failed_undeclared_checks.append(f"{identifier}:{result.name}")
            else:
                self._reporter.check(key, result)
            self._log_check(identifier, result)
        self.published.append(
            lineage.PublishedTable(
                layer=layer,
                table=table,
                schema=[(field.name, field.dataType.simpleString()) for field in written.schema.fields],
                row_count=metadata["row_count"],
                snapshot_id=metadata["snapshot_id"],
                catalog_ref=metadata["catalog_ref"],
                checks=results,
            )
        )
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


def _registry_job(app_name: str) -> Tuple[str, str, Sequence[str]]:
    """(lineage job name, description, reads) for the running script, from the pipeline registry."""
    try:
        script = Path(sys.argv[0]).resolve().relative_to(PROJECT_ROOT).as_posix()
        job = job_for_script(script)
    except (KeyError, ValueError):
        return app_name, f"Spark job {app_name}", ()
    writes = ", ".join(table.key for table in job.writes)
    return job.name, f"{job.script}: writes {writes}", job.reads


@contextmanager
def spark_job(app_name: str, logger: Logger) -> Iterator[JobRun]:
    """Run a job body with a Spark session and a reporting channel, and clean both up."""
    logger.info("Starting job %s", app_name)
    emitter = lineage.LineageEmitter()
    job_name, description, reads = _registry_job(app_name)
    lineage_run = {
        "job_name": job_name,
        "description": description,
        "run_id": lineage.new_run_id(),
        "reads": reads,
        "parent_run_id": os.getenv(lineage.PARENT_RUN_ENV_VAR),
        "parent_job": os.getenv(lineage.PARENT_JOB_ENV_VAR),
    }
    emitter.emit(lineage.start_event(**lineage_run))
    with _reporter() as reporter:
        run = JobRun(create_spark_session(app_name), logger, reporter)
        try:
            yield run
            if run.failed_undeclared_checks:
                raise DataCheckError(
                    f"ERROR-severity checks not declared in Dagster failed: {', '.join(run.failed_undeclared_checks)}"
                )
        except BaseException as error:
            emitter.emit(lineage.end_event(**lineage_run, outputs=run.published, error=error))
            try:
                reporter.error(failure_message(job_name, error))
            except Exception:  # noqa: BLE001 - reporting must never hide the original error
                logger.exception("Could not report the job failure to Dagster")
            raise
        finally:
            run.spark.stop()
            logger.info("Spark session stopped")
    emitter.emit(lineage.end_event(**lineage_run, outputs=run.published))

    if run.failed_checks and not is_orchestrated():
        raise DataCheckError(f"ERROR-severity checks failed: {', '.join(run.failed_checks)}")
    logger.info("Completed job %s", app_name)
