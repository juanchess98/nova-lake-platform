"""Dagster assets generated from the pipeline registry in ``core/pipeline.py``.

Each registry job becomes one ``multi_asset`` (a Silver job materializes both its Silver and
quarantine tables). The asset body runs the unchanged job script with ``spark-submit`` through
Dagster Pipes; the job reports materialization metadata and check results back to Dagster.
ERROR-severity checks are blocking, so a failed check stops downstream assets in the same run.

Write-audit-publish (ADR-013): every step of a run writes to the run's Nessie branch
(``run-<run id>``). The ``catalog/main`` asset depends on every table, so it runs only when all
blocking checks passed; it merges the branch into ``main`` and deletes it. A failed run leaves
``main`` untouched and keeps its branch for inspection.

Module 10 (ADR-022): after the publish, ``semantic/reconciliation`` asks Cube (the semantic layer, reading
``main``) for every governed measure and compares it with the Gold products. A drifting measure fails it.
"""

import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Dict, List, Mapping, Optional

from dagster import (
    AssetCheckSpec,
    AssetExecutionContext,
    AssetKey,
    AssetsDefinition,
    AssetSpec,
    Failure,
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

from core import cdc, lineage, semantic
from core.catalog import NessieBranches, run_branch_name
from core.config import (
    CATALOG_REF_ENV_VAR,
    DECLARED_CHECKS_ENV_VAR,
    DEFAULT_BRANCH,
    PROJECT_ROOT,
    RAW_DIR_ENV_VAR,
    SOURCE_ENV_VAR,
    SOURCES,
    resolve_raw_dir,
    workspace_root,
)
from core.contracts import load_contract
from core.pipeline import ENTITIES, JOBS, JobSpec, TableSpec, tables
from core.quality import ERROR

SPARK_SUBMIT = "/opt/spark/bin/spark-submit"
PUBLISH_KEY = AssetKey(["catalog", DEFAULT_BRANCH])
PUBLISH_GROUP = "publish"
SEMANTIC_RECONCILIATION_KEY = AssetKey(["semantic", "reconciliation"])
SEMANTIC_GROUP = "semantic"
# Run tag naming a project directory with modified raw files (fault-injection evaluations, Module 7).
RAW_DIR_TAG = "novalake/raw_dir"
# Run tag choosing the Bronze source for one run (Module 8): "cdc" or "csv". Without it, the service's
# NOVALAKE_SOURCE applies (cdc in Compose); a raw_dir tag always means csv.
SOURCE_TAG = "novalake/source"
# Run tag naming an agent workspace (Module 9, ADR-020): the run executes that workspace's code. Only the
# evaluation job accepts it, and a run with it never publishes.
WORKSPACE_TAG = "novalake/workspace"
WORKSPACE_JOBS = ("novalake_eval",)


def table_key(table: TableSpec) -> AssetKey:
    return AssetKey([table.layer, table.name])


def dependency_key(reference: str) -> AssetKey:
    layer, name = reference.split(".")
    return AssetKey([layer, name])


def spark_submit_command(script: str, code_root: Path = PROJECT_ROOT) -> List[str]:
    """Submit one job in client mode. Each run gets a share of the cluster so assets can run in parallel."""
    return [
        SPARK_SUBMIT,
        "--master",
        os.getenv("NOVALAKE_SPARK_MASTER", "spark://spark-master:7077"),
        "--conf",
        f"spark.cores.max={os.getenv('NOVALAKE_SPARK_CORES_PER_RUN', '4')}",
        (code_root / script).as_posix(),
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
    """Contract columns for Silver, Gold, and the model (Bronze keeps every source column as a string)."""
    if table.layer not in ("silver", "gold", "model"):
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
            deps=[dependency_key(reference) for reference in job.dependencies],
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
        env = run_env(
            context.run_id,
            context.job_name,
            context.run.tags.get(RAW_DIR_TAG, ""),
            context.run.tags.get(SOURCE_TAG, ""),
            context.run.tags.get(WORKSPACE_TAG, ""),
        )
        code_root = code_root_for(context.run.tags.get(WORKSPACE_TAG, ""))
        branch = NessieBranches().ensure(run_branch_name(context.run_id))
        context.log.info(f"Writing {', '.join(t.key for t in job.writes)} to Nessie branch {branch.name}")
        if code_root != PROJECT_ROOT:
            context.log.info(f"Running agent workspace code from {code_root}")
        return pipes_subprocess_client.run(
            context=context,
            command=spark_submit_command(job.script, code_root),
            cwd=str(code_root),
            env=env,
        ).get_results()

    return _job_asset


def code_root_for(workspace: str) -> Path:
    """The code a run executes: the project, or an agent workspace (``novalake/workspace`` tag)."""
    if not workspace:
        return PROJECT_ROOT
    root = workspace_root(workspace)
    if not (root / "core" / "config.py").is_file():
        raise ValueError(f"Agent workspace {workspace!r} not found at {root}")
    return root


def run_env(
    run_id: str, job_name: str = "", raw_dir: str = "", source: str = "", workspace: str = ""
) -> Dict[str, str]:
    """Environment for a run's Spark job: read and write the run's branch, never ``main``, and report
    lineage under the Dagster run.

    ``raw_dir`` comes from the run tag ``novalake/raw_dir``: fault-injection runs (Module 7) read a
    modified copy of the raw files from that project directory. ``source`` comes from ``novalake/source``.
    ``workspace`` comes from ``novalake/workspace`` (Module 9): the job imports that agent workspace's code
    first. Only the evaluation job accepts it, so agent code never runs in a publishing job. The job also gets
    the checks Dagster declares, so it can evaluate new checks from the workspace's registry on its own.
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
    if workspace:
        if job_name not in WORKSPACE_JOBS:
            raise ValueError(f"Run tag {WORKSPACE_TAG} is only allowed on {', '.join(WORKSPACE_JOBS)}, not {job_name!r}")
        python_path = [code_root_for(workspace).as_posix(), *os.getenv("PYTHONPATH", "").split(os.pathsep)]
        env["PYTHONPATH"] = os.pathsep.join(path for path in python_path if path)
        # The workspace's registry may add checks Dagster has not declared: the job evaluates those itself.
        env[DECLARED_CHECKS_ENV_VAR] = json.dumps(declared_check_names())
    return env


def declared_check_names() -> Dict[str, List[str]]:
    """The asset checks Dagster declares, per asset key (``gold/kpis``), from the project registry."""
    return {table_key(table).to_user_string(): [check.name for check in table.checks] for job in JOBS for table in job.writes}


def job_assets() -> List[AssetsDefinition]:
    return [build_job_asset(job) for job in JOBS]


def ensure_publishable(run_id: str, tags: Mapping[str, str]) -> None:
    """Refuse to publish a run that executed agent workspace code (Module 9). Defense in depth: such runs
    are evaluation runs, which have no publish step."""
    if tags.get(WORKSPACE_TAG):
        raise ValueError(f"Run {run_id} executed agent workspace code: it can never be published to main")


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
    ensure_publishable(context.run_id, context.run.tags)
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


@asset(
    key=SEMANTIC_RECONCILIATION_KEY,
    deps=[PUBLISH_KEY],
    group_name=SEMANTIC_GROUP,
    kinds={"cube", "duckdb"},
    description=(
        "The semantic layer agrees with the published data: every check in semantic/reconciliation.yaml asks "
        "Cube for its measures on main and compares them, row by row, with the Gold product. Fails on any "
        "missing row or different value."
    ),
)
def semantic_reconciliation(context: AssetExecutionContext) -> MaterializeResult:
    results = semantic.reconcile_main()
    summaries = [result.summary() for result in results]
    failed = [result.product for result in results if not result.passed]
    metadata = {
        "products": len(results),
        "failed_products": MetadataValue.json(failed),
        "results": MetadataValue.json(summaries),
    }
    if failed:
        raise Failure(description=f"Cube measures do not reconcile with Gold: {', '.join(failed)}", metadata=metadata)
    context.log.info(f"Cube reconciles with {len(results)} Gold products on main")
    return MaterializeResult(metadata=metadata)
