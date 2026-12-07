"""Module 11 phase 2 (ADR-023): the catalog and the data asset pages.

Every page renders from canned read-tool answers (no service, no Spark), and every link points where
``platform_console/links.py`` says. A failed check leads to its run, its lineage, and its rejected rows.
"""

from datetime import datetime, timedelta, timezone

import pytest

from platform_console import catalog, home, links

RUN_ID = "fc2de9cd-0000-0000-0000-000000000000"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)

DATASETS = {
    "datasets": [
        {"name": "orders", "kind": "entity", "version": "1.2.0", "owner": "team:commerce",
         "description": "Order headers.", "tables": ["bronze.orders", "silver.orders", "quarantine.orders"]},
        {"name": "customers", "kind": "entity", "version": "1.0.0", "owner": "team:commerce",
         "description": "Customer profiles.", "tables": ["bronze.customers", "silver.customers", "quarantine.customers"]},
        {"name": "daily_revenue", "kind": "data_product", "version": "1.0.0", "owner": "team:finance",
         "description": "Revenue per day.", "tables": ["gold.daily_revenue"]},
        {"name": "fct_orders", "kind": "model_table", "version": "1.0.0", "owner": "team:finance",
         "description": "One row per order.", "tables": ["model.fct_orders"]},
    ]
}

ORDERS = {
    "name": "orders", "kind": "entity", "version": "1.2.0", "owner": "team:commerce", "description": "Order headers.",
    "source_file": "data/raw/orders.csv", "key": ["order_id"], "unique_keys": [],
    "foreign_keys": [{"column": "customer_id", "references": "customers.customer_id", "reference_rule": "unknown_customer"}],
    "freshness_hours": {"warn_after": 26.0, "fail_after": 50.0},
    "columns": [
        {"name": "order_id", "type": "string", "nullable": False, "rules": ["invalid_order_id"], "pattern": "^ORD\\d{8}$"},
        {"name": "order_status", "type": "string", "nullable": False, "rules": ["invalid_order_status"],
         "allowed_values": ["completed", "pending"]},
        {"name": "total_amount", "type": "decimal(12,2)", "nullable": False, "rules": ["negative_total_amount"], "minimum": 0},
    ],
    "tables": [
        {"table": "bronze.orders", "job": "bronze_orders", "script": "ingestion/batch/orders.py", "reads": [],
         "checks": [{"name": "not_empty", "severity": "ERROR", "description": "At least one row."}]},
        {"table": "silver.orders", "job": "silver_orders", "script": "transformations/bronze_to_silver/orders.py",
         "reads": ["bronze.orders", "silver.customers"],
         "checks": [
             {"name": "not_empty", "severity": "ERROR", "description": "At least one row."},
             {"name": "unique_order_id", "severity": "ERROR", "description": "Each order_id appears once."},
             {"name": "rejection_rate_below_threshold", "severity": "WARN", "description": "Few rows rejected."},
         ]},
        {"table": "quarantine.orders", "job": "silver_orders", "script": "transformations/bronze_to_silver/orders.py",
         "reads": ["bronze.orders", "silver.customers"], "checks": []},
    ],
}
DAILY_REVENUE = {
    "name": "daily_revenue", "kind": "data_product", "version": "1.0.0", "owner": "team:finance",
    "description": "Revenue per day.", "source_file": None, "grain": ["order_date", "currency"], "unique_keys": [],
    "foreign_keys": [], "freshness_hours": {"warn_after": 26.0, "fail_after": 50.0},
    "columns": [{"name": "order_date", "type": "date", "nullable": False, "rules": []}],
    "tables": [{"table": "gold.daily_revenue", "job": "gold_daily_revenue",
                "script": "transformations/silver_to_gold/daily_revenue.py", "reads": ["silver.orders"],
                "checks": [{"name": "not_empty", "severity": "ERROR", "description": "At least one row."}]}],
}
DESCRIPTIONS = {"orders": ORDERS, "daily_revenue": DAILY_REVENUE}

FAILED_RUN = {
    "run_id": RUN_ID, "status": "FAILURE", "start_time": NOW.timestamp() - 900, "end_time": NOW.timestamp() - 600,
    "steps": {"silver_orders": "SUCCESS", "catalog__main": "SKIPPED"},
    "failed_checks": [{"asset": "silver/orders", "check": "unique_order_id", "severity": "ERROR"}],
    "warning_checks": [{"asset": "silver/customers", "check": "rejection_rate_below_threshold", "severity": "WARN"}],
    "materializations": [
        {"asset": "bronze/orders", "metadata": {"row_count": 15100}},
        {"asset": "silver/orders", "metadata": {"row_count": 15090}},
        {"asset": "silver/customers", "metadata": {"row_count": 1000}},
    ],
    "step_failures": [],
}

SILVER_ORDER_CHECKS = {
    "run_id": RUN_ID, "run_status": "FAILURE", "table": "silver.orders",
    "checks": [
        {"asset": "silver/orders", "check": "not_empty", "passed": True, "severity": "ERROR", "metadata": {"row_count": 15090}},
        {"asset": "silver/orders", "check": "unique_order_id", "passed": False, "severity": "ERROR",
         "metadata": {"duplicated_keys": 3, "key": "order_id"}},
    ],
}


class FakeRead:
    """Canned answers of the read tools, recording the SQL the pages send."""

    def __init__(self, run=FAILED_RUN, runs=None, checks=None, rejected=12, fail=(), snapshot_age=timedelta(hours=2)):
        self.run = run
        self.runs = runs if runs is not None else ([{"run_id": RUN_ID}] if run else [])
        self.checks = checks if checks is not None else {RUN_ID: SILVER_ORDER_CHECKS}
        self.rejected = rejected
        self.fail = set(fail)
        self.snapshot_age = snapshot_age
        self.sql = []

    def _maybe_fail(self, name):
        if name in self.fail:
            raise ConnectionError(f"{name} unreachable")

    def list_datasets(self):
        self._maybe_fail("list_datasets")
        return DATASETS

    def describe_dataset(self, name):
        return DESCRIPTIONS[name]

    def list_runs(self, limit=10, job="", env="main"):
        self._maybe_fail("list_runs")
        assert job == home.PIPELINE_JOB  # evaluation runs never publish: only pipeline runs count
        return {"runs": self.runs[:limit]}

    def get_run_status(self, run_id):
        return self.run

    def get_asset_checks(self, table, run_id=""):
        self._maybe_fail("get_asset_checks")
        found = self.checks.get(run_id, {"run_id": run_id, "run_status": "SUCCESS", "table": table, "checks": []})
        return {**found, "checks": [c for c in found["checks"] if c["asset"] == table.replace(".", "/")]}

    def run_quality_check(self, table, ref="main"):
        self._maybe_fail("run_quality_check")
        if table.startswith("quarantine."):
            return {"table": table, "ref": ref, "checks": [
                {"check": "not_empty", "passed": self.rejected > 0, "row_count": self.rejected},
                {"check": "no_rejected_rows", "passed": self.rejected == 0,
                 "rejections_by_reason": {"invalid_order_status": self.rejected}},
            ]}
        return {"table": table, "ref": ref, "checks": [
            {"check": "not_empty", "passed": True, "row_count": 15090},
            {"check": "unique_order_id", "passed": False, "duplicate_keys": 3},
        ]}

    def query(self, sql, ref="main", limit=100):
        self.sql.append(sql)
        if "iceberg_snapshots" in sql:
            written = (NOW - self.snapshot_age).replace(tzinfo=None)
            return {"columns": ["timestamp_ms", "manifest_list"], "rows": [[
                written.isoformat(sep=" "),
                "s3://novalake-lakehouse/warehouse/silver/orders_63bd/metadata/snap-1-1.avro",
            ]], "truncated": False}
        return {"columns": ["order_id", "total_amount", "_raw_record"],
                "rows": [["ORD00000001", "10.00", "{...}"], ["ORD00000002", "x" * 200, "{...}"]], "truncated": False}

    def get_rejections(self, entity, ref="main", samples=5):
        self._maybe_fail("get_rejections")
        return {"entity": entity, "ref": ref, "rejected_rows": self.rejected,
                "rejections_by_reason": {"invalid_order_status": self.rejected, "unknown_customer": 2} if self.rejected else {},
                "samples": [{"reasons": ["invalid_order_status"], "raw_record": '{"order_id": "ORD00000009"}'}]
                if self.rejected else []}

    def list_metrics(self):
        return {"measures": []}

    def get_lineage(self, dataset, depth=10, env="main"):
        self._maybe_fail("get_lineage")
        return {"dataset": dataset,
                "upstream": {"datasets": ["bronze.orders", "data/raw/orders.csv", "silver.customers"], "jobs": ["x"]},
                "downstream": {"datasets": ["gold.daily_revenue", "evals.scratch_table"], "jobs": ["y"]}}


# --- Catalog facts ------------------------------------------------------------------------------


def test_catalog_lists_every_contract_table_in_flow_order_with_its_last_run_state():
    entries = catalog.entries(DATASETS, FAILED_RUN)
    assert [e.layer for e in entries] == sorted(
        [e.layer for e in entries], key=["bronze", "silver", "quarantine", "gold", "model"].index
    )
    assert len(entries) == 8
    states = {e.table: e.state for e in entries}
    assert states["silver.orders"] == "failed"
    assert states["silver.customers"] == "warning"
    assert states["bronze.orders"] == "ok"
    assert states["gold.daily_revenue"] == "idle"
    rows = {e.table: e.row_count for e in entries}
    assert rows["silver.orders"] == 15090 and rows["gold.daily_revenue"] is None


def test_catalog_without_a_run_has_no_states():
    assert {e.state for e in catalog.entries(DATASETS, None)} == {"idle"}


def test_catalog_filters_by_text_and_layer():
    entries = catalog.entries(DATASETS, None)
    assert {e.table for e in catalog.filter_entries(entries, "REVENUE")} == {"gold.daily_revenue"}
    assert {e.table for e in catalog.filter_entries(entries, "", "quarantine")} == {
        "quarantine.orders", "quarantine.customers"
    }
    assert {e.table for e in catalog.filter_entries(entries, "finance", "model")} == {"model.fct_orders"}
    groups = catalog.by_layer(catalog.filter_entries(entries, "orders"))
    assert [key for key, *_ in groups] == ["bronze", "silver", "quarantine", "model"]


# --- Data asset facts ---------------------------------------------------------------------------


def test_resolve_accepts_both_spellings_and_refuses_tables_outside_the_contract():
    read = FakeRead()
    assert catalog.resolve(read, "novalake.silver.orders").table == "silver.orders"
    asset = catalog.resolve(read, "silver.orders")
    assert asset.detail["job"] == "silver_orders" and asset.keys == ["order_id"] and asset.key_label == "Key"
    assert asset.quarantine_table == "quarantine.orders"
    assert asset.reference_table("customers.customer_id") == "silver.customers"
    gold = catalog.resolve(read, "gold.daily_revenue")
    assert gold.key_label == "Grain" and gold.quarantine_table is None
    for table in ("silver.nope", "orders", "silver.orders; DROP TABLE x", "gold.orders"):
        with pytest.raises(catalog.UnknownTable):
            catalog.resolve(read, table)


def test_quarantine_references_point_to_silver():
    asset = catalog.resolve(FakeRead(), "quarantine.orders")
    assert asset.reference_table("customers.customer_id") == "silver.customers"
    assert asset.quarantine_table == "quarantine.orders"


def test_latest_checks_merge_results_with_the_declared_checks():
    asset = catalog.resolve(FakeRead(), "silver.orders")
    checks = catalog.latest_checks(FakeRead(), asset)
    assert checks.run_id == RUN_ID and checks.run_url == links.dagster_run(RUN_ID)
    states = {row.name: row.state for row in checks.rows}
    assert states == {"not_empty": "passed", "unique_order_id": "failed", "rejection_rate_below_threshold": "not_evaluated"}
    failed = checks.failed[0]
    assert failed.name == "unique_order_id" and ("duplicated keys", 3) in failed.facts


def test_latest_checks_look_back_through_pipeline_runs_only():
    older = "0ld00000-0000-0000-0000-000000000000"
    read = FakeRead(runs=[{"run_id": RUN_ID}, {"run_id": older}], checks={older: {**SILVER_ORDER_CHECKS, "run_id": older}})
    checks = catalog.latest_checks(read, catalog.resolve(read, "silver.orders"))
    assert checks.run_id == older
    nothing = FakeRead(runs=[], checks={})
    none_found = catalog.latest_checks(nothing, catalog.resolve(nothing, "silver.orders"))
    assert none_found.run_id is None and {row.state for row in none_found.rows} == {"not_evaluated"}


def test_on_main_reads_rows_freshness_files_and_a_sample():
    read = FakeRead()
    main = catalog.on_main(read, catalog.resolve(read, "silver.orders"), now=NOW)
    assert main.row_count == 15090
    assert main.written_ago == "2 hours" and main.freshness == "ok"
    assert main.storage_url == links.minio_location("s3://novalake-lakehouse/warehouse/silver/orders_63bd")
    assert [c["check"] for c in main.quality_failed] == ["unique_order_id"]
    assert main.sample_columns == ["order_id", "total_amount"]  # the raw record shows only with rejections
    assert len(main.sample_rows[1][1]) == catalog.CELL_CHARS
    assert all("novalake.silver.orders" in sql for sql in read.sql)


@pytest.mark.parametrize("age, state", [(timedelta(hours=30), "warning"), (timedelta(hours=60), "failed")])
def test_freshness_follows_the_contract_windows(age, state):
    read = FakeRead(snapshot_age=age)
    assert catalog.on_main(read, catalog.resolve(read, "silver.orders"), now=NOW).freshness == state


@pytest.mark.parametrize("rejected", [0, 12])
def test_quarantine_shows_its_rows_and_leaves_the_rest_to_the_rejections_panel(rejected):
    read = FakeRead(rejected=rejected)
    main = catalog.on_main(read, catalog.resolve(read, "quarantine.orders"), now=NOW)
    assert main.row_count == rejected
    assert main.quality == [] and main.sample_rows == []
    body = client(read).get("/panels/datasets/quarantine.orders/main").text
    assert "Re-check against the contract" not in body and "no_rejected_rows" not in body


def test_rejections_sort_rules_by_count_and_only_exist_for_entities():
    read = FakeRead()
    found = catalog.rejections(read, catalog.resolve(read, "silver.orders"))
    assert found.total == 12 and found.by_reason == [("invalid_order_status", 12), ("unknown_customer", 2)]
    assert found.table == "quarantine.orders"
    assert catalog.rejections(read, catalog.resolve(read, "gold.daily_revenue")) is None


def test_lineage_keeps_contract_tables_and_raw_files():
    read = FakeRead()
    known = set(catalog.table_index(DATASETS))
    neighbors = catalog.lineage(read, catalog.resolve(read, "silver.orders"), known)
    assert neighbors.upstream_tables == ["bronze.orders", "silver.customers"]
    assert neighbors.upstream_files == ["data/raw/orders.csv"]
    assert neighbors.downstream_tables == ["gold.daily_revenue"]  # not an evaluation's scratch table


# --- Pages and panels ---------------------------------------------------------------------------

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from platform_console.app import create_app  # noqa: E402


def client(read=None):
    return TestClient(create_app(read=read or FakeRead(), check_services=lambda: []))


def test_catalog_page_links_every_table_to_its_page():
    body = client().get("/catalog").text
    for dataset in DATASETS["datasets"]:
        for table in dataset["tables"]:
            assert f'href="/datasets/{table}"' in body
    assert "did not publish" in body and links.dagster_run(RUN_ID) in body
    assert "15,090" in body and 'aria-current="page">Catalog' in body


def test_catalog_page_filters_and_explains_an_empty_result():
    c = client()
    body = c.get("/catalog", params={"q": "revenue"}).text
    assert "1 of 8 tables" in body and "/datasets/gold.daily_revenue" in body and "/datasets/silver.orders" not in body
    assert 'id="catalog-results"' in body and 'hx-select="#catalog-results"' in body
    assert "No table matches" in c.get("/catalog", params={"q": "zzz"}).text
    assert "/datasets/bronze.orders" in c.get("/catalog", params={"layer": "nonsense"}).text


def test_catalog_page_still_lists_tables_when_dagster_is_down():
    body = client(FakeRead(fail={"list_runs"})).get("/catalog").text
    assert "Dagster did not answer" in body and "/datasets/silver.orders" in body


def test_asset_page_shows_the_contract_and_links_to_every_tool():
    response = client().get("/datasets/silver.orders")
    assert response.status_code == 200
    body = response.text
    assert "Order headers." in body and "team:commerce" in body and "1.2.0" in body
    for link in (links.dagster_asset("silver.orders"), links.marquez_dataset("silver.orders"),
                 links.nessie_table("silver.orders")):
        assert link in body
    for panel in ("checks", "main", "lineage", "rejections"):
        assert f'hx-get="/panels/datasets/silver.orders/{panel}"' in body
    assert "invalid_order_status" in body and "one of completed, pending" in body
    assert 'href="/datasets/silver.customers"' in body  # the foreign key and what the job reads
    assert 'href="/datasets/bronze.orders"' in body
    assert ">Catalog</a>" in body  # breadcrumb back to the catalog


class BranchRead(FakeRead):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.refs = []

    def list_branches(self):
        return {"default_branch": "main", "branches": [{"name": "main"}, {"name": "run-a1b2c3d4"}]}

    def get_rejections(self, entity, ref="main", samples=5):
        self.refs.append(ref)
        return super().get_rejections(entity, ref=ref, samples=samples)


def test_rejected_rows_can_be_read_on_a_kept_run_branch():
    read = BranchRead()
    body = client(read).get("/datasets/quarantine.orders", params={"ref": "run-a1b2c3d4"}).text
    assert 'hx-get="/panels/datasets/quarantine.orders/rejections?ref=run-a1b2c3d4"' in body
    assert "Rejected rows on" in body and 'href="/datasets/quarantine.orders#rejections"' in body
    panel = client(read).get("/panels/datasets/silver.orders/rejections", params={"ref": "run-a1b2c3d4"}).text
    assert read.refs == ["run-a1b2c3d4"]
    assert 'href="/datasets/quarantine.orders?ref=run-a1b2c3d4#rejections"' in panel
    assert 'hx-get="/panels/datasets/quarantine.orders/rejections"' in client(read).get("/datasets/quarantine.orders").text


def test_a_ref_must_be_an_existing_branch():
    read = BranchRead()
    page = client(read).get("/datasets/quarantine.orders", params={"ref": "run-ffffffff"})
    assert page.status_code == 404 and "run-ffffffff is not a Nessie branch." in page.text
    panel = client(read).get("/panels/datasets/quarantine.orders/rejections", params={"ref": "x'; --"})
    assert panel.status_code == 404 and read.refs == []
    # Without Nessie, only main can be asked for.
    assert client().get("/datasets/quarantine.orders", params={"ref": "run-a1b2c3d4"}).status_code == 404


def test_gold_asset_page_has_no_rejections_panel():
    body = client().get("/datasets/novalake.gold.daily_revenue").text
    assert "Grain" in body and "/rejections" not in body


def test_unknown_table_gets_a_404_that_points_to_the_catalog():
    response = client().get("/datasets/silver.nope")
    assert response.status_code == 404
    assert "silver.nope is not a table in the data contract." in response.text
    assert client().get("/panels/datasets/silver.nope/main").status_code == 404


def test_a_failed_check_leads_to_its_run_lineage_and_rejected_rows():
    body = client().get("/panels/datasets/silver.orders/checks").text
    assert "unique_order_id" in body and "Failed" in body and "duplicated keys" in body
    assert links.dagster_run(RUN_ID) in body
    assert links.marquez_dataset("silver.orders") in body
    assert 'href="/datasets/quarantine.orders#rejections"' in body
    assert "Not evaluated" in body  # a declared check the run did not evaluate


def test_rejected_rows_panel_shows_rules_and_raw_records():
    body = client().get("/panels/datasets/quarantine.orders/rejections").text
    assert "invalid_order_status" in body and "ORD00000009" in body and "12 rows" in body
    clean = client(FakeRead(rejected=0)).get("/panels/datasets/silver.orders/rejections").text
    assert "Silver accepted every" in clean


def test_main_panel_shows_rows_freshness_storage_and_sample():
    body = client().get("/panels/datasets/silver.orders/main").text
    assert "15,090" in body and "1 of 2 failed" in body
    assert "http://storage.novalake.localhost/browser/novalake-lakehouse/" in body
    assert "ORD00000001" in body and "_raw_record" not in body


def test_lineage_panel_links_neighbors_to_their_pages():
    body = client().get("/panels/datasets/silver.orders/lineage").text
    assert 'href="/datasets/bronze.orders"' in body and 'href="/datasets/gold.daily_revenue"' in body
    assert "data/raw/orders.csv" in body and "evals.scratch_table" not in body


@pytest.mark.parametrize("panel, tool, source", [
    ("checks", "get_asset_checks", "Dagster"),
    ("main", "run_quality_check", "DuckDB on main"),
    ("lineage", "get_lineage", "Marquez"),
    ("rejections", "get_rejections", "DuckDB"),
])
def test_each_asset_panel_fails_on_its_own_and_names_its_service(panel, tool, source):
    c = client(FakeRead(fail={tool}))
    body = c.get(f"/panels/datasets/silver.orders/{panel}").text
    assert f"{source} did not answer." in body and f"{tool} unreachable" in body
    assert c.get("/datasets/silver.orders").status_code == 200


def test_home_and_search_link_tables_to_their_console_pages():
    from test_platform_console import FakeRead as HomeRead  # noqa: PLC0415
    from test_platform_console import run_status

    status = run_status(status="FAILURE", steps={"catalog__main": "SKIPPED"},
                        failed_checks=[{"asset": "silver/orders", "check": "unique_order_id", "severity": "ERROR"}])
    home_client = TestClient(create_app(read=HomeRead(status=status), check_services=lambda: []))
    assert 'href="/datasets/silver.orders"' in home_client.get("/panels/run").text
    assert 'href="/datasets/gold.daily_revenue"' in client().get("/search", params={"q": "revenue"}).text
