"""Module 7: fault injection, scenarios, diagnosis scoring, and the baseline agent (no services needed)."""

import asyncio
import csv
import json

import pytest

from core.config import RAW_DATA_DIR
from core.contracts import load_contract
from evals.agents import ClaudeCodeAgent, baseline_diagnosis, build_prompt
from evals.diagnosis import ROOT_CAUSES, Diagnosis, Expected, extract_json, load_scenarios, score
from evals.faults import Fault, prepare_raw_dir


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


# --- Scenarios ------------------------------------------------------------------------------------


def test_scenarios_reference_the_contract_and_registry():
    pytest.importorskip("pyspark")
    from core.pipeline import tables

    contract = load_contract()
    checks = {f"{t.layer}/{t.name}:{c.name}" for t in tables() for c in t.checks}
    scenarios = load_scenarios()
    assert len({s.id for s in scenarios}) == len(scenarios) >= 6
    assert {s.expected.root_cause for s in scenarios} >= set(ROOT_CAUSES) - {"none"}
    for scenario in scenarios:
        assert scenario.expected.dataset in contract.entities
        for fault in scenario.faults:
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
