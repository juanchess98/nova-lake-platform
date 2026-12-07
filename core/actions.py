"""The console's actions (ADR-024): a closed list, as data.

The console shows each action's confirmation page from here (what will change), and the ``novalake_ops`` code
location on the host executes it (``platform_ops.operations``) as a run of the Dagster job ``novalake_ops``, so
Dagster's run history is the record of every action. Both validate the parameters with ``validate``: a request
the console would refuse is refused by the job too.

Adding an action is the change ``new_console_action`` (L4, governance/framework.yaml).
"""

import re
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Tuple

from core.environments import Environment, load_environments, resolve

OPS_JOB = "novalake_ops"
ACTION_TAG = "novalake/action"
KIND_TAG = "novalake/kind"  # orchestration.assets.KIND_TAG
# The commit of the code a pipeline run executed, recorded by the run_pipeline action. A promotion needs the
# source's latest run to have passed at the commit being promoted.
COMMIT_TAG = "novalake/commit"
DIRTY_TAG = "novalake/uncommitted_changes"
OPS_KIND = "ops"
# The environment or feature an action is about, so its page lists the actions taken on it.
TARGET_TAG = "novalake/target"
# Written by the action's run when it ends: one sentence, the link to its result (a pull request), and the run it
# launched (run_pipeline).
RESULT_TAG = "novalake/result"
LINK_TAG = "novalake/link"
LAUNCHED_RUN_TAG = "novalake/launched_run"
RUN_BRANCH_PATTERN = re.compile(r"^run-[0-9a-f]{8}$")


@dataclass(frozen=True)
class Action:
    id: str
    title: str
    summary: str
    params: Tuple[str, ...]
    irreversible: bool = False


ACTIONS: Dict[str, Action] = {
    action.id: action
    for action in (
        Action(
            "create_feature",
            "Create a feature",
            "A git branch and worktree for the feature's code, and a Nessie branch for its data, from the "
            "environment features start from.",
            ("name",),
        ),
        Action(
            "run_pipeline",
            "Run the pipeline",
            "Refresh one environment or feature: its code, on a branch forked from its data, published into it only "
            "if every blocking check passes.",
            ("env",),
        ),
        Action(
            "open_promotion",
            "Open a promotion pull request",
            "Propose the code of an environment or feature to the next environment. Merging stays a person's act on "
            "the pull request.",
            ("source",),
        ),
        Action(
            "delete_feature",
            "Delete a feature",
            "Its worktree, its Nessie branch and data, and its git branch once merged.",
            ("name",),
            irreversible=True,
        ),
        Action(
            "delete_run_branch",
            "Delete a run branch",
            "The Nessie branch a failed or unpublished run kept, once its failure is diagnosed.",
            ("branch",),
            irreversible=True,
        ),
        Action(
            "resume_cdc",
            "Resume the CDC connector",
            "Debezium starts capturing Postgres changes again from where it stopped.",
            (),
        ),
    )
}


def get(action_id: str) -> Action:
    if action_id not in ACTIONS:
        raise ValueError(f"Unknown action {action_id!r}. Actions: {', '.join(ACTIONS)}.")
    return ACTIONS[action_id]


def promotion_target(source: Environment) -> Environment:
    """Where an environment's or feature's code is promoted: a feature to the environment features start from,
    an environment to the one promoted from it (dev -> uat -> main)."""
    environments = load_environments()
    if source.is_feature:
        return environments.get(environments.features_created_from)
    for environment in environments.environments:
        if environment.promoted_from == source.name:
            return environment
    raise ValueError(f"{source.name} is not promoted anywhere: it is the last environment.")


def validate(action_id: str, params: Mapping[str, str]) -> Dict[str, str]:
    """The action's parameters, normalized; ValueError says what is wrong."""
    action = get(action_id)
    values = {name: str(params.get(name, "") or "").strip() for name in action.params}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ValueError(f"{action.title} needs {', '.join(missing)}.")
    if action_id in ("create_feature", "delete_feature"):
        values["name"] = load_environments().feature(values["name"]).name
    elif action_id == "run_pipeline":
        values["env"] = resolve(values["env"]).name
    elif action_id == "open_promotion":
        source = resolve(values["source"])
        values["source"] = source.name
        values["target"] = promotion_target(source).name
    elif action_id == "delete_run_branch":
        if not RUN_BRANCH_PATTERN.match(values["branch"]):
            raise ValueError(f"{values['branch']!r} is not a run branch (run-<8 hex characters>).")
    return values


def changes(action_id: str, params: Mapping[str, str], remote: Optional[str] = None) -> List[str]:
    """What the action will change, one sentence each: the confirmation page shows exactly these."""
    values = validate(action_id, params)
    environments = load_environments()
    remote = remote or environments.remote
    if action_id == "create_feature":
        feature = resolve(values["name"])
        base = environments.get(environments.features_created_from)
        return [
            f"Creates the git branch {feature.git_branch} from {remote}/{base.git_branch}, in a new worktree on this "
            "machine. Nothing is pushed.",
            f"Creates the Nessie branch {feature.nessie_branch} from {base.nessie_branch}: a zero-copy fork of its "
            "data.",
            f"Adds {feature.name} to Dagster's environments, so it can run the pipeline.",
        ]
    if action_id == "run_pipeline":
        environment = resolve(values["env"])
        code = (
            "the code in its worktree, as it is (uncommitted changes included)"
            if environment.is_feature
            else f"the code of {remote}/{environment.git_branch}, after moving its worktree there"
        )
        return [
            f"Runs the pipeline on {environment.name} with {code}.",
            f"Writes to a new Nessie branch run-<id> forked from {environment.nessie_branch}.",
            f"Merges it into {environment.nessie_branch} only if every blocking check passes; otherwise "
            f"{environment.nessie_branch} is unchanged and the run keeps its branch.",
        ]
    if action_id == "open_promotion":
        source, target = resolve(values["source"]), resolve(values["target"])
        steps = []
        if source.is_feature:
            steps.append(f"Pushes the git branch {source.git_branch} to {remote}.")
        steps += [
            f"Checks that the latest pipeline run of {source.name} passed at the commit being promoted.",
            f"Opens a pull request from {source.git_branch} into {target.git_branch} on {remote} (or shows the one "
            "already open). Nothing is merged.",
            f"No data moves: after the merge, {target.name} runs the pipeline with the promoted code.",
        ]
        return steps
    if action_id == "delete_feature":
        feature = resolve(values["name"])
        base = environments.get(environments.features_created_from)
        return [
            f"Removes the worktree of {feature.name}. Refused if it has uncommitted changes.",
            f"Deletes the Nessie branch {feature.nessie_branch} and its data (not recoverable).",
            f"Deletes the git branch {feature.git_branch}, here and on {remote}, only if it is merged into "
            f"{remote}/{base.git_branch}; otherwise keeps it.",
            f"Removes {feature.name} from Dagster's environments. Its runs stay in the history.",
        ]
    if action_id == "delete_run_branch":
        return [
            f"Deletes the Nessie branch {values['branch']} and the data only it holds (not recoverable).",
            "The run stays in Dagster's history; its tables can no longer be read.",
        ]
    return ["Resumes the Debezium connector novalake-ops. Changes waiting in Postgres's replication slot are captured."]


def target(action_id: str, values: Mapping[str, str]) -> str:
    """The environment, feature, or branch an action is about."""
    for name in ("name", "env", "source", "branch"):
        if values.get(name):
            return values[name]
    return "cdc"


def run_config(action_id: str, params: Mapping[str, str]) -> Dict[str, object]:
    """The ``novalake_ops`` run config of a request."""
    values = validate(action_id, params)
    return {"ops": {"operate": {"config": {"action": action_id, "params": values}}}}


def run_tags(action_id: str, params: Mapping[str, str]) -> Dict[str, str]:
    """The tags of a request's run: the action, what it is about, and the kind (actions never wait behind a
    pipeline run)."""
    values = validate(action_id, params)
    return {ACTION_TAG: action_id, TARGET_TAG: target(action_id, values), KIND_TAG: OPS_KIND}
