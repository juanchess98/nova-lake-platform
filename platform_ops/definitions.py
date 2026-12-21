"""The ``novalake_ops`` code location (ADR-024): the console's actions as one Dagster job.

Served from the host by ``python -m platform_ops.server``. The console launches ``novalake_ops`` with the
person's request as its config (``core.actions.run_config``) and its tags (``core.actions.run_tags``), so
Dagster's run history records who asked what, when, and the result. The run validates the request again, logs
what the confirmation page promised, does it (``platform_ops.operations``), and records its result as run tags.
"""

from typing import Dict

from dagster import (
    Config,
    DefaultScheduleStatus,
    Definitions,
    Failure,
    OpExecutionContext,
    ScheduleDefinition,
    job,
    op,
)

from core import actions
from core.catalog import NessieError
from platform_ops import backup
from platform_ops.environments import OperationError
from platform_ops.operations import Operations


class ActionRequest(Config):
    action: str
    params: Dict[str, str] = {}


@op(tags={actions.KIND_TAG: actions.OPS_KIND})
def operate(context: OpExecutionContext, config: ActionRequest) -> None:
    """Carry out one console action."""
    operations = Operations(partitions=context.instance, log=context.log.info)
    try:
        outcome = operations.execute(config.action, dict(config.params))
    except (OperationError, NessieError, ValueError) as error:
        context.instance.add_run_tags(context.run_id, {actions.RESULT_TAG: f"Refused: {error}"[:400]})
        title = actions.ACTIONS[config.action].title if config.action in actions.ACTIONS else config.action
        raise Failure(description=f"{title} refused: {error}") from None
    context.instance.add_run_tags(context.run_id, outcome.tags())
    context.log.info(outcome.summary)


@job(
    name=actions.OPS_JOB,
    description="A console action (ADR-024): create or delete a feature, run the pipeline, open a promotion, "
    "delete a run branch, or resume CDC. Launched from the console with the person's confirmed request.",
    tags={actions.KIND_TAG: actions.OPS_KIND},
)
def novalake_ops() -> None:
    operate()


BACKUP_KIND = "backup"
# After the production refresh (06:00 UTC); a run still going makes the backup refuse, and the alert says so.
BACKUP_CRON = "0 8 * * *"


@op(tags={actions.KIND_TAG: BACKUP_KIND})
def back_up(context: OpExecutionContext) -> None:
    """Create a backup, verify it in temporary containers, and keep the last seven (Module 12, ADR-025)."""
    try:
        folder = backup.create()
        context.log.info(f"Backup {folder.name} written to {folder.parent}")
        result = backup.verify(folder)
    except backup.BackupError as error:
        raise Failure(description=f"Backup refused or failed: {error}") from None
    removed = backup.prune()
    context.instance.add_run_tags(context.run_id, {"novalake/backup": folder.name,
                                                   "novalake/backup_verified": str(result["passed"]).lower()})
    if not result["passed"]:
        raise Failure(description=f"Backup {folder.name} failed verification: {'; '.join(result['problems'])}")
    context.log.info(f"Verified in {result['seconds']} s ({result['tables']} tables); removed {', '.join(removed) or 'nothing'}")


@job(
    name=backup.BACKUP_JOB,
    description="Back up Postgres and the object store to NOVALAKE_BACKUP_DIR, verify the copy in temporary "
    "containers, and keep the last seven (ADR-025).",
    tags={actions.KIND_TAG: BACKUP_KIND},
)
def novalake_backup() -> None:
    back_up()


backup_schedule = ScheduleDefinition(
    name="novalake_daily_backup",
    job=novalake_backup,
    cron_schedule=BACKUP_CRON,
    default_status=DefaultScheduleStatus.RUNNING,
    description="Daily backup, two hours after the production refresh.",
)

defs = Definitions(jobs=[novalake_ops, novalake_backup], schedules=[backup_schedule])
