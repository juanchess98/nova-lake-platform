"""Gold data product tests on small Silver-shaped inputs."""

from datetime import datetime
from decimal import Decimal

from transformations.silver_to_gold.daily_revenue import build_daily_revenue
from transformations.silver_to_gold.payment_success_rate import build_payment_success_rate
from transformations.silver_to_gold.top_products import build_top_products


def silver_orders(spark):
    return spark.createDataFrame(
        [
            ("ORD00000001", "CUST000001", datetime(2023, 6, 1, 9), "completed", "USD", Decimal("100.00")),
            ("ORD00000002", "CUST000001", datetime(2023, 6, 1, 15), "completed", "USD", Decimal("50.00")),
            ("ORD00000003", "CUST000001", datetime(2023, 6, 1, 18), "cancelled", "USD", Decimal("999.00")),
        ],
        "order_id string, customer_id string, order_timestamp timestamp, order_status string, "
        "currency string, total_amount decimal(12,2)",
    )


def test_daily_revenue_counts_only_completed_orders(spark):
    rows = build_daily_revenue(silver_orders(spark)).collect()

    assert len(rows) == 1
    assert rows[0]["daily_revenue"] == Decimal("150.00")
    assert rows[0]["order_count"] == 2
    assert rows[0]["avg_order_value"] == Decimal("75.00")


def test_payment_success_rate(spark):
    payments = spark.createDataFrame(
        [
            ("PAY1", datetime(2023, 6, 1, 9), "paypal", "paid", Decimal("10.00"), "USD"),
            ("PAY2", datetime(2023, 6, 1, 10), "paypal", "failed", Decimal("10.00"), "USD"),
            ("PAY3", datetime(2023, 6, 1, 11), "paypal", "paid", Decimal("10.00"), "USD"),
            ("PAY4", datetime(2023, 6, 1, 12), "paypal", "pending", Decimal("10.00"), "USD"),
        ],
        "payment_id string, payment_timestamp timestamp, payment_method string, payment_status string, "
        "payment_amount decimal(12,2), currency string",
    )

    row = build_payment_success_rate(payments).collect()[0]

    assert (row["attempt_count"], row["success_count"], row["failed_count"], row["pending_count"]) == (4, 2, 1, 1)
    assert row["success_rate"] == 0.5


def test_top_products_ranks_by_revenue_from_completed_orders(spark):
    items = spark.createDataFrame(
        [
            ("ORD00000001", "PROD000001", 1, Decimal("100.00")),
            ("ORD00000002", "PROD000002", 1, Decimal("50.00")),
            ("ORD00000003", "PROD000002", 9, Decimal("999.00")),
        ],
        "order_id string, product_id string, quantity int, line_total decimal(12,2)",
    )
    products = spark.createDataFrame(
        [("PROD000001", "Lamp", "Home", "Decor", "Acme"), ("PROD000002", "Ball", "Sports", "Soccer", "Acme")],
        "product_id string, product_name string, category string, subcategory string, brand string",
    )

    rows = build_top_products(items, silver_orders(spark), products).orderBy("revenue_rank").collect()

    assert [(row["product_id"], row["revenue_rank"]) for row in rows] == [("PROD000001", 1), ("PROD000002", 2)]
    assert rows[1]["units_sold"] == 1, "cancelled order lines must not count"
