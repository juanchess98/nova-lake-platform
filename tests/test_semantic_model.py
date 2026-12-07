"""The semantic layer (ADR-022): Cube's data model follows the contract, every measure is governed, and the
reconciliation with Gold compares what it should (no Cube, no Spark)."""

import base64
import hashlib
import hmac
import json
import re
from datetime import date
from decimal import Decimal

import pytest

from core import semantic
from core.config import PROJECT_ROOT
from core.contracts import load_contract

CONTRACT = load_contract()
MODEL = semantic.load_semantic_model()
CHECKS = semantic.load_reconciliation()
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
# Cube dimension type -> contract (Spark) types it may expose.
DIMENSION_TYPES = {
    "string": {"string"},
    "time": {"date", "timestamp"},
    "boolean": {"boolean"},
    "number": {"int", "bigint", "double"},
}


def contract_type_matches(cube_type: str, spark_type: str) -> bool:
    return spark_type in DIMENSION_TYPES[cube_type] or (cube_type == "number" and spark_type.startswith("decimal("))


def test_one_cube_per_model_table():
    assert sorted(cube.table for cube in MODEL.values()) == sorted(CONTRACT.model)


def test_joins_are_the_contract_relationships():
    cube_for_table = {cube.table: cube.name for cube in MODEL.values()}
    for cube in MODEL.values():
        relationships = {
            (cube_for_table[key.entity], key.column, key.ref_column) for key in CONTRACT.model[cube.table].foreign_keys
        }
        assert {(join.cube, join.column, join.ref_column) for join in cube.joins} == relationships, cube.name


def test_dimensions_are_contract_columns_with_compatible_types():
    for cube in MODEL.values():
        schema = CONTRACT.model[cube.table].schema
        assert set(schema) <= {raw["sql"] for raw in cube.dimensions.values()}, f"{cube.name} hides contract columns"
        for name, raw in cube.dimensions.items():
            assert raw["sql"] in schema, f"{cube.name}.{name} is not a column of {cube.table}"
            assert contract_type_matches(raw["type"], schema[raw["sql"]]), f"{cube.name}.{name}"
        keys = [raw["sql"] for raw in cube.dimensions.values() if raw.get("primary_key")]
        assert tuple(keys) == CONTRACT.model[cube.table].key, cube.name


def test_every_measure_is_governed():
    # A measure's meaning is the data owner's (L3): it carries an owner, a version, and a description.
    for cube in MODEL.values():
        for name, raw in cube.measures.items():
            meta = raw.get("meta", {})
            assert raw.get("description", "").strip(), f"{cube.name}.{name} has no description"
            assert str(meta.get("owner", "")).startswith("team:"), f"{cube.name}.{name} has no owner"
            assert SEMVER.match(str(meta.get("version", ""))), f"{cube.name}.{name} has no version"


def test_revenue_measures_count_completed_orders_only():
    # The meaning pinned by the Gold definitions (metadata/definitions): only completed orders count.
    for member in ("orders.revenue", "orders.order_count", "orders.avg_order_value",
                   "order_items.units_sold", "order_items.product_revenue", "order_items.order_count"):
        cube, name = member.split(".")
        filters = [item["sql"] for item in MODEL[cube].measures[name].get("filters", [])]
        assert filters == ["{CUBE}.order_status = 'completed'"], member


def test_every_gold_product_is_reconciled_on_its_grain():
    assert sorted(check.product for check in CHECKS) == sorted(CONTRACT.data_products)
    for check in CHECKS:
        product = CONTRACT.data_products[check.product]
        assert set(check.keys) == set(product.key), check.product
        assert set(check.columns) <= set(product.schema), check.product
        assert set(check.tolerance) <= set(check.values), check.product
        for column, member in check.columns.items():
            assert semantic.member_exists(MODEL, member), f"{check.product}.{column}: {member}"
            is_measure = member.split(".")[1] in MODEL[member.split(".")[0]].measures
            assert is_measure == (column not in check.keys), f"{check.product}.{column}: keys are dimensions"


def test_cube_query_puts_daily_keys_in_time_dimensions():
    query = next(check for check in CHECKS if check.product == "daily_revenue").cube_query()

    assert query["timeDimensions"] == [{"dimension": "orders.order_date", "granularity": "day"}]
    assert query["dimensions"] == ["orders.currency"]
    assert query["measures"] == ["orders.revenue", "orders.order_count", "orders.avg_order_value"]
    assert query["filters"] == [{"member": "orders.order_status", "operator": "equals", "values": ["completed"]}]


CHECK = semantic.ReconciliationCheck(
    product="daily_revenue",
    columns={"order_date": "orders.order_date.day", "currency": "orders.currency",
             "daily_revenue": "orders.revenue", "avg_order_value": "orders.avg_order_value"},
    keys=("order_date", "currency"),
    tolerance={"avg_order_value": 0.005},
)
GOLD = [
    {"order_date": date(2023, 6, 1), "currency": "USD", "daily_revenue": Decimal("30.01"), "avg_order_value": Decimal("15.01")},
    {"order_date": date(2023, 6, 2), "currency": "USD", "daily_revenue": Decimal("5.00"), "avg_order_value": Decimal("5.00")},
]


def cube(*rows):
    return [{"order_date": f"{day}T00:00:00.000", "currency": "USD", "daily_revenue": revenue, "avg_order_value": aov}
            for day, revenue, aov in rows]


def test_reconciliation_passes_within_the_rounding_of_gold():
    result = semantic.compare(CHECK, GOLD, cube(("2023-06-01", "30.01", "15.005"), ("2023-06-02", "5", "5.0")))

    assert result.passed and result.gold_rows == result.cube_rows == 2


def test_reconciliation_fails_on_a_different_value_or_a_missing_row():
    drifted = semantic.compare(CHECK, GOLD, cube(("2023-06-01", "30.02", "15.01"), ("2023-06-02", "5", "5.02")))
    assert not drifted.passed
    assert [(m["column"], m["gold"], m["cube"]) for m in drifted.mismatches] == [
        ("daily_revenue", "30.01", "30.02"), ("avg_order_value", "5.00", "5.02")
    ]

    missing = semantic.compare(CHECK, GOLD, cube(("2023-06-01", "30.01", "15.01"), ("2023-06-03", "1", "1")))
    assert missing.missing_in_cube == ("2023-06-02|USD",) and missing.missing_in_gold == ("2023-06-03|USD",)


def test_reconciliation_of_a_top_n_product_ignores_rows_gold_does_not_keep():
    top = semantic.ReconciliationCheck(**{**CHECK.__dict__, "gold_rows_only": True})

    result = semantic.compare(top, GOLD, cube(("2023-06-01", "30.01", "15.01"), ("2023-06-02", "5", "5"), ("2023-06-03", "1", "1")))

    assert result.passed and result.cube_rows == 3


def test_null_matches_only_null():
    check = semantic.ReconciliationCheck(product="p", columns={"k": "c.k", "v": "c.v"}, keys=("k",))

    assert semantic.compare(check, [{"k": "a", "v": None}], [{"k": "a", "v": None}]).passed
    assert not semantic.compare(check, [{"k": "a", "v": None}], [{"k": "a", "v": "1.5"}]).passed


def test_reconcile_runs_every_check_against_cube_and_gold():
    asked = []

    def load_cube(query):
        asked.append(query)
        return [{"orders.order_date.day": "2023-06-01T00:00:00.000", "orders.currency": "USD",
                 "orders.revenue": "30.01", "orders.avg_order_value": "15.01"}]

    [result] = semantic.reconcile(load_cube, lambda sql: GOLD[:1] if "novalake.gold.daily_revenue" in sql else [], [CHECK])

    assert result.passed and asked == [CHECK.cube_query()]


def test_api_token_is_an_hs256_jwt_signed_with_the_secret():
    token = semantic.api_token("secret", lifetime_seconds=60, now=1000)
    header, payload, signature = token.split(".")
    padded = lambda text: text + "=" * (-len(text) % 4)  # noqa: E731

    assert json.loads(base64.urlsafe_b64decode(padded(header))) == {"alg": "HS256", "typ": "JWT"}
    assert json.loads(base64.urlsafe_b64decode(padded(payload))) == {"iat": 1000, "exp": 1060}
    expected = hmac.new(b"secret", f"{header}.{payload}".encode(), hashlib.sha256).digest()
    assert base64.urlsafe_b64decode(padded(signature)) == expected


def test_api_token_carries_the_environment_ref():
    token = semantic.api_token("secret", lifetime_seconds=60, now=1000, ref="feature/x")
    payload = token.split(".")[1]

    assert json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["ref"] == "feature/x"


def test_cube_reads_the_ref_of_the_security_context_read_only():
    config = (semantic.SEMANTIC_DIR / "cube.js").read_text(encoding="utf-8")

    assert "READ_ONLY" in config and "NOVALAKE_CATALOG_URI" in config
    assert 'DEFAULT_REF = "main"' in config  # BI and agents read production without a ref
    assert "encodeURIComponent(ref)" in config and "contextToAppId" in config  # one cache per environment
    assert "contextToOrchestratorId" in config  # and one driver: without it every ref reads through main's
    dockerfile = (PROJECT_ROOT / "infra" / "cube" / "Dockerfile").read_text(encoding="utf-8")
    assert "DUCKDB_NODE_API_VERSION=2." in dockerfile, "DuckDB 1.5 reads only main (ADR-024 spike addendum)"


def test_a_join_must_name_its_cube_and_columns():
    document = {"cubes": [{"name": "a", "sql_table": "novalake.model.t", "joins": [{"name": "b", "sql": "{CUBE}.x = {c}.y"}]}]}
    with pytest.raises(ValueError, match="join b"):
        semantic.parse_semantic_model([document])
    with pytest.raises(ValueError, match="dimensional model table"):
        semantic.parse_semantic_model([{"cubes": [{"name": "a", "sql_table": "novalake.gold.t"}]}])


def test_members_resolve_to_governed_cube_members_through_views():
    views = semantic.load_views()
    assert semantic.resolve_member(MODEL, views, "orders.revenue") == ("orders", "revenue", semantic.MEASURE)
    assert semantic.resolve_member(MODEL, views, "sales.revenue") == ("orders", "revenue", semantic.MEASURE)
    assert semantic.resolve_member(MODEL, views, "sales.country") == ("customers", "country", semantic.DIMENSION)
    assert semantic.resolve_member(MODEL, views, "orders.order_date") == ("orders", "order_date", semantic.TIME)
    for unknown in ("orders.profit", "sales.subtotal_amount", "orders.order_date.day", "nope.revenue"):
        assert semantic.resolve_member(MODEL, views, unknown) is None
    assert semantic.measure_aliases(views, "orders", "revenue") == ["orders.revenue", "sales.revenue"]

