"""The console's visual pass (ADR-024, Module 11 phase 6.4): history read tools, charts as data, a run's timeline,
lineage one step up and down, pages that update while a run runs, the command palette, and the dark theme."""

import html
import json
import re
import urllib.request

import pytest

from core.config import PROJECT_ROOT
from platform_console import charts

NOW = 1_800_000_000.0
HOUR = 3600.0
RUN = "abcdef12-0000-0000-0000-000000000000"


# --- Scales -------------------------------------------------------------------------------------------------------


def test_axes_start_at_zero_with_clean_ticks():
    assert charts.nice_scale(1156) == (1500.0, [0.0, 500.0, 1000.0, 1500.0])
    assert charts.nice_scale(3.7)[0] == 4.0
    assert charts.nice_scale(0) == (1.0, [0.0, 1.0])


def test_one_number_style_per_axis():
    assert charts.number(5000) == "5,000" and charts.number(12_000) == "12K" and charts.number(12_500) == "12.5K" and charts.number(3_400_000) == "3.4M"
    labels = [tick.label for tick in charts._y_ticks([0, 5000, 10000, 15000, 20000], 20000)]
    assert labels == ["0", "5K", "10K", "15K", "20K"]


def test_dates_on_an_axis_are_labelled_once():
    ticks = charts._x_ticks([0, 20, 40, 60, 80, 100], ["1 Dec", "1 Dec", "1 Dec", "2 Dec", "3 Dec", "3 Dec"])
    assert [tick.label for tick in ticks] == ["1 Dec", "2 Dec", "3 Dec"]


# --- A table's history ----------------------------------------------------------------------------------------------


def history(*entries, warn=26.0, fail=50.0):
    return {"table": "novalake.gold.daily_revenue", "environment": "main", "freshness_hours": {"warn_after": warn, "fail_after": fail},
            "entries": [{"time": time, "run_id": f"run{index:05d}" + "0" * 28, "run_status": "SUCCESS", "row_count": rows,
                         "published": published} for index, (time, rows, published) in enumerate(entries)]}


def test_row_counts_mark_runs_that_did_not_publish():
    chart = charts.row_counts(history((NOW, 1200, True), (NOW - HOUR, 1100, False), (NOW - 2 * HOUR, 1000, True)))
    assert [dot.hollow for dot in chart.dots] == [False, True, False]  # oldest to newest
    assert chart.keys == [("hollow", "A run that did not publish: its rows stayed on its branch")]
    assert [row[2:] for row in chart.table_rows] == [["1,000", "Yes"], ["1,100", "No"], ["1,200", "Yes"]]
    assert all(band.href.startswith("/runs/") for band in chart.bands) and chart.bands[1].value == "1,100 rows"
    assert not chart.legend  # one series: the title names it


def test_a_single_run_draws_no_line():
    assert charts.row_counts(history((NOW, 10, True))) is None


def test_publish_gaps_meet_the_contracts_freshness():
    chart = charts.publish_gaps(history((NOW - 85 * HOUR, 5, True), (NOW - 30 * HOUR, 5, True), (NOW - 29 * HOUR, 5, False)), NOW)
    assert [round(bar.height * chart.y_ticks[-1].position / 100) for bar in chart.bars]  # drawn
    assert [bar.mark for bar in chart.bars] == ["failed", "warning"]  # 55 h after the first, then 30 h since the last
    assert [(rule.state, rule.label) for rule in chart.rules] == [("warning", "Warns after 26 h"), ("failed", "Fails after 50 h")]
    assert ("rule-failed", "Fails after 50 h") in chart.keys and ("failed", "Past the contract's failure threshold") in chart.keys
    assert chart.table_rows[-1][1] == "now" and chart.x_ticks[-1].label == "Now"


def test_no_publish_no_freshness_chart():
    assert charts.publish_gaps(history((NOW, 5, False)), NOW) is None


# --- Runs -----------------------------------------------------------------------------------------------------------


def test_run_durations_mark_failed_runs_and_count_a_running_one_to_now():
    runs = [{"run_id": "b" * 36, "start_time": NOW - 60, "end_time": None, "status": "STARTED"},
            {"run_id": "a" * 36, "start_time": NOW - 600, "end_time": NOW - 300, "status": "FAILURE", "mark": "failed"}]
    chart = charts.run_durations(runs, NOW)
    assert [band.value for band in chart.bands] == ["5 min", "1 min"]  # oldest first
    assert [bar.mark for bar in chart.bars] == ["failed", ""] and chart.keys == [("failed", "Failed")]


def test_a_run_timeline_places_each_step_by_layer():
    timings = {"bronze_orders": {"status": "SUCCESS", "start": NOW, "end": NOW + 60},
               "silver_orders": {"status": "IN_PROGRESS", "start": NOW + 60, "end": None},
               "gold_daily_revenue": {"status": "NOT_STARTED", "start": None, "end": None}}
    layers = [("bronze", "Bronze", [("bronze_orders", "SUCCESS")]), ("silver", "Silver", [("silver_orders", "IN_PROGRESS")]),
              ("gold", "Gold", [("gold_daily_revenue", "NOT_STARTED")])]
    timeline = charts.run_timeline(timings, layers, NOW + 120)
    bronze, silver, gold = (layer.steps[0] for layer in timeline.layers)
    assert (bronze.left, round(bronze.width)) == (0, 50) and silver.left == 50 and round(silver.width) == 50
    assert gold.width == 0 and timeline.running and timeline.total == "2 min"
    assert charts.run_timeline({}, layers, NOW) is None


# --- Measures -------------------------------------------------------------------------------------------------------


def rows(*values):
    return [{"orders.order_date.month": period, "orders.currency": currency, "orders.revenue": value}
            for period, currency, value in values]


def label(value):
    return f"{value:,.2f}"


def test_a_measure_by_period_keeps_each_group_in_its_slot():
    data = rows(("2024-01", "USD", 10), ("2024-01", "EUR", 1), ("2024-02", "USD", 12), ("2024-02", "EUR", 2))
    chart, note = charts.measure_by_period(data, "orders.order_date.month", "orders.revenue", "orders.currency", str, label, "Revenue")
    assert note == "" and chart.legend == [(1, "USD"), (2, "EUR")]  # the largest group takes slot 1
    assert chart.bands[0].value == "10.00 USD; 1.00 EUR"


def test_a_measure_chart_says_why_it_is_not_drawn():
    one_period = rows(("2024-01", "USD", 10))
    assert charts.measure_by_period(one_period, "orders.order_date.month", "orders.revenue", "", str, label, "Revenue")[0] is None
    many = rows(*[(f"2024-0{month}", f"C{group}", 1) for month in (1, 2) for group in range(charts.MAX_SERIES + 1)])
    chart, note = charts.measure_by_period(many, "orders.order_date.month", "orders.revenue", "orders.currency", str, label, "Revenue")
    assert chart is None and "too many lines" in note


# --- Lineage --------------------------------------------------------------------------------------------------------


def test_the_lineage_graph_draws_an_edge_to_each_neighbor():
    graph = charts.lineage_graph("silver.orders", ["bronze.orders", "silver.customers"], [], ["gold.daily_revenue"])
    assert [node.y for node in graph.upstream] == [25.0, 75.0] and graph.downstream[0].y == 50.0
    assert len(graph.left_edges) == 2 and len(graph.right_edges) == 1 and graph.rows == 2
    assert graph.upstream[1].href == "/datasets/silver.customers" and graph.center.href == ""
    assert charts.lineage_graph("silver.orders", [], [], []) is None


def test_lineage_gives_the_neighbors_one_job_away():
    from platform_mcp.tools import PlatformTools

    def edge(origin, destination):
        return {"origin": origin, "destination": destination}

    ns = "novalake"
    graph = [
        {"inEdges": [edge(f"dataset:{ns}:bronze.orders", f"job:{ns}:silver_orders")]},
        {"inEdges": [edge(f"job:{ns}:silver_orders", f"dataset:{ns}:silver.orders")]},
        {"inEdges": [edge(f"dataset:{ns}:raw.orders", f"job:{ns}:bronze_orders"), edge(f"job:{ns}:bronze_orders", f"dataset:{ns}:bronze.orders")]},
        {"inEdges": [edge(f"dataset:{ns}:silver.orders", f"job:{ns}:gold"), edge(f"job:{ns}:gold", f"dataset:{ns}:gold.daily_revenue")]},
    ]

    class Marquez:
        def lineage(self, dataset, depth, namespace):
            return {"graph": graph}

    tools = PlatformTools.__new__(PlatformTools)
    tools.marquez = Marquez()
    result = tools.get_lineage("silver.orders")
    assert result["direct"] == {"upstream": ["bronze.orders"], "downstream": ["gold.daily_revenue"]}
    assert result["upstream"]["datasets"] == ["bronze.orders", "raw.orders"]  # everything reachable stays


# --- The history read tool ------------------------------------------------------------------------------------------


class Response:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps({"data": self.payload}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def materialization(run_id, ms, rows=None, partition=None):
    entries = [{"label": "row_count", "intValue": rows}] if rows is not None else []
    return {"timestamp": str(ms), "runId": run_id, "partition": partition, "metadataEntries": entries}


def test_table_history_keeps_the_environments_pipeline_runs_and_says_which_published():
    from core.contracts import load_contract
    from platform_mcp.clients import DagsterClient
    from platform_mcp.tools import PlatformTools

    answers = {
        ("gold", "daily_revenue"): [materialization("dev1", 3_000_000, 12, "dev"), materialization("main2", 2_000_000, 11, "main"),
                                    materialization("eval3", 1_500_000, 9), materialization("main1", 1_000_000, 10)],
        ("catalog", "publish"): [materialization("main2", 2_000_100)],
        ("catalog", "main"): [materialization("main1", 1_000_100)],
    }
    runs = [
        {"runId": "dev1", "jobName": "novalake_pipeline", "status": "SUCCESS", "tags": [{"key": "dagster/partition", "value": "dev"}]},
        {"runId": "main2", "jobName": "novalake_pipeline", "status": "SUCCESS", "tags": [{"key": "dagster/partition", "value": "main"}]},
        {"runId": "eval3", "jobName": "novalake_eval", "status": "SUCCESS", "tags": []},
        {"runId": "main1", "jobName": "novalake_pipeline", "status": "FAILURE", "tags": []},  # before environments: main
    ]

    def opener(request: urllib.request.Request):
        body = json.loads(request.data)
        if "Materializations" in body["query"]:
            path = tuple(body["variables"]["key"]["path"])
            return Response({"assetOrError": {"__typename": "Asset", "assetMaterializations": answers.get(path, [])}})
        return Response({"runsOrError": {"__typename": "Runs", "results": runs}})

    tools = PlatformTools.__new__(PlatformTools)
    tools.contract = load_contract()
    tools.dagster = DagsterClient("http://dagster/graphql", opener=opener)

    main = tools.get_table_history("gold.daily_revenue")
    assert [(entry["run_id"], entry["row_count"], entry["published"]) for entry in main["entries"]] == [
        ("main2", 11, True), ("main1", 10, True)]
    assert main["entries"][0]["time"] == 2000.0 and main["freshness_hours"]["warn_after"] > 0
    dev = tools.get_table_history("gold.daily_revenue", env="dev", limit=1)
    assert [entry["run_id"] for entry in dev["entries"]] == ["dev1"]


def test_a_runs_steps_carry_their_times():
    from platform_mcp.clients import DagsterClient

    run = {"__typename": "Run", "runId": RUN, "jobName": "novalake_pipeline", "status": "SUCCESS", "startTime": 1.0,
           "endTime": 9.0, "tags": [], "stepStats": [{"stepKey": "bronze_orders", "status": "SUCCESS", "startTime": 2.0, "endTime": 5.0}]}

    def opener(request):
        body = json.loads(request.data)
        if "runsOrError" in body["query"] and "Run(" not in body["query"]:
            return Response({"runsOrError": {"__typename": "Runs", "results": [{**run, "tags": []}]}})
        return Response({"runOrError": run, "logsForRun": {"__typename": "EventConnection", "events": []}})

    status = DagsterClient("http://dagster/graphql", opener=opener).run(RUN)
    assert status["step_timings"] == {"bronze_orders": {"status": "SUCCESS", "start": 2.0, "end": 5.0}}


# --- The console ----------------------------------------------------------------------------------------------------

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from platform_console.app import create_app  # noqa: E402

DATASETS = {"datasets": [{"name": "daily_revenue", "version": "1.0.0", "owner": "finance", "description": "Revenue per day.",
                          "tables": ["gold.daily_revenue"]},
                         {"name": "orders", "version": "2.1.0", "owner": "commerce", "description": "One row per order.",
                          "tables": ["bronze.orders", "silver.orders"]}]}


def run_entry(run_id, status="SUCCESS", start=NOW - 600, end=NOW - 300):
    return {"run_id": run_id, "job": "novalake_pipeline", "status": status, "start_time": start, "end_time": end,
            "tags": {}, "environment": "main"}


class FakeRead:
    def __init__(self, runs=None, status=None):
        self.runs = runs or [run_entry("b" * 36), run_entry("a" * 36, "FAILURE")]
        self.status = status

    def list_branches(self):
        return {"branches": [{"name": "main"}]}

    def list_datasets(self):
        return DATASETS

    def list_metrics(self):
        return {"measures": [{"name": "orders.revenue", "description": "Revenue."}]}

    def describe_dataset(self, name):
        return {"name": name, "kind": "data_product", "version": "1.0.0", "owner": "finance", "description": "",
                "columns": [], "key": [], "freshness_hours": {"warn_after": 26, "fail_after": 50},
                "tables": [{"table": "gold.daily_revenue", "checks": [], "reads": ["silver.orders"], "job": "gold_daily_revenue",
                            "script": "transformations/silver_to_gold/daily_revenue.py"}]}

    def list_runs(self, limit=10, job="", env=""):
        return {"runs": self.runs}

    def get_run_status(self, run_id):
        return self.status

    def get_table_history(self, table, env="main", limit=30):
        return history((NOW, 1156, True), (NOW - 30 * HOUR, 1150, False), (NOW - 60 * HOUR, 1140, True))

    def get_lineage(self, table, env="main"):
        return {"upstream": {"datasets": ["bronze.orders", "silver.orders"]}, "downstream": {"datasets": []},
                "direct": {"upstream": ["silver.orders"], "downstream": []}}


def client(read=None):
    return TestClient(create_app(read=read or FakeRead(), check_services=lambda: [], operator=object()))


def test_the_asset_history_panel_charts_rows_and_freshness():
    text = html.unescape(client().get("/panels/datasets/gold.daily_revenue/history").text)
    assert "Rows at each run" in text and "Hours between publishes" in text
    assert "Show as a table" in text and 'class="chart-band"' in text and 'data-value="1,156 rows"' in text
    assert "Warns after 26 h" in text and "Fails after 50 h" in text


def test_the_lineage_panel_draws_one_step_up_and_down():
    text = client().get("/panels/datasets/gold.daily_revenue/lineage").text
    assert 'class="graph"' in text and 'href="/datasets/silver.orders"' in text
    assert "bronze.orders" not in text.split("further up")[0].split('class="graph"')[1]  # two steps up: only counted
    assert "1 more table or file further up or down the flow" in text


def test_the_runs_page_charts_durations_and_updates_while_a_run_runs():
    idle = client().get("/runs").text
    assert "How long each run took" in idle and "hx-trigger=\"every" not in idle
    running = client(FakeRead(runs=[run_entry("c" * 36, "STARTED", end=None), run_entry("a" * 36)])).get("/runs").text
    assert 'hx-trigger="every 5s"' in running and 'hx-select=".runs-page"' in running


def pipeline_status(state):
    return {"run_id": RUN, "job": "novalake_pipeline", "status": state, "start_time": NOW - 120,
            "end_time": None if state == "STARTED" else NOW, "tags": {}, "environment": "main",
            "nessie_branch": "run-abcdef12", "nessie_branch_exists": True, "steps": {"bronze_orders": "SUCCESS", "silver_orders": "IN_PROGRESS"},
            "step_timings": {"bronze_orders": {"status": "SUCCESS", "start": NOW - 120, "end": NOW - 60},
                             "silver_orders": {"status": "IN_PROGRESS", "start": NOW - 60, "end": None}},
            "step_failures": [], "error_logs": [], "failed_checks": [], "warning_checks": [], "passed_check_count": 0,
            "materializations": []}


def test_a_run_page_shows_its_timeline_and_updates_until_the_run_ends():
    running = client(FakeRead(status=pipeline_status("STARTED"))).get(f"/runs/{RUN}").text
    assert "Steps over time" in running and "timeline-bar-in_progress" in running and 'hx-trigger="every 5s"' in running
    done = client(FakeRead(status=pipeline_status("SUCCESS"))).get(f"/runs/{RUN}").text
    assert "Steps over time" in done and "hx-trigger=\"every" not in done


def test_the_palette_finds_pages_tables_and_measures():
    text = client().get("/panels/palette?q=revenue").text
    assert 'href="/datasets/gold.daily_revenue"' in text and 'href="/metrics/orders.revenue"' in text
    assert 'href="/search?q=revenue"' in text
    pages = client().get("/panels/palette?q=").text
    assert 'href="/runs"' in pages and 'href="/sql"' in pages
    page = client().get("/").text
    assert 'id="palette"' in page and 'id="theme-toggle"' in page and "/static/js/console.js" in page


# --- The design system ----------------------------------------------------------------------------------------------

CSS = (PROJECT_ROOT / "platform_console/static/css/novalake.css").read_text(encoding="utf-8")


def block(selector):
    start = CSS.index(selector + " {")
    return CSS[start:CSS.index("}", start)]


def test_the_dark_theme_sets_its_own_steps_for_every_color_token():
    light = set(re.findall(r"(--[a-z0-9-]+):\s*#", block(":root")))
    dark = set(re.findall(r"(--[a-z0-9-]+):", block(':root[data-theme="dark"]')))
    unchanged = {"--deep-text", "--deep-soft", "--deep-link", "--deep-accent"}  # deep surfaces are dark in both themes
    assert light - dark == unchanged
    assert "@media (prefers-color-scheme: dark)" in CSS


def test_charts_use_eight_series_slots_and_no_dashed_grid():
    for slot in range(1, charts.MAX_SERIES + 1):
        assert f"--series-{slot}:" in block(":root") and f"--series-{slot}:" in block(':root[data-theme="dark"]')
    chart_css = CSS[CSS.index("/* --- Charts (phase 6.4)"):]
    assert "dashed" not in chart_css


def test_scripts_insert_page_values_as_text_only():
    script = (PROJECT_ROOT / "platform_console/static/js/console.js").read_text(encoding="utf-8")
    assert "innerHTML" not in script and "textContent" in script
