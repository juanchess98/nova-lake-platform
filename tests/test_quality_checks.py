"""Table checks, job reporting, and Gold checks on real Gold builder output."""

import json
import logging
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from core import jobs, quality
from core.config import DECLARED_CHECKS_ENV_VAR, WORKSPACE_CHECK_LOG_PREFIX
from core.jobs import DataCheckError, JobRun, _PipesReporter, failure_message
from core.pipeline import table_spec
from transformations.bronze_to_silver.common import rejection_summary
from transformations.silver_to_gold.daily_revenue import build_daily_revenue
from transformations.silver_to_gold.payment_success_rate import build_payment_success_rate


def test_not_empty_and_is_empty(spark):
    empty = spark.createDataFrame([], "id string")
    one = spark.createDataFrame([("a",)], "id string")

    assert not quality.not_empty().run(empty).passed
    assert quality.not_empty().run(one).passed
    warn = quality.is_empty("no_rejected_rows", "no rejects").run(one)
    assert not warn.passed and warn.severity == quality.WARN
    assert warn.metadata == {"row_count": 1}


def test_unique_reports_duplicated_keys(spark):
    df = spark.createDataFrame([("a", 1), ("a", 1), ("b", 1)], "id string, n int")

    result = quality.unique("id").run(df)

    assert result.name == "unique_id"
    assert not result.passed
    assert result.metadata["duplicated_keys"] == 1
    assert quality.unique("id", "n").run(df.dropDuplicates()).passed


def test_rows_satisfy_counts_nulls_as_failures(spark):
    df = spark.createDataFrame([(0.5,), (1.5,), (None,)], "rate double")

    result = quality.rows_satisfy("rate_in_range", "0..1", quality.between("rate", 0, 1)).run(df)

    assert not result.passed
    assert result.metadata == {"failed_rows": 2}


def test_rows_satisfy_passes_on_an_empty_table(spark):
    # Failures are counted with an aggregate (not a filter, which breaks Iceberg pushdown); SUM of no rows is NULL.
    empty = spark.createDataFrame([], "rate double")

    result = quality.rows_satisfy("rate_in_range", "0..1", quality.between("rate", 0, 1)).run(empty)

    assert result.passed and result.metadata == {"failed_rows": 0}


def test_single_value_fails_when_rows_mix_values(spark):
    mixed = spark.createDataFrame([("P1", "USD"), ("P2", "COP"), ("P3", "USD")], "product_id string, currency string")
    check = quality.single_value("currency")

    result = check.run(mixed)

    assert check.name == "single_currency" and check.severity == quality.ERROR
    assert not result.passed and result.metadata == {"distinct_values": 2, "values": "COP, USD"}
    assert check.run(mixed.filter("currency = 'USD'")).passed
    assert check.run(mixed.limit(0)).passed


def test_references_fails_when_a_key_has_no_row_in_the_referenced_table(spark, monkeypatch):
    # Model relationships (ADR-022): the check reads the referenced table on the job's catalog ref.
    import core.spark

    spark.createDataFrame([("CUST000001",), ("CUST000002",)], "customer_id string").createOrReplaceTempView(
        "dim_customer_view"
    )
    monkeypatch.setattr(core.spark, "table_identifier", lambda layer, name: f"{name}_view")
    orders = spark.createDataFrame(
        [("O1", "CUST000001"), ("O2", "CUST000009"), ("O3", "CUST000009"), ("O4", None)], "order_id string, customer_id string"
    )
    check = quality.references("customer_id", "model.dim_customer", "customer_id")

    result = check.run(orders)

    assert check.name == "customer_id_in_dim_customer" and check.severity == quality.ERROR
    assert check.reads == ("model.dim_customer",)
    assert not result.passed and result.metadata["missing_values"] == 1 and result.metadata["sample"] == "CUST000009"
    assert check.run(orders.filter("order_id = 'O1' OR order_id = 'O4'")).passed  # NULL is not a broken reference


def test_has_columns_lists_missing_columns(spark):
    df = spark.createDataFrame([("a",)], "customer_id string")

    result = quality.has_columns(["customer_id", "email"]).run(df)

    assert not result.passed
    assert result.metadata == {"missing_columns": ["email"]}


def test_matches_schema_reports_missing_mismatched_and_unexpected_columns(spark):
    df = spark.createDataFrame([("a", 1.5, "x", "t")], "id string, amount double, extra string, _meta string")

    result = quality.matches_schema({"id": "string", "amount": "decimal(12,2)", "gone": "date"}).run(df)

    assert not result.passed and result.severity == quality.ERROR
    assert result.metadata == {
        "missing_columns": ["gone"],
        "type_mismatches": {"amount": "expected decimal(12,2), got double"},
        "unexpected_columns": ["extra"],
    }


def test_no_unexpected_columns_warns_on_new_source_columns(spark):
    df = spark.createDataFrame([("a", "b", "t")], "customer_id string, loyalty_tier string, _source_file string")

    result = quality.no_unexpected_columns(["customer_id"]).run(df)

    assert not result.passed and result.severity == quality.WARN
    assert result.metadata == {"unexpected_columns": ["loyalty_tier"]}


def test_bronze_contract_check_detects_schema_drift(spark):
    drifted = spark.createDataFrame([("CUST000001", "a@example.com")], "customer_id string, mail string")
    check = next(c for c in table_spec("bronze", "customers").checks if c.name == "has_contract_columns")

    assert "email" in check.run(drifted).metadata["missing_columns"]


def run_checks(layer, table, df):
    return {check.name: check.run(df) for check in table_spec(layer, table).checks}


def test_gold_daily_revenue_checks_pass_on_builder_output(spark):
    orders = spark.createDataFrame(
        [
            ("ORD1", datetime(2023, 6, 1, 9), "completed", "USD", Decimal("100.00")),
            ("ORD2", datetime(2023, 6, 1, 15), "completed", "EUR", Decimal("50.00")),
        ],
        "order_id string, order_timestamp timestamp, order_status string, currency string, total_amount decimal(12,2)",
    )

    results = run_checks("gold", "daily_revenue", build_daily_revenue(orders))

    assert all(result.passed for result in results.values()), results


def test_gold_payment_success_rate_checks_pass_on_builder_output(spark):
    payments = spark.createDataFrame(
        [
            ("PAY1", datetime(2023, 6, 1, 9), "paypal", "paid", Decimal("10.00"), "USD"),
            ("PAY2", datetime(2023, 6, 1, 10), "paypal", "failed", Decimal("10.00"), "USD"),
        ],
        "payment_id string, payment_timestamp timestamp, payment_method string, payment_status string, "
        "payment_amount decimal(12,2), currency string",
    )

    results = run_checks("gold", "payment_success_rate", build_payment_success_rate(payments))

    assert all(result.passed for result in results.values()), results


def test_rejection_summary_counts_each_reason(spark):
    quarantine = spark.createDataFrame(
        [(["invalid_country", "missing_email"],), (["invalid_country"],)], "_rejection_reasons array<string>"
    )

    assert rejection_summary(quarantine) == {"rejections_by_reason": {"invalid_country": 2, "missing_email": 1}}


class FakePipes:
    def __init__(self):
        self.messages = []
        self.log = SimpleNamespace(info=lambda message: self.messages.append(("log", message)))

    def report_asset_materialization(self, **kwargs):
        self.messages.append(("materialization", kwargs))

    def report_asset_check(self, **kwargs):
        self.messages.append(("check", kwargs))


def test_pipes_reporter_sends_asset_keys_and_severity():
    pipes = FakePipes()
    reporter = _PipesReporter(pipes)

    reporter.materialization("gold/daily_revenue", {"row_count": 3, "rejections_by_reason": {}})
    reporter.check("gold/daily_revenue", quality.CheckResult("not_empty", False, quality.ERROR, {"row_count": 0}))

    assert pipes.messages == [
        (
            "materialization",
            {
                # Pipes rejects plain dict values (even empty ones), so they are sent as typed JSON.
                "metadata": {"row_count": 3, "rejections_by_reason": {"raw_value": {}, "type": "json"}},
                "asset_key": "gold/daily_revenue",
            },
        ),
        (
            "check",
            {
                "check_name": "not_empty",
                "passed": False,
                "severity": "ERROR",
                "metadata": {"row_count": 0},
                "asset_key": "gold/daily_revenue",
            },
        ),
    ]


def test_pipes_reporter_logs_the_job_error_to_dagster():
    # Module 7: the cause of a failed job reaches Dagster (and the MCP tools), not only the process output.
    logged = []

    class Log:
        def error(self, message):
            logged.append(message)

    pipes = FakePipes()
    pipes.log = Log()
    _PipesReporter(pipes).error(failure_message("bronze_shipments", FileNotFoundError("Raw dataset not found")))

    assert logged == ["Job bronze_shipments failed: FileNotFoundError: Raw dataset not found"]


def test_only_failed_error_checks_fail_a_cli_run():
    run = JobRun(spark=None, logger=logging.getLogger("test"), reporter=None)

    run._log_check("novalake.quarantine.orders", quality.CheckResult("no_rejected_rows", False, quality.WARN))
    run._log_check("novalake.gold.daily_revenue", quality.CheckResult("unique_order_date", True, quality.ERROR))
    run._log_check("novalake.gold.daily_revenue", quality.CheckResult("not_empty", False, quality.ERROR))

    assert run.failed_checks == ["novalake.gold.daily_revenue:not_empty"]


class FakeTable:
    schema = SimpleNamespace(fields=[])

    def count(self):
        return 3


class FakeSpark:
    def table(self, identifier):
        return FakeTable()

    def sql(self, query):
        return SimpleNamespace(collect=lambda: [])

    def stop(self):
        pass


class FakeCheck:
    def __init__(self, name, passed, severity=quality.ERROR):
        self.result = quality.CheckResult(name, passed, severity, {"failing_rows": 0 if passed else 2})

    def run(self, df):
        return self.result


def gold_spec_with_new_checks(monkeypatch):
    # The registry of an agent workspace: one check Dagster declares and two it does not know.
    spec = SimpleNamespace(
        checks=[FakeCheck("not_empty", True), FakeCheck("has_orders", False), FakeCheck("sane_hours", False, quality.WARN)]
    )
    monkeypatch.setattr(jobs, "table_spec", lambda layer, table: spec)
    monkeypatch.setenv(DECLARED_CHECKS_ENV_VAR, json.dumps({"gold/daily_revenue": ["not_empty"]}))


def test_checks_dagster_has_not_declared_are_logged_and_block(monkeypatch):
    # Module 9: Pipes rejects undeclared checks, so a workspace run logs them itself and fails on ERROR ones.
    gold_spec_with_new_checks(monkeypatch)
    pipes = FakePipes()
    run = JobRun(spark=FakeSpark(), logger=logging.getLogger("test"), reporter=_PipesReporter(pipes))

    run.report("gold", "daily_revenue")

    kinds = [kind for kind, _ in pipes.messages]
    assert kinds == ["materialization", "check", "log", "log"]
    assert pipes.messages[1][1]["check_name"] == "not_empty"
    logged = [json.loads(message.removeprefix(WORKSPACE_CHECK_LOG_PREFIX)) for kind, message in pipes.messages if kind == "log"]
    assert logged == [
        {"asset": "gold/daily_revenue", "check": "has_orders", "passed": False, "severity": "ERROR", "metadata": {"failing_rows": 2}},
        {"asset": "gold/daily_revenue", "check": "sane_hours", "passed": False, "severity": "WARN", "metadata": {"failing_rows": 2}},
    ]
    assert run.failed_undeclared_checks == ["novalake.gold.daily_revenue:has_orders"]
    assert [check.name for check in run.published[0].checks] == ["not_empty", "has_orders", "sane_hours"]


def test_every_check_goes_to_dagster_without_a_declared_list(monkeypatch):
    gold_spec_with_new_checks(monkeypatch)
    monkeypatch.delenv(DECLARED_CHECKS_ENV_VAR)
    pipes = FakePipes()
    run = JobRun(spark=FakeSpark(), logger=logging.getLogger("test"), reporter=_PipesReporter(pipes))

    run.report("gold", "daily_revenue")

    assert [message["check_name"] for kind, message in pipes.messages if kind == "check"] == ["not_empty", "has_orders", "sane_hours"]
    assert "log" not in [kind for kind, _ in pipes.messages]
    assert run.failed_undeclared_checks == []


def test_a_failed_undeclared_error_check_fails_the_orchestrated_job(monkeypatch):
    gold_spec_with_new_checks(monkeypatch)
    errors = []

    class Reporter(_PipesReporter):
        def error(self, message):
            errors.append(message)

    monkeypatch.setattr(jobs, "_reporter", lambda: _single(Reporter(FakePipes())))
    monkeypatch.setattr(jobs, "create_spark_session", lambda app_name: FakeSpark())
    monkeypatch.setattr(jobs.lineage, "LineageEmitter", lambda: SimpleNamespace(emit=lambda event: None))

    with pytest.raises(DataCheckError, match="has_orders"):
        with jobs.spark_job("gold_daily_revenue", logging.getLogger("test")) as run:
            run.report("gold", "daily_revenue")
    assert errors and "has_orders" in errors[0]


class _single:
    """A context manager yielding one value (stands in for the Pipes connection)."""

    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, *args):
        return False
