"""Dagster code location for NovaLake (loaded by ``orchestration/workspace.yaml``).

Every asset is partitioned by environment (ADR-024): a run of ``novalake_pipeline`` for the partition ``dev``
runs dev's code on dev's data and publishes into dev. Schedules come from ``governance/environments.yaml``.
"""

import os
from typing import List

from dagster import (
    AssetSelection,
    DefaultScheduleStatus,
    Definitions,
    PipesSubprocessClient,
    RunRequest,
    ScheduleDefinition,
    ScheduleEvaluationContext,
    define_asset_job,
    multiprocess_executor,
    schedule,
)

from core.environments import PRODUCTION_SCHEDULE_NAME, Environment, load_environments
from orchestration.alerts import build_sensor
from orchestration.assets import (
    KIND_TAG,
    PIPELINE_KIND,
    PUBLISH_GROUP,
    SEMANTIC_GROUP,
    job_assets,
    publish_environment,
    raw_source_specs,
    semantic_reconciliation,
)

PIPELINE_JOB_NAME = "novalake_pipeline"

novalake_pipeline = define_asset_job(
    PIPELINE_JOB_NAME,
    selection=AssetSelection.groups("bronze", "silver", "quarantine", "gold", "model", PUBLISH_GROUP, SEMANTIC_GROUP),
    description=(
        "Refresh of one environment (the run's partition) on a Nessie branch forked from it: sources -> Bronze -> "
        "Silver (+ quarantine) -> Gold and the dimensional model with table checks, then publish into the "
        "environment if every blocking check passed, and reconcile the semantic layer (Cube) with Gold."
    ),
    tags={KIND_TAG: PIPELINE_KIND},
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
    tags={KIND_TAG: PIPELINE_KIND},
)

__all__ = ["PRODUCTION_SCHEDULE_NAME", "defs", "environment_schedule", "environment_schedules", "schedule_name"]


def schedule_name(environment: Environment) -> str:
    return environment.schedule_name or f"novalake_refresh_{environment.name}"


def environment_schedule(environment: Environment) -> ScheduleDefinition:
    """The refresh of one environment on its cron (``schedule`` in governance/environments.yaml). It starts
    running or stopped as ``schedule_starts`` says (ADR-025: production runs by default); a person's start or stop
    in Dagster is stored and wins. After the daemon was down, Dagster launches one run for the missed times."""

    @schedule(
        name=schedule_name(environment),
        job=novalake_pipeline,
        cron_schedule=environment.schedule,
        default_status=DefaultScheduleStatus.RUNNING if environment.schedule_running else DefaultScheduleStatus.STOPPED,
        description=f"Refresh of the environment {environment.name}.",
    )
    def _refresh(context: ScheduleEvaluationContext) -> RunRequest:
        return RunRequest(partition_key=environment.name)

    return _refresh


def environment_schedules() -> List[ScheduleDefinition]:
    return [environment_schedule(e) for e in load_environments().environments if e.schedule]


defs = Definitions(
    assets=[*raw_source_specs(), *job_assets(), publish_environment, semantic_reconciliation],
    jobs=[novalake_pipeline, novalake_eval],
    schedules=environment_schedules(),
    sensors=[build_sensor()],  # Module 12: alerts on main's health
    resources={"pipes_subprocess_client": PipesSubprocessClient()},
    # Each step is one Spark application; cap parallel applications to what the local cluster can run.
    executor=multiprocess_executor.configured(
        {"max_concurrent": int(os.getenv("NOVALAKE_MAX_PARALLEL_SPARK_APPS", "3"))}
    ),
)
