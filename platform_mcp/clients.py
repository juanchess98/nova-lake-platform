"""HTTP clients for the platform services the MCP tools read: Dagster (GraphQL) and Marquez (REST).

Standard library only, like ``core.catalog``. Every client takes an ``opener`` so tests can replace the
network with canned responses.
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from core.config import WORKSPACE_CHECK_LOG_PREFIX

DAGSTER_GRAPHQL_URL = os.getenv("NOVALAKE_DAGSTER_URL", "http://dagster-webserver:3000/graphql")
MARQUEZ_URL = os.getenv("NOVALAKE_MARQUEZ_URL", "http://marquez:5000").rstrip("/")
LINEAGE_NAMESPACE = "novalake"
# Dagster's tag for a run's partition: the run's environment (ADR-024).
PARTITION_TAG = "dagster/partition"
RAW_NAMESPACE = "file"
ERROR_MESSAGE_LIMIT = 1500

Opener = Callable[[urllib.request.Request], Any]


class ServiceError(RuntimeError):
    """A platform service could not answer. Tools return the message to the agent instead of failing."""


def _default_opener(request: urllib.request.Request) -> Any:
    return urllib.request.urlopen(request, timeout=30)


def _send(opener: Opener, request: urllib.request.Request, service: str) -> Any:
    try:
        with opener(request) as response:
            payload = response.read()
    except urllib.error.HTTPError as error:
        raise ServiceError(f"{service} returned HTTP {error.code}: {error.read().decode('utf-8', 'replace')[:300]}")
    except (urllib.error.URLError, OSError) as error:
        raise ServiceError(f"{service} is unreachable: {error}") from error
    return json.loads(payload) if payload else {}


RUN_FIELDS = "runId jobName status startTime endTime tags { key value }"

RUNS_QUERY = f"""
query Runs($limit: Int, $filter: RunsFilter) {{
  runsOrError(limit: $limit, filter: $filter) {{
    __typename
    ... on Runs {{ results {{ {RUN_FIELDS} }} }}
    ... on PythonError {{ message }}
  }}
}}
"""

RUN_QUERY = f"""
query Run($runId: ID!) {{
  runOrError(runId: $runId) {{
    __typename
    ... on Run {{ {RUN_FIELDS} stepStats {{ stepKey status startTime endTime }} }}
    ... on RunNotFoundError {{ message }}
    ... on PythonError {{ message }}
  }}
  logsForRun(runId: $runId, limit: 5000) {{
    __typename
    ... on EventConnection {{
      events {{
        __typename
        ... on ExecutionStepFailureEvent {{ stepKey error {{ message causes {{ message }} }} }}
        ... on LogMessageEvent {{ stepKey message level }}
        ... on AssetCheckEvaluationEvent {{
          evaluation {{
            checkName
            assetKey {{ path }}
            success
            severity
            metadataEntries {{
              label
              ... on IntMetadataEntry {{ intValue }}
              ... on FloatMetadataEntry {{ floatValue }}
              ... on TextMetadataEntry {{ text }}
              ... on JsonMetadataEntry {{ jsonString }}
              ... on BoolMetadataEntry {{ boolValue }}
            }}
          }}
        }}
        ... on MaterializationEvent {{
          stepKey
          assetKey {{ path }}
          metadataEntries {{
            label
            ... on IntMetadataEntry {{ intValue }}
            ... on TextMetadataEntry {{ text }}
            ... on JsonMetadataEntry {{ jsonString }}
          }}
        }}
      }}
    }}
    ... on PythonError {{ message }}
  }}
}}
"""


MATERIALIZATIONS_QUERY = """
query Materializations($key: AssetKeyInput!, $limit: Int) {
  assetOrError(assetKey: $key) {
    __typename
    ... on Asset {
      assetMaterializations(limit: $limit) {
        timestamp
        runId
        partition
        metadataEntries {
          label
          ... on IntMetadataEntry { intValue }
          ... on FloatMetadataEntry { floatValue }
          ... on TextMetadataEntry { text }
        }
      }
    }
  }
}
"""

REPOSITORIES_QUERY = """
{ repositoriesOrError { __typename ... on RepositoryConnection { nodes { name location { name } pipelines { name } } } } }
"""

LAUNCH_MUTATION = """
mutation Launch($executionParams: ExecutionParams!) {
  launchRun(executionParams: $executionParams) {
    __typename
    ... on LaunchRunSuccess { run { runId } }
    ... on PythonError { message }
    ... on InvalidSubsetError { message }
    ... on PipelineNotFoundError { message }
    ... on RunConfigValidationInvalid { errors { message } }
  }
}
"""

RELOAD_MUTATION = """
mutation Reload($location: String!) {
  reloadRepositoryLocation(repositoryLocationName: $location) {
    __typename
    ... on WorkspaceLocationEntry { name }
    ... on PythonError { message }
    ... on RepositoryLocationNotFound { message }
  }
}
"""

SCHEDULES_QUERY = """
{ repositoriesOrError { __typename ... on RepositoryConnection { nodes { schedules {
  name cronSchedule scheduleState { status } futureTicks(limit: 1) { results { timestamp } } } } } } }
"""

LOCATIONS_QUERY = """
{ workspaceOrError { __typename ... on Workspace { locationEntries { name loadStatus
  locationOrLoadError { __typename ... on PythonError { message } } } } } }
"""

FINISHED_STATUSES = ("SUCCESS", "FAILURE", "CANCELED")


def _metadata(entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    values: Dict[str, Any] = {}
    for entry in entries or []:
        for field in ("intValue", "floatValue", "text", "boolValue"):
            if field in entry and entry[field] is not None:
                values[entry["label"]] = entry[field]
        if entry.get("jsonString") is not None:
            try:
                values[entry["label"]] = json.loads(entry["jsonString"])
            except ValueError:
                values[entry["label"]] = entry["jsonString"]
    return values


def _asset(path: List[str]) -> str:
    return "/".join(path)


def _run_summary(run: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "run_id": run["runId"],
        "job": run["jobName"],
        "status": run["status"],
        "start_time": run.get("startTime"),
        "end_time": run.get("endTime"),
        "tags": {tag["key"]: tag["value"] for tag in run.get("tags", []) if not tag["key"].startswith(".dagster")},
    }


class DagsterClient:
    """Run history, step results, and asset check evaluations from the Dagster GraphQL API."""

    def __init__(self, url: str = DAGSTER_GRAPHQL_URL, opener: Optional[Opener] = None) -> None:
        self._url = url
        self._open = opener or _default_opener

    def _query(self, query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
        request = urllib.request.Request(self._url, data=body, headers={"Content-Type": "application/json"})
        payload = _send(self._open, request, "Dagster")
        if payload.get("errors"):
            raise ServiceError(f"Dagster GraphQL error: {payload['errors'][0].get('message', '')[:300]}")
        return payload["data"]

    def runs(
        self, limit: int = 10, job: str = "", tags: Optional[Dict[str, str]] = None, run_ids: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        run_filter: Dict[str, Any] = {}
        if run_ids:
            run_filter["runIds"] = run_ids
        if job:
            run_filter["pipelineName"] = job
        if tags:
            run_filter["tags"] = [{"key": key, "value": value} for key, value in tags.items()]
        data = self._query(RUNS_QUERY, {"limit": limit, "filter": run_filter})["runsOrError"]
        if data["__typename"] != "Runs":
            raise ServiceError(data.get("message", "Dagster could not list runs"))
        return [_run_summary(run) for run in data["results"]]

    def launch_run(self, job: str, tags: Optional[Dict[str, str]] = None, partition: str = "main") -> str:
        """Launch a job run for one environment (its partition, ADR-024; ``main`` by default). Returns the run id.
        Used by the evaluation harness and by the branch-write tier (``validate`` launches ``novalake_eval``);
        the read-only MCP tools never launch runs."""
        repositories = self._query(REPOSITORIES_QUERY, {})["repositoriesOrError"]
        if repositories["__typename"] != "RepositoryConnection":
            raise ServiceError("Dagster could not list its code locations")
        for repository in repositories["nodes"]:
            if job in {pipeline["name"] for pipeline in repository["pipelines"]}:
                selector = {
                    "repositoryLocationName": repository["location"]["name"],
                    "repositoryName": repository["name"],
                    "jobName": job,
                }
                break
        else:
            raise ServiceError(f"No Dagster code location defines job {job!r}")
        params = {
            "selector": selector,
            "runConfigData": {},
            "executionMetadata": {
                "tags": [
                    {"key": key, "value": value}
                    for key, value in {**(tags or {}), PARTITION_TAG: partition}.items()
                ]
            },
        }
        result = self._query(LAUNCH_MUTATION, {"executionParams": params})["launchRun"]
        if result["__typename"] != "LaunchRunSuccess":
            raise ServiceError(f"Dagster did not launch {job}: {result.get('message') or result.get('errors')}")
        return result["run"]["runId"]

    def schedule(self, name: str) -> Optional[Dict[str, Any]]:
        """A schedule's state (``RUNNING`` or ``STOPPED``), cron, and next tick (epoch seconds), or None when no
        code location defines it."""
        repositories = self._query(SCHEDULES_QUERY, {})["repositoriesOrError"]
        if repositories["__typename"] != "RepositoryConnection":
            raise ServiceError("Dagster could not list its code locations")
        for repository in repositories["nodes"]:
            for schedule in repository.get("schedules", []):
                if schedule["name"] == name:
                    ticks = (schedule.get("futureTicks") or {}).get("results") or []
                    return {
                        "name": name,
                        "cron": schedule["cronSchedule"],
                        "status": schedule["scheduleState"]["status"],
                        "next_tick": float(ticks[0]["timestamp"]) if ticks else None,
                    }
        return None

    def locations(self) -> Dict[str, Dict[str, Any]]:
        """Each code location: whether it loaded, and its error when it did not (a stopped gRPC server)."""
        data = self._query(LOCATIONS_QUERY, {})["workspaceOrError"]
        if data["__typename"] != "Workspace":
            raise ServiceError("Dagster could not list its code locations")
        result = {}
        for entry in data["locationEntries"]:
            loaded = entry.get("locationOrLoadError") or {}
            error = loaded.get("message") if loaded.get("__typename") == "PythonError" else None
            result[entry["name"]] = {"status": entry.get("loadStatus"), "loaded": loaded.get("__typename") == "RepositoryLocation", "error": error}
        return result

    def reload_location(self, name: str) -> None:
        """Reload a code location (after the code it loads moved, ADR-024). Used by the novalake_ops actions."""
        result = self._query(RELOAD_MUTATION, {"location": name})["reloadRepositoryLocation"]
        if result["__typename"] != "WorkspaceLocationEntry":
            raise ServiceError(f"Dagster did not reload {name}: {result.get('message', result['__typename'])}")

    def wait_for_run(self, run_id: str, timeout: float = 1800, poll: float = 5, sleep: Callable[[float], None] = time.sleep) -> str:
        """Wait until a run finishes. Returns its final status."""
        waited = 0.0
        while True:
            runs = self.runs(limit=1, run_ids=[run_id])
            status = runs[0]["status"] if runs else "NOT_FOUND"
            if status in FINISHED_STATUSES:
                return status
            if waited >= timeout:
                raise ServiceError(f"Run {run_id} did not finish within {timeout:.0f}s (status {status})")
            sleep(poll)
            waited += poll

    def resolve_run_id(self, run_id: str) -> str:
        """Accept the 8-character prefix the Dagster UI and the Nessie branch names show."""
        if len(run_id) >= 32:
            return run_id
        for run in self.runs(limit=200):
            if run["run_id"].startswith(run_id):
                return run["run_id"]
        raise ServiceError(f"No Dagster run starts with {run_id!r}")

    def materializations(self, asset: str, limit: int = 100) -> List[Dict[str, Any]]:
        """An asset's materializations (``gold/daily_revenue``), newest first: when, by which run, in which
        partition, with their metadata (``row_count`` for tables). An asset never materialized has none."""
        data = self._query(MATERIALIZATIONS_QUERY, {"key": {"path": asset.split("/")}, "limit": limit})["assetOrError"]
        if data["__typename"] != "Asset":
            return []
        return [
            {
                "timestamp": float(item["timestamp"]) / 1000,
                "run_id": item["runId"],
                "partition": item.get("partition"),
                "metadata": _metadata(item.get("metadataEntries", [])),
            }
            for item in data.get("assetMaterializations", [])
        ]

    def run(self, run_id: str) -> Dict[str, Any]:
        data = self._query(RUN_QUERY, {"runId": self.resolve_run_id(run_id)})
        run = data["runOrError"]
        if run["__typename"] != "Run":
            raise ServiceError(run.get("message", f"Run {run_id} not found"))
        events = data["logsForRun"].get("events", []) if data["logsForRun"]["__typename"] == "EventConnection" else []

        failures = []
        error_logs = []
        checks = []
        materializations = []
        for event in events:
            kind = event["__typename"]
            if kind == "LogMessageEvent" and (event.get("message") or "").startswith(WORKSPACE_CHECK_LOG_PREFIX):
                # A check an agent workspace's registry adds, which Dagster has not declared (core.jobs).
                try:
                    check = json.loads(event["message"][len(WORKSPACE_CHECK_LOG_PREFIX):])
                except ValueError:
                    continue
                checks.append({**check, "declared": False})
            elif kind == "LogMessageEvent" and event.get("level") in ("ERROR", "CRITICAL"):
                # Jobs log their exception through Pipes (core.jobs): the cause behind "process failed".
                error_logs.append({"step": event.get("stepKey"), "message": event["message"][:ERROR_MESSAGE_LIMIT]})
            elif kind == "ExecutionStepFailureEvent":
                error = event.get("error") or {}
                messages = [error.get("message", "")] + [cause.get("message", "") for cause in error.get("causes", [])]
                failures.append({"step": event["stepKey"], "error": "\n".join(m for m in messages if m)[:ERROR_MESSAGE_LIMIT]})
            elif kind == "AssetCheckEvaluationEvent":
                evaluation = event["evaluation"]
                checks.append(
                    {
                        "asset": _asset(evaluation["assetKey"]["path"]),
                        "check": evaluation["checkName"],
                        "passed": evaluation["success"],
                        "severity": evaluation["severity"],
                        "metadata": _metadata(evaluation.get("metadataEntries", [])),
                    }
                )
            elif kind == "MaterializationEvent":
                materializations.append(
                    {"asset": _asset(event["assetKey"]["path"]), "metadata": _metadata(event.get("metadataEntries", []))}
                )

        summary = _run_summary(run)
        summary["steps"] = {step["stepKey"]: step["status"] for step in run.get("stepStats", [])}
        summary["step_timings"] = {
            step["stepKey"]: {"status": step["status"], "start": step.get("startTime"), "end": step.get("endTime")}
            for step in run.get("stepStats", [])
        }
        summary["step_failures"] = failures
        summary["error_logs"] = error_logs
        summary["checks"] = checks
        summary["materializations"] = materializations
        return summary


class MarquezClient:
    """OpenLineage lineage collected by Marquez (Module 6)."""

    def __init__(self, url: str = MARQUEZ_URL, opener: Optional[Opener] = None) -> None:
        self._url = url
        self._open = opener or _default_opener

    def lineage(self, dataset: str, depth: int = 20, namespace: str = LINEAGE_NAMESPACE) -> Dict[str, Any]:
        node_id = f"dataset:{namespace}:{dataset}"
        query = urllib.parse.urlencode({"nodeId": node_id, "depth": depth})
        request = urllib.request.Request(f"{self._url}/api/v1/lineage?{query}")
        return _send(self._open, request, "Marquez")
