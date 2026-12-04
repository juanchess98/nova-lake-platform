"""Hidden test of the build evaluation rebuild_customer_revenue (Module 9).

The harness copies this file into the workspace's tests/ only when it scores the build, so the agent
never sees it. The product must match its contract schema and the request's business rules.
"""

from datetime import date, datetime
from decimal import Decimal

from core.contracts import load_contract
from core.quality import matches_schema
from transformations.silver_to_gold.customer_revenue import build_customer_revenue


def silver(spark, entity, rows):
    """A Silver-shaped DataFrame: the contract's columns and types, unspecified values as NULL."""
    schema = load_contract().entities[entity].schema
    ddl = ", ".join(f"{name} {kind}" for name, kind in schema.items())
    return spark.createDataFrame([tuple(row.get(name) for name in schema) for row in rows], ddl)


def customer(customer_id, country, segment, active):
    return {
        "customer_id": customer_id, "email": f"{customer_id.lower()}@example.com", "first_name": "Ana",
        "last_name": "Diaz", "country": country, "city": "City", "signup_date": date(2023, 1, 1),
        "customer_segment": segment, "is_active": active,
    }  # fmt: skip


def order(order_id, customer_id, timestamp, status, currency, total):
    return {
        "order_id": order_id, "customer_id": customer_id, "order_timestamp": timestamp, "order_status": status,
        "currency": currency, "total_amount": Decimal(total), "payment_method": "credit_card",
    }  # fmt: skip


def test_customer_revenue_from_completed_orders(spark):
    customers = silver(
        spark,
        "customers",
        [customer("CUST000001", "US", "Premium", True), customer("CUST000002", "CO", "Standard", False),
         customer("CUST000003", "MX", "VIP", True)],
    )  # fmt: skip
    orders = silver(
        spark,
        "orders",
        [
            order("ORD00000001", "CUST000001", datetime(2023, 6, 1, 9), "completed", "USD", "100.00"),
            order("ORD00000002", "CUST000001", datetime(2023, 6, 3, 10), "completed", "USD", "50.00"),
            order("ORD00000003", "CUST000001", datetime(2023, 6, 5, 8), "completed", "EUR", "30.00"),
            order("ORD00000004", "CUST000001", datetime(2023, 6, 7, 8), "cancelled", "USD", "999.00"),
            order("ORD00000005", "CUST000002", datetime(2023, 6, 2, 8), "completed", "USD", "20.00"),
            order("ORD00000006", "CUST000002", datetime(2023, 6, 2, 9), "completed", "USD", "10.01"),
            order("ORD00000007", "CUST000002", datetime(2023, 6, 4, 9), "pending", "USD", "5.00"),
        ],
    )

    result = build_customer_revenue(orders, customers)

    check = matches_schema(load_contract().data_products["customer_revenue"].schema).run(result)
    assert check.passed, check.metadata
    rows = {(row["customer_id"], row["currency"]): row.asDict() for row in result.collect()}
    assert set(rows) == {("CUST000001", "USD"), ("CUST000001", "EUR"), ("CUST000002", "USD")}

    usd = rows[("CUST000001", "USD")]
    assert (usd["completed_orders"], usd["lifetime_revenue"], usd["avg_order_value"]) == (2, Decimal("150.00"), Decimal("75.00"))
    assert usd["last_order_timestamp"] == datetime(2023, 6, 3, 10), "cancelled orders must not count"
    assert (usd["email"], usd["country"], usd["customer_segment"], usd["is_active"]) == ("cust000001@example.com", "US", "Premium", True)

    eur = rows[("CUST000001", "EUR")]
    assert (eur["completed_orders"], eur["lifetime_revenue"], eur["last_order_timestamp"]) == (1, Decimal("30.00"), datetime(2023, 6, 5, 8))

    second = rows[("CUST000002", "USD")]
    assert (second["completed_orders"], second["lifetime_revenue"]) == (2, Decimal("30.01"))
    assert second["avg_order_value"] == Decimal("15.01"), "15.005 rounds half up"
    assert (second["country"], second["is_active"]) == ("CO", False)
