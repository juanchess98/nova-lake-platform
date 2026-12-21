"""Module 8: change data capture (ADR-019). No Kafka, Postgres, or Iceberg needed.

Spark tests build Kafka-shaped records (key, value as JSON bytes) and Bronze-shaped DataFrames with a
local SparkSession; the MERGE itself and the services are verified by the end-to-end demo.
"""

import json
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from core import cdc
from core.config import RAW_DIR_ENV_VAR, SOURCE_ENV_VAR, source_mode
from core.contracts import load_contract

# --- Source mode -----------------------------------------------------------------------------------


def test_source_mode_defaults_to_csv_and_raw_dir_overrides_cdc(monkeypatch):
    monkeypatch.delenv(SOURCE_ENV_VAR, raising=False)
    monkeypatch.delenv(RAW_DIR_ENV_VAR, raising=False)
    assert source_mode() == "csv"
    monkeypatch.setenv(SOURCE_ENV_VAR, "cdc")
    assert source_mode() == "cdc"
    monkeypatch.setenv(RAW_DIR_ENV_VAR, "evals/.work/x/raw")  # fault injection breaks files: always CSV
    assert source_mode() == "csv"
    monkeypatch.delenv(RAW_DIR_ENV_VAR)
    monkeypatch.setenv(SOURCE_ENV_VAR, "parquet")
    with pytest.raises(ValueError):
        source_mode()


# --- Connector, offsets, lag ------------------------------------------------------------------------


def test_connector_captures_the_contract_tables_with_exact_decimals():
    entities = list(load_contract().entities)
    config = cdc.connector_config(entities, {"host": "pg", "port": "5432", "user": "u", "password": "p", "dbname": "db"})
    assert config["table.include.list"] == ",".join(f"ops.{entity}" for entity in entities)
    assert config["decimal.handling.mode"] == "string"
    assert config["topic.creation.default.cleanup.policy"] == "compact"
    # ADR-024: tombstones outlive the 24-hour Kafka default, so environments that run less often see deletes.
    assert config["topic.creation.default.delete.retention.ms"] == str(30 * 24 * 3600 * 1000)
    assert config["value.converter.schemas.enable"] == "false"
    assert cdc.topic("orders") == "novalake.ops.orders"


def test_offsets_round_trip_and_ignore_other_topics():
    text = cdc.encode_offsets("novalake.ops.orders", {0: 15025})
    assert cdc.decode_offsets(text, "novalake.ops.orders") == {0: 15025}
    assert cdc.decode_offsets(text, "novalake.ops.payments") is None
    assert cdc.decode_offsets(None, "novalake.ops.orders") is None
    assert cdc.decode_offsets("not json", "novalake.ops.orders") is None


def test_lag_counts_unconsumed_events():
    partitions = {0: {"earliest": 0, "end": 120}}
    assert cdc.lag({0: 100}, partitions) == 20
    assert cdc.lag(None, partitions) == 120  # nothing consumed yet
    assert cdc.lag({0: 120}, partitions) == 0


def test_connector_is_running_only_with_running_tasks():
    assert cdc.ConnectorStatus("c", "RUNNING", [{"id": 0, "state": "RUNNING"}]).running
    assert not cdc.ConnectorStatus("c", "RUNNING", []).running
    failed = cdc.ConnectorStatus("c", "RUNNING", [{"id": 0, "state": "FAILED", "trace": "PSQLException: boom\n\tat x"}])
    assert not failed.running
    assert failed.summary()["tasks"][0]["error"] == "PSQLException: boom"
    assert not cdc.ConnectorStatus("c", "PAUSED", [{"id": 0, "state": "PAUSED"}]).running


def test_connect_client_reports_a_missing_connector_and_an_unreachable_service():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(404)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    status = cdc.ConnectClient(f"http://127.0.0.1:{server.server_port}").status()
    server.server_close()
    assert status.state == "MISSING" and not status.running

    with pytest.raises(cdc.CdcError):
        cdc.ConnectClient(f"http://127.0.0.1:{server.server_port}", timeout=2).status()


# --- Debezium events -> Bronze rows (Spark) --------------------------------------------------------

SNAPSHOT_TS = 1732405971000000  # 2024-11-23 23:52:51 as Debezium MicroTimestamp


def kafka_records(spark, events):
    """Kafka source rows: (key, value, topic, partition, offset); value None is a tombstone."""
    from pyspark.sql import types as T

    schema = T.StructType(
        [
            T.StructField("key", T.BinaryType()),
            T.StructField("value", T.BinaryType()),
            T.StructField("topic", T.StringType()),
            T.StructField("partition", T.IntegerType()),
            T.StructField("offset", T.LongType()),
        ]
    )
    rows = [
        (
            json.dumps(key).encode(),
            json.dumps(value).encode() if value is not None else None,
            "novalake.ops.shipments",
            0,
            offset,
        )
        for offset, (key, value) in enumerate(events)
    ]
    return spark.createDataFrame(rows, schema)


def shipment(shipment_id, status="shipped", delivery=None):
    return {
        "shipment_id": shipment_id,
        "order_id": "ORD00002161",
        "shipment_timestamp": SNAPSHOT_TS,
        "delivery_timestamp": delivery,
        "shipment_status": status,
        "carrier": "Correos",
        "shipping_country": "MX",
    }


def event(op, after=None, before=None):
    return {"before": before, "after": after, "op": op, "ts_ms": 1796269832853, "source": {"ts_ms": 1796269831312, "lsn": 1}}


def test_change_events_match_the_raw_csv_text_form(spark):
    bronze = pytest.importorskip("ingestion.cdc.bronze")
    records = kafka_records(
        spark,
        [
            ({"shipment_id": "SHP00000001"}, event("r", shipment("SHP00000001", "delivered", SNAPSHOT_TS + 604800 * 10**6))),
            ({"shipment_id": "SHP00000002"}, event("c", shipment("SHP00000002"))),
            ({"shipment_id": "SHP00000002"}, event("d", before={"shipment_id": "SHP00000002"})),
            ({"shipment_id": "SHP00000002"}, None),  # tombstone after the delete
        ],
    )
    rows = bronze.change_events(records, "shipments").orderBy("_cdc_offset").collect()

    assert len(rows) == 3  # the tombstone is dropped
    first = rows[0].asDict()
    # The same text as data/raw/shipments.csv, so Silver parses CDC and CSV rows identically.
    assert first["shipment_timestamp"] == "2024-11-23 23:52:51"
    assert first["delivery_timestamp"] == "2024-11-30 23:52:51"
    assert (first["_cdc_op"], first["_cdc_deleted"], first["_source_file"]) == ("r", False, "kafka://novalake.ops.shipments/0@0")
    assert rows[1]["delivery_timestamp"] is None
    deleted = rows[2].asDict()
    assert deleted["shipment_id"] == "SHP00000002" and deleted["_cdc_deleted"] and deleted["carrier"] is None
    assert set(bronze.METADATA_COLUMNS) <= set(first)


def test_decimals_dates_and_booleans_keep_their_source_text(spark):
    bronze = pytest.importorskip("ingestion.cdc.bronze")
    from pyspark.sql import functions as F

    values = spark.createDataFrame([(19000, True, "1394.33")], "days int, flag boolean, amount string")
    row = values.select(
        bronze.as_source_text(F.col("days"), "date").alias("date"),
        bronze.as_source_text(F.col("flag"), "boolean").alias("flag"),
        bronze.as_source_text(F.col("amount"), "decimal(12,2)").alias("amount"),
    ).first()
    assert (row["date"], row["flag"], row["amount"]) == ("2022-01-08", "true", "1394.33")


def test_latest_event_per_key_wins(spark):
    bronze = pytest.importorskip("ingestion.cdc.bronze")
    records = kafka_records(
        spark,
        [
            ({"shipment_id": "SHP1"}, event("c", shipment("SHP1", "shipped"))),
            ({"shipment_id": "SHP1"}, event("u", shipment("SHP1", "delayed"))),
            ({"shipment_id": "SHP1"}, event("u", shipment("SHP1", "delivered", SNAPSHOT_TS))),
        ],
    )
    latest = bronze.latest_per_key(bronze.change_events(records, "shipments"), ["shipment_id"]).collect()
    assert [(row["shipment_status"], row["_cdc_offset"]) for row in latest] == [("delivered", 2)]


def test_read_plan_resumes_or_rebuilds():
    bronze = pytest.importorskip("ingestion.cdc.bronze")
    partitions = {0: {"earliest": 0, "end": 500}}
    assert bronze.plan_read(None, partitions) == ({0: 0}, True)  # first CDC load
    assert bronze.plan_read({0: 480}, partitions) == ({0: 480}, False)  # resume
    assert bronze.plan_read({0: 900}, partitions) == ({0: 0}, True)  # topic recreated: rebuild
    assert bronze.plan_read({0: 10}, {0: {"earliest": 50, "end": 500}}) == ({0: 50}, False)  # compacted head


def test_a_new_topic_rebuilds_even_when_it_grew_past_the_stored_offsets():
    # ADR-025 spike: after a restore, a new topic of 15,895 events was resumed at offset 15,164 and 64 orders
    # were skipped without a failed check. The topic's Kafka id tells the topics apart.
    bronze = pytest.importorskip("ingestion.cdc.bronze")
    partitions = {0: {"earliest": 0, "end": 15895}}
    assert bronze.rebuild_reason({0: 15164}, partitions, stored_topic_id="old", topic_id="new") == "topic_recreated"
    assert bronze.plan_read({0: 15164}, partitions, stored_topic_id="old", topic_id="new") == ({0: 0}, True)
    assert bronze.plan_read({0: 15164}, partitions, stored_topic_id="same", topic_id="same") == ({0: 15164}, False)
    # Loaded before ADR-025: no stored id yet, so it resumes (and stores the id); an unreadable id changes nothing.
    assert bronze.plan_read({0: 15164}, partitions, stored_topic_id=None, topic_id="new") == ({0: 15164}, False)
    assert bronze.plan_read({0: 15164}, partitions, stored_topic_id="old", topic_id=None) == ({0: 15164}, False)


def test_the_connector_sends_a_heartbeat_the_slot_can_confirm():
    # ADR-025: a logical message every minute, kept out of Kafka; WAL then stays small while ops is quiet.
    config = cdc.connector_config(["orders"], {"host": "h", "port": "5432", "user": "u", "password": "p", "dbname": "d"})
    assert config["heartbeat.interval.ms"] == "60000"
    assert config["heartbeat.action.query"] == "SELECT pg_logical_emit_message(true, 'novalake-heartbeat', '')"
    assert config["message.prefix.exclude.list"] == "novalake-heartbeat"


def test_a_load_older_than_the_delete_retention_rebuilds(monkeypatch):
    # ADR-024: past the retention, the tombstone of a key deleted since may be gone; resuming would keep the row.
    bronze = pytest.importorskip("ingestion.cdc.bronze")
    partitions = {0: {"earliest": 0, "end": 500}}
    day = 24 * 3600 * 1000
    retention = cdc.delete_retention_ms()
    assert retention == 30 * day
    assert bronze.plan_read({0: 480}, partitions, loaded_at_ms=0, now_ms=29 * day, retention_ms=retention) == (
        {0: 480}, False)
    assert bronze.plan_read({0: 480}, partitions, loaded_at_ms=0, now_ms=31 * day, retention_ms=retention) == (
        {0: 0}, True)
    assert bronze.rebuild_reason({0: 480}, partitions, 0, 31 * day, retention) == "older_than_delete_retention"
    assert bronze.rebuild_reason({0: 480}, partitions, None, 31 * day, retention) is None  # loaded before ADR-024
    monkeypatch.setenv(cdc.DELETE_RETENTION_DAYS_ENV_VAR, "0")
    with pytest.raises(ValueError):
        cdc.delete_retention_ms()


def test_silver_rebuilds_after_a_bronze_rebuild():
    common = pytest.importorskip("transformations.bronze_to_silver.common")
    watermark = "2026-12-01 06:00:00.000000"
    assert not common.bronze_rebuilt_since([None, None], watermark)
    assert not common.bronze_rebuilt_since(["2026-11-30 06:00:00.000000"], watermark)
    assert common.bronze_rebuilt_since([None, "2026-12-07 06:00:00.000000"], watermark)  # an ancestor rebuilt
    assert not common.bronze_rebuilt_since(["2026-12-07 06:00:00.000000"], None)  # no watermark: full rebuild anyway


def test_merge_is_idempotent_and_keeps_deletes_as_marked_rows():
    bronze = pytest.importorskip("ingestion.cdc.bronze")
    statement = bronze.merge_statement("novalake.bronze.orders", "batch", ["order_id"], ["order_id", "_cdc_offset"])
    assert "ON t.order_id = s.order_id" in statement
    # Only a newer Kafka offset changes a row, so reading the same events again changes nothing.
    assert statement.count("s._cdc_offset > t._cdc_offset") == 2
    assert "THEN DELETE" not in statement and "t._cdc_deleted = s._cdc_deleted" in statement
    assert "WHEN NOT MATCHED AND s._cdc_op <> 'd' THEN INSERT" in statement


# --- Incremental Silver scope (Spark) ---------------------------------------------------------------

T0 = datetime(2026, 12, 1, 10, 0, 0)
T1 = T0 + timedelta(hours=1)


def frames(spark, tables):
    """name -> DataFrame from {name: [dict rows]} with _ingestion_timestamp values."""
    built = {name: spark.createDataFrame(rows) for name, rows in tables.items()}
    return lambda name: built[name]


def test_ancestors_follow_the_contract_foreign_keys():
    common = pytest.importorskip("transformations.bronze_to_silver.common")
    assert common.ancestors("customers") == []
    assert common.ancestors("orders") == ["customers"]
    assert set(common.ancestors("order_items")) == {"orders", "customers", "products"}
    assert common.ancestors("shipments") == ["orders", "customers"]


def test_scope_includes_rows_whose_parents_changed(spark):
    common = pytest.importorskip("transformations.bronze_to_silver.common")
    from pyspark.sql import functions as F

    bronze = frames(
        spark,
        {
            "customers": [
                {"customer_id": "C1", "_ingestion_timestamp": T1},  # changed after the watermark
                {"customer_id": "C2", "_ingestion_timestamp": T0},
            ],
            "orders": [
                {"order_id": "O1", "customer_id": "C1", "_ingestion_timestamp": T0},  # its customer changed
                {"order_id": "O2", "customer_id": "C2", "_ingestion_timestamp": T1},  # changed itself
                {"order_id": "O3", "customer_id": "C2", "_ingestion_timestamp": T0},  # unchanged
            ],
            "products": [{"product_id": "P1", "_ingestion_timestamp": T0}],
            "order_items": [
                {"order_item_id": "I1", "order_id": "O1", "product_id": "P1", "_ingestion_timestamp": T0},
                {"order_item_id": "I2", "order_id": "O3", "product_id": "P1", "_ingestion_timestamp": T0},
                {"order_item_id": "I3", "order_id": "O3", "product_id": "P1", "_ingestion_timestamp": T1},
            ],
        },
    )
    since = F.lit(T0)
    orders = {row["order_id"] for row in common.incremental_scope(bronze, "orders", "order_id", since).collect()}
    assert orders == {"O1", "O2"}
    # Items are recomputed per order (the subtotal rule sums an order's lines): O3 is complete, I2 included.
    items = {row["order_id"] for row in common.incremental_scope(bronze, "order_items", "order_id", since).collect()}
    assert items == {"O1", "O3"}


def test_live_rows_drop_deleted_rows_and_cdc_columns(spark):
    common = pytest.importorskip("transformations.bronze_to_silver.common")
    df = spark.createDataFrame(
        [("O1", "c", 1, T0, False, ["order_id"]), ("O2", "d", 2, T0, True, None)],
        "order_id string, _cdc_op string, _cdc_offset long, _cdc_source_ts timestamp, _cdc_deleted boolean, "
        "_cdc_columns array<string>",
    )
    live = common.live_rows(df)
    assert [row["order_id"] for row in live.collect()] == ["O1"]
    assert live.columns == ["order_id"]


# --- Schema drift in the source (Spark) --------------------------------------------------------------


def test_change_events_record_the_columns_the_source_sent(spark):
    bronze = pytest.importorskip("ingestion.cdc.bronze")
    drifted = {**shipment("SHP3"), "tracking_url": "https://t/3"}
    dropped = {k: v for k, v in shipment("SHP4").items() if k != "carrier"}
    records = kafka_records(
        spark,
        [
            ({"shipment_id": "SHP3"}, event("u", drifted)),
            ({"shipment_id": "SHP4"}, event("u", dropped)),
            ({"shipment_id": "SHP5"}, event("d", before={"shipment_id": "SHP5"})),
        ],
    )
    rows = {row["shipment_id"]: row for row in bronze.change_events(records, "shipments").collect()}
    assert rows["SHP3"]["_cdc_columns"] == sorted(drifted)  # the extra column is recorded, not loaded
    assert "tracking_url" not in rows["SHP3"].asDict()
    assert "carrier" not in rows["SHP4"]["_cdc_columns"] and rows["SHP4"]["carrier"] is None
    assert rows["SHP5"]["_cdc_columns"] is None  # a delete has no source row


def bronze_rows(spark, columns_per_row):
    return spark.createDataFrame(
        # Bronze always has every contract column: events are parsed with the contract schema.
        [(f"P{i}", "1.00", "c", columns) for i, columns in enumerate(columns_per_row)],
        "product_id string, unit_price string, _cdc_op string, _cdc_columns array<string>",
    )


def test_column_checks_read_the_source_columns_of_cdc_rows(spark):
    from core import quality

    contract = ["product_id", "unit_price"]
    clean = bronze_rows(spark, [["product_id", "unit_price"], None])
    drifted = bronze_rows(spark, [["product_id", "unit_price"], ["discount_code", "product_id", "unit_price"],
                                  ["discount_code", "product_id", "unit_price"]])
    assert quality.no_unexpected_columns(contract).run(clean).passed
    result = quality.no_unexpected_columns(contract).run(drifted)
    assert not result.passed and result.severity == quality.WARN
    assert result.metadata == {"unexpected_columns": ["discount_code"], "source": "cdc", "rows_with_unexpected_columns": {"discount_code": 2}}

    # A column dropped from ops: rows sent after the drop lack it (blocking, like a missing CSV column).
    dropped = bronze_rows(spark, [["product_id", "unit_price"], ["product_id"], None])
    result = quality.has_columns(contract).run(dropped)
    assert not result.passed and result.severity == quality.ERROR
    assert result.metadata["missing_columns"] == ["unit_price"] and result.metadata["rows_missing_columns"] == {"unit_price": 1}
    assert quality.has_columns(contract).run(clean).passed


# --- Connector check -------------------------------------------------------------------------------


def test_connector_check_passes_csv_loads_and_warns_on_a_stopped_connector(spark, monkeypatch):
    from core import quality

    check = quality.cdc_connector_running()
    assert check.severity == quality.WARN
    assert check.run(spark.createDataFrame([("x",)], ["order_id"])).passed  # CSV Bronze

    monkeypatch.setattr(cdc.ConnectClient, "status", lambda self: cdc.ConnectorStatus("novalake-ops", "PAUSED", [{"id": 0, "state": "PAUSED"}]))
    result = check.run(spark.createDataFrame([("x", "c")], ["order_id", "_cdc_op"]))
    assert not result.passed and result.metadata["state"] == "PAUSED"


def test_wal_check_passes_csv_loads_and_warns_past_its_threshold(spark, monkeypatch):
    from core import quality

    check = quality.replication_slot_wal_in_range()
    assert check.severity == quality.WARN
    assert check.run(spark.createDataFrame([("x",)], ["order_id"])).passed  # CSV Bronze

    cdc_df = spark.createDataFrame([("x", "c")], ["order_id", "_cdc_op"])
    slot = {"slot": cdc.SLOT_NAME, "active": True, "retained_wal_bytes": 40_000, "wal_status": "reserved"}
    monkeypatch.setattr(cdc, "replication_slot", lambda: slot)
    assert check.run(cdc_df).passed
    monkeypatch.setenv(cdc.WAL_WARN_BYTES_ENV_VAR, "1")  # what the evaluation scenario's run tag sets
    result = check.run(cdc_df)
    assert not result.passed and result.metadata["retained_wal_bytes"] == 40_000 and result.metadata["warn_above_bytes"] == 1
    monkeypatch.delenv(cdc.WAL_WARN_BYTES_ENV_VAR)
    monkeypatch.setattr(cdc, "replication_slot", lambda: {**slot, "wal_status": "lost"})
    assert not check.run(cdc_df).passed


# --- Simulator ---------------------------------------------------------------------------------------


def test_simulated_orders_satisfy_the_silver_amount_rules():
    import random

    from ingestion.cdc.simulate import build_order

    rng = random.Random(7)
    products = [("PROD000001", "212.26"), ("PROD000002", "119.94"), ("PROD000003", "32.44")]
    for number in range(50):
        order = build_order(rng, number + 1, 1, ("CUST000001", "CO"), products, datetime(2026, 12, 1))
        for item in order["items"]:
            assert item["line_total"] == (item["unit_price"] * item["quantity"] - item["discount_amount"]).quantize(Decimal("0.01"))
        assert order["subtotal_amount"] == sum(item["line_total"] for item in order["items"])
        assert order["total_amount"] == order["subtotal_amount"] + order["tax_amount"] + order["shipping_amount"]
        assert order["order_id"].startswith("ORD") and len(order["order_id"]) == 11


def ops_database():
    """A tiny ops schema in DuckDB that runs the simulator's SQL (psycopg2 placeholders become ?)."""
    import duckdb

    db = duckdb.connect()
    db.execute("CREATE SCHEMA ops")
    db.execute("CREATE TABLE ops.customers (customer_id VARCHAR, country VARCHAR)")
    db.execute("CREATE TABLE ops.orders (order_id VARCHAR, customer_id VARCHAR, order_timestamp TIMESTAMP, order_status VARCHAR)")
    db.execute(
        "CREATE TABLE ops.shipments (shipment_id VARCHAR, order_id VARCHAR, shipment_timestamp TIMESTAMP, "
        "delivery_timestamp TIMESTAMP, shipment_status VARCHAR)"
    )
    db.execute("INSERT INTO ops.customers VALUES ('CUST000001', 'CO')")
    return db


SIMULATION_NOW = datetime(2026, 12, 4, 12)


def test_simulation_completes_the_most_recent_pending_orders_first():
    from ingestion.cdc.simulate import PENDING_TO_COMPLETE_SQL

    db = ops_database()
    db.executemany(
        "INSERT INTO ops.orders VALUES (?, 'CUST000001', ?, ?)",
        [
            ("ORD00000001", datetime(2023, 1, 2), "pending"),  # historical backlog
            ("ORD00000002", datetime(2026, 12, 3, 9), "pending"),  # an earlier simulation
            ("ORD00000003", datetime(2026, 12, 4, 8), "pending"),
            ("ORD00000004", datetime(2026, 12, 4, 9), "completed"),
            ("ORD00000005", SIMULATION_NOW, "pending"),  # created in this simulation: stays pending
        ],
    )

    rows = db.execute(PENDING_TO_COMPLETE_SQL.replace("%s", "?"), [SIMULATION_NOW, 2]).fetchall()

    assert rows == [("ORD00000003", "CO"), ("ORD00000002", "CO")]


def test_simulation_delivers_recent_shipments_never_in_the_future():
    from ingestion.cdc.simulate import DELIVER_SHIPMENTS_SQL

    db = ops_database()
    db.executemany(
        "INSERT INTO ops.shipments VALUES (?, 'ORD00000001', ?, NULL, 'shipped')",
        [
            ("SHP00000001", datetime(2023, 1, 3)),  # historical: delivered three days later
            ("SHP00000002", datetime(2026, 12, 4, 10)),  # recent: delivered now, not in three days
            ("SHP00000003", SIMULATION_NOW),  # shipped in this simulation: not delivered yet
        ],
    )

    db.execute(DELIVER_SHIPMENTS_SQL.replace("%s", "?"), [SIMULATION_NOW, SIMULATION_NOW, 1])
    db.execute(DELIVER_SHIPMENTS_SQL.replace("%s", "?"), [SIMULATION_NOW + timedelta(hours=1), SIMULATION_NOW, 5])
    rows = dict(db.execute("SELECT shipment_id, delivery_timestamp FROM ops.shipments WHERE shipment_status = 'delivered'").fetchall())

    assert rows == {"SHP00000002": SIMULATION_NOW, "SHP00000001": datetime(2023, 1, 6)}
