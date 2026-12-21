"""Module 11 phase 3 (ADR-023): the runs, branches, and ingestion pages.

Pages render from canned read-tool answers shaped like the live ones (no service, no Spark). A failed run, its
branch, and its errors can be read in the console, and the ingestion page shows what get_ingestion_status says.
"""

import pytest

from platform_console import home, links, operations

NOW = 1_800_000_000.0
FAILED = "bdb464e6-7714-4c36-b636-8a6a18159bcc"
PUBLISHED = "fc2de9cd-e750-4dcd-aef1-84f390c9f174"
KEPT = "a1b2c3d4-0000-0000-0000-000000000000"

RUNS = [
    {"run_id": PUBLISHED, "job": "novalake_pipeline", "status": "SUCCESS", "start_time": NOW - 3600,
     "end_time": NOW - 3600 + 221, "tags": {}},
    {"run_id": KEPT, "job": "novalake_pipeline", "status": "FAILURE", "start_time": NOW - 7200,
     "end_time": NOW - 7000, "tags": {}},
    {"run_id": FAILED, "job": "novalake_eval", "status": "FAILURE", "start_time": NOW - 86400 * 2,
     "end_time": NOW - 86400 * 2 + 136,
     "tags": {"novalake/source": "csv", "novalake/workspace": "ws-newchecks-fail", "novalake/agent": "ws-newchecks-fail",
              "novalake/fingerprint": "a8e21d1254651ff0", "dagster/failure_reason": "STEP_FAILURE"}},
]

EVAL_STATUS = {
    "run_id": FAILED, "job": "novalake_eval", "status": "FAILURE", "start_time": NOW - 86400 * 2,
    "end_time": NOW - 86400 * 2 + 136, "tags": RUNS[2]["tags"],
    "nessie_branch": "run-bdb464e6", "nessie_branch_exists": False,
    "steps": {"bronze_orders": "SUCCESS", "silver_orders": "SUCCESS", "gold_sales_by_country": "FAILURE",
              "gold_daily_revenue": "SUCCESS"},
    "step_failures": [{"step": "gold_sales_by_country", "error": (
        "dagster._core.errors.DagsterExecutionStepExecutionError: Error occurred while executing op "
        "\"gold_sales_by_country\":\n\ndagster._core.errors.DagsterPipesExecutionError: External execution process "
        "failed with code 1\n")}],
    "error_logs": [{"step": "gold_sales_by_country", "message": (
        "Job gold_sales_by_country failed: DataCheckError: ERROR-severity checks not declared in Dagster failed: "
        "novalake.gold.sales_by_country:revenue_below_one_trillion")}],
    "failed_checks": [{"asset": "gold/sales_by_country", "check": "revenue_below_one_trillion", "passed": False,
                       "severity": "ERROR", "metadata": {"failed_rows": 6653}, "declared": False}],
    "warning_checks": [],
    "passed_check_count": 71,
    "materializations": [
        {"asset": "bronze/orders", "metadata": {"row_count": 15000, "source": "csv"}},
        {"asset": "gold/daily_revenue", "metadata": {"row_count": 1155}},
        {"asset": "quarantine/orders", "metadata": {"row_count": 3, "rejections_by_reason": {"invalid_order_status": 3}}},
        {"asset": "silver/orders", "metadata": {"row_count": 14997}},
    ],
}

KEPT_STATUS = {
    "run_id": KEPT, "job": "novalake_pipeline", "status": "FAILURE", "start_time": NOW - 7200, "end_time": NOW - 7000,
    "tags": {}, "nessie_branch": "run-a1b2c3d4", "nessie_branch_exists": True,
    "steps": {"silver_orders": "SUCCESS", "catalog__publish": "SKIPPED"},
    "step_failures": [], "error_logs": [],
    "failed_checks": [{"asset": "silver/orders", "check": "unique_order_id", "passed": False, "severity": "ERROR",
                       "metadata": {"duplicated_keys": 3}}],
    "warning_checks": [{"asset": "silver/customers", "check": "rejection_rate_below_threshold", "passed": False,
                        "severity": "WARN", "metadata": {}}],
    "passed_check_count": 40,
    "materializations": [{"asset": "silver/orders", "metadata": {"row_count": 15090}}],
}

PUBLISHED_STATUS = {
    "run_id": PUBLISHED, "job": "novalake_pipeline", "status": "SUCCESS", "start_time": NOW - 3600,
    "end_time": NOW - 3379, "tags": {}, "nessie_branch": "run-fc2de9cd", "nessie_branch_exists": False,
    "steps": {"bronze_orders": "SUCCESS", "catalog__publish": "SUCCESS", "semantic__reconciliation": "SUCCESS"},
    "step_failures": [], "error_logs": [], "failed_checks": [], "warning_checks": [], "passed_check_count": 120,
    "materializations": [{"asset": "bronze/orders", "metadata": {"row_count": 15164, "source": "cdc"}}],
}

BRANCHES = {"default_branch": "main", "branches": [
    {"name": "run-a1b2c3d4", "hash": "9f9f9f9f9f9f9f9f", "changed_tables": ["novalake.silver.orders", "novalake.quarantine.orders"]},
    {"name": "main", "hash": "b425d7add21989e2"},
    {"name": "run-0ld00000", "hash": "1111111111111111", "changed_tables": []},
]}

INGESTION = {
    "ref": "main",
    "connector": {"connector": "novalake-ops", "state": "RUNNING", "running": True, "tasks": [{"id": 0, "state": "RUNNING"}]},
    "replication_slot": {"slot": "novalake_cdc", "active": True, "confirmed_flush_lsn": "0/1436B5E8",
                         "retained_wal_bytes": 222232776},
    "entities": [
        {"entity": "customers", "topic": "novalake.ops.customers", "topic_exists": True, "bronze_source": "cdc",
         "end_offsets": {"0": 1012}, "consumed_offsets": {"0": 1012}, "lag_events": 0,
         "silver_watermark": "2026-12-04 02:50:38.432233"},
        {"entity": "orders", "topic": "novalake.ops.orders", "topic_exists": True, "bronze_source": "cdc",
         "end_offsets": {"0": 15200}, "consumed_offsets": {"0": 15164}, "lag_events": 36,
         "silver_watermark": "2026-12-04 02:50:39.567816"},
        {"entity": "products", "topic": "novalake.ops.products", "topic_exists": False, "bronze_source": "csv",
         "silver_watermark": None},
    ],
    "total_lag_events": 36,
}
PAUSED = {
    **INGESTION,
    "connector": {"connector": "novalake-ops", "state": "PAUSED", "running": False, "tasks": [{"id": 0, "state": "PAUSED"}]},
    "replication_slot": {"slot": "novalake_cdc", "active": False, "confirmed_flush_lsn": "0/1436B5E8",
                         "retained_wal_bytes": 5 * 1024 ** 3},
}


class FakeRead:
    def __init__(self, fail=(), ingestion=INGESTION, branches=BRANCHES, runs=RUNS):
        self.fail = set(fail)
        self.ingestion = ingestion
        self.branches = branches
        self.runs = runs
        self.asked = []

    def _maybe_fail(self, name):
        if name in self.fail:
            raise ConnectionError(f"{name} unreachable")

    def list_runs(self, limit=10, job="", env="main"):
        self._maybe_fail("list_runs")
        self.asked.append(("list_runs", limit, job))
        self.envs = [*getattr(self, "envs", []), env]
        return {"runs": [run for run in self.runs if not job or run["job"] == job][:limit]}

    def get_run_status(self, run_id):
        self._maybe_fail("get_run_status")
        for status in (EVAL_STATUS, KEPT_STATUS, PUBLISHED_STATUS):
            if status["run_id"].startswith(run_id):
                return status
        raise ValueError(f"Run {run_id} not found")

    def list_branches(self):
        self._maybe_fail("list_branches")
        return self.branches

    def get_ingestion_status(self, ref="main"):
        self._maybe_fail("get_ingestion_status")
        self.asked.append(("get_ingestion_status", ref))
        return {**self.ingestion, "ref": ref}


# --- Facts --------------------------------------------------------------------------------------


@pytest.mark.parametrize("seconds, text", [(None, ""), (42, "42 s"), (221, "3 min 41 s"), (3900, "1 h 5 min")])
def test_duration(seconds, text):
    assert operations.duration(seconds) == text


@pytest.mark.parametrize("value, ok", [
    (FAILED, True), ("bdb464e6", True), ("BDB464E6", False), ("run-bdb464e6", False), ("../etc", False), ("", False),
])
def test_run_ids_are_validated_before_asking_dagster(value, ok):
    assert operations.is_run_id(value) is ok


def test_run_rows_carry_outcome_job_source_and_workspace():
    rows = operations.run_rows(RUNS, now=NOW)
    assert [row.state for row in rows] == ["ok", "failed", "failed"]
    assert rows[0].source == "cdc" and rows[0].took == "3 min 41 s" and rows[0].started_ago == "1 hour"
    assert rows[2].job_label == "Evaluation" and rows[2].source == "csv" and rows[2].workspace == "ws-newchecks-fail"
    assert rows[2].url == f"/runs/{FAILED}" and rows[2].short_id == "bdb464e6"


def test_a_failed_evaluation_run_shows_the_jobs_own_error_first():
    run = operations.summarize(EVAL_STATUS, now=NOW)
    assert run.headline == "Evaluation run failed. It never publishes."
    assert run.detail == "Because 1 blocking check failed and 1 step failed."
    [error] = run.errors
    assert error.step == "gold_sales_by_country"
    assert error.message.startswith("Job gold_sales_by_country failed: DataCheckError")
    assert "External execution process failed" in error.dagster_error
    [check] = run.failed_checks
    assert check["table"] == "gold.sales_by_country" and check["declared"] is False
    assert check["page"] == "/datasets/gold.sales_by_country"
    assert ("workspace", "ws-newchecks-fail") in run.workspace_tags
    assert run.branch == "run-bdb464e6" and run.branch_note == "Deleted."


def test_a_failed_pipeline_run_keeps_its_branch():
    run = operations.summarize(KEPT_STATUS, now=NOW)
    assert run.headline == "Did not publish. main kept the previous data."
    assert run.state == "failed" and run.branch_exists
    assert run.branch_note.startswith("The run kept its branch")
    assert [c["name"] for c in run.failed_checks + run.warning_checks] == ["unique_order_id", "rejection_rate_below_threshold"]


def test_a_published_run_says_where_its_branch_went():
    run = operations.summarize(PUBLISHED_STATUS, now=NOW)
    assert run.headline == "Published to main." and run.reconciled is True
    assert run.branch_note == "Merged into main and deleted."
    assert [key for key, _name, _steps in run.steps] == ["bronze", "catalog", "semantic"]


def test_a_run_names_the_environment_it_publishes_into():
    feature = "feature/demo-revenue"
    published = operations.summarize({**PUBLISHED_STATUS, "environment": feature}, now=NOW)
    assert published.headline == f"Published to {feature}." and published.branch_note == f"Merged into {feature} and deleted."
    kept = operations.summarize({**KEPT_STATUS, "environment": "dev"}, now=NOW)
    assert kept.headline == "Did not publish. dev kept the previous data."
    running = operations.summarize({**PUBLISHED_STATUS, "status": "STARTED", "environment": "uat"}, now=NOW)
    assert running.detail == "It writes to its own branch; uat changes only if it publishes."


def test_steps_group_by_layer_in_flow_order_and_tables_by_layer():
    run = operations.summarize(EVAL_STATUS, now=NOW)
    assert [name for _key, name, _steps in run.steps] == ["Bronze", "Silver", "Gold"]
    assert dict(run.steps[2][2])["gold_sales_by_country"] == "FAILURE"
    assert [t.table for t in run.tables] == ["bronze.orders", "silver.orders", "quarantine.orders", "gold.daily_revenue"]
    assert {t.table: t.rejected for t in run.tables}["quarantine.orders"] == 3


def test_a_logged_error_without_a_failed_step_still_shows():
    status = {**PUBLISHED_STATUS, "error_logs": [{"step": "bronze_orders", "message": "Kafka slow"}]}
    assert [(e.step, e.message, e.dagster_error) for e in operations.summarize(status, now=NOW).errors] == [
        ("bronze_orders", "Kafka slow", "")
    ]


def test_branches_put_main_first_and_match_run_branches_to_their_runs():
    rows = operations.branch_rows(BRANCHES, RUNS, now=NOW)
    assert [row.name for row in rows] == ["main", "run-a1b2c3d4", "run-0ld00000"]
    kept = rows[1]
    assert kept.run.run_id == KEPT and kept.run_url == f"/runs/{KEPT}"
    assert rows[2].run is None and rows[2].run_url == "/runs/0ld00000"


@pytest.mark.parametrize("size, text", [(None, ""), (512, "512 bytes"), (222232776, "211.9 MB"), (5 * 1024 ** 3, "5.0 GB")])
def test_wal_size(size, text):
    assert operations.wal_size(size) == text


def test_feed_state_follows_the_connector_lag_and_topics():
    assert operations.summarize_feed(INGESTION).state == "warning"  # 36 events waiting, a topic missing
    healthy = {**INGESTION, "entities": INGESTION["entities"][:1], "total_lag_events": 0}
    assert operations.summarize_feed(healthy).state == "ok"
    assert operations.summarize_feed(PAUSED).state == "failed"
    assert operations.summarize_feed({**healthy, "kafka_error": "no broker"}).state == "failed"
    orders = operations.summarize_feed(INGESTION).entities[1]
    assert orders["end_total"] == 15200 and orders["consumed_total"] == 15164


# --- Pages --------------------------------------------------------------------------------------

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from platform_console import environment  # noqa: E402
from platform_console.app import SECTIONS, create_app  # noqa: E402


def client(read=None):
    return TestClient(create_app(read=read or FakeRead(), check_services=lambda: []))


def test_the_sidebar_groups_every_section_once():
    from platform_console.app import SECTION_GROUPS

    grouped = [key for _title, keys in SECTION_GROUPS for key in keys]
    assert sorted(grouped) == sorted(key for key, _name, _href in SECTIONS)


def test_the_sidebar_lists_the_new_sections():
    assert [key for key, _name, _href in SECTIONS][:6] == ["home", "catalog", "runs", "incidents", "features", "branches"]
    body = client().get("/runs").text
    for _key, name, href in SECTIONS:
        assert f'href="{href}"' in body and name in body


def test_runs_page_lists_runs_with_links_and_filters_by_job():
    read = FakeRead()
    body = client(read).get("/runs").text
    for run in RUNS:
        assert f'href="/runs/{run["run_id"]}"' in body and links.dagster_run(run["run_id"]) in body
    assert "ws-newchecks-fail" in body and "Failed" in body and "Succeeded" in body
    evals = client(read).get("/runs", params={"job": "novalake_eval"}).text
    assert f"/runs/{FAILED}" in evals and f"/runs/{PUBLISHED}" not in evals
    client(read).get("/runs", params={"job": "anything"})
    assert ("list_runs", operations.RUN_LIST_LIMIT, "") in read.asked  # an unknown job is ignored


def test_runs_page_says_when_dagster_is_down():
    body = client(FakeRead(fail={"list_runs"})).get("/runs").text
    assert "Dagster did not answer." in body and "list_runs unreachable" in body


def test_the_home_page_loads_the_recent_runs_panel():
    assert 'hx-get="/panels/recent-runs"' in client().get("/").text


def test_recent_runs_chart_the_environments_pipeline_runs_and_mark_the_failed_one():
    read = FakeRead()
    body = client(read).get("/panels/recent-runs", params={"env": "dev"}).text
    assert ("list_runs", 14, home.PIPELINE_JOB) in read.asked and read.envs[-1] == "dev"
    assert "How long each run took" in body
    assert f'href="/runs/{PUBLISHED}"' in body and f'href="/runs/{KEPT}"' in body
    assert f"/runs/{FAILED}" not in body  # an evaluation run is not a pipeline run
    assert "Pipeline run a1b2c3d4" in body and "state-failed" in body
    assert "Show as a table" in body


def test_recent_runs_say_when_the_environment_has_none():
    body = client(FakeRead(runs=[])).get("/panels/recent-runs", params={"env": "dev"}).text
    assert "No pipeline run of" in body and ">dev<" in body
    assert "How long each run took" not in body


def test_recent_runs_with_one_run_say_what_it_did():
    body = client(FakeRead(runs=[RUNS[1]])).get("/panels/recent-runs").text
    assert "One pipeline run of" in body and f'href="/runs/{KEPT}"' in body and "Failed" in body
    assert "How long each run took" not in body


def test_recent_runs_say_when_dagster_is_down():
    response = client(FakeRead(fail={"list_runs"})).get("/panels/recent-runs")
    assert response.status_code == 200  # the other home panels still load
    assert "Dagster did not answer." in response.text and "list_runs unreachable" in response.text


def test_a_failed_run_page_shows_errors_checks_steps_tables_and_branch():
    body = client().get(f"/runs/{FAILED}").text
    assert "Evaluation run failed. It never publishes." in body
    assert "DataCheckError" in body and "Dagster's step failure" in body
    assert "revenue_below_one_trillion" in body and "added by the workspace" in body
    assert 'href="/datasets/gold.sales_by_country"' in body
    assert links.marquez_dataset("gold.sales_by_country") in body
    assert links.dagster_asset("gold.sales_by_country", "checks") in body
    assert links.dagster_run(FAILED) in body
    assert "run-bdb464e6" in body and "Deleted." in body
    assert "gold_sales_by_country" in body and "14,997" in body


def test_a_kept_branch_is_linked_from_its_run():
    body = client().get("/runs/a1b2c3d4").text  # the 8-character prefix works too
    assert "Did not publish. main kept the previous data." in body
    assert 'href="/branches#run-a1b2c3d4"' in body
    assert links.nessie_tree("run-a1b2c3d4") in body
    assert 'href="/ingestion?ref=run-a1b2c3d4"' in body
    # A Silver check's rejected rows are on the branch the run kept, not on main.
    assert 'href="/datasets/quarantine.orders?ref=run-a1b2c3d4#rejections">Rejected rows on run-a1b2c3d4' in body


def test_rejected_rows_link_to_main_when_the_run_kept_no_branch():
    run = operations.summarize({**KEPT_STATUS, "nessie_branch_exists": False}, NOW)
    assert run.failed_checks[0]["rejected"] == ("/datasets/quarantine.orders#rejections", "Rejected rows on main")
    gold = operations.summarize(EVAL_STATUS, NOW)
    assert gold.failed_checks[0]["rejected"] is None  # a Gold check has no quarantine


def test_run_page_refuses_what_is_not_a_run_id_and_reports_unknown_runs():
    response = client().get("/runs/not-a-run")
    assert response.status_code == 404 and "not-a-run is not a run id." in response.text
    unknown = client().get("/runs/ffffffff").text
    assert "Dagster did not answer for this run." in unknown and "Run ffffffff not found" in unknown


def test_branches_page_shows_main_and_kept_branches_with_their_runs_and_tables():
    body = client().get("/branches").text
    assert 'id="main"' in body and 'id="run-a1b2c3d4"' in body
    assert f'href="/runs/{KEPT}"' in body and "Pipeline run" in body
    assert 'href="/datasets/silver.orders"' in body and 'href="/datasets/quarantine.orders"' in body
    assert "Changed 2 tables" in body and "Changed no table." in body
    assert links.nessie_commits("run-a1b2c3d4") in body
    assert 'href="/runs/0ld00000"' in body  # an old run outside the recent list still links by prefix


def test_branches_page_without_run_branches_or_dagster():
    only_main = FakeRead(branches={"branches": [{"name": "main", "hash": "b425d7add21989e2"}]})
    assert "No run branch is kept" in client(only_main).get("/branches").text
    no_dagster = client(FakeRead(fail={"list_runs"})).get("/branches").text
    assert "Dagster did not answer," in no_dagster and 'id="run-a1b2c3d4"' in no_dagster
    assert "Nessie did not answer." in client(FakeRead(fail={"list_branches"})).get("/branches").text


def test_ingestion_page_shows_what_get_ingestion_status_reports():
    body = client().get("/ingestion").text
    for entity in INGESTION["entities"]:
        assert entity["topic"] in body and f'href="/datasets/bronze.{entity["entity"]}"' in body
    assert "novalake-ops" in body and "Running" in body
    assert "novalake_cdc" in body and "211.9 MB" in body and "0/1436B5E8" in body
    assert "15,200" in body and "15,164" in body and ">36<" in body.replace(" ", "")
    assert "2026-12-04 02:50:39.567816" in body
    assert "No topic yet" in body and "CSV file" in body
    assert body.index('aria-current="true">main') < body.index(">run-a1b2c3d4</a>")  # main first among the refs


def test_ingestion_page_reports_a_stopped_connector():
    body = client(FakeRead(ingestion=PAUSED)).get("/ingestion").text
    assert "Paused" in body and "Postgres changes are not captured" in body and "Inactive" in body
    assert "5.0 GB" in body


def test_ingestion_reads_offsets_on_a_branch_only_when_it_exists():
    read = FakeRead()
    body = client(read).get("/ingestion", params={"ref": "run-a1b2c3d4"}).text
    assert ("get_ingestion_status", "run-a1b2c3d4") in read.asked and "on <span class=\"id\">run-a1b2c3d4" in body
    response = client(read).get("/ingestion", params={"ref": "nope'; --"})
    assert response.status_code == 404 and ("get_ingestion_status", "nope'; --") not in read.asked


def test_ingestion_page_says_when_the_feed_cannot_be_read():
    body = client(FakeRead(fail={"get_ingestion_status"})).get("/ingestion").text
    assert "The change feed could not be read." in body


def test_home_links_the_run_and_the_sources_to_their_console_pages():
    from test_platform_console import FakeRead as HomeRead  # noqa: PLC0415

    body = TestClient(create_app(read=HomeRead(), check_services=lambda: [])).get("/panels/run").text
    assert 'href="/runs/1a2b3c4d-0000-0000-0000-000000000000"' in body
    assert 'href="/ingestion"' in body
    assert home.PIPELINE_JOB  # the home page still reads only pipeline runs



# --- Environments (ADR-024) -------------------------------------------------------------------------


def test_every_page_names_its_environment_and_production_is_the_default():
    body = client().get("/runs").text
    assert "Production" in body and 'id="env-select"' in body
    assert '<option value="dev"' in body and '<option value="main" selected>' in body


def test_choosing_an_environment_remembers_it_and_pages_read_it():
    read = FakeRead()
    browser = client(read)
    response = browser.get("/env", params={"env": "dev", "next": "/runs?job=novalake_pipeline&env=uat"},
                           follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/runs?job=novalake_pipeline"  # the page's own env is dropped
    assert "novalake_env=dev" in response.headers["set-cookie"]
    body = browser.get("/runs").text
    assert read.envs[-1] == "dev"
    assert "Not production" in body and "previews" in body
    browser.get("/runs", params={"env": "uat"})  # a link to another environment wins, and is remembered
    assert read.envs[-1] == "uat"
    browser.get("/runs")
    assert read.envs[-1] == "uat"


def test_unknown_environments_and_foreign_return_paths_fall_back_safely():
    read = FakeRead()
    browser = client(read)
    response = browser.get("/env", params={"env": "prod", "next": "https://evil.example/x"}, follow_redirects=False)
    assert response.headers["location"] == "/" and "novalake_env=main" in response.headers["set-cookie"]
    browser.get("/runs", params={"env": "feature/not-a-branch"})  # a feature needs its Nessie branch
    assert read.envs[-1] == "main"
    for target in ("//evil.example", "javascript:alert(1)", "runs"):
        assert environment.safe_next(target) == "/"


def test_ingestion_reads_the_environment_branch():
    read = FakeRead()
    client(read).get("/ingestion", params={"env": "dev"}, follow_redirects=False)
    assert ("get_ingestion_status", "dev") in read.asked



def test_environment_branches_are_not_mistaken_for_kept_runs():
    branches = {"branches": [
        {"name": "run-1a2b3c4d", "hash": "a", "changed_tables": []},
        {"name": "dev", "hash": "b", "environment": "dev", "kind": "environment"},
        {"name": "main", "hash": "c", "environment": "main", "kind": "environment"},
    ]}
    rows = operations.branch_rows(branches, [])
    assert [row.name for row in rows] == ["main", "dev", "run-1a2b3c4d"]
    assert rows[1].is_environment and not rows[1].run_prefix and not rows[0].is_environment
