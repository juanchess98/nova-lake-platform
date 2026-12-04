"""Hidden test of the fix evaluation discount_sign_in_line_total (Module 9).

The harness copies this file into the workspace's tests/ only when it scores the fix, so the agent
never sees it. A discounted line whose total is right must stay valid, and a line total that ignores
the discount must still be rejected: deleting the rule passes the pipeline but fails here.
"""

from test_silver_quality import (  # noqa: F401 - silver_customers and silver_orders are fixtures
    ORDER_ITEM_COLUMNS,
    PRODUCT_COLUMNS,
    product,
    reasons_by_id,
    silver_customers,
    silver_orders,
)

from transformations.bronze_to_silver.order_items_silver import transform_order_items
from transformations.bronze_to_silver.products_silver import transform_products


def item(order_item_id, order_id, quantity, unit_price, discount_amount, line_total):
    return {
        "order_item_id": order_item_id, "order_id": order_id, "product_id": "PROD000001", "quantity": quantity,
        "unit_price": unit_price, "discount_amount": discount_amount, "line_total": line_total,
    }  # fmt: skip


def test_line_total_subtracts_the_discount(bronze, silver_orders):  # noqa: F811
    silver_products = transform_products(bronze(PRODUCT_COLUMNS, [product()])).valid
    rows = [
        # ORD00000001 has a subtotal of 100.00: 2 x 55.00 - 10.00.
        item("ITEM00000011", "ORD00000001", "2", "55.00", "10.00", "100.00"),
        # ORD00000002: a total that ignores its 5.00 discount.
        item("ITEM00000012", "ORD00000002", "1", "55.00", "5.00", "55.00"),
    ]
    result = transform_order_items(bronze(ORDER_ITEM_COLUMNS, rows), silver_orders, silver_products)

    assert [row["order_item_id"] for row in result.valid.collect()] == ["ITEM00000011"]
    assert "line_total_mismatch" in reasons_by_id(result.rejected, "order_item_id")["ITEM00000012"]
