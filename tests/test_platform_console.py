"""Module 11 (ADR-023): the gateway, the console, its read tier, deep links, and health checks.

Nothing here needs a running service or Spark: pages run with fake read tools and fake health checks.
"""

import ast
import re
import time

import pytest

from core import config
from core.config import GATEWAY_ROUTES, PROJECT_ROOT
from platform_console import health, home, links
from platform_console.read_tier import READ_TOOLS, NotAReadTool, ReadTier

CONSOLE_DIR = PROJECT_ROOT / "platform_console"
CADDYFILE = PROJECT_ROOT / "infra" / "gateway" / "Caddyfile"
RUN_ID = "1a2b3c4d-0000-0000-0000-000000000000"


# --- Gateway and configuration ------------------------------------------------------------------


def test_caddyfile_serves_every_gateway_route_and_nothing_else():
    text = CADDYFILE.read_text(encoding="utf-8")
    sites = re.findall(r"^http://(?:([a-z]+)\.)?\{\$NOVALAKE_GATEWAY_DOMAIN:novalake\.localhost\} \{", text, re.M)
    assert sorted(sites) == sorted(GATEWAY_ROUTES.values())


def test_every_gateway_route_proxies_to_a_compose_service():
    compose = (PROJECT_ROOT / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
    upstreams = re.findall(r"import tool ([a-z-]+):\d+", CADDYFILE.read_text(encoding="utf-8"))
    assert len(upstreams) == len(GATEWAY_ROUTES)
    for service in upstreams:
        assert re.search(rf"^  {re.escape(service)}:(?:\s|$)", compose, re.M), f"{service} is not a Compose service"


def test_gateway_urls_add_the_port_only_when_it_is_not_80(monkeypatch):
    assert config.gateway_host("console") == "novalake.localhost"
    assert config.gateway_host("dagster") == "dagster.novalake.localhost"
    monkeypatch.setattr(config, "GATEWAY_PORT", 80)
    assert config.gateway_url("bi", "/x") == "http://bi.novalake.localhost/x"
    monkeypatch.setattr(config, "GATEWAY_PORT", 8080)
    assert config.gateway_url("bi", "/x") == "http://bi.novalake.localhost:8080/x"


# --- Deep links ---------------------------------------------------------------------------------


def test_deep_links_use_the_formats_confirmed_in_the_spike():
    assert links.tool("dagster") == "http://dagster.novalake.localhost/"
    assert links.dagster_asset("silver.orders") == "http://dagster.novalake.localhost/assets/silver/orders"
    assert links.dagster_asset("novalake.gold.daily_revenue", "checks") == (
        "http://dagster.novalake.localhost/assets/gold/daily_revenue?view=checks"
    )
    assert links.dagster_run(RUN_ID) == f"http://dagster.novalake.localhost/runs/{RUN_ID}"
    assert links.marquez_dataset("silver.orders") == (
        "http://lineage.novalake.localhost/lineage/dataset/novalake/silver.orders"
    )
    assert links.marquez_job("novalake_pipeline.silver_orders") == (
        "http://lineage.novalake.localhost/lineage/job/novalake/novalake_pipeline.silver_orders"
    )
    assert links.superset_dashboard("novalake-sales") == (
        "http://bi.novalake.localhost/superset/dashboard/novalake-sales/"
    )
    assert links.nessie_tree("main", "gold") == "http://catalog.novalake.localhost/tree/main/gold"
    assert links.nessie_table("gold.daily_revenue", "run-1a2b") == (
        "http://catalog.novalake.localhost/content/run-1a2b/gold/daily_revenue"
    )
    assert links.nessie_commits() == "http://catalog.novalake.localhost/commits/main/"


def test_minio_links_come_from_the_catalog_location():
    location = "s3://novalake/warehouse/gold/daily_revenue_0f1e2d3c"
    assert links.minio_location(location) == (
        "http://storage.novalake.localhost/browser/novalake/warehouse%2Fgold%2Fdaily_revenue_0f1e2d3c%2F"
    )
    assert links.minio_location("s3a://novalake") == "http://storage.novalake.localhost/browser/novalake"
    with pytest.raises(ValueError):
        links.minio_location("/local/path")


@pytest.mark.parametrize("table", ["orders", "a.b.c", "silver.", ".orders"])
def test_links_refuse_names_that_are_not_layer_and_table(table):
    with pytest.raises(ValueError):
        links.dagster_asset(table)


def test_every_tool_link_is_a_gateway_route():
    for route, _name, _role in links.TOOLS:
        assert route in GATEWAY_ROUTES
    assert {route for route, *_ in links.TOOLS} == set(GATEWAY_ROUTES) - {"console"}


# --- Read tier ----------------------------------------------------------------------------------


class FakeTools:
    def list_datasets(self):
        return {"datasets": []}

    def launch_run(self):  # a writer the console must never reach
        raise AssertionError("reached a writer")


@pytest.mark.parametrize("name", ["launch_run", "dagster", "nessie", "merge", "_private"])
def test_read_tier_refuses_everything_but_the_read_tools(name):
    tier = ReadTier(FakeTools)
    with pytest.raises(AttributeError):
        getattr(tier, name)


def test_read_tier_builds_the_tools_once():
    built = []

    def factory():
        built.append(1)
        return FakeTools()

    tier = ReadTier(factory)
    assert tier.list_datasets() == {"datasets": []}
    assert tier.list_datasets() == {"datasets": []}
    assert len(built) == 1
    with pytest.raises(NotAReadTool):
        tier.launch_run()


def _function_names(tree: ast.AST) -> set:
    return {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}


def test_read_tools_are_the_tools_the_mcp_server_registers():
    server = ast.parse((PROJECT_ROOT / "platform_mcp" / "server.py").read_text(encoding="utf-8"))
    build = next(n for n in ast.walk(server) if isinstance(n, ast.FunctionDef) and n.name == "build_server")
    registered = {n.name for n in build.body if isinstance(n, ast.FunctionDef)}
    assert READ_TOOLS == registered
    tools = ast.parse((PROJECT_ROOT / "platform_mcp" / "tools.py").read_text(encoding="utf-8"))
    assert READ_TOOLS <= _function_names(tools)


WRITERS = ("platform_agent", "core.catalog", "core.jobs", "core.spark", "core.cdc", "ingestion", "transformations")


def test_console_imports_no_writer():
    """The console reads through the read tier only: no module that writes tables, branches, runs, or files. Its
    one way to change the platform is operate.py, which asks Dagster for a novalake_ops run (ADR-024)."""
    for path in CONSOLE_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert not name.startswith(WRITERS), f"{path.name} imports {name}"
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"launch_run", "merge", "delete_branch"}, f"{path.name} uses {node.attr}"
            if isinstance(node, ast.Name) and node.id == "LAUNCH_MUTATION":
                assert path.name == "operate.py", f"{path.name} launches runs: only operate.py may"


def test_the_operate_tier_names_no_job_but_novalake_ops():
    source = (CONSOLE_DIR / "operate.py").read_text(encoding="utf-8")
    assert "novalake_pipeline" not in source and "novalake_eval" not in source
    assert '"jobName": actions.OPS_JOB' in source


# --- Home page facts ----------------------------------------------------------------------------

NOW = 1_000_000.0


def run_status(**overrides):
    status = {
        "run_id": RUN_ID,
        "status": "SUCCESS",
        "start_time": NOW - 900,
        "end_time": NOW - 300,
        "steps": {"bronze_orders": "SUCCESS", "silver_orders": "SUCCESS", "catalog__publish": "SUCCESS",
                  "semantic__reconciliation": "SUCCESS"},
        "materializations": [{"asset": "bronze/orders"}, {"asset": "silver/orders"}, {"asset": "gold/daily_revenue"}],
        "failed_checks": [],
        "warning_checks": [],
        "step_failures": [],
    }
    status.update(overrides)
    return status


def test_ago_uses_whole_units():
    assert home.ago(1) == "1 second"
    assert home.ago(59) == "59 seconds"
    assert home.ago(300) == "5 minutes"
    assert home.ago(7200) == "2 hours"
    assert home.ago(86400) == "1 day"
    assert home.ago(-5) == "0 seconds"


def env_health(freshness="fresh", age_seconds=300, problems=(), fail_after=50.0):
    """``get_environment_health`` as the home page reads it (Module 12, ADR-025)."""
    return {"freshness": freshness, "last_publish": {"time": NOW - age_seconds, "run_id": RUN_ID},
            "freshness_hours": {"warn_after": 26.0, "fail_after": fail_after}, "problems": list(problems)}


def test_a_published_run_says_main_is_up_to_date():
    summary = home.summarize_run(run_status(), now=NOW, health=env_health())
    assert summary.published and summary.reconciled is True
    assert summary.headline == "main is up to date, published 5 minutes ago."
    assert summary.freshness_state == "ok"
    layers = {layer.key: layer for layer in summary.layers}
    assert [layers[k].tables_written for k in ("bronze", "silver", "gold", "model")] == [1, 1, 1, 0]
    assert layers["gold"].state == "ok" and layers["model"].state == "idle"
    assert summary.dagster_url == links.dagster_run(RUN_ID)


def test_a_failed_run_names_its_blocking_checks_and_links_them():
    status = run_status(
        status="FAILURE",
        steps={"silver_orders": "SUCCESS", "catalog__publish": "SKIPPED"},
        failed_checks=[{"asset": "silver/orders", "check": "unique_order_id", "severity": "ERROR"}],
        warning_checks=[{"asset": "silver/customers", "check": "rejection_rate_below_threshold", "severity": "WARN"}],
    )
    summary = home.summarize_run(status, now=NOW)
    assert not summary.published
    assert summary.headline == "The last run did not publish. It ended 5 minutes ago."
    assert summary.detail.startswith("Because 1 blocking check failed, main still holds")
    silver = next(layer for layer in summary.layers if layer.key == "silver")
    assert silver.state == "failed"
    check = summary.failed_checks[0]
    assert check.table == "silver.orders"
    assert check.dagster_url == links.dagster_asset("silver.orders", "checks")
    assert check.lineage_url == links.marquez_dataset("silver.orders")


def test_a_failed_step_fails_its_layer():
    status = run_status(
        status="FAILURE",
        steps={"gold_daily_revenue": "FAILURE"},
        step_failures=[{"step": "gold_daily_revenue", "error": "AnalysisException: boom\nTraceback"}],
    )
    summary = home.summarize_run(status, now=NOW)
    gold = next(layer for layer in summary.layers if layer.key == "gold")
    assert gold.state == "failed" and gold.failed_steps == 1
    assert "1 step failed" in summary.detail


def test_a_running_run_says_so():
    summary = home.summarize_run(run_status(status="STARTED", end_time=None, steps={}), now=NOW)
    assert summary.running and not summary.published
    assert summary.headline == "A pipeline run is in progress."


def test_a_reconciliation_failure_after_publish_is_reported():
    steps = {"catalog__publish": "SUCCESS", "semantic__reconciliation": "FAILURE"}
    summary = home.summarize_run(run_status(steps=steps), now=NOW)
    assert summary.published and summary.reconciled is False
    assert "do not match Gold" in summary.detail


def test_sources_state_follows_the_connector_and_its_lag():
    assert home.summarize_sources({"connector": {"state": "RUNNING"}, "total_lag_events": 0}).state == "ok"
    assert home.summarize_sources({"connector": {"state": "RUNNING"}, "total_lag_events": 12}).state == "warning"
    paused = home.summarize_sources({"connector": {"state": "PAUSED"}, "total_lag_events": None})
    assert paused.state == "failed" and paused.connector_state == "PAUSED"


# --- Health checks ------------------------------------------------------------------------------


def test_a_service_is_up_when_it_answers_below_500():
    service = health.Service("x", "X", "Role", "http://x/health")
    assert health.check_service(service, lambda url, headers, timeout: 200).up
    assert health.check_service(service, lambda url, headers, timeout: 302).up  # a login redirect
    assert health.check_service(service, lambda url, headers, timeout: 401).up
    down = health.check_service(service, lambda url, headers, timeout: 503)
    assert not down.up and down.state == "down" and down.detail == "HTTP 503"


def test_an_optional_service_that_does_not_answer_is_off_not_down():
    def refuse(url, headers, timeout):
        raise ConnectionRefusedError("refused")

    statuses = health.check_services(health.SERVICES, refuse)
    states = {status.key: status.state for status in statuses}
    assert states["lab"] == "off"
    assert all(state == "down" for key, state in states.items() if key != "lab")
    assert [status.key for status in statuses] == [service.key for service in health.SERVICES]


def test_routes_are_checked_through_the_gateway_by_host_name(capsys):
    seen = {}

    def gateway(url, headers, timeout):
        seen[headers["Host"]] = url
        return 502 if headers["Host"].startswith("lab.") else 200

    statuses = health.check_routes(gateway)
    assert set(seen) == {config.gateway_host(route) for route in GATEWAY_ROUTES}
    assert set(seen.values()) == {config.GATEWAY_INTERNAL_URL + "/"}
    assert health.report(statuses)  # the lab route is optional
    assert "OFF: lab.novalake.localhost" in capsys.readouterr().out


def test_health_report_fails_when_a_required_route_fails():
    statuses = health.check_routes(lambda url, headers, timeout: 502)
    assert not health.report(statuses)


# --- Pages and panels ---------------------------------------------------------------------------

starlette = pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from platform_console.app import create_app  # noqa: E402

DATASETS = {
    "datasets": [
        {"name": "orders", "version": "2.1.0", "owner": "commerce", "description": "One row per order.",
         "tables": ["silver.orders", "quarantine.orders"]},
        {"name": "daily_revenue", "version": "1.0.0", "owner": "finance", "description": "Revenue per day.",
         "tables": ["gold.daily_revenue"]},
    ]
}
MEASURES = {"measures": [{"name": "orders.revenue", "version": "1.0.0", "owner": "finance",
                          "description": "Revenue of delivered orders."}]}


class FakeRead:
    def __init__(self, runs=None, status=None, ingestion=None, fail=None):
        self.runs = runs if runs is not None else [{"run_id": RUN_ID}]
        self.status = status or run_status()
        self.ingestion = ingestion or {"connector": {"state": "RUNNING"}, "total_lag_events": 0}
        self.fail = fail or set()

    def _maybe_fail(self, name):
        if name in self.fail:
            raise ConnectionError(f"{name} unreachable")

    def list_runs(self, limit=10, job="", env="main"):
        self._maybe_fail("list_runs")
        assert job == home.PIPELINE_JOB
        return {"runs": self.runs[:limit]}

    def get_run_status(self, run_id):
        return self.status

    def get_ingestion_status(self, ref="main"):
        self._maybe_fail("get_ingestion_status")
        return self.ingestion

    def get_environment_health(self, env="main"):
        self._maybe_fail("get_environment_health")
        problems = [{"kind": "schedule_stopped", "severity": "warn", "message": "The scheduled refresh is stopped."}]
        return {"freshness": "fresh", "last_publish": {"time": time.time() - 600, "run_id": RUN_ID},
                "freshness_hours": {"warn_after": 26.0, "fail_after": 50.0}, "problems": problems}

    def list_datasets(self):
        self._maybe_fail("list_datasets")
        return DATASETS

    def list_metrics(self):
        return MEASURES


def statuses():
    return [
        health.Status("dagster", "Dagster", "Orchestration", True, False, 12, "HTTP 200", "dagster"),
        health.Status("cube", "Cube", "Governed measures", False, False, 3000, "TimeoutError", None),
        health.Status("lab", "JupyterLab", "Notebooks", False, True, 5, "refused", "lab"),
    ]


def client(read=None, check=statuses):
    return TestClient(create_app(read=read or FakeRead(), check_services=check))


def test_home_page_is_a_shell_whose_panels_load_on_their_own():
    response = client().get("/")
    assert response.status_code == 200
    body = response.text
    assert 'hx-get="/panels/run"' in body and 'hx-get="/panels/services"' in body
    for route, name, _role in links.TOOLS:
        assert links.tool(route) in body and name in body
    assert 'aria-current="page"' in body


def test_run_panel_shows_each_layer_and_the_publish():
    body = client().get("/panels/run").text
    assert "main is up to date, published" in body
    for name in ("Sources", "Bronze", "Silver", "Gold", "Model"):
        assert name in body
    assert "Published by this run, measures match Gold" in body
    assert links.dagster_run(RUN_ID) in body
    assert links.nessie_commits("main") in body


def test_run_panel_lists_failed_checks_with_their_links():
    status = run_status(
        status="FAILURE", steps={"catalog__publish": "SKIPPED"},
        failed_checks=[{"asset": "silver/orders", "check": "unique_order_id", "severity": "ERROR"}],
    )
    body = client(FakeRead(status=status)).get("/panels/run").text
    assert "Not published" in body and "unique_order_id" in body and "Blocks publishing" in body
    assert links.dagster_asset("silver.orders", "checks") in body


def test_run_panel_without_runs_says_how_to_start_one():
    body = client(FakeRead(runs=[])).get("/panels/run").text
    assert "No pipeline run yet." in body


def test_run_panel_lists_what_else_needs_attention():
    body = client().get("/panels/run").text
    assert "The scheduled refresh is stopped." in body and 'class="health-problems"' in body


def test_run_panel_without_health_says_when_not_whether():
    body = client(FakeRead(fail={"get_environment_health"})).get("/panels/run").text
    assert "main was published" in body and "up to date" not in body


def test_run_panel_says_which_service_failed():
    body = client(FakeRead(fail={"list_runs"})).get("/panels/run").text
    assert "Dagster did not answer." in body and "list_runs unreachable" in body


def test_run_panel_still_shows_the_run_when_the_change_feed_is_down():
    body = client(FakeRead(fail={"get_ingestion_status"})).get("/panels/run").text
    assert "main is up to date" in body and "Not capturing" in body


def test_services_panel_shows_state_as_shape_and_word():
    body = client().get("/panels/services").text
    assert "Up" in body and "Down" in body and "Not started" in body
    assert "Cube is not answering." in body
    assert links.tool("dagster") in body
    assert body.count('class="state-mark"') == 3


def test_services_panel_reports_its_own_failure():
    def broken():
        raise RuntimeError("no network")

    body = client(check=broken).get("/panels/services").text
    assert "Service health did not answer." in body


def test_search_finds_tables_and_measures_with_their_links():
    body = client().get("/search", params={"q": "revenue"}).text
    assert "2 results for" in body
    assert links.dagster_asset("gold.daily_revenue") in body
    assert links.marquez_dataset("gold.daily_revenue") in body
    assert links.nessie_table("gold.daily_revenue") in body
    assert "orders.revenue" in body


def test_search_without_a_query_or_a_match_explains_itself():
    assert "Type a table" in client().get("/search").text
    assert "0 results for" in client().get("/search", params={"q": "zzz"}).text
    failing = client(FakeRead(fail={"list_datasets"})).get("/search", params={"q": "x"}).text
    assert "The search could not read the platform." in failing


def test_unknown_pages_get_a_404_page():
    response = client().get("/nope")
    assert response.status_code == 404
    assert "This page does not exist." in response.text


def test_static_files_and_healthz_are_served():
    c = client()
    assert c.get("/healthz").text == "ok"
    assert c.get("/static/css/novalake.css").status_code == 200
    assert c.get("/static/js/htmx.min.js").status_code == 200
    assert c.get("/static/img/mark.svg").status_code == 200


def test_static_files_are_linked_with_their_contents_version(tmp_path, monkeypatch):
    from platform_console import app as console_app

    url = console_app.static_url("css/novalake.css")
    assert url.startswith("/static/css/novalake.css?v=") and len(url.rsplit("=", 1)[1]) == 12
    assert f'href="{url}"' in client().get("/").text
    monkeypatch.setattr(console_app, "PACKAGE_DIR", tmp_path)
    (tmp_path / "static").mkdir()
    style = tmp_path / "static" / "a.css"
    style.write_text("a {}", encoding="utf-8")
    first = console_app.static_url("a.css")
    style.write_text("a { color: red }", encoding="utf-8")
    import os
    os.utime(style, (style.stat().st_atime, style.stat().st_mtime + 5))
    assert console_app.static_url("a.css") != first  # a changed file gets a new address
    assert console_app.static_url("missing.css") == "/static/missing.css"


def test_every_template_and_static_file_is_part_of_the_console():
    assert (CONSOLE_DIR / "static" / "fonts" / "OFL.txt").is_file()
    for template in (CONSOLE_DIR / "templates").rglob("*.html"):
        assert template.read_text(encoding="utf-8").strip(), f"{template.name} is empty"


def test_runs_from_before_environments_count_as_published():
    # ADR-024 renamed the publish step (catalog__main -> catalog__publish); older runs keep their step name.
    assert home.was_published({"catalog__main": "SUCCESS"})
    assert home.was_published({"catalog__publish": "SUCCESS"})
    assert not home.was_published({"catalog__publish": "SKIPPED"})



def test_the_run_summary_names_the_environment_branch():
    assert home.summarize_run(run_status(), now=NOW, branch="dev").headline == "dev was published 5 minutes ago."


def test_without_health_the_home_page_never_says_up_to_date():
    # ADR-025: publishing in the last run says nothing about the age of the data now.
    summary = home.summarize_run(run_status(), now=NOW)
    assert summary.headline == "main was published 5 minutes ago." and summary.freshness_state == "idle"


def test_old_data_is_called_out_of_date_whatever_the_last_run_did():
    stale = env_health("stale", age_seconds=4 * 86400, problems=[{"kind": "stale", "severity": "fail", "message": "x"}])
    summary = home.summarize_run(run_status(), now=NOW, health=stale)
    assert summary.headline == "main is out of date: published 4 days ago, the limit is 50 hours."
    assert summary.freshness_state == "failed" and summary.problems == []  # the headline already says it


def test_data_past_the_warning_limit_is_due_for_a_refresh():
    summary = home.summarize_run(run_status(), now=NOW, health=env_health("due", age_seconds=30 * 3600))
    assert summary.headline == "main is due for a refresh: published 30 hours ago." and summary.freshness_state == "warning"


def test_a_failed_run_over_a_fresh_publish_says_how_old_the_data_is():
    failed = run_status(status="FAILURE", steps={"catalog__publish": "SKIPPED"})
    summary = home.summarize_run(failed, now=NOW, health=env_health(age_seconds=20 * 3600))
    assert summary.headline == "The last run did not publish. main holds data from 20 hours ago."
    stale = home.summarize_run(failed, now=NOW, health=env_health("stale", age_seconds=60 * 3600))
    assert stale.headline.startswith("main is out of date") and stale.detail.startswith("The last run did not publish either.")


def test_environments_without_a_schedule_say_their_age_only():
    summary = home.summarize_run(run_status(), now=NOW, branch="dev", health=env_health("unscheduled", 9 * 86400))
    assert summary.headline == "dev was published 9 days ago." and "when someone runs its pipeline" in summary.detail


def test_other_problems_are_listed_under_the_headline():
    problems = [{"kind": "due", "severity": "warn", "message": "due"},
                {"kind": "schedule_stopped", "severity": "warn", "message": "The scheduled refresh is stopped."}]
    summary = home.summarize_run(run_status(), now=NOW, health=env_health(problems=problems))
    assert [p["kind"] for p in summary.problems] == ["schedule_stopped"]


def test_ages_read_in_hours_next_to_the_contract_limits():
    assert home.age(30 * 3600) == "30 hours" and home.age(3600) == "1 hour"
    assert home.age(80 * 3600) == "3 days" and home.age(300) == "5 minutes"
