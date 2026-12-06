"""Dagster code location for NovaLake (loaded by ``orchestration/workspace.yaml``)."""

import os

from dagster import (
    AssetSelection,
    DefaultScheduleStatus,
    Definitions,
    PipesSubprocessClient,
    ScheduleDefinition,
    define_asset_job,
    multiprocess_executor,
)

from orchestration.assets import (
    PUBLISH_GROUP,
    SEMANTIC_GROUP,
    job_assets,
    publish_main,
    raw_source_specs,
    semantic_reconciliation,
)

PIPELINE_JOB_NAME = "novalake_pipeline"

novalake_pipeline = define_asset_job(
    PIPELINE_JOB_NAME,
    selection=AssetSelection.groups("bronze", "silver", "quarantine", "gold", "model", PUBLISH_GROUP, SEMANTIC_GROUP),
    description=(
        "Full refresh on a Nessie branch: raw CSV -> Bronze -> Silver (+ quarantine) -> Gold and the dimensional "
        "model with table checks, "
        "then publish to main if every blocking check passed, and reconcile the semantic layer (Cube) with Gold."
    ),
)

# Module 7 (ADR-018): fault-injection evaluations run the same steps without the publish step, so a run
# never reaches main, even when its injected fault only raises warnings. Its branch stays for diagnosis.
EVAL_JOB_NAME = "novalake_eval"

novalake_eval = define_asset_job(
    EVAL_JOB_NAME,
    selection=AssetSelection.groups("bronze", "silver", "quarantine", "gold", "model"),
    description=(
        "Evaluation run: the pipeline steps and checks on a Nessie branch, without publishing to main. "
        "The run tag novalake/raw_dir points the jobs at a modified copy of the raw files."
    ),
)

daily_refresh = ScheduleDefinition(
    name="novalake_daily_refresh",
    job=novalake_pipeline,
    cron_schedule="0 6 * * *",
    default_status=DefaultScheduleStatus.STOPPED,
)

defs = Definitions(
    assets=[*raw_source_specs(), *job_assets(), publish_main, semantic_reconciliation],
    jobs=[novalake_pipeline, novalake_eval],
    schedules=[daily_refresh],
    resources={"pipes_subprocess_client": PipesSubprocessClient()},
    # Each step is one Spark application; cap parallel applications to what the local cluster can run.
    executor=multiprocess_executor.configured(
        {"max_concurrent": int(os.getenv("NOVALAKE_MAX_PARALLEL_SPARK_APPS", "3"))}
    ),
)
