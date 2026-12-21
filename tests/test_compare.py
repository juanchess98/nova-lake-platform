"""Data comparison (Module 12, feature 2), on local DuckDB tables named like the Iceberg ones."""

import pytest

from platform_mcp import compare

duckdb = pytest.importorskip("duckdb")


def sides(base_sql, other_sql):
    """A connection with ``base`` and ``other`` attached, each with a gold schema built by its SQL."""
    connection = duckdb.connect()
    for alias, sql in (("base", base_sql), ("other", other_sql)):
        connection.execute(f"ATTACH ':memory:' AS {alias}")
        connection.execute(f"CREATE SCHEMA {alias}.gold")
        for statement in filter(None, (s.strip() for s in sql.split(";"))):
            connection.execute(statement.replace("T(", f"{alias}.gold.daily_revenue("))
    return connection


TABLE = "CREATE TABLE T(order_date DATE, currency VARCHAR, daily_revenue DECIMAL(23,2), order_count BIGINT, _loaded_at VARCHAR)"
BASE_ROWS = (f"{TABLE}; INSERT INTO base.gold.daily_revenue VALUES "
             "('2026-12-01','USD',100.00,2,'x'), ('2026-12-01','EUR',50.00,1,'x'), ('2026-12-02','USD',70.00,1,'x')")
KEY = ("order_date", "currency")


def test_added_removed_and_changed_rows_with_totals_and_a_sample():
    other = (f"{TABLE}; INSERT INTO other.gold.daily_revenue VALUES "
             "('2026-12-01','USD',120.00,3,'y'), ('2026-12-02','USD',70.00,1,'y'), ('2026-12-03','USD',10.00,1,'y')")
    found = compare.compare_table(sides(BASE_ROWS, other), "gold", "daily_revenue", KEY)
    assert found["exists"] == {"base": True, "other": True} and not found["same"]
    assert found["rows"] == {"base": 3, "other": 3}
    assert (found["rows_added"], found["rows_removed"], found["rows_changed"]) == (1, 1, 1)
    assert found["changed_by_column"] == {"daily_revenue": 1, "order_count": 1}  # _loaded_at is technical
    assert found["changed_sample"] == [{"key": {"order_date": "2026-12-01", "currency": "USD"},
                                        "changes": {"daily_revenue": {"base": "100.00", "other": "120.00"},
                                                    "order_count": {"base": 2, "other": 3}}}]
    assert found["totals"]["daily_revenue"] == {"base": "220.00", "other": "200.00", "difference": "-20.00"}


def test_a_changed_column_is_reported_by_name():
    other = ("CREATE TABLE T(order_date DATE, currency VARCHAR, daily_revenue DOUBLE, refunds BIGINT); "
             "INSERT INTO other.gold.daily_revenue VALUES ('2026-12-01','USD',100.0,0)")
    found = compare.compare_table(sides(BASE_ROWS, other), "gold", "daily_revenue", KEY)
    assert found["columns_added"] == ["refunds"] and found["columns_removed"] == ["order_count"]
    assert found["columns_retyped"] == [{"column": "daily_revenue", "base": "DECIMAL(23,2)", "other": "DOUBLE"}]
    assert not found["same"]


def test_equal_tables_are_the_same():
    other = BASE_ROWS.replace("base.gold", "other.gold").replace("'x'", "'later'")  # only technical columns differ
    found = compare.compare_table(sides(BASE_ROWS, other), "gold", "daily_revenue", KEY)
    assert found["same"] and found["rows_changed"] == 0 and found["changed_sample"] == []



def test_equal_float_totals_differ_by_zero():
    """Seen in a feature: two equal sums of a DOUBLE column gave a difference of 0E-13."""
    table = "CREATE TABLE T(order_date DATE, currency VARCHAR, rate DOUBLE)"
    rows = "VALUES ('2026-12-01','USD',0.1), ('2026-12-02','USD',0.2), ('2026-12-03','USD',3574.5935000000277)"
    found = compare.compare_table(
        sides(f"{table}; INSERT INTO base.gold.daily_revenue {rows}", f"{table}; INSERT INTO other.gold.daily_revenue {rows}"),
        "gold", "daily_revenue", KEY)
    assert found["totals"]["rate"]["difference"] == "0"

def test_a_table_missing_on_one_side():
    found = compare.compare_table(sides(BASE_ROWS, ""), "gold", "daily_revenue", KEY)
    assert found == {"table": "gold.daily_revenue", "exists": {"base": True, "other": False}, "same": False}
    assert compare.compare_table(sides("", ""), "gold", "daily_revenue", KEY)["same"]


def test_sides_that_processed_different_events_are_named():
    base = {"orders": {"0": 100}, "customers": {"0": 50}, "products": None}
    other = {"orders": {"0": 130}, "customers": {"0": 50}, "products": None}
    assert compare.feed_difference(base, other) == [{"entity": "orders", "base": {"0": 100}, "other": {"0": 130}}]
    assert compare.feed_difference(base, base) == []


class FakeHistory:
    def __init__(self):
        self.branches = ["main", "dev"]

    def list(self):
        from core.catalog import Branch

        return [Branch(name, "h") for name in self.branches]

    def history(self, name, limit=20):
        return [{"hash": "aaa", "time": "t0", "message": "publish"}, {"hash": "bbb", "time": "t1", "message": "before"}][:limit]


class FakeProbe:
    def __init__(self, offsets):
        self.offsets = offsets

    def properties(self, namespace, table, ref):
        from core import cdc

        offset = self.offsets.get((ref, table))
        return {cdc.OFFSETS_PROPERTY: cdc.encode_offsets(cdc.topic(table), {0: offset})} if offset is not None else {}


def test_the_tool_resolves_sides_and_says_when_the_feed_differs_before_any_number():
    from tests.test_platform_mcp import make_tools

    tools = make_tools(nessie=FakeHistory(), cdc_probe=FakeProbe({("main@bbb", "orders"): 100, ("main", "orders"): 130}))
    refs = []

    def connect(mapping):
        refs.append(mapping)
        other = BASE_ROWS.replace("base.gold", "other.gold").replace("100.00,2", "90.00,2")
        return sides(BASE_ROWS, other)

    tools._connect_refs = connect
    found = tools.compare_data("gold.daily_revenue", base="main~1", other="main")
    assert refs == [{"base": "main@bbb", "other": "main"}]
    assert found["base"]["ref"] == "main@bbb" and found["other"]["ref"] == "main"
    assert not found["feed"]["same"] and found["feed"]["entities"][0]["entity"] == "orders"
    assert found["different"] == ["gold.daily_revenue"] and found["tables"][0]["rows_changed"] == 1
    with pytest.raises(ValueError, match="main~1"):
        tools.compare_data("gold.daily_revenue", base="main~x", other="main")


# --- The comparison page -------------------------------------------------------------------------------


def found_tables(table=""):
    daily = {"table": "gold.daily_revenue", "exists": {"base": True, "other": True}, "same": False,
             "rows": {"base": 3, "other": 4}, "rows_added": 1, "rows_removed": 0, "rows_changed": 1,
             "columns_added": ["refunds"], "columns_removed": [], "columns_retyped": [],
             "changed_by_column": {"daily_revenue": 1},
             "changed_sample": [{"key": {"order_date": "2026-12-01", "currency": "USD"},
                                 "changes": {"daily_revenue": {"base": "100.00", "other": "120.00"}}}],
             "totals": {"daily_revenue": {"base": "220.00", "other": "240.00", "difference": "20.00"}}}
    customers = {"table": "model.dim_customer", "exists": {"base": True, "other": False}, "same": False}
    tables = [daily] if table else [daily, customers]
    return {"base": {"name": "main", "ref": "main"}, "other": {"name": "dev", "ref": "dev"},
            "feed": {"same": False, "entities": [{"entity": "orders"}], "note": "x"},
            "tables": tables, "different": [t["table"] for t in tables]}


def compare_read(calls):
    from tests.test_platform_console import FakeRead

    class Read(FakeRead):
        def compare_data(self, table="", base="main", other="dev"):
            calls.append((table, base, other))
            return found_tables(table)

    return Read()


def test_the_page_says_first_when_the_feed_differs_then_every_table_then_one():
    from tests.test_platform_console import client

    calls = []
    body = client(compare_read(calls)).get("/compare?base=main&other=dev&table=gold.daily_revenue").text
    assert calls == [("", "main", "dev"), ("gold.daily_revenue", "main", "dev")]
    assert body.index("loaded different change events") < body.index("compare-summary")
    assert "Missing in dev" in body and "+refunds" in body and "3 → 4" in body
    assert "120.00" in body and "20.00" in body and 'href="/compare"' in body


def test_the_page_refuses_odd_sides_without_reading():
    from tests.test_platform_console import client

    calls = []
    body = client(compare_read(calls)).get("/compare?base=main;drop&other=dev").text
    assert "This comparison cannot run." in body and calls == []
    assert calls == [] and "Compare" in client(compare_read(calls)).get("/compare").text  # a blank form reads nothing


def test_a_promotion_shows_what_it_does_to_the_data():
    from platform_console import compare as page

    assert page.summary(found_tables()) == "2 of 2 tables differ: gold.daily_revenue, model.dim_customer."
    same = {**found_tables(), "different": []}
    assert page.summary(same).startswith("The data of every Gold and model table is the same in dev and main")
