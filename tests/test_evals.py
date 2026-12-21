"""Module 7: fault injection, scenarios, diagnosis scoring, and the baseline agent (no services needed)."""

import asyncio
import csv
import json

import pytest

from core.config import RAW_DATA_DIR
from core.contracts import load_contract
from evals.agents import ClaudeCodeAgent, baseline_diagnosis, build_prompt
from evals.diagnosis import ROOT_CAUSES, Diagnosis, Expected, extract_json, load_scenarios, score
from evals.faults import Fault, feed_faults, prepare_raw_dir
from platform_mcp.diagnosis import ALL_DATASETS


def read(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


# --- Faults ---------------------------------------------------------------------------------------


def test_faults_change_only_the_copy(tmp_path):
    original = read(RAW_DATA_DIR / "orders.csv")
    raw = prepare_raw_dir(
        tmp_path / "raw",
        [
            Fault("drop_column", "orders", {"column": "payment_method"}),
            Fault("add_column", "products", {"column": "discount_code", "value": "NONE"}),
            Fault("delete_file", "shipments"),
            Fault("truncate_file", "customers"),
            Fault("set_values", "payments", {"column": "payment_status", "value": "refunded", "fraction": 0.5, "seed": 1}),
        ],
    )
    assert "payment_method" not in read(raw / "orders.csv")[0]
    assert read(raw / "products.csv")[0][-1] == "discount_code"
    assert not (raw / "shipments.csv").exists()
    assert len(read(raw / "customers.csv")) == 1
    statuses = [row[4] for row in read(raw / "payments.csv")[1:]]
    assert 0.4 < statuses.count("refunded") / len(statuses) < 0.6
    assert read(RAW_DATA_DIR / "orders.csv") == original  # data/raw is never modified


def test_set_values_is_deterministic(tmp_path):
    fault = Fault("set_values", "orders", {"column": "order_status", "value": "lost", "fraction": 0.1, "seed": 3})
    first = read(prepare_raw_dir(tmp_path / "a", [fault]) / "orders.csv")
    second = read(prepare_raw_dir(tmp_path / "b", [fault]) / "orders.csv")
    assert first == second


def test_unknown_fault_kind_is_rejected():
    with pytest.raises(ValueError):
        Fault("melt", "orders")
    with pytest.raises(ValueError):
        Fault("drop_column")  # file faults name the entity


class FakeConnect:
    def __init__(self):
        self.calls = []

    def pause(self):
        self.calls.append("pause")

    def resume(self):
        self.calls.append("resume")

    def status(self):
        from core import cdc

        return cdc.ConnectorStatus(cdc.CONNECTOR_NAME, "PAUSED" if self.calls[-1] == "pause" else "RUNNING")


class FakeSource:
    """Records what the add_source_column fault does to ops; each change publishes one event per row."""

    def __init__(self):
        self.calls, self.offset = [], 1000

    def keys(self, entity, rows):
        return [f"PROD{i:06d}" for i in range(1, rows + 1)]

    def end_offset(self, entity):
        return self.offset

    def wait_for_events(self, entity, since, count):
        self.calls.append(("wait", since, count))

    def add_column(self, entity, column, value, keys):
        self.calls.append(("add", entity, column, value, len(keys)))
        self.offset += len(keys)

    def drop_column(self, entity, column, keys):
        self.calls.append(("drop", entity, column, len(keys)))
        self.offset += len(keys)


def test_source_column_fault_is_captured_before_the_run_and_undone_after():
    source = FakeSource()
    fault = Fault("add_source_column", "products", {"column": "discount_code", "value": "SPRING25", "rows": 3})
    with pytest.raises(RuntimeError):
        with feed_faults([fault], source=source):
            assert source.calls == [("add", "products", "discount_code", "SPRING25", 3), ("wait", 1000, 3)]
            raise RuntimeError("the run failed")
    # Dropped, and the same rows touched again so their latest events no longer carry the column.
    assert source.calls[2:] == [("drop", "products", "discount_code", 3), ("wait", 1003, 3)]

    with pytest.raises(ValueError):
        with feed_faults([Fault("add_source_column", "products", {"column": "x; DROP TABLE ops.orders"})], source=FakeSource()):
            pass
    with pytest.raises(ValueError):
        Fault("add_source_column")  # needs the entity whose table changes


def test_feed_faults_pause_the_connector_and_always_resume_it(tmp_path):
    from evals.run import run_tags

    client = FakeConnect()
    with pytest.raises(RuntimeError):
        with feed_faults([Fault("pause_connector")], client=client):
            assert client.calls == ["pause"]
            raise RuntimeError("the run failed")
    assert client.calls == ["pause", "resume"]

    untouched = FakeConnect()
    with feed_faults([Fault("drop_column", "orders", {"column": "payment_method"})], client=untouched):
        pass
    assert untouched.calls == []

    # Feed scenarios load Bronze through CDC with the files untouched; file scenarios force CSV.
    by_id = {scenario.id: scenario for scenario in load_scenarios()}
    assert run_tags(by_id["cdc_connector_paused"], "abcd") == {"novalake/source": "cdc", "novalake/eval": "abcd"}
    csv_tags = run_tags(by_id["missing_column_orders"], "abcd")
    assert csv_tags["novalake/raw_dir"] == "evals/.work/abcd/raw" and csv_tags["novalake/source"] == "csv"
    raw = prepare_raw_dir(tmp_path / "raw", [Fault("pause_connector")])
    assert read(raw / "orders.csv") == read(RAW_DATA_DIR / "orders.csv")


# --- Scenarios ------------------------------------------------------------------------------------


def test_scenarios_reference_the_contract_and_registry():
    pytest.importorskip("pyspark")
    from core.pipeline import tables

    contract = load_contract()
    checks = {f"{t.layer}/{t.name}:{c.name}" for t in tables() for c in t.checks}
    scenarios = load_scenarios()
    assert len({s.id for s in scenarios}) == len(scenarios) >= 6
    assert {s.expected.root_cause for s in scenarios} >= set(ROOT_CAUSES) - {"none", "unknown"}  # unknown: no fault is designed to be unrecognized
    for scenario in scenarios:
        assert scenario.expected.dataset in contract.entities or (scenario.source == "cdc" and scenario.expected.dataset == ALL_DATASETS)
        for fault in scenario.faults:
            if fault.on_feed:
                continue
            assert fault.entity in contract.entities
            if "column" in fault.params and fault.kind != "add_column":
                assert fault.params["column"] in contract.entities[fault.entity].column_names
        for check in scenario.expected.checks:
            assert check in checks, check


# --- Diagnosis and scoring ------------------------------------------------------------------------

EXPECTED = Expected("failed", "missing_columns", "orders", ("bronze/orders:has_contract_columns",))


def test_a_correct_diagnosis_scores_one():
    diagnosis = Diagnosis("failed", "missing_columns", "novalake.bronze.orders", ["bronze.orders: has_contract_columns"])
    result = score(EXPECTED, diagnosis)
    assert result.total == 1.0 and result.passed


def test_wrong_cause_and_dataset_fail():
    result = score(EXPECTED, Diagnosis("failed", "invalid_values", "customers", []))
    assert result.total == pytest.approx(0.1) and not result.passed


def test_diagnosis_json_is_found_in_agent_text():
    text = 'Here it is:\n```json\n{"root_cause": "missing_columns", "dataset": "orders"}\n```'
    assert extract_json(text) == {"root_cause": "missing_columns", "dataset": "orders"}
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json("no json") is None


def test_prompt_does_not_reveal_the_scenario():
    prompt = build_prompt("1a2b3c4d")
    assert "1a2b3c4d" in prompt
    for scenario in load_scenarios():
        assert scenario.id not in prompt


def test_claude_agent_is_limited_to_the_novalake_tools():
    command = ClaudeCodeAgent(binary="claude").command("prompt", "mcp.json")
    assert command[command.index("--tools") + 1] == ""
    assert command[command.index("--allowedTools") + 1] == "mcp__novalake"
    assert "--strict-mcp-config" in command
    schema = json.loads(command[command.index("--json-schema") + 1])
    assert schema["properties"]["root_cause"]["enum"] == list(ROOT_CAUSES)


# --- Baseline agent -------------------------------------------------------------------------------


class FakeResult:
    def __init__(self, payload):
        self.structured_content = {"result": payload}


class FakeClient:
    def __init__(self, status, rejections=None):
        self.status = status
        self.rejections = rejections or {}

    async def call_tool(self, name, arguments):
        if name == "get_run_status":
            return FakeResult(self.status)
        return FakeResult(self.rejections[arguments["entity"]])


def diagnose(status, rejections=None):
    return asyncio.run(baseline_diagnosis(FakeClient(status, rejections), "run"))


def check(asset, name, severity="ERROR"):
    return {"asset": asset, "check": name, "severity": severity, "passed": False, "metadata": {}}


def test_baseline_reads_failed_checks():
    diagnosis = diagnose({"status": "FAILURE", "failed_checks": [check("bronze/orders", "has_contract_columns")]})
    assert (diagnosis.root_cause, diagnosis.dataset, diagnosis.run_outcome) == ("missing_columns", "orders", "failed")
    assert diagnosis.failed_checks == ["bronze/orders:has_contract_columns"]
    empty = diagnose({"status": "FAILURE", "failed_checks": [check("bronze/customers", "not_empty")]})
    assert (empty.root_cause, empty.dataset) == ("empty_source_file", "customers")


def test_baseline_reads_step_errors_and_the_job_error_log():
    status = {
        "status": "FAILURE",
        "step_failures": [{"step": "bronze_shipments", "error": "External execution process failed with code 1"}],
        "error_logs": [{"step": "bronze_shipments", "message": "Job bronze_shipments failed: FileNotFoundError: Raw dataset not found"}],
    }
    diagnosis = diagnose(status)
    assert (diagnosis.root_cause, diagnosis.dataset) == ("missing_source_file", "shipments")


def test_baseline_reads_warnings_and_quarantine():
    unexpected = diagnose({"status": "SUCCESS", "warning_checks": [check("bronze/products", "no_unexpected_columns", "WARN")]})
    assert (unexpected.root_cause, unexpected.run_outcome) == ("unexpected_columns", "succeeded_with_warnings")

    status = {"status": "SUCCESS", "nessie_branch": "run-x", "warning_checks": [
        check("quarantine/order_items", "no_rejected_rows", "WARN"), check("quarantine/orders", "no_rejected_rows", "WARN")]}
    rejections = {
        # Seen in the broken_references scenario: the cascade reason can outnumber the cause.
        "order_items": {"entity": "order_items", "rejected_rows": 900,
                        "rejections_by_reason": {"order_subtotal_mismatch": 950, "unknown_product": 900}},
        "orders": {"entity": "orders", "rejected_rows": 10, "rejections_by_reason": {"order_subtotal_mismatch": 10}},
    }
    diagnosis = diagnose(status, rejections)
    assert (diagnosis.root_cause, diagnosis.dataset) == ("broken_references", "order_items")


def test_baseline_reads_a_stopped_change_feed():
    warnings = [check(f"bronze/{entity}", "cdc_connector_running", "WARN") for entity in ("orders", "payments")]
    diagnosis = diagnose({"status": "SUCCESS", "warning_checks": warnings})
    assert (diagnosis.root_cause, diagnosis.dataset, diagnosis.run_outcome) == ("cdc_connector_down", "all", "succeeded_with_warnings")
    assert diagnosis.failed_checks == ["bronze/orders:cdc_connector_running", "bronze/payments:cdc_connector_running"]




def test_baseline_reads_wal_kept_for_the_feed():
    warnings = [check(f"bronze/{entity}", "replication_slot_wal_in_range", "WARN") for entity in ("orders", "payments")]
    diagnosis = diagnose({"status": "SUCCESS", "warning_checks": warnings})
    assert (diagnosis.root_cause, diagnosis.dataset) == ("wal_retained", "all")


def test_the_wal_scenario_lowers_the_threshold_on_the_evaluation_run_only():
    from evals.diagnosis import load_scenarios
    from evals.run import WAL_WARN_TAG, run_tags

    scenario = next(s for s in load_scenarios() if s.id == "cdc_wal_retained")
    assert scenario.source == "cdc" and run_tags(scenario, "t")[WAL_WARN_TAG] == "1"
    from orchestration.assets import run_env

    assert run_env("1a2b3c4d-0000", "novalake_eval", wal_warn_bytes="1")["NOVALAKE_CDC_WAL_WARN_BYTES"] == "1"
    with pytest.raises(ValueError, match="wal_warn_bytes"):
        run_env("1a2b3c4d-0000", "novalake_pipeline", wal_warn_bytes="1")


# --- MCP endpoint and preflight -------------------------------------------------------------------


def test_claude_agent_reaches_the_server_over_stdio_from_the_host():
    from evals.agents import DOCKER_MCP_COMMAND, MCPEndpoint

    endpoint = MCPEndpoint.from_args("http://localhost:8765/mcp", DOCKER_MCP_COMMAND)
    config = ClaudeCodeAgent(endpoint, binary="claude").mcp_config()["mcpServers"]["novalake"]
    assert config == {
        "type": "stdio",
        "command": "docker",
        "args": ["exec", "-i", "novalake-mcp", "python", "-m", "platform_mcp.server"],
    }
    http = ClaudeCodeAgent(MCPEndpoint.from_args("http://mcp:8765/mcp"), binary="claude").mcp_config()
    assert http["mcpServers"]["novalake"] == {"type": "http", "url": "http://mcp:8765/mcp"}


def test_baseline_needs_http():
    from evals.agents import DOCKER_MCP_COMMAND, BaselineAgent, MCPEndpoint

    with pytest.raises(ValueError):
        BaselineAgent(MCPEndpoint.from_args("http://mcp:8765/mcp", DOCKER_MCP_COMMAND))


def http_response(body: bytes) -> bytes:
    head = b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: %d\r\nconnection: close\r\n\r\n"
    return head % len(body) + body


def serve(responses):
    """A TCP server that answers its next requests with ``responses``, in order; returns its URL."""
    import socket
    import threading

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(len(responses))

    def answer():
        for raw in responses:
            connection, _ = listener.accept()
            with connection:
                connection.recv(65536)
                connection.sendall(raw)
        listener.close()

    threading.Thread(target=answer, daemon=True).start()
    return f"http://127.0.0.1:{listener.getsockname()[1]}/fake"  # not /mcp: host security software may rewrite it


INIT_REPLY = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "novalake", "version": "1"}}}).encode()
ACCEPTED = b"HTTP/1.1 202 Accepted\r\ncontent-length: 0\r\nconnection: close\r\n\r\n"


def test_preflight_counts_the_tools_over_http():
    from evals.agents import MCPEndpoint, check_mcp_server

    tools = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "a"}, {"name": "b"}]}}).encode()
    url = serve([http_response(INIT_REPLY), ACCEPTED, http_response(tools)])
    assert check_mcp_server(MCPEndpoint(url=url), timeout=5) == ("novalake", 2)


def test_preflight_rejects_a_rewritten_tool_list():
    from evals.agents import MCPEndpoint, MCPUnavailable, check_mcp_server

    # Seen on a host with Avast: initialize passed, then tools/list came back as a chunked header over an
    # unchunked body, so the agent connected but saw no tools.
    mangled = b'HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\ncontent-type: application/json\r\n\r\n{"jsonrpc":"2.0"}'
    url = serve([http_response(INIT_REPLY), ACCEPTED, mangled])
    with pytest.raises(MCPUnavailable, match="security software"):
        check_mcp_server(MCPEndpoint(url=url), timeout=5)


def test_preflight_rejects_a_closed_port_and_a_missing_command():
    import socket

    from evals.agents import MCPEndpoint, MCPUnavailable, check_mcp_server

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with pytest.raises(MCPUnavailable):
        check_mcp_server(MCPEndpoint(url=f"http://127.0.0.1:{port}/mcp"), timeout=5)
    with pytest.raises(MCPUnavailable, match="run_job up"):
        check_mcp_server(MCPEndpoint(command=("novalake-no-such-command",)), timeout=5)


FAKE_STDIO_SERVER = """
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    if message.get("id") == 1:
        print(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "x"}}}), flush=True)
    if message.get("id") == 2:
        print(json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": []}}), flush=True)
"""


def test_preflight_over_stdio_with_a_server_that_lists_no_tools():
    import sys

    from evals.agents import MCPEndpoint, MCPUnavailable, check_mcp_server

    with pytest.raises(MCPUnavailable, match="list its tools"):
        check_mcp_server(MCPEndpoint(command=(sys.executable, "-c", FAKE_STDIO_SERVER)), timeout=20)
