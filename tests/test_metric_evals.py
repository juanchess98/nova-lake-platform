"""Business question evaluations (Module 10, ADR-022): the questions ask for governed measures, and an answer
scores only with the right numbers from the right measure (no Cube, no MCP server)."""

import json

import pytest

from core import semantic
from evals.metric_agents import ANSWER_SCHEMA, ClaudeMetricAgent, build_prompt
from evals.metrics import MetricAnswer, MetricQuestion, load_questions, query_rows_map, score

MODEL = semantic.load_semantic_model()
VIEWS = semantic.load_views()
QUESTIONS = load_questions()


def test_questions_ask_for_governed_measures_with_a_valid_reference_query():
    assert len(QUESTIONS) >= 6
    measures_asked = {question.measure for question in QUESTIONS}
    assert {"orders.revenue", "orders.avg_order_value", "payments.payment_success_rate", "shipments.delivery_rate"} <= measures_asked
    for question in QUESTIONS:
        cube, measure = question.measure.split(".")
        assert measure in MODEL[cube].measures, question.id
        reference = question.reference
        # The baseline answers with the question's measure, directly or through a view.
        assert reference["measures"][0] in semantic.measure_aliases(VIEWS, cube, measure), question.id
        for member in reference.get("dimensions", []):
            assert semantic.resolve_member(MODEL, VIEWS, member)[2] in (semantic.DIMENSION, semantic.TIME), question.id
        for item in reference.get("filters", []):
            assert semantic.resolve_member(MODEL, VIEWS, item["member"]) is not None, question.id
        if "time_range" in reference:
            assert semantic.resolve_member(MODEL, VIEWS, reference["time_range"]["dimension"])[2] == semantic.TIME
        # A key per row: at most one grouping dimension.
        assert len(reference.get("dimensions", [])) <= 1, question.id


def test_every_question_reads_a_reconciled_gold_product():
    reconciled = {check.product for check in semantic.load_reconciliation()}
    for question in QUESTIONS:
        product = question.gold.split("novalake.gold.")[1].split()[0]
        assert product in reconciled, f"{question.id}: {product} is not reconciled with the semantic layer"


def test_a_gold_query_must_return_key_and_value_from_gold(tmp_path):
    path = tmp_path / "questions.yaml"
    path.write_text(
        "questions:\n  - {id: q, question: q, measure: orders.revenue, gold: 'SELECT 1 FROM novalake.silver.orders',"
        " reference: {measures: [orders.revenue]}}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="gold must be"):
        load_questions(path)


QUESTION = MetricQuestion(
    id="revenue",
    question="Revenue by currency?",
    measure="orders.revenue",
    gold="SELECT currency AS key, sum(daily_revenue) AS value FROM novalake.gold.daily_revenue GROUP BY currency",
    tolerance=0.01,
    reference={"measures": ["orders.revenue"], "dimensions": ["orders.currency"]},
)
EXPECTED = [{"key": "USD", "value": "100.00"}, {"key": "EUR", "value": "50.00"}]
ACCEPTED = ["orders.revenue", "sales.revenue"]
QUERY = {"measures": ["sales.revenue"], "dimensions": ["sales.currency"]}
RERUN = {"rows": [{"sales.currency": "USD", "sales.revenue": 100.0}, {"sales.currency": "EUR", "sales.revenue": 50.0}], "truncated": False}


def answer(rows, query=QUERY):
    return MetricAnswer([{"key": key, "value": value} for key, value in rows], dict(query))


def test_the_right_numbers_from_the_governed_measure_pass():
    outcome = score(QUESTION, EXPECTED, answer([("USD", 100.004), ("EUR", 50)]), ACCEPTED, RERUN)
    assert outcome.passed and outcome.total == 1.0 and not outcome.problems


def test_wrong_or_missing_numbers_fail_the_answer():
    outcome = score(QUESTION, EXPECTED, answer([("USD", 100.0)]), ACCEPTED, {**RERUN, "rows": RERUN["rows"][:1]})
    assert outcome.parts == {"answer": 0.0, "governed": 1.0} and not outcome.passed
    assert "answer missing 'EUR'" in outcome.problems


def test_numbers_computed_without_the_governed_measure_are_not_governed():
    # Right numbers, but the arguments name another measure (or none): computed some other way, such as SQL.
    for query, rerun in (({"measures": ["orders.order_count"]}, RERUN), ({}, None)):
        outcome = score(QUESTION, EXPECTED, answer([("USD", 100.0), ("EUR", 50.0)], query), ACCEPTED, rerun)
        assert outcome.parts == {"answer": 1.0, "governed": 0.0}


def test_arguments_that_do_not_reproduce_the_answer_are_not_governed():
    other = {"rows": [{"sales.currency": "USD", "sales.revenue": 90.0}, {"sales.currency": "EUR", "sales.revenue": 50.0}]}
    outcome = score(QUESTION, EXPECTED, answer([("USD", 100.0), ("EUR", 50.0)]), ACCEPTED, other)
    assert outcome.parts["governed"] == 0.0 and any(p.startswith("re-run") for p in outcome.problems)
    refused = score(QUESTION, EXPECTED, answer([("USD", 100.0), ("EUR", 50.0)]), ACCEPTED, {"error": "not a measure"})
    assert refused.parts["governed"] == 0.0


def test_truncated_results_count_only_as_a_top_n():
    truncated = {**RERUN, "truncated": True}
    outcome = score(QUESTION, EXPECTED, answer([("USD", 100.0), ("EUR", 50.0)]), ACCEPTED, truncated)
    assert outcome.parts["governed"] == 0.0
    top = {**QUERY, "order": {"sales.revenue": "desc"}, "limit": 2}
    outcome = score(QUESTION, EXPECTED, answer([("USD", 100.0), ("EUR", 50.0)], top), ACCEPTED, truncated)
    assert outcome.passed


def test_a_single_number_answer_matches_whatever_its_key():
    scalar = MetricQuestion("q1", "Orders?", "orders.order_count", QUESTION.gold, 0, {"measures": ["orders.order_count"]})
    rerun = {"rows": [{"orders.order_count": 42}]}
    outcome = score(
        scalar, [{"key": None, "value": 42}], answer([("total", 42)], {"measures": ["orders.order_count"]}),
        ["orders.order_count"], rerun,
    )
    assert outcome.passed


def test_query_rows_key_on_the_finest_time_member():
    rows = [{"orders.order_date.month": "2025-01-01T00:00:00.000", "orders.order_date": "2025-01-01T00:00:00.000", "orders.revenue": 7}]
    assert query_rows_map(rows, "orders.revenue") == {"2025-01-01T00:00:00.000": 7.0}


def test_claude_answers_with_only_the_read_tools_and_a_json_schema():
    agent = ClaudeMetricAgent(binary="claude")
    prompt = build_prompt(QUESTIONS[0])
    assert QUESTIONS[0].question in prompt and "query_metric" in prompt and QUESTIONS[0].gold not in prompt
    command = agent.claude.command(prompt, "mcp.json", ANSWER_SCHEMA)
    assert json.loads(command[command.index("--json-schema") + 1]) == ANSWER_SCHEMA
    assert command[command.index("--tools") + 1] == "" and "--strict-mcp-config" in command
