"""Hidden test of the build evaluation rebuild_sales_by_country (Module 9).

The harness copies this file into the workspace's tests/ only when it scores the build, so the agent
never sees it. The product must match its contract schema and the request's business rules.
"""

from datetime import date, datetime
from decimal import Decimal

from core.contracts import load_contract
from core.quality import matches_schema
from transformations.silver_to_gold.sales_by_country import build_sales_by_country


def silver(spark, entity, rows):
    """A Silver-shaped DataFrame: the contract's columns and types, unspecified values as NULL."""
    schema = load_contract().entities[entity].schema
    ddl = ", ".join(f"{name} {kind}" for name, kind in schema.items())
    return spark.createDataFrame([tuple(row.get(name) for name in schema) for row in rows], ddl)


def customer(customer_id, country):
    return {
        "customer_id": customer_id, "email": f"{customer_id.lower()}@example.com", "first_name": "Ana",
        "last_name": "Diaz", "country": country, "city": "City", "signup_date": date(2023, 1, 1),
        "customer_segment": "Standard", "is_active": True,
    }  # fmt: skip


def order(order_id, customer_id, timestamp, status, currency, total):
    return {
        "order_id": order_id, "customer_id": customer_id, "order_timestamp": timestamp, "order_status": status,
        "currency": currency, "total_amount": Decimal(total), "payment_method": "credit_card",
    }  # fmt: skip


def test_sales_by_country_from_completed_orders(spark):
    customers = silver(spark, "customers", [customer("CUST000001", "US"), customer("CUST000002", "CO")])
    orders = silver(
        spark,
        "orders",
        [
            order("ORD00000001", "CUST000001", datetime(2023, 6, 1, 9), "completed", "USD", "100.00"),
            order("ORD00000002", "CUST000001", datetime(2023, 6, 1, 23), "completed", "USD", "50.00"),
            order("ORD00000003", "CUST000001", datetime(2023, 6, 1, 8), "completed", "EUR", "30.00"),
            order("ORD00000004", "CUST000001", datetime(2023, 6, 1, 8), "cancelled", "USD", "999.00"),
            order("ORD00000005", "CUST000002", datetime(2023, 6, 1, 8), "completed", "USD", "20.00"),
            order("ORD00000006", "CUST000002", datetime(2023, 6, 1, 9), "completed", "USD", "10.01"),
            order("ORD00000007", "CUST000002", datetime(2023, 6, 2, 9), "pending", "USD", "5.00"),
            order("ORD00000008", "CUST000002", datetime(2023, 6, 3, 9), "completed", "USD", "7.00"),
        ],
    )

    result = build_sales_by_country(orders, customers)

    check = matches_schema(load_contract().data_products["sales_by_country"].schema).run(result)
    assert check.passed, check.metadata
    rows = {
        (row["order_date"], row["country"], row["currency"]): (row["order_count"], row["gross_revenue"], row["avg_order_value"])
        for row in result.collect()
    }
    assert rows == {
        (date(2023, 6, 1), "US", "USD"): (2, Decimal("150.00"), Decimal("75.00")),
        (date(2023, 6, 1), "US", "EUR"): (1, Decimal("30.00"), Decimal("30.00")),
        (date(2023, 6, 1), "CO", "USD"): (2, Decimal("30.01"), Decimal("15.01")),  # 15.005 rounds half up
        (date(2023, 6, 3), "CO", "USD"): (1, Decimal("7.00"), Decimal("7.00")),
    }
