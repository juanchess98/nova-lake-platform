"""The ``novalake_ops`` code location (ADR-024): the console's actions as one Dagster job.

Served from the host by ``python -m platform_ops.server``. The console launches ``novalake_ops`` with the
person's request as its config (``core.actions.run_config``) and its tags (``core.actions.run_tags``), so
Dagster's run history records who asked what, when, and the result. The run validates the request again, logs
what the confirmation page promised, does it (``platform_ops.operations``), and records its result as run tags.
"""

from typing import Dict

from dagster import Config, Definitions, Failure, OpExecutionContext, job, op

from core import actions
from core.catalog import NessieError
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


defs = Definitions(jobs=[novalake_ops])
