"""Dagster assets generated from the pipeline registry in ``core/pipeline.py``.

Each registry job becomes one ``multi_asset`` (a Silver job materializes both its Silver and
quarantine tables). The asset body runs the unchanged job script with ``spark-submit`` through
Dagster Pipes; the job reports materialization metadata and check results back to Dagster.
ERROR-severity checks are blocking, so a failed check stops downstream assets in the same run.

Environments (ADR-024): every asset and check is partitioned by environment (the dynamic partitions
``novalake_env``: ``main``, ``uat``, ``dev``, and features). A run's partition key is its environment: it
executes that environment's code (its worktree) on that environment's data.

Write-audit-publish (ADR-013) inside the environment: every step of a run writes to the run's Nessie branch
(``run-<run id>``), forked from the environment's branch. The ``catalog/publish`` asset depends on every table,
so it runs only when all blocking checks passed; it merges the run's branch into the environment's branch and
deletes it. A failed run leaves the environment untouched and keeps its branch for inspection.

Module 10 (ADR-022): after the publish, ``semantic/reconciliation`` asks Cube (the semantic layer, reading the
environment) for every governed measure and compares it with the Gold products. A drifting measure fails it.
"""

import json
import os
import warnings
from datetime import timedelta
from pathlib import Path
from typing import Dict, List, Mapping, Optional

from dagster import (
    AssetCheckSpec,
    AssetExecutionContext,
    AssetKey,
    AssetsDefinition,
    AssetSpec,
    DynamicPartitionsDefinition,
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
    PROJECT_ROOT,
    RAW_DIR_ENV_VAR,
    SOURCE_ENV_VAR,
    SOURCES,
    resolve_raw_dir,
    workspace_root,
)
from core.contracts import load_contract
from core.environments import Environment, code_root, resolve
from core.pipeline import ENTITIES, JOBS, JobSpec, TableSpec, tables
from core.quality import ERROR

SPARK_SUBMIT = "/opt/spark/bin/spark-submit"
# Environments (ADR-024) are the partitions of every asset: a run's partition key is its environment.
# Partitioned asset checks are a Dagster preview feature (ADR-024 spike addendum): accepted, without the warning.
warnings.filterwarnings("ignore", message="Specifying a partitions_def on an AssetCheckSpec", category=Warning)
ENVIRONMENT_PARTITIONS = DynamicPartitionsDefinition(name="novalake_env")
PUBLISH_KEY = AssetKey(["catalog", "publish"])
# The publish step's key in runs from before environments (Module 11 phase 6), when it merged into main only.
LEGACY_PUBLISH_STEP = "catalog__main"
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
# Run tag of every job that runs Spark: the run queue runs one of them at a time (orchestration/dagster.yaml),
# while other runs (phase 6.2 actions) do not wait behind them.
# Module 11 phase 6.2 (ADR-024): the project checkout (the person's working copy, /opt/novalake in the containers).
# This code location loads from main's worktree; evaluation runs without a workspace run the checkout instead,
# because they evaluate the platform as it is being developed, and their fault copies live in its evals/.work.
CHECKOUT_ENV_VAR = "NOVALAKE_CHECKOUT"
KIND_TAG = "novalake/kind"
# ADR-025: an evaluation scenario lowers the retained WAL the check compares with (evaluation job only).
WAL_WARN_TAG = "novalake/wal_warn_bytes"
PIPELINE_KIND = "pipeline"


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
            partitions_def=ENVIRONMENT_PARTITIONS,
        )
        for table in job.writes
    ]
    check_specs = [
        AssetCheckSpec(
            check.name,
            asset=table_key(table),
            description=check.description,
            blocking=check.severity == ERROR,
            partitions_def=ENVIRONMENT_PARTITIONS,
        )
        for table in job.writes
        for check in table.checks
    ]

    @multi_asset(name=job.name, specs=specs, check_specs=check_specs, partitions_def=ENVIRONMENT_PARTITIONS)
    def _job_asset(context: AssetExecutionContext, pipes_subprocess_client: PipesSubprocessClient):
        environment = resolve(context.partition_key)
        workspace = context.run.tags.get(WORKSPACE_TAG, "")
        env = run_env(
            context.run_id,
            context.job_name,
            context.run.tags.get(RAW_DIR_TAG, ""),
            context.run.tags.get(SOURCE_TAG, ""),
            workspace,
            environment,
            context.run.tags.get(WAL_WARN_TAG, ""),
        )
        root = code_root_for(workspace, environment, context.job_name)
        branch = NessieBranches().ensure(run_branch_name(context.run_id), source=environment.nessie_branch)
        context.log.info(
            f"Environment {environment.name}: writing {', '.join(t.key for t in job.writes)} to Nessie branch "
            f"{branch.name}, forked from {environment.nessie_branch}"
        )
        context.log.info(f"Running code from {root}")
        return pipes_subprocess_client.run(
            context=context,
            command=spark_submit_command(job.script, root),
            cwd=str(root),
            env=env,
        ).get_results()

    return _job_asset


def checkout_root() -> Path:
    configured = os.getenv(CHECKOUT_ENV_VAR, "").strip()
    return Path(configured) if configured else PROJECT_ROOT


def code_root_for(workspace: str, environment: Optional[Environment] = None, job_name: str = "") -> Path:
    """The code a run executes: an agent workspace (``novalake/workspace`` tag); the project checkout for an
    evaluation run without one; or the worktree of the run's environment (production falls back to the code
    this location loaded until its worktree exists)."""
    if workspace:
        root = workspace_root(workspace)
        if not (root / "core" / "config.py").is_file():
            raise ValueError(f"Agent workspace {workspace!r} not found at {root}")
        return root
    if job_name in WORKSPACE_JOBS:
        return checkout_root()
    if environment is None:
        return PROJECT_ROOT
    return code_root(environment, fallback=PROJECT_ROOT)


def run_env(
    run_id: str,
    job_name: str = "",
    raw_dir: str = "",
    source: str = "",
    workspace: str = "",
    environment: Optional[Environment] = None,
    wal_warn_bytes: str = "",
) -> Dict[str, str]:
    """Environment for a run's Spark job: read and write the run's branch, never an environment's own branch,
    and report lineage under the Dagster run, in the environment's lineage namespace.

    ``raw_dir`` comes from the run tag ``novalake/raw_dir``: fault-injection runs (Module 7) read a
    modified copy of the raw files from that project directory. ``source`` comes from ``novalake/source``.
    ``workspace`` comes from ``novalake/workspace`` (Module 9): the job imports that agent workspace's code
    first. Only the evaluation job accepts it, so agent code never runs in a publishing job. The job also gets
    the checks Dagster declares, so it can evaluate new checks from the workspace's registry on its own.
    """
    env = {CATALOG_REF_ENV_VAR: run_branch_name(run_id), lineage.PARENT_RUN_ENV_VAR: run_id}
    if environment is not None:
        env[lineage.NAMESPACE_ENV_VAR] = environment.lineage_namespace
    if job_name:
        env[lineage.PARENT_JOB_ENV_VAR] = job_name
    if raw_dir:
        resolve_raw_dir(raw_dir)  # rejects paths outside the project before any job starts
        env[RAW_DIR_ENV_VAR] = raw_dir
    if source:
        if source not in SOURCES:
            raise ValueError(f"Run tag {SOURCE_TAG} must be one of {', '.join(SOURCES)}, not {source!r}")
        env[SOURCE_ENV_VAR] = source
    if wal_warn_bytes:
        if job_name not in WORKSPACE_JOBS or not wal_warn_bytes.isdigit():
            raise ValueError(f"Run tag {WAL_WARN_TAG} takes a number of bytes, on {', '.join(WORKSPACE_JOBS)} only")
        env[cdc.WAL_WARN_BYTES_ENV_VAR] = wal_warn_bytes
    if workspace and job_name not in WORKSPACE_JOBS:
        raise ValueError(f"Run tag {WORKSPACE_TAG} is only allowed on {', '.join(WORKSPACE_JOBS)}, not {job_name!r}")
    root = code_root_for(workspace, environment, job_name)
    # The job imports its own code first: an agent workspace's, the checkout's, or the environment's worktree
    # (the services' PYTHONPATH names the checkout, which may not be the code the run executes).
    python_path = [root.as_posix(), *os.getenv("PYTHONPATH", "").split(os.pathsep)]
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(path for path in python_path if path))
    if root != PROJECT_ROOT:
        # That registry may add checks Dagster has not declared: the job evaluates those itself.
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
    partitions_def=ENVIRONMENT_PARTITIONS,
    description=(
        "Published state of an environment: the run's Nessie branch merged into the environment's branch (main "
        "for production). Runs only after every table in the run passed its blocking checks."
    ),
)
def publish_environment(context: AssetExecutionContext) -> MaterializeResult:
    ensure_publishable(context.run_id, context.run.tags)
    environment = resolve(context.partition_key)
    nessie = NessieBranches()
    branch = run_branch_name(context.run_id)
    published = nessie.changed_tables(branch, target=environment.nessie_branch)
    target_hash = nessie.merge(branch, target=environment.nessie_branch, message=f"Publish Dagster run {context.run_id}")
    nessie.delete(branch)
    lineage.LineageEmitter().emit(
        lineage.publish_event(
            lineage.new_run_id(),
            branch,
            target_hash,
            published,
            parent_run_id=context.run_id,
            parent_job=context.job_name,
            target=environment.nessie_branch,
            namespace=environment.lineage_namespace,
        )
    )
    context.log.info(
        f"Merged {branch} into {environment.nessie_branch} ({len(published)} tables) and deleted the branch"
    )
    return MaterializeResult(
        metadata={
            "environment": environment.name,
            "branch": branch,
            "target_branch": environment.nessie_branch,
            "target_hash": target_hash,
            "tables_published": MetadataValue.json(published),
            "table_count": len(published),
        }
    )


@asset(
    key=SEMANTIC_RECONCILIATION_KEY,
    deps=[PUBLISH_KEY],
    group_name=SEMANTIC_GROUP,
    kinds={"cube", "duckdb"},
    partitions_def=ENVIRONMENT_PARTITIONS,
    description=(
        "The semantic layer agrees with the published data: every check in semantic/reconciliation.yaml asks "
        "Cube for its measures on the environment and compares them, row by row, with the Gold product. Fails on "
        "any missing row or different value."
    ),
)
def semantic_reconciliation(context: AssetExecutionContext) -> MaterializeResult:
    environment = resolve(context.partition_key)
    results = semantic.reconcile_ref(environment.nessie_branch)
    summaries = [result.summary() for result in results]
    failed = [result.product for result in results if not result.passed]
    metadata = {
        "products": len(results),
        "failed_products": MetadataValue.json(failed),
        "results": MetadataValue.json(summaries),
        "environment": environment.name,
    }
    if failed:
        raise Failure(description=f"Cube measures do not reconcile with Gold: {', '.join(failed)}", metadata=metadata)
    context.log.info(f"Cube reconciles with {len(results)} Gold products on {environment.nessie_branch}")
    return MaterializeResult(metadata=metadata)
