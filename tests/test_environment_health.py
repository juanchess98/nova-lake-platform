"""Environment health (Module 12, ADR-025): one answer about whether an environment's data can be trusted now."""

import pytest

from core import cdc
from core.environments import PRODUCTION_SCHEDULE_NAME, resolve
from platform_mcp import health
from tests.test_platform_mcp import RUN_DATA, RUN_ID, FakeCdcProbe, make_tools

NOW = 1_800_000_000.0
HOUR = 3600.0
RUNNING_CONNECTOR = {"connector": "novalake-ops", "state": "RUNNING", "running": True, "tasks": [{"id": 0, "state": "RUNNING"}]}
SCHEDULE_ON = {"name": PRODUCTION_SCHEDULE_NAME, "cron": "0 6 * * *", "status": "RUNNING", "next_tick": NOW + HOUR}


def facts(age_hours=3.0, scheduled=True, run=None, schedule=SCHEDULE_ON, connector=RUNNING_CONNECTOR,
          slot=None, errors=None, environment="main", backup=None):
    return health.Facts(
        environment=environment, production=environment == "main", scheduled=scheduled, now=NOW,
        warn_after_hours=26.0, fail_after_hours=50.0,
        last_publish=None if age_hours is None else {"time": NOW - age_hours * HOUR, "run_id": RUN_ID},
        last_run=run, schedule=schedule, connector=connector,
        slot=slot or {"slot": cdc.SLOT_NAME, "active": True, "retained_wal_bytes": 4096}, errors=errors or {}, backup=backup,
    )


def kinds(result):
    return [problem["kind"] for problem in result["problems"]]


@pytest.mark.parametrize("age, freshness, trusted, problem", [
    (3.0, health.FRESH, True, []),
    (26.0, health.FRESH, True, []),  # the limits are "more than"
    (26.1, health.DUE, True, ["due"]),
    (50.0, health.DUE, True, ["due"]),
    (50.1, health.STALE, False, ["stale"]),
    (None, health.NEVER_PUBLISHED, False, ["never_published"]),
])
def test_freshness_is_judged_by_the_contract_limits(age, freshness, trusted, problem):
    result = health.assess(facts(age))
    assert (result["freshness"], result["trusted"], kinds(result)) == (freshness, trusted, problem)


def test_a_stale_environment_says_its_age_and_the_limit():
    result = health.assess(facts(96.0))
    assert result["last_publish"]["age_hours"] == 96.0
    assert result["problems"][0]["message"] == "main is out of date: published 96 hours ago, the limit is 50."


def test_environments_without_a_schedule_are_never_stale():
    result = health.assess(facts(500.0, scheduled=False, schedule=None, environment="dev"))
    assert result["freshness"] == health.UNSCHEDULED and result["trusted"] and result["problems"] == []
    assert result["last_publish"]["age_hours"] == 500.0 and result["schedule"] is None
    assert health.assess(facts(None, scheduled=False, schedule=None, environment="dev"))["freshness"] == health.UNSCHEDULED


def test_a_failed_run_over_a_fresh_publish_keeps_the_data_trusted():
    run = {"run_id": "9" * 36, "status": "FAILURE", "end_time": NOW, "published": False}
    result = health.assess(facts(20.0, run=run))
    assert result["freshness"] == health.FRESH and result["trusted"] and kinds(result) == ["run_failed"]
    stale = health.assess(facts(60.0, run=run))
    assert not stale["trusted"] and kinds(stale) == ["stale", "run_failed"]


def test_a_stopped_or_missing_schedule_needs_attention():
    assert kinds(health.assess(facts(schedule={**SCHEDULE_ON, "status": "STOPPED"}))) == ["schedule_stopped"]
    assert kinds(health.assess(facts(schedule=None))) == ["schedule_missing"]


def test_a_stopped_feed_fails_even_when_the_connector_says_running():
    unassigned = {**RUNNING_CONNECTOR, "running": False, "tasks": [{"id": 0, "state": "UNASSIGNED"}]}
    result = health.assess(facts(connector=unassigned))
    assert not result["trusted"] and kinds(result) == ["feed_stopped"]
    assert "connector running, task unassigned" in result["problems"][0]["message"]


def test_retained_wal_past_half_the_limit_warns():
    slot = {"slot": cdc.SLOT_NAME, "active": True, "retained_wal_bytes": cdc.WAL_WARN_BYTES + 1}
    assert kinds(health.assess(facts(slot=slot))) == ["wal_retained"]


def test_a_slot_past_the_limit_fails():
    slot = {"slot": cdc.SLOT_NAME, "active": False, "retained_wal_bytes": 0, "wal_status": "lost"}
    result = health.assess(facts(slot=slot))
    assert not result["trusted"] and kinds(result) == ["wal_lost"]


def test_services_that_do_not_answer_become_problems():
    result = health.assess(facts(None, errors={"dagster": "unreachable"}, schedule={"error": "unreachable"},
                                 connector={"state": "UNREACHABLE", "error": "down"}, slot={"error": "refused"}))
    assert result["freshness"] == health.UNKNOWN and not result["trusted"]
    assert kinds(result) == ["unknown", "unknown", "feed_unknown", "feed_unknown"]


def publishes(*items):
    return {"assetOrError": {"__typename": "Asset", "assetMaterializations": [
        {"timestamp": str(int(t * 1000)), "runId": run, "partition": partition, "metadataEntries": []}
        for t, run, partition in items]}}


def runs(status="SUCCESS"):
    return {"runsOrError": {"__typename": "Runs", "results": [{**RUN_DATA["runOrError"], "jobName": "novalake_pipeline",
                                                              "status": status, "tags": []}]}}


def backup_runs(*ends):
    """Runs of the job novalake_backup (Module 12), newest first; each ends at the given time."""
    return {"runsOrError": {"__typename": "Runs", "results": [
        {**RUN_DATA["runOrError"], "runId": f"b{i}" * 9, "jobName": "novalake_backup", "status": "SUCCESS",
         "endTime": end, "tags": [{"key": "novalake/backup_verified", "value": "true"}]} for i, end in enumerate(ends)]}}


def schedules(status="STOPPED"):
    return {"repositoriesOrError": {"__typename": "RepositoryConnection", "nodes": [{"schedules": [
        {"name": PRODUCTION_SCHEDULE_NAME, "cronSchedule": "0 6 * * *", "scheduleState": {"status": status},
         "futureTicks": {"results": [{"timestamp": NOW + HOUR}]}}]}]}}


class QuietFeed(FakeCdcProbe):
    def connector(self):
        return cdc.ConnectorStatus(cdc.CONNECTOR_NAME, "RUNNING", [{"id": 0, "state": "RUNNING"}])

    def slot(self):
        return {"slot": cdc.SLOT_NAME, "active": True, "retained_wal_bytes": 8192}


def test_the_tool_reads_the_environment_publish_and_the_production_schedule(monkeypatch):
    monkeypatch.setattr("platform_mcp.tools.time.time", lambda: NOW)
    tools = make_tools([
        # catalog/publish: a newer publish of dev comes first and is skipped
        publishes((NOW - 1 * HOUR, "d" * 36, "dev"), (NOW - 30 * HOUR, RUN_ID, "main")),
        publishes(),  # catalog/main (before environments)
        runs("SUCCESS"),  # production's latest pipeline run
        schedules("STOPPED"),
        backup_runs(NOW - 3 * HOUR),
    ], cdc_probe=QuietFeed())
    result = tools.get_environment_health("main")

    assert result["last_publish"] == {"time": NOW - 30 * HOUR, "run_id": RUN_ID, "age_hours": 30.0}
    assert result["freshness"] == health.DUE and result["last_run"]["published"]
    assert result["schedule"]["status"] == "STOPPED"
    assert kinds(result) == ["due", "schedule_stopped"]
    assert result["freshness_hours"] == {"warn_after": 26.0, "fail_after": 50.0}
    assert result["backup"]["age_hours"] == 3.0 and result["backup"]["verified"]


def test_production_counts_publishes_from_before_environments(monkeypatch):
    monkeypatch.setattr("platform_mcp.tools.time.time", lambda: NOW)
    tools = make_tools([publishes(), publishes((NOW - 2 * HOUR, RUN_ID, None)), runs(), schedules("RUNNING"),
                        backup_runs(NOW - 20 * HOUR)], cdc_probe=QuietFeed())
    result = tools.get_environment_health("main")
    assert result["freshness"] == health.FRESH and result["trusted"] and result["problems"] == []


def test_production_warns_without_a_recent_backup():
    never = health.assess(facts(backup={}))
    assert kinds(never) == ["backup_stale"] and never["trusted"]  # a missing backup does not make data untrusted
    old = health.assess(facts(backup={"time": NOW - 60 * HOUR, "run_id": "b", "verified": True}))
    assert kinds(old) == ["backup_stale"] and "60 hours old" in old["problems"][0]["message"]
    assert kinds(health.assess(facts(backup={"time": NOW - 5 * HOUR, "run_id": "b", "verified": True}))) == []
    assert kinds(health.assess(facts(backup={"error": "dagster down"}))) == ["unknown"]


def test_only_scheduled_environments_name_a_schedule():
    assert resolve("main").schedule_name == PRODUCTION_SCHEDULE_NAME
    assert resolve("dev").schedule_name is None
