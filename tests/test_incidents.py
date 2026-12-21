"""Incidents that explain themselves (Module 12, feature 1): the diagnosis rules, incidents, and the tools."""

import pytest

from evals.diagnosis import load_scenarios
from platform_mcp import diagnosis
from platform_mcp.tools import downstream_tables
from tests.test_platform_mcp import RUN_DATA, RUN_ID, FakeNessie, make_tools


def failing(asset, check, severity="ERROR"):
    return {"asset": asset, "check": check, "severity": severity, "passed": False, "metadata": {}}


def status_of(scenario):
    """The evidence a run of the scenario leaves, as get_run_status reports it."""
    expected = scenario.expected
    checks = [failing(*item.split(":"), "ERROR" if expected.run_outcome == "failed" else "WARN") for item in expected.checks]
    status = {"run_id": scenario.id, "status": "FAILURE" if expected.run_outcome == "failed" else "SUCCESS",
              "failed_checks": checks if expected.run_outcome == "failed" else [],
              "warning_checks": checks if expected.run_outcome != "failed" else []}
    if expected.root_cause == "missing_source_file":
        status["step_failures"] = [{"step": f"bronze_{expected.dataset}", "error": "Step failed"}]
        status["error_logs"] = [{"step": f"bronze_{expected.dataset}", "message": "FileNotFoundError: shipments.csv"}]
    return status


def rejections_of(scenario):
    reason = "unknown_product" if scenario.expected.root_cause == "broken_references" else "invalid_payment_method"
    return {scenario.expected.dataset: {"entity": scenario.expected.dataset, "rejected_rows": 40,
                                        "rejections_by_reason": {"order_subtotal_mismatch": 90, reason: 40}}}


@pytest.mark.parametrize("scenario", load_scenarios(), ids=lambda s: s.id)
def test_every_evaluation_scenario_gets_its_expected_cause(scenario):
    status = status_of(scenario)
    found = diagnosis.diagnose(status, rejections_of(scenario))
    assert (found["cause"], found["dataset"], found["run_outcome"]) == (
        scenario.expected.root_cause, scenario.expected.dataset, scenario.expected.run_outcome)
    assert found["known"] and found["summary"] and found["recommended_action"]


def test_a_failure_the_rules_do_not_know_is_unknown_with_its_evidence():
    found = diagnosis.diagnose({"status": "FAILURE", "failed_checks": [failing("silver/orders", "unique_order_id")]})
    assert (found["cause"], found["known"], found["dataset"]) == ("unknown", False, "orders")
    assert "silver/orders:unique_order_id" in found["evidence"][0]
    step = diagnosis.diagnose({"status": "FAILURE", "step_failures": [{"step": "gold_daily_revenue", "error": "OOM"}]})
    assert step["cause"] == "unknown" and "OOM" in step["evidence"][0]
    assert diagnosis.diagnose({"status": "FAILURE"})["cause"] == "unknown"
    # Seen on main: a Nessie merge answered 404 while publishing. Not a missing source file, and no dataset.
    publish = diagnosis.diagnose({"status": "FAILURE", "step_failures": [
        {"step": "catalog__main", "error": "NessieError: Nessie API returned HTTP 404: Not Found"}]})
    assert (publish["cause"], publish["dataset"], publish["known"]) == ("unknown", "", False)
    assert diagnosis.diagnose({"status": "SUCCESS"})["cause"] == "none"



def test_a_built_table_off_contract_points_at_its_job_not_a_source():
    """Seen in a feature: a Gold builder that dropped a column. Bronze keeps the source's wording."""
    gold = diagnosis.diagnose({"status": "FAILURE",
                               "failed_checks": [failing("gold/payment_success_rate", "matches_contract_schema")]})
    assert (gold["cause"], gold["dataset"]) == ("missing_columns", "payment_success_rate")
    assert "job that builds payment_success_rate" in gold["summary"] and "fix the job" in gold["recommended_action"]
    bronze = diagnosis.diagnose({"status": "FAILURE",
                                 "failed_checks": [failing("bronze/orders", "has_contract_columns")]})
    assert "source of orders" in bronze["summary"] and "fix the source" in bronze["recommended_action"]

def test_rejections_are_read_only_when_quarantine_is_the_only_evidence():
    quarantine = failing("quarantine/payments", "no_rejected_rows", "WARN")
    assert diagnosis.rejections_needed({"warning_checks": [quarantine]}) == ["payments"]
    assert diagnosis.rejections_needed({"failed_checks": [failing("bronze/orders", "not_empty")],
                                        "warning_checks": [quarantine]}) == []


def run(run_id, status, start):
    return {"run_id": run_id, "status": status, "start_time": start, "end_time": start + 100}


def cause(name, dataset="orders"):
    return {"cause": name, "dataset": dataset, "known": True, "summary": name, "evidence": [], "checks": [],
            "recommended_action": "x"}


def test_failures_in_a_row_with_the_same_cause_are_one_incident():
    runs = [run("a", "SUCCESS", 0), run("b", "FAILURE", 1000), run("c", "FAILURE", 2000), run("d", "SUCCESS", 3000),
            run("e", "FAILURE", 4000), run("f", "FAILURE", 5000), run("g", "STARTED", 6000)]
    diagnoses = {"b": cause("missing_columns"), "c": cause("missing_columns"), "e": cause("missing_columns"),
                 "f": cause("cdc_connector_down", "all")}
    found = diagnosis.incidents(runs, diagnoses)
    assert [(i["id"], i["runs"], i["open"]) for i in found] == [
        ("f", ["f"], True), ("e", ["e"], False), ("b", ["b", "c"], False)]
    assert found[2]["ended_at"] == 3100 and found[2]["duration_seconds"] == 2100 and found[2]["closed_by"] == "d"
    assert found[1]["closed_by"] == "f"  # a new cause closes the previous incident
    assert found[0]["duration_seconds"] is None


def test_downstream_tables_follow_the_registry():
    tables = downstream_tables("payments")
    assert {"silver.payments", "quarantine.payments", "gold.payment_success_rate", "model.fct_payments"} <= set(tables)
    assert "gold.daily_revenue" not in tables and not any(t.startswith("bronze.") for t in tables)
    assert "gold.daily_revenue" in downstream_tables(diagnosis.ALL_DATASETS)
    assert downstream_tables("") == []


def test_diagnose_run_reads_the_run_and_names_what_it_blocks():
    tools = make_tools([RUN_DATA], nessie=FakeNessie(["main"]))
    found = tools.diagnose_run(RUN_ID)
    assert (found["cause"], found["dataset"], found["run_outcome"]) == ("missing_columns", "orders", "failed")
    assert "gold.daily_revenue" in found["downstream"]


def test_the_evaluation_harness_hides_the_platforms_diagnosis_from_the_agent():
    from evals.agents import ClaudeCodeAgent

    command = ClaudeCodeAgent(binary="claude").command("prompt", "mcp.json")
    hidden = command[command.index("--disallowedTools") + 1].split(",")
    assert {"mcp__novalake__diagnose_run", "mcp__novalake__list_incidents"} == set(hidden)


# --- The incidents page -------------------------------------------------------------------------------


def incident(open_, cause_name="missing_columns", known=True):
    return {"id": "aaaa1111-2222", "open": open_, "cause": cause_name, "known": known, "dataset": "orders",
            "summary": f"Summary of {cause_name}.", "recommended_action": "Do the thing.",
            "evidence": ["bronze/orders:has_contract_columns failed: {}"], "checks": ["bronze/orders:has_contract_columns"],
            "started_at": 1000.0, "duration_seconds": None if open_ else 7200, "runs": ["aaaa1111-2222", "bbbb"],
            "downstream": ["silver.orders", "gold.daily_revenue"]}


def test_the_page_lists_open_incidents_first_with_cause_action_and_links():
    from tests.test_platform_console import FakeRead, client

    class Read(FakeRead):
        def list_incidents(self, env="main"):
            return {"environment": env, "runs_read": 12, "open": [incident(True)],
                    "closed": [incident(False, "unknown", known=False)]}

    body = client(Read()).get("/incidents").text
    assert body.index("Summary of missing_columns.") < body.index("Summary of unknown.")
    assert "Open" in body and "Closed" in body and "lasted 2 hours" in body
    assert "Do the thing." in body and "gold.daily_revenue" in body
    assert 'href="/source?target=bronze.orders#has_contract_columns"' in body
    assert 'href="/runs/bbbb"' in body and "/wiki/tools/dagster" in body
    assert "Summary of unknown." in body
    assert 'href="/incidents"' in body  # in the rail


def test_the_page_says_when_there_is_no_incident_or_dagster_is_down():
    from tests.test_platform_console import FakeRead, client

    class Quiet(FakeRead):
        def list_incidents(self, env="main"):
            return {"environment": env, "runs_read": 12, "open": [], "closed": []}

    assert "No incident in the last 12 pipeline runs of main." in client(Quiet()).get("/incidents").text

    class Down(FakeRead):
        def list_incidents(self, env="main"):
            raise ConnectionError("dagster unreachable")

    assert "Dagster did not answer." in client(Down()).get("/incidents").text
