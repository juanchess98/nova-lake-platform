"""The console's operate tier (ADR-024): a person's confirmed action, requested as a run of ``novalake_ops``.

Separate from ``ReadTier``: pages still read only through the read tools. This module does one thing: ask
Dagster to launch the job ``novalake_ops`` (the code location the host serves, ``python -m platform_ops.server``)
with the person's request as its config. The run carries the action out, so the console never changes state in
its own process, and Dagster's run history records every action. No other job can be launched from here.

The actions, their parameters, and what each changes come from ``core.actions``: the confirmation page shows
``actions.changes`` and the run validates the same request again.
"""

import json
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional

from core import actions
from platform_mcp.clients import (
    DAGSTER_GRAPHQL_URL,
    LAUNCH_MUTATION,
    LOCATIONS_QUERY,
    REPOSITORIES_QUERY,
    ServiceError,
)

OPS_LOCATION = "novalake_ops"
START_COMMAND = "python -m platform_ops.server"
FINISHED = ("SUCCESS", "FAILURE", "CANCELED")

Opener = Callable[[urllib.request.Request], Any]


def _default_opener(request: urllib.request.Request) -> Any:
    return urllib.request.urlopen(request, timeout=15)


class OperateUnavailable(RuntimeError):
    """The actions cannot be requested now; the message says why and what to do."""


@dataclass(frozen=True)
class Confirmation:
    """What a confirmation page shows: the action, its normalized parameters, and exactly what will change."""

    action: actions.Action
    values: Dict[str, str]
    changes: List[str]


def confirmation(action_id: str, params: Mapping[str, str]) -> Confirmation:
    """The confirmation of a request; ValueError says what is wrong with it."""
    action = actions.get(action_id)
    values = actions.validate(action_id, params)
    return Confirmation(action, values, actions.changes(action_id, values))


@dataclass(frozen=True)
class ActionResult:
    """An action's run, as its result page shows it."""

    run_id: str
    action: Optional[actions.Action]
    target: str
    status: str
    result: str
    link: Optional[str]
    launched_run: Optional[str]
    errors: List[str]

    @property
    def finished(self) -> bool:
        return self.status in FINISHED

    @property
    def state(self) -> str:
        if self.status == "SUCCESS":
            return "ok"
        if self.status in ("FAILURE", "CANCELED"):
            return "failed"
        return "running"


def action_result(status: Dict[str, Any]) -> ActionResult:
    """An action's result from its run status (the read tool ``get_run_status``)."""
    tags = status.get("tags", {})
    action_id = tags.get(actions.ACTION_TAG, "")
    errors = [failure["error"] for failure in status.get("step_failures", []) if failure.get("error")]
    return ActionResult(
        run_id=status["run_id"],
        action=actions.ACTIONS.get(action_id),
        target=tags.get(actions.TARGET_TAG, ""),
        status=status.get("status", ""),
        result=tags.get(actions.RESULT_TAG, ""),
        link=tags.get(actions.LINK_TAG),
        launched_run=tags.get(actions.LAUNCHED_RUN_TAG),
        errors=errors,
    )


class OperateTier:
    """Requests console actions from Dagster. Only ``novalake_ops`` runs, in its own code location."""

    def __init__(self, url: str = DAGSTER_GRAPHQL_URL, opener: Optional[Opener] = None) -> None:
        self._url = url
        self._open = opener or _default_opener

    def _post(self, query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
        request = urllib.request.Request(self._url, data=body, headers={"Content-Type": "application/json"})
        try:
            with self._open(request) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError) as error:
            raise ServiceError(f"Dagster is unreachable: {error}") from error
        if payload.get("errors"):
            raise ServiceError(f"Dagster GraphQL error: {payload['errors'][0].get('message', '')[:300]}")
        return payload["data"]

    def unavailable_reason(self) -> Optional[str]:
        """None when actions can be requested; otherwise why not, and how to fix it."""
        try:
            data = self._post(LOCATIONS_QUERY, {})["workspaceOrError"]
        except ServiceError as error:
            return f"Dagster did not answer, so no action can be requested. {error}"
        entries = {entry["name"]: entry for entry in data.get("locationEntries", [])}
        entry = entries.get(OPS_LOCATION)
        if entry is None:
            return f"Dagster has no {OPS_LOCATION} code location: orchestration/workspace.yaml must list it."
        loaded = (entry.get("locationOrLoadError") or {}).get("__typename") == "RepositoryLocation"
        if not loaded:
            return (
                f"The {OPS_LOCATION} code location is not running, so no action can be requested. On the host, in the "
                f"project: {START_COMMAND}; then reload it in Dagster (Deployment, Reload) or wait a minute."
            )
        return None

    def _selector(self) -> Dict[str, str]:
        repositories = self._post(REPOSITORIES_QUERY, {})["repositoriesOrError"]
        for repository in repositories.get("nodes", []):
            if repository["location"]["name"] == OPS_LOCATION and actions.OPS_JOB in {
                pipeline["name"] for pipeline in repository["pipelines"]
            }:
                return {
                    "repositoryLocationName": OPS_LOCATION,
                    "repositoryName": repository["name"],
                    "jobName": actions.OPS_JOB,
                }
        raise OperateUnavailable(
            f"The {OPS_LOCATION} code location is not loaded in Dagster. On the host, in the project: {START_COMMAND}"
        )

    def request(self, action_id: str, params: Mapping[str, str]) -> str:
        """Launch the action's ``novalake_ops`` run with the person's confirmed request. Returns the run id."""
        run_config = actions.run_config(action_id, params)
        tags = actions.run_tags(action_id, params)
        execution = {
            "selector": self._selector(),
            "runConfigData": run_config,
            "executionMetadata": {"tags": [{"key": key, "value": value} for key, value in tags.items()]},
        }
        result = self._post(LAUNCH_MUTATION, {"executionParams": execution})["launchRun"]
        if result["__typename"] != "LaunchRunSuccess":
            raise ServiceError(f"Dagster did not launch the action: {result.get('message') or result.get('errors')}")
        return result["run"]["runId"]
