"""Module 7: the platform MCP server and its read-only tools (no services needed)."""

import asyncio
import io
import json
import shutil
import urllib.request

import pytest

pytest.importorskip("pyspark")  # core.pipeline -> core.quality imports pyspark

from core.catalog import Branch, run_branch_name  # noqa: E402
from core.config import PROJECT_ROOT, raw_file_path, resolve_raw_dir  # noqa: E402
from platform_mcp.clients import DagsterClient, MarquezClient  # noqa: E402
from platform_mcp.readonly_sql import QueryRefused, QueryResult, harden, run_query, validate  # noqa: E402
from platform_mcp.tools import PlatformTools, duckdb_type  # noqa: E402

RUN_ID = "1a2b3c4d-0000-0000-0000-000000000000"


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def graphql_opener(responses):
    """Answer GraphQL requests in order, recording each request body."""
    sent = []

    def opener(request: urllib.request.Request):
        sent.append(json.loads(request.data))
        return FakeResponse(json.dumps({"data": responses.pop(0)}).encode())

    opener.sent = sent
    return opener


RUN_DATA = {
    "runOrError": {
        "__typename": "Run",
        "runId": RUN_ID,
        "jobName": "novalake_eval",
        "status": "FAILURE",
        "startTime": 1.0,
        "endTime": 2.0,
        "tags": [{"key": "novalake/raw_dir", "value": "evals/.work/abcd/raw"}, {"key": ".dagster/x", "value": "y"}],
        "stepStats": [{"stepKey": "bronze_orders", "status": "FAILURE"}],
    },
    "logsForRun": {
        "__typename": "EventConnection",
        "events": [
            {"__typename": "ExecutionStepFailureEvent", "stepKey": "bronze_orders", "error": {"message": "boom", "causes": []}},
            {
                "__typename": "AssetCheckEvaluationEvent",
                "evaluation": {
                    "checkName": "has_contract_columns",
                    "assetKey": {"path": ["bronze", "orders"]},
                    "success": False,
                    "severity": "ERROR",
                    "metadataEntries": [{"label": "missing_columns", "jsonString": "[\"payment_method\"]"}],
                },
            },
            {
                "__typename": "AssetCheckEvaluationEvent",
                "evaluation": {
                    "checkName": "not_empty",
                    "assetKey": {"path": ["bronze", "orders"]},
                    "success": True,
                    "severity": "ERROR",
                    "metadataEntries": [{"label": "row_count", "intValue": 10}],
                },
            },
            {"__typename": "LogMessageEvent"},
        ],
    },
}


class FakeNessie:
    def __init__(self, branches=("main",)):
        self.branches = list(branches)

    def list(self):
        return [Branch(name, "h") for name in self.branches]

    def changed_tables(self, name):
        return ["bronze.orders"]


def fake_query(sql, ref="main", limit=100):
    if sql.startswith("DESCRIBE"):
        return QueryResult(["column_name", "column_type"], [["order_id", "VARCHAR"], ["total_amount", "DECIMAL(13,2)"]], False)
    if "count(*) FILTER" in sql:
        return QueryResult(["order_id"], [[0]], False)
    return QueryResult(["count"], [[3]], False)


def make_tools(responses=None, nessie=None, query=fake_query):
    return PlatformTools(
        dagster=DagsterClient("http://dagster/graphql", opener=graphql_opener(list(responses or []))),
        marquez=MarquezClient("http://marquez", opener=lambda request: FakeResponse(b"{}")),
        nessie=nessie or FakeNessie(),
        query_runner=query,
    )


def test_get_run_status_separates_blocking_failures_from_warnings():
    tools = make_tools([RUN_DATA], nessie=FakeNessie(["main", run_branch_name(RUN_ID)]))
    status = tools.get_run_status(RUN_ID)

    assert status["status"] == "FAILURE"
    assert status["nessie_branch"] == "run-1a2b3c4d" and status["nessie_branch_exists"]
    assert status["tags"] == {"novalake/raw_dir": "evals/.work/abcd/raw"}  # internal .dagster tags hidden
    assert status["step_failures"] == [{"step": "bronze_orders", "error": "boom"}]
    assert [c["check"] for c in status["failed_checks"]] == ["has_contract_columns"]
    assert status["failed_checks"][0]["metadata"] == {"missing_columns": ["payment_method"]}
    assert status["warning_checks"] == [] and status["passed_check_count"] == 1


def test_run_prefix_is_resolved_from_recent_runs():
    runs = {"runsOrError": {"__typename": "Runs", "results": [{**RUN_DATA["runOrError"], "tags": []}]}}
    tools = make_tools([runs, RUN_DATA])
    assert tools.get_run_status("1a2b3c4d")["run_id"] == RUN_ID


def test_describe_dataset_combines_contract_and_registry():
    described = make_tools().describe_dataset("orders")
    assert described["key"] == ["order_id"]
    assert {"column": "customer_id", "references": "customers.customer_id", "reference_rule": "unknown_customer"} in described["foreign_keys"]
    tables = {table["table"]: table for table in described["tables"]}
    assert set(tables) == {"bronze.orders", "silver.orders", "quarantine.orders"}
    assert "has_contract_columns" in [check["name"] for check in tables["bronze.orders"]["checks"]]
    status = next(c for c in described["columns"] if c["name"] == "order_status")
    assert status["rules"] == ["invalid_order_status"] and "allowed_values" in status


def test_list_datasets_covers_entities_and_products():
    names = {dataset["name"]: dataset for dataset in make_tools().list_datasets()["datasets"]}
    assert len(names) == 12
    assert names["daily_revenue"]["tables"] == ["gold.daily_revenue"]


def test_quality_check_reports_type_drift_against_the_contract():
    result = make_tools().run_quality_check("silver.orders")
    columns = next(check for check in result["checks"] if check["check"] == "matches_contract_columns")
    assert not columns["passed"]
    assert columns["type_mismatches"]["total_amount"] == {"expected": "DECIMAL(12,2)", "actual": "DECIMAL(13,2)"}
    assert "customer_id" in columns["missing_columns"]


def test_contract_types_map_to_duckdb_types():
    assert duckdb_type("timestamp") == "TIMESTAMP WITH TIME ZONE"
    assert duckdb_type("decimal(23,2)") == "DECIMAL(23,2)"


def test_unknown_tables_and_entities_are_refused():
    tools = make_tools()
    with pytest.raises(ValueError, match="Unknown table"):
        tools.run_quality_check("silver.nope")
    with pytest.raises(ValueError, match="Unknown entity"):
        tools.get_rejections("nope")


def test_inspect_source_file_reads_the_run_raw_dir():
    raw = PROJECT_ROOT / "evals" / ".work" / "pytest-inspect" / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "orders.csv").write_text("order_id,extra\nORD00000001,x\n", encoding="utf-8")
    run = {**RUN_DATA, "runOrError": {**RUN_DATA["runOrError"], "tags": [{"key": "novalake/raw_dir", "value": "evals/.work/pytest-inspect/raw"}]}}
    try:
        report = make_tools([run]).inspect_source_file("orders", RUN_ID)
    finally:
        shutil.rmtree(raw.parent, ignore_errors=True)
    assert report["exists"] and report["row_count"] == 1
    assert report["unexpected_columns"] == ["extra"]
    assert "payment_method" in report["missing_columns"]


def test_raw_dir_override_stays_inside_the_project(monkeypatch):
    monkeypatch.setenv("NOVALAKE_RAW_DIR", "evals/.work/x/raw")
    assert raw_file_path("data/raw/orders.csv") == PROJECT_ROOT.resolve() / "evals/.work/x/raw/orders.csv"
    with pytest.raises(ValueError):
        resolve_raw_dir("../outside")
    monkeypatch.delenv("NOVALAKE_RAW_DIR")
    assert raw_file_path("data/raw/orders.csv") == PROJECT_ROOT / "data/raw/orders.csv"


# --- Read-only SQL --------------------------------------------------------------------------------

duckdb = pytest.importorskip("duckdb")


def local_connection(ref):
    return duckdb.connect()


@pytest.mark.parametrize(
    "sql",
    ["COPY (SELECT 1) TO 'x.csv'", "ATTACH 'x.db'", "INSTALL spatial", "SET threads=1", "PRAGMA version",
     "SELECT 1; SELECT 2", "CREATE TABLE t AS SELECT 1", ""],
)
def test_only_single_select_statements_are_allowed(sql):
    with pytest.raises(QueryRefused):
        validate(duckdb.connect(), sql)


def test_select_runs_with_a_row_cap():
    result = run_query("SELECT range AS n FROM range(10)", limit=3, connect_fn=local_connection)
    assert result.columns == ["n"] and result.rows == [[0], [1], [2]] and result.truncated


def test_hardened_connection_cannot_read_files_or_change_settings():
    connection = harden(duckdb.connect())
    with pytest.raises(duckdb.Error):
        connection.execute(f"SELECT * FROM read_csv('{(PROJECT_ROOT / 'data/raw/orders.csv').as_posix()}')").fetchall()
    with pytest.raises(duckdb.Error):
        connection.execute("SET disabled_filesystems=''")


# --- MCP server -----------------------------------------------------------------------------------

mcp = pytest.importorskip("mcp")


def test_server_exposes_only_read_only_tools():
    from mcp import Client

    from platform_mcp.server import PERMISSION_TIER, build_server

    async def list_tools():
        async with Client(build_server(make_tools())) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(list_tools())
    assert {tool.name for tool in tools} == {
        "list_datasets", "describe_dataset", "list_runs", "get_run_status", "get_asset_checks", "list_branches",
        "get_lineage", "query", "run_quality_check", "get_rejections", "inspect_source_file",
    }
    for tool in tools:
        assert tool.annotations.read_only_hint is True and tool.annotations.destructive_hint is False
        assert (tool.meta or {}).get("novalake/tier") == PERMISSION_TIER == "read"


def test_tool_errors_are_returned_to_the_agent():
    from mcp import Client

    from platform_mcp.server import build_server

    async def call():
        async with Client(build_server(make_tools())) as client:
            return await client.call_tool("describe_dataset", {"name": "nope"})

    result = asyncio.run(call())
    assert "not declared" in result.structured_content["result"]["error"]



def free_port():
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_eval_preflight_lists_the_tools_over_http():
    import threading
    import time

    from evals.agents import MCPEndpoint, check_mcp_server
    from platform_mcp.server import build_server

    port = free_port()
    server = build_server(make_tools())
    run = server.run_streamable_http_async(host="127.0.0.1", port=port, json_response=True, stateless_http=True)
    threading.Thread(target=lambda: asyncio.run(run), daemon=True).start()
    endpoint = MCPEndpoint(url=f"http://127.0.0.1:{port}/mcp")
    deadline = time.monotonic() + 20
    while True:
        try:
            assert check_mcp_server(endpoint, timeout=2) == ("novalake", 11)
            break
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)


def test_eval_preflight_lists_the_tools_over_stdio():
    import sys

    from evals.agents import MCPEndpoint, check_mcp_server

    # The same command shape the host uses inside docker exec: the server module over stdio.
    endpoint = MCPEndpoint(command=(sys.executable, "-m", "platform_mcp.server"))
    assert check_mcp_server(endpoint, timeout=60) == ("novalake", 11)


def test_claude_code_config_matches_the_eval_command():
    from evals.agents import DOCKER_MCP_COMMAND

    config = json.loads((PROJECT_ROOT / ".mcp.json").read_text())["mcpServers"]["novalake"]
    assert config["type"] == "stdio"
    assert [config["command"], *config["args"]] == DOCKER_MCP_COMMAND.split()
