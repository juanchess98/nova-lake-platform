"""The diagnosis of a run from its evidence, and the incidents of an environment (Module 12, feature 1).

The rules began as the baseline agent of the evaluations (Module 7). They live here, without Spark or MCP, so
the platform and the evaluations share one copy: the read tool ``diagnose_run`` calls them on a run, and the
baseline agent calls them on what the MCP tools return. Every scenario of ``evals/scenarios.yaml`` measures them.

The rules never guess. Evidence they do not know becomes the cause ``unknown``, with the evidence shown.

An incident is derived, not stored: it opens with the first pipeline run of an environment that did not
publish, and closes with the environment's next successful run. Failed runs in a row with the same cause are
one incident; a different cause opens a new one.
"""

import json
from typing import Any, Dict, Iterable, List, Mapping, Optional

# The dataset of a diagnosis whose cause affects every entity (the change data capture feed as a whole).
ALL_DATASETS = "all"
UNKNOWN = "unknown"

CAUSES = (
    "missing_source_file",
    "empty_source_file",
    "missing_columns",
    "unexpected_columns",
    "invalid_values",
    "broken_references",
    "cdc_connector_down",
    "wal_retained",
    UNKNOWN,
    "none",
)

# One sentence per cause: what happened, then what to do. {dataset} is the entity (or "every entity").
EXPLANATIONS = {
    "missing_source_file": "The source of {dataset} is missing, so its Bronze load failed.",
    "empty_source_file": "The source of {dataset} is empty, so Bronze {dataset} has no rows.",
    "missing_columns": "The source of {dataset} lacks columns the contract requires.",
    "unexpected_columns": "The source of {dataset} has columns the contract does not declare; Bronze dropped them from Silver.",
    "invalid_values": "Rows of {dataset} broke the contract's rules and went to quarantine.",
    "broken_references": "Rows of {dataset} point at keys that do not exist and went to quarantine.",
    "cdc_connector_down": "The change feed stopped: changes in the operational Postgres no longer reach Kafka.",
    "wal_retained": "Postgres keeps too much WAL for the change feed; past its limit the feed needs a new snapshot.",
    UNKNOWN: "The rules do not recognize this failure. The evidence is below.",
    "none": "Nothing needs attention in this run.",
}
ACTIONS = {
    "missing_source_file": "Restore the source of {dataset} (the raw file, or the ops table and its topic), then run the pipeline again.",
    "empty_source_file": "Find why the source of {dataset} is empty and reload it; nothing downstream published.",
    "missing_columns": "Compare the source of {dataset} with metadata/datasets.yaml: fix the source, or change the contract (L3, with its owner).",
    "unexpected_columns": "Ask the owner of {dataset} whether the column belongs in the contract (a minor version), or remove it at the source.",
    "invalid_values": "Read the rejected rows (get_rejections) and fix the source of {dataset}; the rules are the contract's.",
    "broken_references": "Load the referenced entity first or fix the keys of {dataset}; get_rejections shows the unknown keys.",
    "cdc_connector_down": "Resume or restart the Debezium connector (see the Kafka and Debezium guide), then run the pipeline.",
    "wal_retained": "Check that the connector runs and confirms its slot (the heartbeat); see the PostgreSQL guide.",
    UNKNOWN: "Read the step errors and the failed checks in Dagster, then the guide of the tool that failed.",
    "none": "No action.",
}


# A table a job builds (Silver, Gold, the model) whose schema differs from the contract: the job is the cause.
BUILT_EXPLANATION = "The job that builds {dataset} writes a schema that differs from the contract."
BUILT_ACTION = (
    "Compare what the job of {dataset} writes (its script in core/pipeline.py) with metadata/datasets.yaml: "
    "fix the job, or change the contract (L3, with its owner)."
)


def check_id(check: Mapping[str, Any]) -> str:
    return f"{check['asset']}:{check['check']}"


def _entity(asset: str) -> str:
    return asset.split("/")[-1]


def run_outcome(status: Mapping[str, Any]) -> str:
    if status.get("status") == "FAILURE":
        return "failed"
    return "succeeded_with_warnings" if status.get("warning_checks") else "succeeded"


def rejections_needed(status: Mapping[str, Any]) -> List[str]:
    """The entities whose rejections the rules read: only when quarantine warnings are the run's only evidence."""
    if status.get("failed_checks") or status.get("step_failures"):
        return []
    warnings = status.get("warning_checks", [])
    if any(check["check"] in ("cdc_connector_running", "replication_slot_wal_in_range", "no_unexpected_columns")
           for check in warnings):
        return []
    return list(dict.fromkeys(_entity(c["asset"]) for c in warnings if c["asset"].startswith("quarantine/")))


def diagnose(status: Mapping[str, Any], rejections: Optional[Mapping[str, Mapping[str, Any]]] = None) -> Dict[str, Any]:
    """The cause of a run, from ``get_run_status`` and the ``get_rejections`` of ``rejections_needed(status)``.

    Returns the run's outcome, the cause (one of ``CAUSES``), whether the rules recognized it (``known``), the
    dataset where it started, the checks that failed or warned, the evidence, one sentence on what happened, and
    the recommended action.
    """
    rejections = rejections or {}
    failed: List[Dict[str, Any]] = list(status.get("failed_checks", []))
    warnings: List[Dict[str, Any]] = list(status.get("warning_checks", []))
    cause, dataset, evidence = "none", "", []
    built = False  # the failed table is written by a job from other tables, not loaded from a source

    if failed:
        first = failed[0]
        layer, entity = first["asset"].split("/")
        dataset = entity
        if first["check"] == "not_empty" and layer == "bronze":
            cause = "empty_source_file"
        elif first["check"] in ("has_contract_columns", "matches_contract_schema"):
            cause = "missing_columns"
            built = layer != "bronze"
        else:
            cause = UNKNOWN
        evidence.append(f"{check_id(first)} failed: {json.dumps(first.get('metadata', {}))[:300]}")
    elif status.get("step_failures"):
        failure = status["step_failures"][0]
        layer, _, name = failure["step"].partition("_")
        # Only a load or validation step names an entity; the publish step (catalog__main) and others do not.
        dataset = name if layer in ("bronze", "silver") else ""
        logged = [log["message"] for log in status.get("error_logs", []) if log.get("step") == failure["step"]]
        text = "\n".join([failure.get("error", ""), *logged])
        # A Bronze load that could not find its source. "Not found" elsewhere (a Nessie 404 while publishing)
        # is another failure: unknown, never this guess.
        missing = layer == "bronze" and ("FileNotFoundError" in text or "not found" in text.lower())
        cause = "missing_source_file" if missing else UNKNOWN
        evidence.append(f"step {failure['step']} failed: {(logged or [failure.get('error', '')])[0][:300]}")
    elif warnings:
        connector = [c for c in warnings if c["check"] == "cdc_connector_running"]
        wal = [c for c in warnings if c["check"] == "replication_slot_wal_in_range"]
        bronze = [c for c in warnings if c["check"] == "no_unexpected_columns"]
        quarantine = [c for c in warnings if c["asset"].startswith("quarantine/")]
        if connector or wal:
            # Every Bronze table loaded through CDC warns: the feed as a whole, not one entity.
            first = (connector or wal)[0]
            cause, dataset = ("cdc_connector_down" if connector else "wal_retained"), ALL_DATASETS
            evidence.append(f"{check_id(first)}: {json.dumps(first.get('metadata', {}))[:300]}")
        elif bronze:
            cause, dataset = "unexpected_columns", _entity(bronze[0]["asset"])
            evidence.append(f"{check_id(bronze[0])}: {json.dumps(bronze[0].get('metadata', {}))[:300]}")
        elif quarantine:
            worst: Optional[Mapping[str, Any]] = None
            for check in quarantine:
                found = rejections.get(_entity(check["asset"])) or {}
                if worst is None or found.get("rejected_rows", 0) > worst.get("rejected_rows", 0):
                    worst = found
            reasons = list((worst or {}).get("rejections_by_reason", {}))
            dataset = (worst or {}).get("entity", "") or _entity(quarantine[0]["asset"])
            # A missing reference also breaks sums across rows (order_subtotal_mismatch), so any unknown_<entity>
            # rule points at the cause, whichever reason is the most frequent.
            cause = "broken_references" if any(r.startswith("unknown_") for r in reasons) else "invalid_values"
            evidence.append(f"quarantine reasons: {reasons}")
        else:
            cause, dataset = UNKNOWN, _entity(warnings[0]["asset"])
            evidence.append(f"{check_id(warnings[0])} warned: {json.dumps(warnings[0].get('metadata', {}))[:300]}")
    elif status.get("status") == "FAILURE":
        cause = UNKNOWN
        evidence.append("The run failed without a failed check or a step error.")

    named = dataset if dataset and dataset != ALL_DATASETS else "every entity"
    return {
        "run_id": status.get("run_id", ""),
        "environment": status.get("environment", ""),
        "run_outcome": run_outcome(status),
        "cause": cause,
        "known": cause != UNKNOWN,
        "dataset": dataset,
        "checks": [check_id(c) for c in failed + warnings],
        "evidence": evidence,
        "summary": (BUILT_EXPLANATION if built else EXPLANATIONS[cause]).format(dataset=named),
        "recommended_action": (BUILT_ACTION if built else ACTIONS[cause]).format(dataset=named),
    }


def incidents(runs: Iterable[Mapping[str, Any]], diagnoses: Mapping[str, Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Group pipeline runs, oldest first, into incidents (newest first in the result).

    ``runs`` carry ``run_id``, ``status``, ``start_time`` and ``end_time``; ``diagnoses`` has the diagnosis of every
    run that did not succeed. Runs still in progress change nothing.
    """
    result: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for run in runs:
        status = run.get("status")
        if status == "SUCCESS":
            if current is not None:
                current.update(open=False, ended_at=run.get("end_time"), closed_by=run["run_id"])
                current = None
            continue
        if status not in ("FAILURE", "CANCELED"):
            continue
        diagnosis = diagnoses.get(run["run_id"]) or {"cause": UNKNOWN, "dataset": "", "known": False,
                                                       "summary": EXPLANATIONS[UNKNOWN], "evidence": [],
                                                       "recommended_action": ACTIONS[UNKNOWN], "checks": []}
        same = current is not None and (current["cause"], current["dataset"]) == (diagnosis["cause"], diagnosis["dataset"])
        if not same:
            if current is not None:
                current.update(open=False, ended_at=run.get("start_time"), closed_by=run["run_id"])
            current = {
                "id": run["run_id"],
                "cause": diagnosis["cause"],
                "dataset": diagnosis["dataset"],
                "known": diagnosis["known"],
                "summary": diagnosis["summary"],
                "evidence": diagnosis["evidence"],
                "checks": diagnosis["checks"],
                "recommended_action": diagnosis["recommended_action"],
                "started_at": run.get("start_time"),
                "ended_at": None,
                "closed_by": None,
                "open": True,
                "runs": [],
            }
            result.append(current)
        current["runs"].append(run["run_id"])
        current["last_failure_at"] = run.get("end_time") or run.get("start_time")
    for incident in result:
        start, end = incident["started_at"], incident["ended_at"]
        incident["duration_seconds"] = round(end - start) if start and end else None
    return list(reversed(result))
