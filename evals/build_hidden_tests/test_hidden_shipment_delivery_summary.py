"""Hidden test of the build evaluation rebuild_shipment_delivery_summary (Module 9).

The harness copies this file into the workspace's tests/ only when it scores the build, so the agent
never sees it. The product must match its contract schema and the request's business rules.
"""

from datetime import date, datetime

import pytest

from core.contracts import load_contract
from core.quality import matches_schema
from transformations.silver_to_gold.shipment_delivery_summary import build_shipment_delivery_summary


def silver(spark, entity, rows):
    """A Silver-shaped DataFrame: the contract's columns and types, unspecified values as NULL."""
    schema = load_contract().entities[entity].schema
    ddl = ", ".join(f"{name} {kind}" for name, kind in schema.items())
    return spark.createDataFrame([tuple(row.get(name) for name in schema) for row in rows], ddl)


def shipment(shipment_id, shipped, delivered, status, carrier="DHL", country="US"):
    return {
        "shipment_id": shipment_id, "order_id": "ORD00000001", "shipment_timestamp": shipped,
        "delivery_timestamp": delivered, "shipment_status": status, "carrier": carrier, "shipping_country": country,
    }  # fmt: skip


def test_shipment_delivery_summary_counts_rates_and_hours(spark):
    shipments = silver(
        spark,
        "shipments",
        [
            shipment("SHP00000001", datetime(2023, 6, 1, 8), datetime(2023, 6, 2, 8), "delivered"),
            shipment("SHP00000002", datetime(2023, 6, 1, 10), datetime(2023, 6, 1, 22), "delivered"),
            shipment("SHP00000003", datetime(2023, 6, 1, 12), None, "shipped"),
            shipment("SHP00000004", datetime(2023, 6, 1, 13), None, "delayed"),
            shipment("SHP00000005", datetime(2023, 6, 1, 9), None, "shipped", carrier="UPS", country="CO"),
            shipment("SHP00000006", datetime(2023, 6, 2, 0), datetime(2023, 6, 2, 10, 30), "delivered"),
            shipment("SHP00000007", datetime(2023, 6, 2, 1), None, "shipped"),
            shipment("SHP00000008", datetime(2023, 6, 2, 2), None, "shipped"),
        ],
    )

    result = build_shipment_delivery_summary(shipments)

    check = matches_schema(load_contract().data_products["shipment_delivery_summary"].schema).run(result)
    assert check.passed, check.metadata
    rows = {(row["shipment_date"], row["shipping_country"], row["carrier"]): row.asDict() for row in result.collect()}
    assert set(rows) == {(date(2023, 6, 1), "US", "DHL"), (date(2023, 6, 1), "CO", "UPS"), (date(2023, 6, 2), "US", "DHL")}

    first = rows[(date(2023, 6, 1), "US", "DHL")]
    counts = ("shipment_count", "delivered_count", "in_transit_count", "delayed_count")
    assert tuple(first[name] for name in counts) == (4, 2, 1, 1)
    assert first["avg_delivery_hours"] == pytest.approx(18.0)
    assert first["delivery_rate"] == pytest.approx(0.5)

    undelivered = rows[(date(2023, 6, 1), "CO", "UPS")]
    assert tuple(undelivered[name] for name in counts) == (1, 0, 1, 0)
    assert undelivered["avg_delivery_hours"] is None, "no delivered shipment: no delivery time"
    assert undelivered["delivery_rate"] == 0.0

    third = rows[(date(2023, 6, 2), "US", "DHL")]
    assert third["avg_delivery_hours"] == pytest.approx(10.5)
    assert third["delivery_rate"] == pytest.approx(0.3333), "rounded to 4 decimals"
