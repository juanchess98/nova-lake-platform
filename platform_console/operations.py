"""The runs, branches, and ingestion pages' facts, as plain data (Module 11 phase 3, ADR-023).

- Runs: recent Dagster runs, and one page per run with its outcome, errors, checks, steps, tables, and branch.
- Branches: ``main`` and the ``run-*`` branches failed or unpublished runs keep, with the tables they changed.
- Ingestion: the CDC feed from Postgres into Bronze, exactly as ``get_ingestion_status`` reports it.

Everything comes from the read tier (``list_runs``, ``get_run_status``, ``list_branches``,
``get_ingestion_status``); the functions here only shape it, so tests feed them canned tool answers.
"""

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from platform_console import catalog, home, links

RUN_LIST_LIMIT = 30  # list_runs answers at most 50
EVAL_JOB = "novalake_eval"
OPS_JOB = "novalake_ops"  # core.actions.OPS_JOB: console actions (ADR-024)
JOBS = (("", "All jobs"), (home.PIPELINE_JOB, "Pipeline"), (EVAL_JOB, "Evaluations"), (OPS_JOB, "Actions"))
RUN_BRANCH_PREFIX = "run-"
RUN_ID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$")
FAILED_STATES = ("FAILURE", "CANCELED")
WORKSPACE_TAGS = ("novalake/workspace", "novalake/agent", "novalake/fingerprint", "novalake/scenario")


def is_run_id(value: str) -> bool:
    """A full Dagster run id or its 8-character prefix (the form run branches use)."""
    return bool(RUN_ID.match(value))


def duration(seconds: Optional[float]) -> str:
    """``42 s``, ``3 min 41 s``, ``1 h 5 min``."""
    if seconds is None:
        return ""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min"


def run_state(status: str) -> str:
    """The design system's state for a Dagster run status."""
    if status in home.RUNNING_STATES:
        return "running"
    if status == "SUCCESS":
        return "ok"
    if status in FAILED_STATES:
        return "failed"
    return "idle"


def job_label(job: str) -> str:
    return {home.PIPELINE_JOB: "Pipeline", EVAL_JOB: "Evaluation", OPS_JOB: "Action"}.get(job, job)


# --- Runs list ----------------------------------------------------------------------------------


@dataclass
class RunRow:
    run_id: str
    job: str
    status: str
    started_ago: str
    took: str
    source: str
    workspace: str

    @property
    def short_id(self) -> str:
        return self.run_id[:8]

    @property
    def state(self) -> str:
        return run_state(self.status)

    @property
    def job_label(self) -> str:
        return job_label(self.job)

    @property
    def url(self) -> str:
        return f"/runs/{self.run_id}"


def run_rows(runs: List[Dict[str, Any]], now: Optional[float] = None) -> List[RunRow]:
    now = time.time() if now is None else now
    rows = []
    for run in runs:
        tags = run.get("tags") or {}
        start, end = run.get("start_time"), run.get("end_time")
        rows.append(
            RunRow(
                run_id=run["run_id"],
                job=run.get("job", ""),
                status=run.get("status", "UNKNOWN"),
                started_ago=home.ago(now - start) if start else "",
                took=duration((end or now) - start) if start else "",
                source=tags.get("novalake/source", "cdc" if run.get("job") == home.PIPELINE_JOB else ""),
                workspace=tags.get("novalake/workspace", ""),
            )
        )
    return rows


# --- One run ------------------------------------------------------------------------------------


@dataclass
class RunError:
    step: str
    message: str  # what the job logged (its exception), or the step failure when it logged nothing
    dagster_error: str  # Dagster's step failure (usually "process failed")


@dataclass
class TableWritten:
    table: str
    rows: Optional[int]
    rejected: int
    source: str

    @property
    def layer(self) -> str:
        return self.table.split(".")[0]


@dataclass
class RunPage:
    run_id: str
    job: str
    status: str
    tags: Dict[str, str]
    started_ago: str
    took: str
    headline: str
    detail: str
    published: bool
    reconciled: Optional[bool]
    errors: List[RunError]
    failed_checks: List[Dict[str, Any]]
    warning_checks: List[Dict[str, Any]]
    passed_checks: int
    steps: List[Tuple[str, str, List[Tuple[str, str]]]]  # (layer key, layer name, [(step, status)])
    tables: List[TableWritten]
    branch: str
    branch_exists: bool
    workspace_tags: List[Tuple[str, str]] = field(default_factory=list)
    environment: str = "main"  # the environment or feature the run publishes into: its partition (ADR-024)

    @property
    def short_id(self) -> str:
        return self.run_id[:8]

    @property
    def state(self) -> str:
        if self.job == home.PIPELINE_JOB and not self.running and self.status == "SUCCESS" and not self.published:
            return "warning"
        return run_state(self.status)

    @property
    def running(self) -> bool:
        return self.status in home.RUNNING_STATES

    @property
    def job_label(self) -> str:
        return job_label(self.job)

    @property
    def is_eval(self) -> bool:
        return self.job == EVAL_JOB

    @property
    def source(self) -> str:
        return self.tags.get("novalake/source", "cdc" if self.job == home.PIPELINE_JOB else "")

    @property
    def dagster_url(self) -> str:
        return links.dagster_run(self.run_id)

    @property
    def branch_note(self) -> str:
        if self.running:
            return "The run writes here until it finishes."
        if self.branch_exists:
            return "The run kept its branch: its tables stay there for diagnosis."
        if self.published:
            return f"Merged into {self.environment} and deleted."
        return "Deleted."


def _rejected_rows(table: str, branch: str) -> Optional[Tuple[str, str]]:
    """(url, label) of the rejected rows behind a Silver or quarantine check: on the kept branch, else on main."""
    layer, _, name = table.partition(".")
    if layer not in ("silver", "quarantine"):
        return None
    query = f"?{urlencode({'ref': branch})}" if branch else ""
    return f"/datasets/quarantine.{name}{query}#rejections", f"Rejected rows on {branch or 'main'}"


def _check(item: Dict[str, Any], branch: str = "") -> Dict[str, Any]:
    table = item["asset"].replace("/", ".")
    return {
        "rejected": _rejected_rows(table, branch),
        "table": table,
        "name": item["check"],
        "severity": item.get("severity", "ERROR"),
        "declared": item.get("declared", True),
        "metadata": {k: v for k, v in (item.get("metadata") or {}).items() if v not in (None, "", [], {})},
        "page": f"/datasets/{table}",
        "dagster_url": links.dagster_asset(table, "checks"),
    }


def _errors(status: Dict[str, Any]) -> List[RunError]:
    """One entry per failed step: the job's own error first, Dagster's failure as context."""
    logged: Dict[str, List[str]] = {}
    for log in status.get("error_logs", []):
        logged.setdefault(log.get("step") or "", []).append(log["message"])
    errors = []
    for failure in status.get("step_failures", []):
        step = failure["step"]
        message = " ".join(logged.pop(step, [])) or failure.get("error", "").strip()
        errors.append(RunError(step, message, failure.get("error", "").strip()))
    for step, messages in logged.items():  # logged errors of steps Dagster did not mark failed
        errors.append(RunError(step or "run", " ".join(messages), ""))
    return errors


def _steps(steps: Dict[str, str]) -> List[Tuple[str, str, List[Tuple[str, str]]]]:
    names = dict((key, name) for key, name, _role in catalog.LAYERS)
    names.update({"catalog": "Publish", "semantic": "Semantic layer"})
    order = [key for key, _name, _role in catalog.LAYERS] + ["catalog", "semantic"]
    groups: Dict[str, List[Tuple[str, str]]] = {}
    for step, state in steps.items():
        groups.setdefault(home.layer_of(step), []).append((step, state))
    keys = sorted(groups, key=lambda key: (order.index(key) if key in order else len(order), key))
    return [(key, names.get(key, key), sorted(groups[key])) for key in keys]


def _tables(status: Dict[str, Any]) -> List[TableWritten]:
    order = {key: index for index, (key, _name, _role) in enumerate(catalog.LAYERS)}
    tables = []
    for item in status.get("materializations", []):
        metadata = item.get("metadata") or {}
        tables.append(
            TableWritten(
                table=item["asset"].replace("/", "."),
                rows=metadata.get("row_count"),
                rejected=sum((metadata.get("rejections_by_reason") or {}).values()),
                source=metadata.get("source", ""),
            )
        )
    return sorted(tables, key=lambda t: (order.get(t.layer, len(order)), t.table))


def summarize(status: Dict[str, Any], now: Optional[float] = None) -> RunPage:
    """Shape ``get_run_status`` into the run page: what happened, why, and where its data is."""
    now = time.time() if now is None else now
    steps = status.get("steps", {})
    job = status.get("job", "")
    run_status = status.get("status", "UNKNOWN")
    published = home.was_published(steps)
    reconciliation = steps.get(home.RECONCILIATION_STEP)
    reconciled = None if reconciliation in (None, "SKIPPED") else reconciliation == "SUCCESS"
    kept = status.get("nessie_branch") or "" if status.get("nessie_branch_exists") else ""
    failed = [_check(item, kept) for item in status.get("failed_checks", [])]
    warnings = [_check(item, kept) for item in status.get("warning_checks", [])]
    errors = _errors(status)
    start, end = status.get("start_time"), status.get("end_time")
    target = status.get("environment") or "main"

    reasons = []
    if failed:
        reasons.append(f"{len(failed)} blocking {'check' if len(failed) == 1 else 'checks'} failed")
    failed_steps = sum(1 for state in steps.values() if state == "FAILURE")
    if failed_steps:
        reasons.append(f"{failed_steps} {'step' if failed_steps == 1 else 'steps'} failed")

    if run_status in home.RUNNING_STATES:
        headline, detail = "This run is in progress.", f"It writes to its own branch; {target} changes only if it publishes."
    elif job == EVAL_JOB:
        headline = f"Evaluation run {'passed' if run_status == 'SUCCESS' else 'failed'}. It never publishes."
        detail = ("Because " + " and ".join(reasons) + "." if reasons else
                  "Every check passed on the run's branch.")
    elif published:
        headline = f"Published to {target}."
        detail = "Every blocking check passed."
        if warnings:
            detail += f" {len(warnings)} {'check needs' if len(warnings) == 1 else 'checks need'} attention."
        if reconciled is False:
            detail += " The measures do not match Gold: the reconciliation failed after the publish."
    else:
        headline = f"Did not publish. {target} kept the previous data."
        detail = "Because " + " and ".join(reasons) + "." if reasons else f"The run ended in {run_status.lower()}."

    tags = status.get("tags") or {}
    return RunPage(
        run_id=status["run_id"],
        job=job,
        status=run_status,
        tags=tags,
        started_ago=home.ago(now - start) if start else "",
        took=duration((end or now) - start) if start else "",
        headline=headline,
        detail=detail,
        published=published,
        reconciled=reconciled,
        errors=errors,
        failed_checks=failed,
        warning_checks=warnings,
        passed_checks=status.get("passed_check_count", 0),
        steps=_steps(steps),
        tables=_tables(status),
        branch=status.get("nessie_branch", ""),
        branch_exists=bool(status.get("nessie_branch_exists")),
        workspace_tags=[(key.split("/", 1)[1], tags[key]) for key in WORKSPACE_TAGS if tags.get(key)],
        environment=target,
    )


# --- Branches -----------------------------------------------------------------------------------


@dataclass
class BranchRow:
    name: str
    hash: str
    changed_tables: List[str]
    run: Optional[RunRow] = None
    environment: str = ""  # the environment or feature whose data the branch holds (ADR-024)

    @property
    def is_main(self) -> bool:
        return self.name == "main"

    @property
    def is_environment(self) -> bool:
        return bool(self.environment) and not self.is_main

    @property
    def run_prefix(self) -> str:
        return self.name.removeprefix(RUN_BRANCH_PREFIX) if self.name.startswith(RUN_BRANCH_PREFIX) else ""

    @property
    def run_url(self) -> str:
        return f"/runs/{self.run.run_id if self.run else self.run_prefix}"


def branch_rows(branches: Dict[str, Any], runs: List[Dict[str, Any]], now: Optional[float] = None) -> List[BranchRow]:
    """main first, then the other environments' branches, then run branches newest run first; each run branch
    with its run when it is recent."""
    by_prefix = {row.short_id: row for row in run_rows(runs, now)}
    rows = [
        BranchRow(
            b["name"], b.get("hash", ""), b.get("changed_tables", []),
            by_prefix.get(b["name"][4:12]) if b["name"].startswith(RUN_BRANCH_PREFIX) else None,
            b.get("environment", ""),
        )
        for b in branches.get("branches", [])
    ]
    recency = {row.short_id: index for index, row in enumerate(by_prefix.values())}
    return sorted(
        rows, key=lambda r: (not r.is_main, not r.is_environment, recency.get(r.run_prefix, len(recency)), r.name)
    )


# --- Ingestion ----------------------------------------------------------------------------------


def wal_size(size: Optional[int]) -> str:
    """Bytes as a person reads them: ``212 MB``."""
    if size is None:
        return ""
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


@dataclass
class Feed:
    ref: str
    connector: Dict[str, Any]
    slot: Dict[str, Any]
    entities: List[Dict[str, Any]]
    total_lag: int
    kafka_error: str

    @property
    def connector_state(self) -> str:
        return self.connector.get("state", "UNKNOWN")

    @property
    def state(self) -> str:
        if self.connector_state != "RUNNING" or self.kafka_error:
            return "failed"
        if any(entity.get("error") or not entity.get("topic_exists", True) for entity in self.entities):
            return "warning"
        return "warning" if self.total_lag else "ok"

    @property
    def retained_wal(self) -> str:
        return wal_size(self.slot.get("retained_wal_bytes"))


def summarize_feed(report: Dict[str, Any]) -> Feed:
    entities = []
    for entity in report.get("entities", []):
        end = entity.get("end_offsets") or {}
        consumed = entity.get("consumed_offsets") or {}
        entities.append({
            **entity,
            "end_total": sum(end.values()) if end else None,
            "consumed_total": sum(consumed.values()) if consumed else None,
            "partitions": len(end),
        })
    return Feed(
        ref=report.get("ref", "main"),
        connector=report.get("connector") or {},
        slot=report.get("replication_slot") or {},
        entities=entities,
        total_lag=report.get("total_lag_events") or 0,
        kafka_error=report.get("kafka_error", ""),
    )
