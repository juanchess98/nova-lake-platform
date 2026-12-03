"""Dagster assets generated from the pipeline registry in ``core/pipeline.py``.

Each registry job becomes one ``multi_asset`` (a Silver job materializes both its Silver and
quarantine tables). The asset body runs the unchanged job script with ``spark-submit`` through
Dagster Pipes; the job reports materialization metadata and check results back to Dagster.
ERROR-severity checks are blocking, so a failed check stops downstream assets in the same run.

Write-audit-publish (ADR-013): every step of a run writes to the run's Nessie branch
(``run-<run id>``). The ``catalog/main`` asset depends on every table, so it runs only when all
blocking checks passed; it merges the branch into ``main`` and deletes it. A failed run leaves
``main`` untouched and keeps its branch for inspection.
"""

import os
from datetime import timedelta
from typing import Dict, List, Optional

from dagster import (
    AssetCheckSpec,
    AssetExecutionContext,
    AssetKey,
    AssetsDefinition,
    AssetSpec,
    FreshnessPolicy,
    MaterializeResult,
    MetadataValue,
    PipesSubprocessClient,
    TableColumn,
    TableColumnConstraints,
    TableSchema,
    asset,
    multi_asset,
)

from core import cdc, lineage
from core.catalog import NessieBranches, run_branch_name
from core.config import (
    CATALOG_REF_ENV_VAR,
    DEFAULT_BRANCH,
    PROJECT_ROOT,
    RAW_DIR_ENV_VAR,
    SOURCE_ENV_VAR,
    SOURCES,
    resolve_raw_dir,
)
from core.contracts import load_contract
from core.pipeline import ENTITIES, JOBS, JobSpec, TableSpec, tables
from core.quality import ERROR

SPARK_SUBMIT = "/opt/spark/bin/spark-submit"
PUBLISH_KEY = AssetKey(["catalog", DEFAULT_BRANCH])
PUBLISH_GROUP = "publish"
# Run tag naming a project directory with modified raw files (fault-injection evaluations, Module 7).
RAW_DIR_TAG = "novalake/raw_dir"
# Run tag choosing the Bronze source for one run (Module 8): "cdc" or "csv". Without it, the service's
# NOVALAKE_SOURCE applies (cdc in Compose); a raw_dir tag always means csv.
SOURCE_TAG = "novalake/source"


def table_key(table: TableSpec) -> AssetKey:
    return AssetKey([table.layer, table.name])


def dependency_key(reference: str) -> AssetKey:
    layer, name = reference.split(".")
    return AssetKey([layer, name])


def spark_submit_command(script: str) -> List[str]:
    """Submit one job in client mode. Each run gets a share of the cluster so assets can run in parallel."""
    return [
        SPARK_SUBMIT,
        "--master",
        os.getenv("NOVALAKE_SPARK_MASTER", "spark://spark-master:7077"),
        "--conf",
        f"spark.cores.max={os.getenv('NOVALAKE_SPARK_CORES_PER_RUN', '4')}",
        (PROJECT_ROOT / script).as_posix(),
    ]


def raw_source_specs() -> List[AssetSpec]:
    """Raw CSV files are external assets: Dagster tracks them as lineage roots but does not build them."""
    return [
        AssetSpec(
            AssetKey(["raw", entity]),
            description=(
                f"Source of {entity}: Postgres ops.{entity}, captured by Debezium into Kafka topic {cdc.topic(entity)} "
                f"(scheduled runs), or the synthetic file {dataset.file_path} (CSV runs and fault-injection evaluations)."
            ),
            group_name="raw",
            kinds={"postgres", "kafka", "csv"},
            owners=[dataset.owner],
            metadata={
                "postgres_table": f"ops.{entity}",
                "kafka_topic": cdc.topic(entity),
                "path": dataset.file_path,
                "contract_version": dataset.version,
            },
        )
        for entity, dataset in ((entity, load_contract().entities[entity]) for entity in ENTITIES)
    ]


def freshness_policy(table: TableSpec) -> Optional[FreshnessPolicy]:
    """Contract freshness: warn and fail when the table was not updated within the windows."""
    if table.freshness is None:
        return None
    return FreshnessPolicy.time_window(
        fail_window=timedelta(hours=table.freshness.fail_after_hours),
        warn_window=timedelta(hours=table.freshness.warn_after_hours),
    )


def column_schema(table: TableSpec) -> Optional[TableSchema]:
    """Contract columns for Silver and Gold (Bronze keeps every source column as a string)."""
    if table.layer not in ("silver", "gold"):
        return None
    dataset = load_contract().dataset(table.name)
    return TableSchema(
        columns=[
            TableColumn(column.name, column.type, constraints=TableColumnConstraints(nullable=column.nullable))
            for column in dataset.columns
        ]
    )


def table_metadata(table: TableSpec, job: JobSpec) -> Dict[str, object]:
    metadata: Dict[str, object] = {
        "table": f"novalake.{table.layer}.{table.name}",
        "script": job.script,
        "contract_version": table.contract_version,
    }
    schema = column_schema(table)
    if schema is not None:
        metadata["dagster/column_schema"] = schema
    return metadata


def build_job_asset(job: JobSpec) -> AssetsDefinition:
    specs = [
        AssetSpec(
            table_key(table),
            deps=[dependency_key(reference) for reference in job.reads],
            description=table.description,
            group_name=table.layer,
            kinds={"spark", "iceberg"},
            owners=[table.owner] if table.owner else None,
            freshness_policy=freshness_policy(table),
            metadata=table_metadata(table, job),
        )
        for table in job.writes
    ]
    check_specs = [
        AssetCheckSpec(
            check.name,
            asset=table_key(table),
            description=check.description,
            blocking=check.severity == ERROR,
        )
        for table in job.writes
        for check in table.checks
    ]

    @multi_asset(name=job.name, specs=specs, check_specs=check_specs)
    def _job_asset(context: AssetExecutionContext, pipes_subprocess_client: PipesSubprocessClient):
        branch = NessieBranches().ensure(run_branch_name(context.run_id))
        context.log.info(f"Writing {', '.join(t.key for t in job.writes)} to Nessie branch {branch.name}")
        return pipes_subprocess_client.run(
            context=context,
            command=spark_submit_command(job.script),
            cwd=str(PROJECT_ROOT),
            env=run_env(
                context.run_id,
                context.job_name,
                context.run.tags.get(RAW_DIR_TAG, ""),
                context.run.tags.get(SOURCE_TAG, ""),
            ),
        ).get_results()

    return _job_asset


def run_env(run_id: str, job_name: str = "", raw_dir: str = "", source: str = "") -> Dict[str, str]:
    """Environment for a run's Spark job: read and write the run's branch, never ``main``, and report
    lineage under the Dagster run.

    ``raw_dir`` comes from the run tag ``novalake/raw_dir``: fault-injection runs (Module 7) read a
    modified copy of the raw files from that project directory. ``source`` comes from ``novalake/source``.
    """
    env = {CATALOG_REF_ENV_VAR: run_branch_name(run_id), lineage.PARENT_RUN_ENV_VAR: run_id}
    if job_name:
        env[lineage.PARENT_JOB_ENV_VAR] = job_name
    if raw_dir:
        resolve_raw_dir(raw_dir)  # rejects paths outside the project before any job starts
        env[RAW_DIR_ENV_VAR] = raw_dir
    if source:
        if source not in SOURCES:
            raise ValueError(f"Run tag {SOURCE_TAG} must be one of {', '.join(SOURCES)}, not {source!r}")
        env[SOURCE_ENV_VAR] = source
    return env


def job_assets() -> List[AssetsDefinition]:
    return [build_job_asset(job) for job in JOBS]


@asset(
    key=PUBLISH_KEY,
    deps=[table_key(table) for table in tables()],
    group_name=PUBLISH_GROUP,
    kinds={"nessie"},
    description=(
        "Published lakehouse state: the run's Nessie branch merged into main. Runs only after every table "
        "in the run passed its blocking checks."
    ),
)
def publish_main(context: AssetExecutionContext) -> MaterializeResult:
    nessie = NessieBranches()
    branch = run_branch_name(context.run_id)
    published = nessie.changed_tables(branch)
    main_hash = nessie.merge(branch, message=f"Publish Dagster run {context.run_id}")
    nessie.delete(branch)
    lineage.LineageEmitter().emit(
        lineage.publish_event(
            lineage.new_run_id(), branch, main_hash, published, parent_run_id=context.run_id, parent_job=context.job_name
        )
    )
    context.log.info(f"Merged {branch} into {DEFAULT_BRANCH} ({len(published)} tables) and deleted the branch")
    return MaterializeResult(
        metadata={
            "branch": branch,
            "main_hash": main_hash,
            "tables_published": MetadataValue.json(published),
            "table_count": len(published),
        }
    )
