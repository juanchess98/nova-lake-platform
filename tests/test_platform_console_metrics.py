"""Module 11 phase 4 (ADR-023): the metrics and governance pages.

Measures and values come from canned read-tool answers shaped like the live ones (no Cube, no service). The
dashboards, the reconciliation, and the framework are the repository's own files, so a drift between them and
the pages fails here.
"""

import pytest

from core import governance as framework_data
from core import semantic
from platform_console import governance, links, metrics

LISTING = {
    "ref": "main",
    "measures": [
        {"name": "customers.customer_count", "description": "Number of customers.", "type": "count",
         "owner": "team:novalake-platform", "version": "1.0.0", "also_in_views": []},
        {"name": "orders.revenue", "type": "sum", "owner": "team:novalake-platform", "version": "1.0.0",
         "description": "Sum of total_amount of completed orders, in the order currency (never converted).",
         "also_in_views": ["sales.revenue"]},
        {"name": "orders.order_count", "description": "Number of completed orders.", "type": "count",
         "owner": "team:novalake-platform", "version": "1.0.0", "also_in_views": ["sales.order_count"]},
        {"name": "order_items.units_sold", "description": "Units on lines of completed orders.", "type": "sum",
         "owner": "team:novalake-platform", "version": "1.0.0", "also_in_views": ["product_sales.units_sold"]},
        {"name": "payments.payment_success_rate", "description": "Paid attempts divided by all attempts (0 to 1).",
         "type": "number", "owner": "team:novalake-platform", "version": "1.0.0",
         "also_in_views": ["payment_attempts.payment_success_rate"]},
        {"name": "shipments.avg_delivery_hours", "type": "avg", "owner": "team:novalake-platform", "version": "1.0.0",
         "description": "Average hours from shipment to delivery, over shipments with a delivery time.",
         "also_in_views": ["shipment_operations.avg_delivery_hours"]},
    ],
    "dimensions": {
        "customers": [{"name": "customers.customer_id", "type": "string"}, {"name": "customers.country", "type": "string"},
                      {"name": "customers.signup_date", "type": "time"}],
        "orders": [{"name": "orders.order_id", "type": "string"}, {"name": "orders.order_date", "type": "time"},
                   {"name": "orders.order_status", "type": "string"}, {"name": "orders.currency", "type": "string"}],
        "dates": [{"name": "dates.year", "type": "number"}],
        "order_items": [{"name": "order_items.quantity", "type": "number"}],
        "payments": [{"name": "payments.payment_date", "type": "time"}, {"name": "payments.payment_method", "type": "string"}],
        "shipments": [{"name": "shipments.carrier", "type": "string"}, {"name": "shipments.shipment_date", "type": "time"}],
    },
    "joins": {"customers": [], "dates": [], "orders": ["customers", "dates"], "order_items": ["orders", "dates"],
              "payments": ["orders", "dates"], "shipments": ["orders", "dates"]},
    "views": [],
    "time_granularities": ["day", "week", "month", "quarter", "year"],
    "filter_operators": ["equals"],
}


def answer(rows, query=None, truncated=False):
    return {"ref": "main", "query": query or {}, "rows": rows, "truncated": truncated, "measures": {}}


def measure(name, uses=None):
    return metrics.find(metrics.measures(LISTING, uses or {}, metrics.reconciled_columns()), name)


# --- Dashboards and reconciliation, from the repository -----------------------------------------------------


def test_dashboard_tiles_are_traced_to_the_view_members_they_use():
    uses = metrics.dashboard_uses()
    sales = {use.title: [(tile.name, tile.kind) for tile in use.tiles] for use in uses["sales.revenue"]}
    assert sales == {"NovaLake - Sales": [("Revenue", "number"), ("Revenue by month", "line"), ("Revenue by country", "bars")]}
    top = [tile.name for use in uses["product_sales.order_count"] for tile in use.tiles]
    assert top == ["Top 10 products by revenue"]  # a table tile counts every metric it shows


def test_every_traced_member_is_a_governed_measure_and_every_chart_is_traced():
    model, views = semantic.load_semantic_model(), semantic.load_views()
    aliases = {alias for cube in model.values() for name in cube.measures for alias in semantic.measure_aliases(views, cube.name, name)}
    uses = metrics.dashboard_uses()
    assert set(uses) <= aliases
    traced = {tile.name for member_uses in uses.values() for use in member_uses for tile in use.tiles}
    charts = {chart["slice_name"] for chart in metrics._load(metrics.BUNDLE_DIR, "charts")}
    assert traced == charts


def test_a_new_export_of_the_dashboards_is_read_on_the_next_page(tmp_path):
    import os
    import shutil

    bundle = tmp_path / "dashboards"
    shutil.copytree(metrics.BUNDLE_DIR, bundle)
    assert metrics.dashboard_uses(bundle) == metrics.dashboard_uses(bundle)
    sales = bundle / "dashboards" / "NovaLake_-_Sales.yaml"
    sales.write_text(sales.read_text(encoding="utf-8").replace("dashboard_title: NovaLake - Sales", "dashboard_title: Sales v2"),
                     encoding="utf-8")
    os.utime(sales, ns=(sales.stat().st_atime_ns, sales.stat().st_mtime_ns + 1_000_000_000))
    assert [use.title for use in metrics.dashboard_uses(bundle)["sales.revenue"]] == ["Sales v2"]


def test_reconciled_columns_name_the_gold_column_each_measure_reproduces():
    reconciled = metrics.reconciled_columns()
    assert metrics.Reconciled("daily_revenue", "daily_revenue") in reconciled["orders.revenue"]
    assert metrics.Reconciled("daily_revenue", "daily_revenue").table == "gold.daily_revenue"
    assert "orders.currency" not in reconciled  # key columns are dimensions, not measures
    assert all(member_reconciled for member_reconciled in reconciled.values())


# --- Measures --------------------------------------------------------------------------------------------------


def test_measures_carry_their_dashboards_gold_columns_and_views():
    uses = {"sales.revenue": [metrics.DashboardUse("novalake-sales", "NovaLake - Sales", (metrics.Tile("Revenue", "number"),))]}
    items = metrics.measures(LISTING, uses, metrics.reconciled_columns())
    revenue = metrics.find(items, "orders.revenue")
    assert [use.slug for use in revenue.dashboards] == ["novalake-sales"]
    assert revenue.dashboards[0].url == links.superset_dashboard("novalake-sales")
    assert revenue.reconciled and revenue.views == ["sales.revenue"] and revenue.url == "/metrics/orders.revenue"
    assert (revenue.cube, revenue.member, revenue.is_money, revenue.is_rate) == ("orders", "revenue", True, False)
    assert metrics.find(items, "customers.customer_count").dashboards == []
    assert [cube for cube, _ in metrics.by_cube(items)][0] == "orders"  # cubes with dashboards first
    with pytest.raises(metrics.UnknownMeasure):
        metrics.find(items, "orders.profit")


def test_a_measure_can_use_its_cubes_and_its_joins_members_but_not_identifiers():
    dimensions, times = metrics.members_for(LISTING, "orders")
    assert [member.name for member in dimensions] == [
        "orders.order_status", "orders.currency", "customers.country", "dates.year"]
    assert [member.name for member in times] == ["orders.order_date", "customers.signup_date"]
    assert dimensions[2].label == "country (customers)"


def test_the_form_is_checked_against_the_measure():
    revenue = measure("orders.revenue")
    form = metrics.parse_form({"by": "customers.country", "limit": "10"}, LISTING, revenue)
    assert (form.by, form.time, form.limit) == ("customers.country", "", 10)
    assert form.query_string() == "?by=customers.country&limit=10"
    trend = metrics.parse_form({"grain": "month", "from": "2024-01-01"}, LISTING, revenue)
    assert (trend.time, trend.grain, trend.start) == ("orders.order_date", "month", "2024-01-01")  # first date
    assert metrics.parse_form({"time": "orders.order_date"}, LISTING, revenue).time == ""  # unused without dates
    bad = [{"by": "orders.order_id"}, {"by": "payments.payment_method"}, {"time": "orders.order_status", "grain": "day"},
           {"grain": "hour"}, {"from": "01/02/2024"}, {"from": "2024-02-01", "to": "2024-01-01"}, {"limit": "0"},
           {"limit": "101"}, {"limit": "many"}]
    for params in bad:
        with pytest.raises(metrics.BadQuery):
            metrics.parse_form(params, LISTING, revenue)
    with pytest.raises(metrics.BadQuery, match="no date"):
        metrics.parse_form({"grain": "day"}, {**LISTING, "dimensions": {**LISTING["dimensions"], "customers": []}},
                           measure("customers.customer_count"))


def test_tool_arguments_order_groups_by_value_and_periods_by_time():
    revenue = measure("orders.revenue")
    assert metrics.tool_arguments(revenue, metrics.QueryForm()) == {"measures": ["orders.revenue"], "limit": 25}
    grouped = metrics.tool_arguments(revenue, metrics.QueryForm(by="customers.country", limit=5))
    assert grouped["dimensions"] == ["customers.country"] and grouped["order"] == {"orders.revenue": "desc"}
    trend = metrics.tool_arguments(revenue, metrics.QueryForm(time="orders.order_date", grain="month", end="2024-06-30"))
    assert trend["time_range"] == {"dimension": "orders.order_date", "date_range": ["1900-01-01", "2024-06-30"],
                                   "granularity": "month"}
    assert trend["order"] == {"orders.order_date": "asc"}
    call = metrics.tool_call(grouped)
    assert call.splitlines()[0] == "query_metric(" and call.index("measures=") < call.index("dimensions=")


@pytest.mark.parametrize("name, value, text", [
    ("orders.revenue", 22334347.96, "22,334,347.96"),
    ("orders.revenue", "1500", "1,500.00"),
    ("orders.order_count", 11806.0, "11,806"),
    ("order_items.units_sold", 82497.0, "82,497"),
    ("payments.payment_success_rate", 0.7437263, "74.4%"),
    ("shipments.avg_delivery_hours", 114.85458, "114.85"),
    ("orders.revenue", None, "No value"),
])
def test_values_read_as_counts_rates_or_amounts(name, value, text):
    assert metrics.format_value(value, measure(name)) == text


@pytest.mark.parametrize("grain, text", [
    ("day", "2024-03-05"), ("week", "2024-03-05"), ("month", "2024-03"), ("quarter", "2024 Q1"), ("year", "2024")])
def test_periods_read_as_the_period(grain, text):
    assert metrics.format_period("2024-03-05T00:00:00.000", grain) == text


def test_answers_are_a_total_or_a_table_and_say_when_currencies_add_up():
    revenue = measure("orders.revenue")
    total = metrics.summarize_answer(answer([{"orders.revenue": 10.5}]), revenue, metrics.QueryForm(), LISTING)
    assert total.total == "10.50" and total.rows == [] and total.adds_currencies
    form = metrics.QueryForm(by="customers.country", time="orders.order_date", grain="month")
    rows = [{"orders.order_date.month": "2024-01-01T00:00:00.000", "orders.order_date": "2024-01-01T00:00:00.000",
             "customers.country": None, "orders.revenue": 3.0}]
    table = metrics.summarize_answer(answer(rows, truncated=True), revenue, form, LISTING)
    assert table.total is None and table.truncated
    assert table.columns == ["order date by month", "country (customers)", "revenue"]
    assert table.rows == [["2024-01", "(empty)", "3.00"]]
    by_currency = metrics.summarize_answer(answer([]), revenue, metrics.QueryForm(by="orders.currency"), LISTING)
    assert not by_currency.adds_currencies and by_currency.rows == []
    hours = metrics.summarize_answer(answer([{"shipments.avg_delivery_hours": 1.0}]), measure("shipments.avg_delivery_hours"),
                                     metrics.QueryForm(), LISTING)
    assert not hours.adds_currencies  # an average of hours is not money


# --- Governance -------------------------------------------------------------------------------------------------


def test_the_index_lists_every_level_in_order_with_its_change_types():
    framework = framework_data.load_framework()
    index = governance.index()
    assert [group.level.id for group in index.levels] == ["L0", "L1", "L2", "L3", "L4"]
    assert sum(len(group.changes) for group in index.levels) == len(framework.changes)
    assert all(change.level == group.level.id for group in index.levels for change in group.changes)
    assert index.boundaries == framework.boundaries


def test_a_policy_is_a_path_or_a_change_type():
    path = governance.summarize("metadata/datasets.yaml", framework_data.change_policy("metadata/datasets.yaml"))
    assert path.kind == "path" and path.item["type"] == "data_contract" and path.level["id"] == "L3" and path.changes
    change = governance.summarize("add_entity_column", framework_data.change_policy("add_entity_column"))
    assert change.kind == "change" and change.change["id"] == "add_entity_column" and change.items
    assert governance.clean_target("  transformations\\silver_to_gold\\x.py ") == "transformations/silver_to_gold/x.py"
    assert len(governance.clean_target("a" * 500)) == governance.TARGET_MAX_LENGTH


# --- Pages --------------------------------------------------------------------------------------------------------

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from platform_console.app import SECTIONS, create_app  # noqa: E402


class FakeRead:
    def __init__(self, fail=(), rows=None, refuse=""):
        self.fail = set(fail)
        self.rows = rows if rows is not None else [{"orders.revenue": 22334347.96}]
        self.refuse = refuse
        self.asked = []

    def _maybe_fail(self, name):
        if name in self.fail:
            raise ConnectionError(f"{name} unreachable")

    def list_metrics(self):
        self._maybe_fail("list_metrics")
        return LISTING

    def query_metric(self, **arguments):
        self._maybe_fail("query_metric")
        self.asked.append(arguments)
        if self.refuse:
            raise ValueError(self.refuse)
        result = answer(self.rows, {**arguments})
        if arguments.get("env"):  # what query_metric says outside production
            result["preview"] = f"Numbers of the environment {arguments['env']}, not published production data."
        return result

    def get_change_policy(self, target):
        self.asked.append(target)
        return framework_data.change_policy(target)

    def list_datasets(self):
        return {"datasets": []}


def client(read=None):
    return TestClient(create_app(read=read or FakeRead(), check_services=lambda: []))


def test_the_sidebar_lists_metrics_and_governance():
    assert [key for key, _name, _href in SECTIONS][-3:] == ["metrics", "governance", "wiki"]  # the wiki is last (phase 7)
    body = client().get("/metrics").text
    assert 'href="/metrics" aria-current="page"' in body and 'href="/governance"' in body


def test_metrics_page_lists_every_measure_with_its_dashboards():
    body = client().get("/metrics").text
    for raw in LISTING["measures"]:
        assert f'href="/metrics/{raw["name"]}"' in body
    assert links.superset_dashboard("novalake-sales") in body and links.superset_dashboard("novalake-operations") in body
    assert body.index("orders.revenue") < body.index("customers.customer_count")  # cubes with dashboards first


def test_metrics_page_without_the_semantic_model_or_the_dashboards(monkeypatch):
    down = client(FakeRead(fail={"list_metrics"})).get("/metrics").text
    assert "The semantic model could not be read." in down and "list_metrics unreachable" in down

    def broken():
        raise OSError("bi/dashboards is missing")

    monkeypatch.setattr(metrics, "dashboard_uses", broken)
    body = client().get("/metrics").text
    assert "bi/dashboards is missing" in body and 'href="/metrics/orders.revenue"' in body


def test_a_measure_page_shows_the_form_its_dashboards_and_its_gold_columns():
    response = client().get("/metrics/orders.revenue", params={"by": "customers.country", "limit": "8"})
    body = response.text
    assert response.status_code == 200
    assert 'hx-get="/panels/metrics/orders.revenue/query?by=customers.country&amp;limit=8"' in body
    assert '<option value="customers.country" selected>' in body and 'value="orders.order_id"' not in body
    assert links.superset_dashboard("novalake-sales") in body and "Revenue by month (line)" in body
    assert 'href="/datasets/gold.daily_revenue"' in body and links.dagster_asset("semantic.reconciliation") in body
    assert "sales.revenue" in body
    # A bad parameter in a shared URL opens the page with the defaults; the panel says what was wrong.
    assert client().get("/metrics/orders.revenue", params={"by": "nope"}).status_code == 200


def test_a_measure_outside_the_semantic_layer_is_not_found():
    response = client().get("/metrics/orders.profit")
    assert response.status_code == 404 and "orders.profit is not a governed measure." in response.text
    assert client().get("/panels/metrics/orders.profit/query").status_code == 404


def test_the_query_panel_answers_with_a_total_or_a_table():
    read = FakeRead()
    total = client(read).get("/panels/metrics/orders.revenue/query").text
    assert "22,334,347.96" in total and "never converted" in total and "query_metric(" in total
    assert read.asked[-1] == {"measures": ["orders.revenue"], "limit": 25}
    rows = [{"customers.country": "CL", "orders.revenue": 3418804.4}]
    table = client(FakeRead(rows=rows)).get("/panels/metrics/orders.revenue/query", params={"by": "customers.country"}).text
    assert ">CL<" in table and "3,418,804.40" in table


def test_the_query_panel_explains_refused_queries_and_names_cube_when_it_is_down():
    read = FakeRead()
    bad = client(read).get("/panels/metrics/orders.revenue/query", params={"by": "orders.order_id"}).text
    assert "The query was not sent." in bad and "cannot be grouped by" in bad and read.asked == []
    refused = client(FakeRead(refuse="limit must be between 1 and 1000.")).get("/panels/metrics/orders.revenue/query").text
    assert "limit must be between 1 and 1000." in refused
    down = client(FakeRead(fail={"query_metric"})).get("/panels/metrics/orders.revenue/query").text
    assert "Cube" in down and "query_metric unreachable" in down


def test_a_submitted_form_updates_the_page_url():
    params = {"by": "customers.country", "limit": "8"}
    loaded = client().get("/panels/metrics/orders.revenue/query", params=params)
    assert "HX-Push-Url" not in loaded.headers
    submitted = client().get("/panels/metrics/orders.revenue/query", params=params, headers={"HX-Trigger": "metric-form"})
    assert submitted.headers["HX-Push-Url"] == "/metrics/orders.revenue?by=customers.country&limit=8"


def test_governance_page_shows_levels_change_types_and_boundaries():
    body = client().get("/governance").text
    for level in ("L0", "L1", "L2", "L3", "L4"):
        assert f'id="{level.lower()}"' in body
    framework = framework_data.load_framework()
    for change in framework.changes:
        assert f'href="/governance?target={change.id}"' in body
    for boundary in framework.boundaries:
        assert boundary in body


def test_governance_looks_up_a_path_or_a_change_type_through_the_read_tool():
    read = FakeRead()
    path = client(read).get("/governance", params={"target": "transformations\\silver_to_gold\\daily_revenue.py"}).text
    assert read.asked == ["transformations/silver_to_gold/daily_revenue.py"]
    assert "Data product job (Gold)" in path and "change_kpi_meaning" in path
    assert "decided by a developer, through a pull request, after CI and review" in path  # CI keeps its case
    change = client().get("/governance", params={"target": "add_entity_column"}).text
    assert "The change type" in change and "minor" in change and "Applies to" in change


def test_governance_says_when_a_target_has_no_policy():
    response = client().get("/governance", params={"target": "nowhere/file.unknown"})
    assert response.status_code == 404
    assert "No policy for" in response.text and "nowhere/file.unknown" in response.text


def test_search_links_measures_to_their_page():
    class SearchRead(FakeRead):
        def list_metrics(self):
            return {"measures": [{"name": "orders.revenue", "description": "Revenue", "owner": "o", "version": "1.0.0"}]}

    body = client(SearchRead()).get("/search", params={"q": "revenue"}).text
    assert 'href="/metrics/orders.revenue"' in body



def test_a_measure_outside_production_is_a_labelled_preview():
    read = FakeRead()
    browser = client(read)
    production = browser.get("/panels/metrics/orders.revenue/query").text
    assert "env" not in read.asked[-1] and "A preview." not in production
    body = browser.get("/panels/metrics/orders.revenue/query", params={"env": "dev"}).text
    assert read.asked[-1]["env"] == "dev"
    assert "A preview." in body and '<span class="id">dev</span>' in body
