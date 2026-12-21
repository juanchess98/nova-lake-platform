"""Whether an environment can be trusted now (Module 12, ADR-025): one answer for the home page, alerts, and agents.

``assess`` judges facts the read tools already gather: the last publish against the contract's freshness, the last
pipeline run, the schedule, and the change feed. It is pure, so tests give it facts directly. Only an environment
with a schedule can be stale: the others run on demand, and their age is reported without a judgment.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from core import cdc

FRESH = "fresh"
DUE = "due"
STALE = "stale"
NEVER_PUBLISHED = "never_published"
UNSCHEDULED = "unscheduled"
UNKNOWN = "unknown"

FAIL = "fail"
WARN = "warn"

FINISHED_UNPUBLISHED = ("FAILURE", "CANCELED")


# A daily backup that has not succeeded for two days (ADR-025).
BACKUP_MAX_AGE_HOURS = 48

@dataclass(frozen=True)
class Facts:
    environment: str
    production: bool
    scheduled: bool
    now: float
    warn_after_hours: float
    fail_after_hours: float
    last_publish: Optional[Dict[str, Any]]  # {"time", "run_id"}
    last_run: Optional[Dict[str, Any]]  # {"run_id", "status", "end_time", "published"}
    schedule: Optional[Dict[str, Any]]  # DagsterClient.schedule, or {"error"}
    connector: Optional[Dict[str, Any]]  # ConnectorStatus.summary, or {"state": "UNREACHABLE", "error"}
    slot: Optional[Dict[str, Any]]  # cdc.replication_slot, or {"error"}
    errors: Dict[str, str]  # a part that could not be read: dagster, ...
    # Production only (Module 12): the newest successful run of the backup job {"time", "run_id", "verified"},
    # {} when there is none, {"error"} when Dagster did not answer, None when not checked.
    backup: Optional[Dict[str, Any]] = None


def _hours(seconds: float) -> float:
    return round(seconds / 3600, 1)


def assess(facts: Facts) -> Dict[str, Any]:
    problems: List[Dict[str, str]] = []

    def problem(kind: str, severity: str, message: str) -> None:
        problems.append({"kind": kind, "severity": severity, "message": message})

    age_hours = None
    if "dagster" in facts.errors:
        freshness = UNKNOWN
        problem("unknown", WARN, f"Dagster did not answer, so the age of the data is unknown: {facts.errors['dagster']}")
    elif facts.last_publish is None:
        freshness = NEVER_PUBLISHED if facts.scheduled else UNSCHEDULED
        if facts.scheduled:
            problem("never_published", FAIL, f"{facts.environment} has never been published.")
    else:
        age_hours = _hours(facts.now - facts.last_publish["time"])
        if not facts.scheduled:
            freshness = UNSCHEDULED
        elif age_hours > facts.fail_after_hours:
            freshness = STALE
            problem("stale", FAIL, f"{facts.environment} is out of date: published {age_hours:g} hours ago, "
                                   f"the limit is {facts.fail_after_hours:g}.")
        elif age_hours > facts.warn_after_hours:
            freshness = DUE
            problem("due", WARN, f"{facts.environment} is due for a refresh: published {age_hours:g} hours ago.")
        else:
            freshness = FRESH

    run = facts.last_run
    if run and run.get("status") in FINISHED_UNPUBLISHED and not run.get("published"):
        problem("run_failed", WARN, f"The last pipeline run ({run['run_id'][:8]}) did not publish.")

    if facts.scheduled:
        schedule = facts.schedule or {}
        if "error" in schedule:
            problem("unknown", WARN, f"The schedule's state is unknown: {schedule['error']}")
        elif not schedule:
            problem("schedule_missing", WARN, "No Dagster code location defines this environment's schedule.")
        elif schedule.get("status") != "RUNNING":
            problem("schedule_stopped", WARN, "The scheduled refresh is stopped: it runs only when someone starts it.")

    connector = facts.connector or {}
    if connector.get("state") == "UNREACHABLE":
        problem("feed_unknown", WARN, f"Kafka Connect did not answer: {connector.get('error', '')}".rstrip(": "))
    elif connector and not connector.get("running"):
        tasks = [task.get("state") for task in connector.get("tasks", [])]
        state = connector.get("state", "UNKNOWN")
        detail = f"connector {state.lower()}" + (f", task {', '.join(t.lower() for t in tasks)}" if tasks else ", no task")
        problem("feed_stopped", FAIL, f"Postgres changes are not captured ({detail}).")
    slot = facts.slot or {}
    if "error" in slot:
        problem("feed_unknown", WARN, f"The replication slot could not be read: {slot['error']}")
    elif slot.get("wal_status") == "lost":
        problem("wal_lost", FAIL, "Postgres dropped the change feed's WAL past its limit: the connector needs a "
                                  "new snapshot (see the Kafka and Debezium guide).")
    elif slot and (slot.get("retained_wal_bytes") or 0) > cdc.WAL_WARN_BYTES:
        problem("wal_retained", WARN, f"Postgres retains {slot['retained_wal_bytes'] // 1024**2} MB of WAL for the "
                                      f"change feed, past half of its {cdc.WAL_LIMIT_BYTES // 1024**3} GB limit.")

    backup = facts.backup
    if backup is not None:
        if backup.get("error"):
            problem("unknown", WARN, f"The age of the last backup is unknown: {backup['error']}")
        elif not backup:
            problem("backup_stale", WARN, "No backup has been made: the daily job novalake_backup has not succeeded yet.")
        else:
            backup = {**backup, "age_hours": _hours(facts.now - backup["time"])}
            if backup["age_hours"] > BACKUP_MAX_AGE_HOURS:
                problem("backup_stale", WARN, f"The last backup is {backup['age_hours']:g} hours old (the limit is "
                                              f"{BACKUP_MAX_AGE_HOURS}): the daily job novalake_backup has not succeeded since.")

    return {
        "environment": facts.environment,
        "production": facts.production,
        "checked_at": facts.now,
        "freshness": freshness,
        "trusted": freshness in (FRESH, DUE, UNSCHEDULED) and not any(p["severity"] == FAIL for p in problems),
        "last_publish": None if facts.last_publish is None else {**facts.last_publish, "age_hours": age_hours},
        "freshness_hours": {"warn_after": facts.warn_after_hours, "fail_after": facts.fail_after_hours},
        "last_run": run,
        "schedule": facts.schedule if facts.scheduled else None,
        "feed": {"connector": connector or None, "replication_slot": slot or None},
        "backup": backup,
        "problems": problems,
    }
