"""What each console action does (ADR-024), executed by the ``novalake_ops`` job on the host.

The list of actions and their parameters is ``core.actions``; this module carries them out with git, the GitHub
CLI, Nessie, Dagster, and Kafka Connect. Each action refuses, with a sentence that says why, whatever its
confirmation page did not promise: a feature that exists, a worktree with uncommitted changes, a promotion whose
latest run did not pass at the commit being promoted, an environment's branch. Nothing here merges a git branch
or a Nessie branch into an environment.
"""

import os
import subprocess
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from core import actions
from core.catalog import NessieBranches, NessieError
from core.cdc import CdcError, ConnectClient
from core.config import NESSIE_API_URI, PROJECT_ROOT
from core.environments import Environment, Environments, load_environments, resolve
from platform_ops.environments import EnvironmentWorktrees, OperationError

PIPELINE_JOB = "novalake_pipeline"
KIND_TAG = "novalake/kind"  # orchestration.assets.KIND_TAG (not imported: no Dagster graph here)
PIPELINE_KIND = "pipeline"
PARTITION_TAG = "dagster/partition"
PARTITIONS_NAME = "novalake_env"
PLATFORM_LOCATION = "orchestration.definitions"  # orchestration/workspace.yaml
REQUESTED_BY_TAG = "novalake/requested_by"
ACTIVE_STATUSES = ("QUEUED", "NOT_STARTED", "STARTING", "STARTED", "CANCELING")

Runner = Callable[..., str]


def run_command(*args: str, cwd=PROJECT_ROOT) -> str:
    result = subprocess.run(list(args), cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise OperationError(f"{' '.join(args[:3])} failed: {(result.stderr or result.stdout).strip()[:500]}")
    return result.stdout.strip()


@dataclass
class Outcome:
    """What an action did: sentences for the run's log and the console, and the link to its result."""

    summary: str
    done: List[str] = field(default_factory=list)
    link: Optional[str] = None
    run_id: Optional[str] = None

    def tags(self) -> Dict[str, str]:
        tags = {actions.RESULT_TAG: self.summary[:400]}
        if self.link:
            tags[actions.LINK_TAG] = self.link
        if self.run_id:
            tags[actions.LAUNCHED_RUN_TAG] = self.run_id
        return tags


class Operations:
    def __init__(
        self,
        worktrees: Optional[EnvironmentWorktrees] = None,
        nessie: Optional[NessieBranches] = None,
        dagster: Any = None,
        connect: Optional[ConnectClient] = None,
        partitions: Any = None,
        gh: Runner = run_command,
        environments: Optional[Environments] = None,
        log: Callable[[str], None] = print,
    ) -> None:
        self.environments = environments or load_environments()
        self.worktrees = worktrees or EnvironmentWorktrees(environments=self.environments)
        self.nessie = nessie or NessieBranches(NESSIE_API_URI)
        self._dagster = dagster
        self.connect = connect or ConnectClient()
        self.partitions = partitions  # a DagsterInstance (the run's own, in the job)
        self.gh = gh
        self.log = log

    @property
    def dagster(self):
        if self._dagster is None:
            from platform_mcp.clients import DagsterClient

            self._dagster = DagsterClient(os.environ.get("NOVALAKE_DAGSTER_URL", "http://localhost:3000/graphql"))
        return self._dagster

    def execute(self, action_id: str, params: Dict[str, str]) -> Outcome:
        values = actions.validate(action_id, params)
        for sentence in actions.changes(action_id, values, remote=self.environments.remote):
            self.log(f"Promised: {sentence}")
        handler = getattr(self, action_id)
        outcome = handler(values)
        for sentence in outcome.done:
            self.log(f"Done: {sentence}")
        return outcome

    # --- helpers -----------------------------------------------------------------------------------------

    def _branches(self) -> Dict[str, str]:
        return {branch.name: branch.hash for branch in self.nessie.list()}

    def _active_runs(self, environment: Environment) -> List[Dict[str, Any]]:
        runs = self.dagster.runs(limit=10, job=PIPELINE_JOB, tags={PARTITION_TAG: environment.name})
        return [run for run in runs if run["status"] in ACTIVE_STATUSES]

    # --- actions -----------------------------------------------------------------------------------------

    def create_feature(self, values: Dict[str, str]) -> Outcome:
        feature = self.environments.feature(values["name"])
        base = self.environments.get(self.environments.features_created_from)
        if feature.nessie_branch in self._branches():
            raise OperationError(f"The feature {feature.name} already exists (its Nessie branch does)")
        self.worktrees.fetch()
        state = self.worktrees.create_feature(feature)
        done = [f"Created the worktree of {feature.name} at {state.path}, on branch {feature.git_branch} ({(state.commit or '')[:8]})."]
        self.nessie.create(feature.nessie_branch, source=base.nessie_branch)
        done.append(f"Created the Nessie branch {feature.nessie_branch} from {base.nessie_branch}.")
        if self.partitions is not None:
            self.partitions.add_dynamic_partitions(PARTITIONS_NAME, [feature.name])
            done.append(f"Added {feature.name} to Dagster's environments.")
        return Outcome(f"Created {feature.name}: edit its code at {state.path}, then run its pipeline.", done)

    def run_pipeline(self, values: Dict[str, str]) -> Outcome:
        environment = resolve(values["env"])
        if environment.is_feature and environment.nessie_branch not in self._branches():
            raise OperationError(f"The feature {environment.name} does not exist: create it first")
        if self._active_runs(environment):
            raise OperationError(f"{environment.name} already has a pipeline run queued or in progress")
        done = []
        if environment.is_feature:
            path = self.worktrees.path(environment)
            if not (path / ".git").exists():
                raise OperationError(f"The feature {environment.name} has no worktree at {path}")
        else:
            self.worktrees.fetch()
            before = self.worktrees.state(environment).commit
            state = self.worktrees.sync(environment)
            path = state.path
            done.append(f"Moved the worktree of {environment.name} to {state.source} ({(state.commit or '')[:8]}).")
            if environment.is_production and before != state.commit:
                # Dagster's platform location loads main's worktree: serve the code this run executes.
                self.dagster.reload_location(PLATFORM_LOCATION)
                done.append(f"Reloaded Dagster's code location {PLATFORM_LOCATION} from main's worktree.")
        commit = self.worktrees.commit(path)
        dirty = self.worktrees.has_changes(path)
        tags = {
            KIND_TAG: PIPELINE_KIND,
            actions.COMMIT_TAG: commit,
            actions.DIRTY_TAG: "true" if dirty else "false",
            REQUESTED_BY_TAG: "console",
        }
        run_id = self.dagster.launch_run(PIPELINE_JOB, tags=tags, partition=environment.name)
        code = f"{commit[:8]}" + (" with uncommitted changes" if dirty else "")
        done.append(f"Launched pipeline run {run_id} on {environment.name}, code at {code}.")
        return Outcome(f"Pipeline run {run_id[:8]} launched on {environment.name} ({code}).", done, run_id=run_id)

    def _promoted_commit(self, source: Environment) -> str:
        if source.is_feature:
            path = self.worktrees.path(source)
            if not (path / ".git").exists():
                raise OperationError(f"The feature {source.name} has no worktree at {path}")
            if self.worktrees.has_changes(path):
                raise OperationError(f"The worktree of {source.name} has uncommitted changes: commit them, run the pipeline, then promote")
            return self.worktrees.commit(path)
        if not self.worktrees.remote_branch_exists(source.git_branch):
            raise OperationError(
                f"{source.git_branch} is not on {self.environments.remote}: push it first (git push {self.environments.remote} {source.git_branch})"
            )
        return self.worktrees.git("rev-parse", f"refs/remotes/{self.environments.remote}/{source.git_branch}")

    def _check_latest_run(self, source: Environment, commit: str) -> Dict[str, Any]:
        runs = self.dagster.runs(limit=1, job=PIPELINE_JOB, tags={PARTITION_TAG: source.name})
        if not runs:
            raise OperationError(f"{source.name} has no pipeline run: run it before promoting")
        run = runs[0]
        tags = run.get("tags", {})
        if run["status"] != "SUCCESS":
            raise OperationError(f"The latest pipeline run of {source.name} ({run['run_id'][:8]}) is {run['status']}, not SUCCESS")
        if tags.get(actions.COMMIT_TAG) != commit or tags.get(actions.DIRTY_TAG) == "true":
            ran = tags.get(actions.COMMIT_TAG, "an unrecorded commit")[:8]
            raise OperationError(
                f"The latest pipeline run of {source.name} ran {ran}"
                + (" with uncommitted changes" if tags.get(actions.DIRTY_TAG) == "true" else "")
                + f", not {commit[:8]}: run the pipeline from the console at the commit being promoted"
            )
        return run

    def open_promotion(self, values: Dict[str, str]) -> Outcome:
        source, target = resolve(values["source"]), resolve(values["target"])
        if not source.is_feature:
            self.worktrees.fetch()
        commit = self._promoted_commit(source)
        run = self._check_latest_run(source, commit)
        done = [f"The latest pipeline run of {source.name}, {run['run_id'][:8]}, passed at {commit[:8]}."]
        remote = self.environments.remote
        if source.is_feature:
            self.worktrees.git("push", "--quiet", remote, f"refs/heads/{source.git_branch}:refs/heads/{source.git_branch}")
            done.append(f"Pushed {source.git_branch} to {remote}.")
        existing = self.gh("gh", "pr", "list", "--head", source.git_branch, "--base", target.git_branch,
                           "--state", "open", "--json", "url", "--jq", ".[0].url")
        if existing:
            done.append(f"A pull request from {source.git_branch} into {target.git_branch} was already open: {existing}.")
            return Outcome(f"Promotion of {source.name} into {target.name} is open: {existing}", done, link=existing)
        body = "\n".join([
            f"Promotes the code of `{source.name}` into `{target.name}` (ADR-024). No data moves: after the merge, "
            f"`{target.name}` runs the pipeline with this code and publishes only if every blocking check passes.",
            "",
            f"- Commit: `{commit}`",
            f"- Latest pipeline run of `{source.name}`: `{run['run_id']}` (SUCCESS at this commit)",
            "",
            "Opened from the NovaLake console. Merging is a person's decision on this pull request.",
        ])
        url = self.gh("gh", "pr", "create", "--head", source.git_branch, "--base", target.git_branch,
                      "--title", f"Promote {source.name} into {target.name}", "--body", body)
        url = url.strip().splitlines()[-1] if url.strip() else ""
        done.append(f"Opened the pull request {url}.")
        return Outcome(f"Promotion of {source.name} into {target.name} opened: {url}", done, link=url or None)

    def delete_feature(self, values: Dict[str, str]) -> Outcome:
        feature = self.environments.feature(values["name"])
        if self._active_runs(feature):
            raise OperationError(f"{feature.name} has a pipeline run queued or in progress: wait for it")
        branches = self._branches()
        if feature.nessie_branch not in branches:
            # Not a platform feature: a git branch named feature/<name> may be a person's own work, and is never
            # deleted by this action.
            raise OperationError(f"{feature.name} is not a platform feature: it has no Nessie branch")
        self.worktrees.fetch()
        self.worktrees.remove_feature(feature)  # refuses uncommitted changes before anything is deleted
        done = [f"Removed the worktree of {feature.name}."]
        self.nessie.delete(feature.nessie_branch)
        done.append(f"Deleted the Nessie branch {feature.nessie_branch}.")
        remote = self.environments.remote
        if self.worktrees.is_merged(feature):
            if self.worktrees.remote_branch_exists(feature.git_branch):
                self.worktrees.git("push", "--quiet", remote, "--delete", feature.git_branch)
                done.append(f"Deleted {feature.git_branch} on {remote}.")
            self.worktrees.git("branch", "--quiet", "-D", feature.git_branch)
            done.append(f"Deleted the merged git branch {feature.git_branch}.")
        elif self.worktrees.local_branch_exists(feature.git_branch):
            done.append(f"Kept the git branch {feature.git_branch}: it is not merged into "
                        f"{remote}/{self.environments.features_created_from}.")
        if self.partitions is not None and self.partitions.has_dynamic_partition(PARTITIONS_NAME, feature.name):
            self.partitions.delete_dynamic_partition(PARTITIONS_NAME, feature.name)
            done.append(f"Removed {feature.name} from Dagster's environments.")
        return Outcome(f"Deleted {feature.name}.", done)

    def delete_run_branch(self, values: Dict[str, str]) -> Outcome:
        branch = values["branch"]
        if branch not in self._branches():
            raise OperationError(f"The Nessie branch {branch} does not exist")
        prefix = branch[len("run-"):]
        for run in self.dagster.runs(limit=50):
            if run["run_id"].startswith(prefix) and run["status"] in ACTIVE_STATUSES:
                raise OperationError(f"Run {run['run_id'][:8]} still uses {branch}: it is {run['status']}")
        try:
            self.nessie.delete(branch)
        except NessieError as error:
            raise OperationError(f"Nessie did not delete {branch}: {error}") from error
        return Outcome(f"Deleted the run branch {branch}.", [f"Deleted the Nessie branch {branch}."])

    def resume_cdc(self, values: Dict[str, str]) -> Outcome:
        try:
            before = self.connect.status()
            if before.state == "MISSING":
                raise OperationError("The connector novalake-ops does not exist: start the cdc-setup service")
            self.connect.resume()
            after = self.connect.status()
        except CdcError as error:
            raise OperationError(str(error)) from error
        return Outcome(
            f"CDC connector {after.name}: {before.state} -> {after.state}.",
            [f"Resumed the connector {after.name} (it was {before.state}; now {after.state})."],
        )
