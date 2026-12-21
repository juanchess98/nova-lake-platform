"""Module 7: the platform MCP server and its read-only tools (no services needed)."""

import asyncio
import io
import json
import urllib.request

import pytest

pytest.importorskip("pyspark")  # core.pipeline -> core.quality imports pyspark

from core import cdc  # noqa: E402
from core.catalog import Branch, run_branch_name  # noqa: E402
from core.config import PROJECT_ROOT, WORKSPACE_CHECK_LOG_PREFIX, raw_file_path, resolve_raw_dir  # noqa: E402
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

    def changed_tables(self, name, target="main"):
        self.diffs = getattr(self, "diffs", []) + [(name, target)]
        return ["bronze.orders"]


def fake_query(sql, ref="main", limit=100):
    if sql.startswith("DESCRIBE"):
        return QueryResult(["column_name", "column_type"], [["order_id", "VARCHAR"], ["total_amount", "DECIMAL(13,2)"]], False)
    if "count(*) FILTER" in sql:
        return QueryResult(["order_id"], [[0]], False)
    return QueryResult(["count"], [[3]], False)


class FakeCube:
    """Cube's REST API: records each query and answers with the given rows."""

    def __init__(self, rows=None):
        self.rows = rows if rows is not None else [{"orders.currency": "USD", "orders.revenue": "7017181.98"}]
        self.queries = []

    def load(self, query, strict=True, ref=None):
        self.queries.append(query)
        self.refs = [*getattr(self, "refs", []), ref]
        return self.rows[: query["limit"]]


def make_tools(responses=None, nessie=None, query=fake_query, cdc_probe=None, cube=None):
    return PlatformTools(
        dagster=DagsterClient("http://dagster/graphql", opener=graphql_opener(list(responses or []))),
        marquez=MarquezClient("http://marquez", opener=lambda request: FakeResponse(b"{}")),
        nessie=nessie or FakeNessie(),
        query_runner=query,
        cdc_probe=cdc_probe,
        cube=cube or FakeCube(),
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


def test_get_run_status_includes_checks_a_workspace_registry_adds():
    # Module 9: checks Dagster has not declared arrive as log events (they survive a failed step) and count
    # like the others.
    data = json.loads(json.dumps(RUN_DATA))
    for check, passed, severity in (("has_orders", False, "ERROR"), ("non_negative_hours", False, "WARN"),
                                    ("positive_revenue", True, "ERROR")):
        result = {"asset": "gold/kpis", "check": check, "passed": passed, "severity": severity,
                  "metadata": {"failing_rows": 0 if passed else 2}}
        message = WORKSPACE_CHECK_LOG_PREFIX + json.dumps(result)
        data["logsForRun"]["events"].append({"__typename": "LogMessageEvent", "stepKey": "gold_kpis", "level": "INFO", "message": message})
    data["logsForRun"]["events"].append(
        {"__typename": "LogMessageEvent", "stepKey": "gold_kpis", "level": "INFO", "message": WORKSPACE_CHECK_LOG_PREFIX + "{broken"}
    )
    status = make_tools([data]).get_run_status(RUN_ID)

    assert [c["check"] for c in status["failed_checks"]] == ["has_contract_columns", "has_orders"]
    assert status["failed_checks"][1] == {
        "asset": "gold/kpis", "check": "has_orders", "passed": False, "severity": "ERROR",
        "metadata": {"failing_rows": 2}, "declared": False,
    }  # fmt: skip
    assert [c["check"] for c in status["warning_checks"]] == ["non_negative_hours"]
    assert status["passed_check_count"] == 2
    assert status["error_logs"] == []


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


def test_list_datasets_covers_entities_products_and_the_model():
    names = {dataset["name"]: dataset for dataset in make_tools().list_datasets()["datasets"]}
    assert len(names) == 19
    assert names["daily_revenue"]["tables"] == ["gold.daily_revenue"]
    assert names["fct_orders"]["tables"] == ["model.fct_orders"] and names["fct_orders"]["kind"] == "model_table"


def test_describe_dataset_names_the_check_of_each_model_relationship():
    described = make_tools().describe_dataset("fct_order_items")
    keys = {fk["column"]: fk for fk in described["foreign_keys"]}

    assert described["grain"] == ["order_item_id"]
    assert keys["product_id"] == {
        "column": "product_id", "references": "dim_product.product_id", "reference_check": "product_id_in_dim_product"
    }
    checks = {check["name"] for check in described["tables"][0]["checks"]}
    assert {fk["reference_check"] for fk in keys.values()} <= checks


def test_quality_check_reports_type_drift_against_the_contract():
    result = make_tools().run_quality_check("silver.orders")
    columns = next(check for check in result["checks"] if check["check"] == "matches_contract_columns")
    assert not columns["passed"]
    assert columns["type_mismatches"]["total_amount"] == {"expected": "DECIMAL(12,2)", "actual": "DECIMAL(13,2)"}
    assert "customer_id" in columns["missing_columns"]


def test_contract_types_map_to_duckdb_types():
    assert duckdb_type("timestamp") == "TIMESTAMP WITH TIME ZONE"
    assert duckdb_type("decimal(23,2)") == "DECIMAL(23,2)"


def test_list_metrics_serves_the_governed_measures_and_where_to_group_them():
    metrics = make_tools().list_metrics()
    measures = {measure["name"]: measure for measure in metrics["measures"]}
    revenue = measures["orders.revenue"]
    assert revenue["owner"] and revenue["version"] and "completed" in revenue["description"]
    assert "sales.revenue" in revenue["also_in_views"]
    assert "customers" in metrics["joins"]["orders"]
    assert {"name": "customers.country", "type": "string"} in metrics["dimensions"]["customers"]


def test_query_metric_builds_a_cube_query_on_main_and_returns_numbers():
    cube = FakeCube()
    result = make_tools(cube=cube).query_metric(
        ["orders.revenue"],
        ["orders.currency"],
        filters=[{"member": "customers.country", "operator": "equals", "values": "CL"}],
        time_range={"dimension": "orders.order_date", "date_range": ["2025-01-01", "2025-12-31"], "granularity": "month"},
        order={"orders.revenue": "desc"},
        limit=10,
    )
    assert cube.queries == [{
        "measures": ["orders.revenue"],
        "dimensions": ["orders.currency"],
        "timeDimensions": [{"dimension": "orders.order_date", "dateRange": ["2025-01-01", "2025-12-31"], "granularity": "month"}],
        "filters": [{"member": "customers.country", "operator": "equals", "values": ["CL"]}],
        "order": {"orders.revenue": "desc"},
        "limit": 11,  # one more row than asked: tells a complete answer from a truncated one
    }]
    assert result["ref"] == "main" and result["query"]["limit"] == 10
    assert result["rows"] == [{"orders.currency": "USD", "orders.revenue": 7017181.98}]
    assert result["truncated"] is False
    assert result["measures"]["orders.revenue"]["owner"] == "team:novalake-platform"


def test_query_metric_resolves_view_members_to_their_governed_measure():
    result = make_tools(cube=FakeCube(rows=[{"sales.revenue": "10"}, {"sales.revenue": "5"}])).query_metric(
        ["sales.revenue"], limit=1
    )
    assert result["measures"]["sales.revenue"]["measure"] == "orders.revenue"
    assert result["rows"] == [{"sales.revenue": 10}] and result["truncated"] is True


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"measures": []}, "at least one measure"),
        ({"measures": ["orders.total_amount"]}, "not a measure"),  # a column, not a governed measure
        ({"measures": ["orders.revenue"], "dimensions": ["orders.revenue"]}, "not a dimension"),
        ({"measures": ["orders.revenue"], "time_range": {"dimension": "orders.currency"}}, "not a time dimension"),
        ({"measures": ["orders.revenue"], "filters": [{"member": "orders.currency", "operator": "like"}]}, "operator"),
        ({"measures": ["orders.revenue"], "order": {"orders.currency": "desc"}}, "order"),
        ({"measures": ["orders.revenue"], "limit": 5000}, "limit"),
    ],
)
def test_query_metric_refuses_what_is_not_governed_or_not_valid(arguments, message):
    cube = FakeCube()
    with pytest.raises(ValueError, match=message):
        make_tools(cube=cube).query_metric(**arguments)
    assert cube.queries == []


def test_unknown_tables_and_entities_are_refused():
    tools = make_tools()
    with pytest.raises(ValueError, match="Unknown table"):
        tools.run_quality_check("silver.nope")
    with pytest.raises(ValueError, match="Unknown entity"):
        tools.get_rejections("nope")


def test_inspect_source_file_reads_the_run_raw_dir(tmp_path, monkeypatch):
    # A temporary project root: the suite also runs on read-only checkouts (agent workspaces, Module 9).
    monkeypatch.setattr("core.config.PROJECT_ROOT", tmp_path)
    raw = tmp_path / "evals" / ".work" / "pytest-inspect" / "raw"
    raw.mkdir(parents=True)
    (raw / "orders.csv").write_text("order_id,extra\nORD00000001,x\n", encoding="utf-8")
    run = {**RUN_DATA, "runOrError": {**RUN_DATA["runOrError"], "tags": [{"key": "novalake/raw_dir", "value": "evals/.work/pytest-inspect/raw"}]}}
    report = make_tools([run]).inspect_source_file("orders", RUN_ID)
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


def test_arrays_come_back_as_lists():
    result = run_query("SELECT ['invalid_payment_status', 'unknown_order'] AS reasons", connect_fn=local_connection)
    assert result.rows == [[["invalid_payment_status", "unknown_order"]]]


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
        "list_environments", "list_datasets", "describe_dataset", "list_runs", "get_run_status", "get_asset_checks", "list_branches",
        "get_lineage", "query", "run_quality_check", "get_rejections", "inspect_source_file", "get_ingestion_status",
        "get_change_policy", "locate_source", "list_metrics", "query_metric", "get_table_history", "get_environment_health", "diagnose_run", "list_incidents", "compare_data",
        "list_docs", "read_doc", "search_docs",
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


def test_get_change_policy_answers_agents_before_they_act():
    # ADR-021: an agent asks who decides a change and what it needs, by path or by change id.
    from mcp import Client

    from platform_mcp.server import build_server

    async def call(target):
        async with Client(build_server(make_tools())) as client:
            return (await client.call_tool("get_change_policy", {"target": target})).structured_content["result"]

    by_path = asyncio.run(call("metadata/definitions/top_products.yaml"))
    by_change = asyncio.run(call("change_kpi_meaning"))
    unknown = asyncio.run(call("nowhere.txt"))

    assert by_path["item"]["type"] == "product_definition" and by_path["item"]["level"]["id"] == "L3"
    assert by_change["change"]["version_bump"] == "major" and by_change["change"]["level"]["name"] == "Contract"
    assert "Change ids:" in unknown["error"]



def free_port():
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def local_http_is_rewritten() -> bool:
    """True when something on this host rewrites local HTTP responses (no uvicorn or MCP involved).

    Some antivirus web shields (Avast on Windows) turn a ``content-length`` response to a POST between two local
    sockets into ``transfer-encoding: chunked`` without chunking the body, so every HTTP client fails to read it. The
    platform avoids local MCP-over-HTTP on such hosts (``.mcp.json`` uses stdio); this probe tells that host
    apart from a broken server.
    """
    import socket
    import threading

    body = b'{"ok":true}'
    response = b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: %d\r\n\r\n" % len(body) + body
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)

        def serve():
            connection, _ = listener.accept()
            with connection:
                connection.recv(65536)
                connection.sendall(response)

        threading.Thread(target=serve, daemon=True).start()
        received = b""
        with socket.create_connection(listener.getsockname(), timeout=5) as client:
            # A POST, like MCP: the rewrite seen on Windows hosts leaves responses to GET alone.
            client.sendall(b"POST /mcp HTTP/1.1\r\nHost: probe\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
            while part := client.recv(65536):
                received += part
    headers = received.partition(b"\r\n\r\n")[0].lower()
    return b"content-length" not in headers


def test_eval_preflight_lists_the_tools_over_http():
    import threading
    import time

    if local_http_is_rewritten():
        pytest.skip("Security software on this host rewrites local HTTP responses (content-length -> unframed chunked)")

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
            assert check_mcp_server(endpoint, timeout=2) == ("novalake", 25)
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
    assert check_mcp_server(endpoint, timeout=60) == ("novalake", 25)


def test_claude_code_config_matches_the_eval_command():
    from evals.agents import DOCKER_MCP_COMMAND

    config = json.loads((PROJECT_ROOT / ".mcp.json").read_text())["mcpServers"]["novalake"]
    assert config["type"] == "stdio"
    assert [config["command"], *config["args"]] == DOCKER_MCP_COMMAND.split()


class FakeCdcProbe:
    """Orders consumed up to 15000 of 15040 on main; payments still loaded from CSV; Kafka Connect paused."""

    def connector(self):
        return cdc.ConnectorStatus(cdc.CONNECTOR_NAME, "PAUSED", [{"id": 0, "state": "PAUSED"}])

    def offsets(self, topics):
        return {name: {0: {"earliest": 0, "end": 15040}} for name in topics if name.endswith((".orders", ".payments"))}

    def slot(self):
        return {"slot": cdc.SLOT_NAME, "active": False, "retained_wal_bytes": 81920}

    def properties(self, namespace, table, ref):
        if table == "orders" and namespace == "bronze":
            return {cdc.OFFSETS_PROPERTY: cdc.encode_offsets(cdc.topic("orders"), {0: 15000})}
        if table == "orders" and namespace == "silver":
            return {cdc.WATERMARK_PROPERTY: "2026-12-03 03:51:00.000000"}
        return {"format-version": "2"} if table == "payments" else {}


def test_ingestion_status_reports_connector_lag_and_watermarks():
    status = make_tools(cdc_probe=FakeCdcProbe()).get_ingestion_status("main")
    entities = {row["entity"]: row for row in status["entities"]}

    assert status["connector"]["state"] == "PAUSED" and not status["connector"]["running"]
    assert status["replication_slot"]["retained_wal_bytes"] == 81920
    assert entities["orders"]["bronze_source"] == "cdc" and entities["orders"]["lag_events"] == 40
    assert entities["orders"]["silver_watermark"] == "2026-12-03 03:51:00.000000"
    assert entities["payments"]["bronze_source"] == "csv" and entities["payments"]["lag_events"] == 15040
    assert not entities["customers"]["topic_exists"] and entities["customers"]["bronze_source"] == "missing"
    assert status["total_lag_events"] == 40 + 15040


def test_ingestion_status_survives_unreachable_services():
    class Down(FakeCdcProbe):
        def connector(self):
            raise cdc.CdcError("Kafka Connect at http://kafka-connect:8083 is unreachable")

        def offsets(self, topics):
            raise cdc.CdcError("Kafka at kafka:9092 is unreachable")

    status = make_tools(cdc_probe=Down()).get_ingestion_status()
    assert status["connector"]["state"] == "UNREACHABLE" and "kafka_error" in status
    assert status["total_lag_events"] == 0


def test_launched_runs_carry_their_environment_partition():
    repositories = {"repositoriesOrError": {"__typename": "RepositoryConnection", "nodes": [
        {"name": "__repository__", "location": {"name": "novalake"}, "pipelines": [{"name": "novalake_eval"}]}]}}
    launched = {"launchRun": {"__typename": "LaunchRunSuccess", "run": {"runId": RUN_ID}}}
    opener = graphql_opener([repositories, launched, dict(repositories), dict(launched)])
    client = DagsterClient("http://dagster/graphql", opener=opener)

    assert client.launch_run("novalake_eval", tags={"novalake/source": "csv"}) == RUN_ID
    client.launch_run("novalake_eval", partition="dev")
    tags = [{t["key"]: t["value"] for t in sent["variables"]["executionParams"]["executionMetadata"]["tags"]}
            for sent in opener.sent[1::2]]
    assert tags == [{"novalake/source": "csv", "dagster/partition": "main"}, {"dagster/partition": "dev"}]



def runs_response(*partitions):
    return {"runsOrError": {"__typename": "Runs", "results": [
        {**RUN_DATA["runOrError"], "tags": [{"key": "dagster/partition", "value": p}] if p else []} for p in partitions
    ]}}


def eval_runs_response(*workspaces):
    return {"runsOrError": {"__typename": "Runs", "results": [
        {**RUN_DATA["runOrError"], "runId": f"{index:08d}-0000-0000-0000-000000000000", "jobName": "novalake_eval",
         "tags": [{"key": "novalake/workspace", "value": w}] if w else []}
        for index, w in enumerate(workspaces)
    ]}}


def test_list_environments_reports_branches_features_and_latest_runs():
    nessie = FakeNessie(["main", "dev", "feature/orders-fix", "run-1a2b3c4d"])
    tools = make_tools(
        [runs_response("uat", None), runs_response(), runs_response("dev"), runs_response(),
         eval_runs_response("ws-1a2b3c4d", None, "ws-1a2b3c4d", "ws-5e6f7a8b")],
        nessie=nessie,
    )
    result = tools.list_environments()

    by_name = {e["name"]: e for e in result["environments"]}
    assert list(by_name) == ["main", "uat", "dev", "feature/orders-fix"]
    assert result["production"] == "main" and by_name["main"]["production"]
    assert by_name["uat"]["nessie_hash"] is None and by_name["uat"]["latest_run"] is None  # no branch yet
    assert by_name["dev"]["latest_run"]["run_id"] == RUN_ID
    assert by_name["feature/orders-fix"]["kind"] == "feature"
    assert by_name["feature/orders-fix"]["lineage_namespace"] == "novalake-feature-orders-fix"
    # A feature's data is compared with the environment it came from (ADR-024).
    assert by_name["feature/orders-fix"]["created_from"] == "dev"
    assert by_name["feature/orders-fix"]["changed_tables"] == ["bronze.orders"]
    assert nessie.diffs == [("feature/orders-fix", "dev")]
    # Agent workspaces are features owned by an agent: one entry each, with its latest validation run.
    workspaces = result["agent_workspaces"]
    assert [(w["id"], w["owner"], w["git_branch"]) for w in workspaces] == [
        ("ws-1a2b3c4d", "agent", "agent/ws-1a2b3c4d"), ("ws-5e6f7a8b", "agent", "agent/ws-5e6f7a8b")]
    assert workspaces[0]["latest_run"]["run_id"].startswith("00000000")
    sent = tools.dagster._open.sent
    assert sent[2]["variables"]["filter"]["tags"] == [{"key": "dagster/partition", "value": "dev"}]


def test_console_actions_run_on_no_environment():
    tools = make_tools([{"runsOrError": {"__typename": "Runs", "results": [
        {**RUN_DATA["runOrError"], "jobName": "novalake_ops",
         "tags": [{"key": "novalake/kind", "value": "ops"}, {"key": "novalake/action", "value": "resume_cdc"}]}]}}])
    assert [run["environment"] for run in tools.list_runs()["runs"]] == ["platform"]


def test_runs_report_their_environment_and_filter_by_it():
    tools = make_tools([runs_response("dev", None)])
    runs = tools.list_runs(env="dev")["runs"]

    assert [run["environment"] for run in runs] == ["dev", "main"]  # runs before environments ran on main
    assert tools.dagster._open.sent[0]["variables"]["filter"]["tags"] == [{"key": "dagster/partition", "value": "dev"}]
    with pytest.raises(ValueError):
        tools.list_runs(env="prod")


def test_branches_are_marked_with_their_environment():
    tools = make_tools(nessie=FakeNessie(["main", "dev", "feature/x1", "run-1a2b3c4d", "scratch"]))
    kinds = {b["name"]: (b.get("environment"), b["kind"]) for b in tools.list_branches()["branches"]}

    assert kinds == {
        "main": ("main", "environment"), "dev": ("dev", "environment"), "feature/x1": ("feature/x1", "feature"),
        "run-1a2b3c4d": (None, "run"), "scratch": (None, "other"),
    }


def test_query_metric_previews_other_environments_and_says_so():
    cube = FakeCube()
    tools = make_tools(cube=cube)
    main = tools.query_metric(["orders.revenue"], ["orders.currency"])
    dev = tools.query_metric(["orders.revenue"], ["orders.currency"], env="dev")

    assert cube.refs == [None, "dev"]  # main reads Cube's default; dev asks for its branch
    assert main["ref"] == "main" and "preview" not in main
    assert dev["ref"] == "dev" and dev["environment"] == "dev" and "not published" in dev["preview"]


def test_lineage_reads_the_environment_namespace():
    asked = []

    def opener(request):
        asked.append(request.full_url)
        return FakeResponse(b"{}")

    tools = make_tools()
    tools.marquez = MarquezClient("http://marquez", opener=opener)
    assert tools.get_lineage("gold.daily_revenue", env="dev")["environment"] == "dev"
    tools.get_lineage("gold.daily_revenue")
    assert "novalake-dev" in asked[0] and "novalake-dev" not in asked[1]



def test_production_runs_include_the_runs_from_before_environments():
    # Runs launched before ADR-024 have no partition tag: they ran on main.
    tools = make_tools([runs_response("dev", None, "main")])
    runs = tools.list_runs(limit=5, env="main")["runs"]

    assert [run["environment"] for run in runs] == ["main", "main"]
    assert "tags" not in tools.dagster._open.sent[0]["variables"]["filter"]  # filtered after reading
