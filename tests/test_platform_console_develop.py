"""Development from the console (ADR-024, Module 11 phase 6.3): where a detail is defined (``locate_source``),
editor links at the file and line in the chosen environment's tree, and the SQL page on the environment's data."""

import html
from pathlib import Path

import pytest

from core.config import PROJECT_ROOT
from platform_console import develop, links, sql
from platform_mcp import sources

# --- Where a detail is defined -----------------------------------------------------------------------------------


def paths(found):
    return [(item.path, item.role) for item in found]


def line_of(path, text):
    lines = (PROJECT_ROOT / path).read_text(encoding="utf-8").splitlines()
    return next(index + 1 for index, line in enumerate(lines) if line.startswith(text))


def test_a_gold_table_is_its_builder_contract_definition_and_registry():
    found = sources.locate(PROJECT_ROOT, "gold.daily_revenue")
    assert [item.path for item in found] == [
        "transformations/silver_to_gold/daily_revenue.py", "metadata/datasets.yaml",
        "metadata/definitions/daily_revenue.yaml", "core/pipeline.py",
    ]
    assert found[0].line == line_of(found[0].path, "def build_daily_revenue")
    contract = found[1]
    assert (PROJECT_ROOT / contract.path).read_text(encoding="utf-8").splitlines()[contract.line - 1] == "  daily_revenue:"
    assert line_of(contract.path, "data_products:") < contract.line


def test_a_silver_table_is_its_transform_and_its_entity_in_the_contract():
    found = sources.locate(PROJECT_ROOT, "novalake.silver.orders")
    assert found[0].line == line_of(found[0].path, "def transform_orders")
    assert found[1].path == "metadata/datasets.yaml" and line_of("metadata/datasets.yaml", "entities:") < found[1].line
    assert all(item.path != "metadata/definitions/orders.yaml" for item in found)  # entities have no definition


def test_a_quarantine_table_points_at_the_rules_that_fill_it():
    found = sources.locate(PROJECT_ROOT, "quarantine.orders")
    assert found[0].role == "Silver job whose rules send rows here"
    assert found[0].line == line_of(found[0].path, "def quality_rules")


def test_a_check_is_its_registry_entry_or_the_helper_that_builds_it():
    generated = sources.locate(PROJECT_ROOT, "silver.order_items#unique_order_item_id")
    assert generated[0].path == "core/quality.py" and generated[0].line == line_of("core/quality.py", "def unique")
    reference = sources.locate(PROJECT_ROOT, "model.fct_orders#customer_id_in_dim_customer")
    assert reference[0].path == "core/quality.py" and reference[0].line == line_of("core/quality.py", "def references")
    assert [item.path for item in reference[1:]] == [item.path for item in sources.locate(PROJECT_ROOT, "model.fct_orders")]


def test_a_measure_is_its_cube_entry_and_its_reconciliation():
    found = sources.locate(PROJECT_ROOT, "orders.revenue")
    assert paths(found)[0][0] == "semantic/model/cubes/orders.yml"
    assert (PROJECT_ROOT / found[0].path).read_text(encoding="utf-8").splitlines()[found[0].line - 1].strip() == "- name: revenue"
    assert found[1].path == "semantic/reconciliation.yaml"


@pytest.mark.parametrize("target", ["orders", "gold.daily_revenue.x", "Gold.daily_revenue", "orders.revenue#x",
                                    "orders.no_such_measure", "no_cube.revenue", "gold.no_such_product"])
def test_targets_that_name_nothing_are_refused(target):
    with pytest.raises(ValueError):
        sources.locate(PROJECT_ROOT, target)


def test_a_feature_is_located_in_its_own_worktree(tmp_path, monkeypatch):
    from platform_mcp.tools import PlatformTools

    script = "transformations/silver_to_gold/daily_revenue.py"
    worktree = tmp_path / "feature--xy"
    (worktree / script).parent.mkdir(parents=True)
    (worktree / script).write_text('"""Changed in the feature."""\n\n\ndef build_daily_revenue(orders):\n', encoding="utf-8")
    monkeypatch.setenv("NOVALAKE_ENVIRONMENTS", str(tmp_path))
    tools = PlatformTools.__new__(PlatformTools)  # locate_source reads files only

    result = tools.locate_source("gold.daily_revenue", env="feature/xy")
    assert result["tree"] == "feature_worktree" and result["tree_directory"] == "feature--xy"
    assert result["files"][0] == {"path": script, "line": 4, "role": "Job that writes the table"}
    assert [item["path"] for item in result["files"]] == [script]  # files the worktree lacks are not invented
    assert result["item"]["level"].startswith("L") and result["changes"]

    on_main = tools.locate_source("gold.daily_revenue")
    assert on_main["tree"] == "checkout" and on_main["environment"] == "main" and len(on_main["files"]) == 4
    with pytest.raises(ValueError, match="no worktree"):
        tools.locate_source("gold.daily_revenue", env="feature/zz")


# --- Editor links --------------------------------------------------------------------------------------------------


def test_editor_links_open_the_host_file_at_its_line():
    assert links.editor("C:\\Users\\me\\nova lake\\core\\pipeline.py", 12) == "vscode://file/C:/Users/me/nova%20lake/core/pipeline.py:12"
    assert links.editor("/home/me/nova/core/pipeline.py", 0) == "vscode://file/home/me/nova/core/pipeline.py:1"


LOCATED = {
    "target": "gold.daily_revenue", "environment": "main", "tree": "checkout", "tree_directory": None,
    "files": [{"path": "transformations/silver_to_gold/daily_revenue.py", "line": 10, "role": "Job that writes the table"},
              {"path": "core/pipeline.py", "line": 180, "role": "Pipeline registry"}],
    "item": {"type": "gold_job", "name": "A Gold job", "level": "L2"},
    "changes": [{"id": "change_kpi", "title": "Change a KPI", "level": "L3",
                 "together": ["metadata/definitions/<product>.yaml", "core/pipeline.py"]}],
}


def test_files_link_into_the_project_checkout_or_the_feature_worktree():
    environ = {develop.HOST_PROJECT_ENV_VAR: "C:\\nova", develop.HOST_ENVIRONMENTS_ENV_VAR: "C:\\envs\\"}
    checkout = develop.development(LOCATED, environ)
    assert checkout.files[0].url == "vscode://file/C:/nova/transformations/silver_to_gold/daily_revenue.py:10"
    assert checkout.together == [("metadata/definitions/<product>.yaml", "Change a KPI")]  # located files are not repeated

    feature = develop.development({**LOCATED, "environment": "feature/xy", "tree": "feature_worktree",
                                   "tree_directory": "feature--xy"}, environ)
    assert feature.in_feature and feature.files[1].url == "vscode://file/C:/envs/feature--xy/core/pipeline.py:180"


def test_without_host_paths_the_files_show_without_links():
    development = develop.development(LOCATED, {})
    assert development.host_root is None and all(file.url is None for file in development.files)


# --- The console's pages -------------------------------------------------------------------------------------------

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from platform_console.app import create_app  # noqa: E402


class FakeRead:
    def __init__(self, query_error=None):
        self.query_error = query_error
        self.calls = []

    def list_branches(self):
        return {"branches": [{"name": name} for name in ("main", "dev", "feature/xy")]}

    def locate_source(self, target, env="main"):
        self.calls.append(("locate_source", target, env))
        if target == "nothing.here":
            raise ValueError("No cube named nothing")
        return {**LOCATED, "target": target, "environment": env}

    def query(self, sql_text, ref="main", limit=100):
        self.calls.append(("query", sql_text, ref, limit))
        if self.query_error:
            raise self.query_error
        return {"ref": ref, "columns": ["order_status", "orders"], "rows": [["COMPLETED", 3], [None, 1]], "truncated": False}


def client(read, host=True, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setenv(develop.HOST_PROJECT_ENV_VAR, "C:\\nova" if host else "")
    return TestClient(create_app(read=read, check_services=lambda: [], operator=object()))


def test_the_source_panel_links_each_file_in_the_chosen_environment(monkeypatch):
    read = FakeRead()
    answer = client(read, monkeypatch=monkeypatch).get("/panels/source?target=gold.daily_revenue&env=dev")
    assert answer.status_code == 200
    assert read.calls == [("locate_source", "gold.daily_revenue", "dev")]
    assert 'href="vscode://file/C:/nova/transformations/silver_to_gold/daily_revenue.py:10"' in answer.text
    assert "promotion pull request" in answer.text and "metadata/definitions/&lt;product&gt;.yaml" in answer.text


def test_the_source_panel_without_host_paths_says_how_to_get_links(monkeypatch):
    answer = client(FakeRead(), host=False, monkeypatch=monkeypatch).get("/panels/source?target=gold.daily_revenue")
    assert "vscode://" not in answer.text and "run_job up" in answer.text


def test_a_target_that_names_nothing_says_so(monkeypatch):
    app = client(FakeRead(), monkeypatch=monkeypatch)
    assert "No cube named nothing" in app.get("/panels/source?target=nothing.here").text
    page = app.get("/source?target=nothing.here")
    assert page.status_code == 404 and "No cube named nothing" in page.text


def test_pages_link_to_where_their_details_are_defined():
    templates = PROJECT_ROOT / "platform_console" / "templates"
    assert "/panels/source?target={{ asset.table" in (templates / "asset.html").read_text(encoding="utf-8")
    assert "/panels/source?target={{ measure.name" in (templates / "metric.html").read_text(encoding="utf-8")
    assert "/source?target={{ (asset.table ~ '#' ~ row.name)" in (templates / "panels/asset_checks.html").read_text(encoding="utf-8")


def test_the_sql_page_runs_one_query_on_the_chosen_environment():
    read = FakeRead()
    page = client(read).get("/sql", params={"q": "SELECT 1", "env": "feature/xy"})
    assert page.status_code == 200
    assert read.calls == [("query", "SELECT 1", "feature/xy", sql.ROW_LIMIT)]
    text = html.unescape(page.text)
    assert "COMPLETED" in text and "NULL" in text and "2 rows on" in text
    assert "Not production" in text  # outside production the page says so


def test_the_sql_page_without_a_query_runs_nothing():
    read = FakeRead()
    page = client(read).get("/sql")
    assert page.status_code == 200 and read.calls == [] and "<textarea" in page.text


def test_a_refused_query_says_why_and_a_down_service_says_which():
    refused = client(FakeRead(ValueError("Only read-only SELECT statements are allowed (got Delete)."))).get("/sql?q=DELETE+FROM+x")
    assert "The query did not run." in refused.text and "Only read-only SELECT" in refused.text
    down = client(FakeRead(ConnectionError("Nessie refused the connection"))).get("/sql?q=SELECT+1")
    assert "did not answer" in down.text and "Nessie refused the connection" in down.text


def test_a_query_duckdb_rejects_is_the_query_s_fault_not_the_service_s():
    duckdb = pytest.importorskip("duckdb")
    error = duckdb.CatalogException("Catalog Error: Table with name nope does not exist!\nLINE 1: SELECT")
    answer = sql.run(FakeRead(error), "SELECT * FROM novalake.gold.nope", "main")
    assert answer.refused == "Catalog Error: Table with name nope does not exist!" and not answer.ran


def test_sql_queries_are_bounded():
    assert sql.clean("  x" * sql.MAX_LENGTH) == ("  x" * sql.MAX_LENGTH).strip()[: sql.MAX_LENGTH]
    assert sql.run(FakeRead(), "   ", "main").sql == ""


def test_the_sidebar_has_the_sql_page():
    from platform_console.app import SECTIONS

    assert ("sql", "SQL", "/sql") in SECTIONS
    assert Path(PROJECT_ROOT / "platform_console/templates/sql.html").is_file()
