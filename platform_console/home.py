"""The home page's facts, as plain data (Module 11, ADR-023): what the last pipeline run did to each layer,
whether it published, which checks need attention, and how far the change feed is behind.

Whether the data is current comes from ``get_environment_health`` (Module 12, ADR-025): the age of the last
publish against the contract's freshness, not whether the last run published. Without it the page says when the
data was published, never that it is up to date.

Everything comes from the read tier (``list_runs``, ``get_run_status``, ``get_ingestion_status``,
``get_environment_health``). The functions here only shape it, so tests feed them canned tool answers.
"""

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from platform_console import links

PIPELINE_JOB = "novalake_pipeline"
# The publish step: catalog__publish since environments (ADR-024), catalog__main in earlier runs.
PUBLISH_STEPS = ("catalog__publish", "catalog__main")
RECONCILIATION_STEP = "semantic__reconciliation"
RUNNING_STATES = ("STARTED", "STARTING", "QUEUED", "NOT_STARTED", "CANCELING")

# The layers a run writes, from the surface (sources) down to what readers see (main). Gold and the dimensional
# model are both built from Silver, side by side.
LAYERS = (
    ("bronze", "Bronze", "Sources as loaded"),
    ("silver", "Silver", "Validated entities"),
    ("gold", "Gold", "Data products"),
    ("model", "Model", "Facts and dimensions"),
)


def was_published(steps: Dict[str, str]) -> bool:
    """Whether a run's publish step succeeded (its step name changed with environments)."""
    return any(steps.get(step) == "SUCCESS" for step in PUBLISH_STEPS)


@dataclass
class Check:
    table: str
    name: str
    severity: str
    dagster_url: str
    lineage_url: str


@dataclass
class Layer:
    key: str
    name: str
    role: str
    tables_written: int = 0
    failed_steps: int = 0
    failed_checks: List[Check] = field(default_factory=list)
    warning_checks: List[Check] = field(default_factory=list)

    @property
    def state(self) -> str:
        if self.failed_steps or self.failed_checks:
            return "failed"
        if self.warning_checks:
            return "warning"
        return "ok" if self.tables_written else "idle"


@dataclass
class Sources:
    connector_state: str
    lag_events: Optional[int]
    error: str = ""

    @property
    def state(self) -> str:
        if self.connector_state != "RUNNING":
            return "failed"
        return "warning" if self.lag_events else "ok"


@dataclass
class RunSummary:
    run_id: str
    status: str
    published: bool
    reconciled: Optional[bool]
    ended_ago: str
    headline: str
    detail: str
    layers: List[Layer]
    failed_checks: List[Check]
    warning_checks: List[Check]
    step_failures: List[Dict[str, str]]
    dagster_url: str
    # The state of the headline (ok, warning, failed) and what else needs a person, from the environment's health.
    freshness_state: str = "idle"
    problems: List[Dict[str, str]] = field(default_factory=list)

    @property
    def running(self) -> bool:
        return self.status in RUNNING_STATES


def ago(seconds: float) -> str:
    """``42 seconds``, ``5 minutes``, ``3 hours``, ``2 days`` (whole units, rounded down)."""
    seconds = max(0, int(seconds))
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            count = seconds // size
            return f"{count} {unit}{'s' if count != 1 else ''}"
    return f"{seconds} second{'s' if seconds != 1 else ''}"


def _check(item: Dict[str, Any]) -> Check:
    table = item["asset"].replace("/", ".")
    return Check(
        table=table,
        name=item["check"],
        severity=item.get("severity", "ERROR"),
        dagster_url=links.dagster_asset(table, "checks"),
        lineage_url=links.marquez_dataset(table),
    )


def layer_of(asset_or_step: str) -> str:
    return asset_or_step.replace("/", "_").split("_", 1)[0]


def age(seconds: float) -> str:
    """Like ``ago``, but in hours up to three days, so an age reads next to the contract's limits (26, 50 hours)."""
    if 3600 <= seconds < 72 * 3600:
        hours = int(seconds // 3600)
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return ago(seconds)


# Problems the headline already says; the rest are listed under it.
HEADLINE_PROBLEMS = ("stale", "due", "never_published", "run_failed")
FRESHNESS_STATES = {"fresh": "ok", "unscheduled": "ok", "due": "warning", "stale": "failed", "never_published": "failed"}


def summarize_run(
    status: Dict[str, Any], now: Optional[float] = None, branch: str = "main", health: Optional[Dict[str, Any]] = None
) -> RunSummary:
    """Shape ``get_run_status`` into what the home page says about the run, and ``get_environment_health`` (when
    given) into whether the data is current."""
    now = time.time() if now is None else now
    steps: Dict[str, str] = status.get("steps", {})
    failed = [_check(item) for item in status.get("failed_checks", [])]
    warnings = [_check(item) for item in status.get("warning_checks", [])]
    layers = []
    for key, name, role in LAYERS:
        layer = Layer(key, name, role)
        layer.tables_written = sum(1 for m in status.get("materializations", []) if layer_of(m["asset"]) == key)
        layer.failed_steps = sum(1 for step, state in steps.items() if layer_of(step) == key and state == "FAILURE")
        layer.failed_checks = [check for check in failed if check.table.split(".")[0] == key]
        layer.warning_checks = [check for check in warnings if check.table.split(".")[0] == key]
        layers.append(layer)

    published = was_published(steps)
    reconciliation = steps.get(RECONCILIATION_STEP)
    reconciled = None if reconciliation in (None, "SKIPPED") else reconciliation == "SUCCESS"
    end = status.get("end_time") or status.get("start_time") or now
    ended_ago = ago(now - end)
    run_status = status.get("status", "UNKNOWN")

    if run_status in RUNNING_STATES:
        headline = "A pipeline run is in progress."
        detail = f"{branch} still shows the data of the last publish. This page shows the run as it goes."
    elif published:
        headline = f"{branch} was published {ended_ago} ago."
        detail = "Every blocking check passed in the last run."
        if warnings:
            detail += f" {len(warnings)} {'check needs' if len(warnings) == 1 else 'checks need'} attention."
        if reconciled is False:
            detail += " The measures do not match Gold: the reconciliation failed after the publish."
    else:
        headline = f"The last run did not publish. It ended {ended_ago} ago."
        reasons = []
        if failed:
            reasons.append(f"{len(failed)} blocking {'check' if len(failed) == 1 else 'checks'} failed")
        if status.get("step_failures"):
            count = len(status["step_failures"])
            reasons.append(f"{count} {'step' if count == 1 else 'steps'} failed")
        detail = ("Because " + " and ".join(reasons) + ", " if reasons else "") + (
            f"{branch} still holds the data of the previous publish."
        )

    freshness_state, problems = "idle", []
    publish = (health or {}).get("last_publish")
    freshness = (health or {}).get("freshness")
    if run_status not in RUNNING_STATES and publish and freshness in FRESHNESS_STATES:
        published_ago = age(now - publish["time"])
        limit = health["freshness_hours"]["fail_after"]
        freshness_state = FRESHNESS_STATES[freshness]
        problems = [p for p in health.get("problems", []) if p["kind"] not in HEADLINE_PROBLEMS]
        if freshness == "stale":
            headline = f"{branch} is out of date: published {published_ago} ago, the limit is {limit:g} hours."
        elif not published:
            headline = f"The last run did not publish. {branch} holds data from {published_ago} ago."
        elif freshness == "due":
            headline = f"{branch} is due for a refresh: published {published_ago} ago."
        elif freshness == "unscheduled":
            headline = f"{branch} was published {published_ago} ago."
            detail += " It refreshes when someone runs its pipeline."
        else:
            headline = f"{branch} is up to date, published {published_ago} ago."
        if freshness == "stale" and not published:
            detail = "The last run did not publish either. " + detail

    return RunSummary(
        run_id=status.get("run_id", ""),
        status=run_status,
        published=published,
        reconciled=reconciled,
        ended_ago=ended_ago,
        headline=headline,
        detail=detail,
        layers=layers,
        failed_checks=failed,
        warning_checks=warnings,
        step_failures=status.get("step_failures", []),
        dagster_url=links.dagster_run(status["run_id"]) if status.get("run_id") else links.dagster_runs(),
        freshness_state=freshness_state,
        problems=problems,
    )


def summarize_sources(ingestion: Dict[str, Any]) -> Sources:
    connector = ingestion.get("connector", {})
    return Sources(
        connector_state=connector.get("state", "UNKNOWN"),
        lag_events=ingestion.get("total_lag_events"),
        error=connector.get("error", "") or ingestion.get("kafka_error", ""),
    )


def latest_run_status(read: Any, env: str = "main") -> Optional[Dict[str, Any]]:
    """``get_run_status`` of the environment's newest pipeline run, or None when there is none yet."""
    runs = read.list_runs(limit=1, job=PIPELINE_JOB, env=env)["runs"]
    return read.get_run_status(runs[0]["run_id"]) if runs else None
