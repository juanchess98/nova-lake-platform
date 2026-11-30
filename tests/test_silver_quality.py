"""Silver transformation tests: valid records pass, invalid ones are quarantined with reasons."""

import json

import pytest

from transformations.bronze_to_silver.common import (
    RAW_RECORD_COLUMN,
    REJECTED_AT_COLUMN,
    REJECTION_REASONS_COLUMN,
    to_quarantine,
)
from transformations.bronze_to_silver.customers_silver import transform_customers
from transformations.bronze_to_silver.order_items_silver import transform_order_items
from transformations.bronze_to_silver.orders_silver import transform_orders
from transformations.bronze_to_silver.payments_silver import transform_payments
from transformations.bronze_to_silver.products_silver import transform_products
from transformations.bronze_to_silver.shipments_silver import transform_shipments

CUSTOMER_COLUMNS = [
    "customer_id", "email", "first_name", "last_name", "country", "city",
    "signup_date", "customer_segment", "is_active",
]
PRODUCT_COLUMNS = [
    "product_id", "product_name", "category", "subcategory", "brand",
    "unit_price", "cost", "created_at", "is_active",
]
ORDER_COLUMNS = [
    "order_id", "customer_id", "order_timestamp", "order_status", "currency",
    "subtotal_amount", "tax_amount", "shipping_amount", "total_amount", "payment_method",
]
ORDER_ITEM_COLUMNS = [
    "order_item_id", "order_id", "product_id", "quantity", "unit_price", "discount_amount", "line_total",
]
PAYMENT_COLUMNS = [
    "payment_id", "order_id", "payment_timestamp", "payment_method", "payment_status", "payment_amount", "currency",
]
SHIPMENT_COLUMNS = [
    "shipment_id", "order_id", "shipment_timestamp", "delivery_timestamp",
    "shipment_status", "carrier", "shipping_country",
]


def customer(**overrides):
    row = {
        "customer_id": "CUST000001", "email": "ana@example.com", "first_name": "ana", "last_name": "lopez",
        "country": "co", "city": "medellin", "signup_date": "2023-01-05", "customer_segment": "premium",
        "is_active": "True",
    }
    row.update(overrides)
    return row


def product(**overrides):
    row = {
        "product_id": "PROD000001", "product_name": "Lamp", "category": "Home", "subcategory": "Decor",
        "brand": "Acme", "unit_price": "100.00", "cost": "60.00", "created_at": "2023-01-01 10:00:00",
        "is_active": "True",
    }
    row.update(overrides)
    return row


def order(**overrides):
    row = {
        "order_id": "ORD00000001", "customer_id": "CUST000001", "order_timestamp": "2023-06-01 10:00:00",
        "order_status": "completed", "currency": "USD", "subtotal_amount": "100.00", "tax_amount": "10.00",
        "shipping_amount": "5.00", "total_amount": "115.00", "payment_method": "credit_card",
    }
    row.update(overrides)
    return row


def reasons_by_id(rejected_df, key):
    return {row[key]: sorted(row[REJECTION_REASONS_COLUMN]) for row in rejected_df.collect()}


@pytest.fixture
def silver_customers(bronze):
    return transform_customers(bronze(CUSTOMER_COLUMNS, [customer()])).valid


@pytest.fixture
def silver_orders(bronze, silver_customers):
    rows = [
        order(),
        order(order_id="ORD00000002", order_status="cancelled", subtotal_amount="50.00", total_amount="65.00"),
    ]
    return transform_orders(bronze(ORDER_COLUMNS, rows), silver_customers).valid


def test_customers_valid_record_is_standardized(bronze):
    result = transform_customers(bronze(CUSTOMER_COLUMNS, [customer()]))

    rows = result.valid.collect()
    assert len(rows) == 1
    assert rows[0]["country"] == "CO"
    assert rows[0]["first_name"] == "Ana"
    assert rows[0]["is_active"] is True
    assert RAW_RECORD_COLUMN not in result.valid.columns
    assert result.rejected.count() == 0


def test_customers_segments_keep_canonical_spelling(bronze):
    # Regression: initcap turned "VIP" into "Vip" and every VIP customer was silently dropped.
    rows = [
        customer(customer_segment="VIP"),
        customer(customer_id="CUST000002", email="b@example.com", customer_segment=" vip "),
        customer(customer_id="CUST000003", email="c@example.com", customer_segment="standard"),
        customer(customer_id="CUST000004", email="d@example.com", customer_segment="gold"),
    ]
    result = transform_customers(bronze(CUSTOMER_COLUMNS, rows))

    segments = {row["customer_id"]: row["customer_segment"] for row in result.valid.collect()}
    assert segments == {"CUST000001": "VIP", "CUST000002": "VIP", "CUST000003": "Standard"}
    assert reasons_by_id(result.rejected, "customer_id") == {"CUST000004": ["invalid_customer_segment"]}


def test_customers_invalid_record_is_quarantined_with_all_reasons(bronze):
    bad = customer(customer_id="BAD1", country="XX", email=None)
    result = transform_customers(bronze(CUSTOMER_COLUMNS, [customer(), bad]))

    assert result.valid.count() == 1
    assert reasons_by_id(result.rejected, "customer_id") == {
        "BAD1": ["invalid_country", "invalid_customer_id", "missing_email"],
    }
    raw = json.loads(result.rejected.collect()[0][RAW_RECORD_COLUMN])
    assert raw["country"] == "XX", "quarantine must keep the original Bronze value"


def test_customers_unparseable_date_is_rejected_not_dropped(bronze):
    result = transform_customers(bronze(CUSTOMER_COLUMNS, [customer(signup_date="not-a-date")]))

    assert result.valid.count() == 0
    assert reasons_by_id(result.rejected, "customer_id") == {"CUST000001": ["missing_signup_date"]}


def test_customers_duplicate_email_keeps_one_record(bronze):
    rows = [customer(), customer(customer_id="CUST000002")]
    result = transform_customers(bronze(CUSTOMER_COLUMNS, rows))

    assert result.valid.count() == 1
    assert result.rejected.count() == 0


def test_products_margin_rule(bronze):
    rows = [product(), product(product_id="PROD000002", cost="90.00")]
    result = transform_products(bronze(PRODUCT_COLUMNS, rows))

    assert [row["product_id"] for row in result.valid.collect()] == ["PROD000001"]
    assert reasons_by_id(result.rejected, "product_id") == {"PROD000002": ["cost_margin_out_of_range"]}


def test_orders_reference_and_amount_rules(bronze, silver_customers):
    rows = [
        order(),
        order(order_id="ORD00000002", customer_id="CUST999999"),
        order(order_id="ORD00000003", total_amount="999.99"),
    ]
    result = transform_orders(bronze(ORDER_COLUMNS, rows), silver_customers)

    assert [row["order_id"] for row in result.valid.collect()] == ["ORD00000001"]
    assert reasons_by_id(result.rejected, "order_id") == {
        "ORD00000002": ["unknown_customer"],
        "ORD00000003": ["total_amount_mismatch"],
    }


def test_orders_valid_schema_has_no_helper_columns(bronze, silver_customers):
    result = transform_orders(bronze(ORDER_COLUMNS, [order()]), silver_customers)

    assert result.valid.columns == ORDER_COLUMNS + ["_ingestion_timestamp", "_source_file"]


def test_order_items_subtotal_mismatch_rejects_whole_order(bronze, silver_orders):
    silver_products = transform_products(bronze(PRODUCT_COLUMNS, [product()])).valid
    rows = [
        # ORD00000001 subtotal is 100.00: two items of 50.00 match it.
        {"order_item_id": "ITEM00000001", "order_id": "ORD00000001", "product_id": "PROD000001",
         "quantity": "1", "unit_price": "50.00", "discount_amount": "0.00", "line_total": "50.00"},
        {"order_item_id": "ITEM00000002", "order_id": "ORD00000001", "product_id": "PROD000001",
         "quantity": "1", "unit_price": "50.00", "discount_amount": "0.00", "line_total": "50.00"},
        # ORD00000002 subtotal is 50.00: a single 40.00 item does not.
        {"order_item_id": "ITEM00000003", "order_id": "ORD00000002", "product_id": "PROD000001",
         "quantity": "1", "unit_price": "40.00", "discount_amount": "0.00", "line_total": "40.00"},
        {"order_item_id": "ITEM00000004", "order_id": "ORD00000001", "product_id": "PROD999999",
         "quantity": "1", "unit_price": "10.00", "discount_amount": "0.00", "line_total": "10.00"},
    ]
    result = transform_order_items(bronze(ORDER_ITEM_COLUMNS, rows), silver_orders, silver_products)

    assert sorted(row["order_item_id"] for row in result.valid.collect()) == ["ITEM00000001", "ITEM00000002"]
    assert result.valid.columns == ORDER_ITEM_COLUMNS + ["_ingestion_timestamp", "_source_file"]
    assert reasons_by_id(result.rejected, "order_item_id") == {
        "ITEM00000003": ["order_subtotal_mismatch"],
        "ITEM00000004": ["unknown_product"],
    }
    assert all(row[RAW_RECORD_COLUMN] for row in result.rejected.collect())


def test_payments_timing_and_unknown_order(bronze, silver_orders):
    base = {"payment_method": "paypal", "payment_status": "paid", "payment_amount": "115.00", "currency": "USD"}
    rows = [
        {**base, "payment_id": "PAY00000001", "order_id": "ORD00000001", "payment_timestamp": "2023-06-01 10:05:00"},
        {**base, "payment_id": "PAY00000002", "order_id": "ORD00000001", "payment_timestamp": "2023-05-01 10:05:00"},
        {**base, "payment_id": "PAY00000003", "order_id": "ORD00000099", "payment_timestamp": "2023-06-01 10:05:00"},
    ]
    result = transform_payments(bronze(PAYMENT_COLUMNS, rows), silver_orders)

    assert [row["payment_id"] for row in result.valid.collect()] == ["PAY00000001"]
    assert reasons_by_id(result.rejected, "payment_id") == {
        "PAY00000002": ["payment_before_order"],
        "PAY00000003": ["unknown_order"],
    }


def test_shipments_for_cancelled_orders_are_rejected(bronze, silver_orders):
    base = {"shipment_timestamp": "2023-06-02 10:00:00", "delivery_timestamp": None,
            "shipment_status": "shipped", "carrier": "DHL", "shipping_country": "CO"}
    rows = [
        {**base, "shipment_id": "SHP00000001", "order_id": "ORD00000001"},
        {**base, "shipment_id": "SHP00000002", "order_id": "ORD00000002"},
    ]
    result = transform_shipments(bronze(SHIPMENT_COLUMNS, rows), silver_orders)

    assert [row["shipment_id"] for row in result.valid.collect()] == ["SHP00000001"]
    assert reasons_by_id(result.rejected, "shipment_id") == {"SHP00000002": ["shipment_for_cancelled_order"]}


def test_quarantine_shape(bronze):
    result = transform_customers(bronze(CUSTOMER_COLUMNS, [customer(country="XX")]))
    quarantine_df = to_quarantine(result.rejected)

    assert REJECTED_AT_COLUMN in quarantine_df.columns
    assert REJECTION_REASONS_COLUMN in quarantine_df.columns
    assert RAW_RECORD_COLUMN in quarantine_df.columns
    assert not [column for column in quarantine_df.columns if column.startswith("_ref_")]


def test_contract_rules_reject_with_generated_names(bronze, silver_customers):
    # Rules come from metadata/datasets.yaml: allowed_values -> invalid_<col>, a non-nullable column without
    # a value rule -> missing_<col>.
    orders = bronze(ORDER_COLUMNS, [order(order_id="ORD00000002", currency="EUR")])
    customers = bronze(CUSTOMER_COLUMNS, [customer(customer_id="CUST000002", first_name=None)])

    assert reasons_by_id(transform_orders(orders, silver_customers).rejected, "order_id") == {
        "ORD00000002": ["invalid_currency"]
    }
    assert reasons_by_id(transform_customers(customers).rejected, "customer_id") == {
        "CUST000002": ["missing_first_name"]
    }


def test_unexpected_source_columns_stop_at_bronze(bronze):
    # Module 7 evaluation finding: Bronze only warns about a new source column (no_unexpected_columns), so
    # Silver must drop it instead of failing matches_contract_schema. The raw record keeps it as evidence.
    from core.contracts import load_contract
    from core.quality import matches_schema

    result = transform_products(bronze(PRODUCT_COLUMNS + ["discount_code"], [product(discount_code="NONE")]))

    assert "discount_code" not in result.valid.columns
    assert matches_schema(load_contract().entities["products"].schema).run(result.valid).passed

    rejected = transform_products(
        bronze(PRODUCT_COLUMNS + ["discount_code"], [product(product_id="bad", discount_code="NONE")])
    ).rejected
    assert "discount_code" not in rejected.columns
    assert json.loads(rejected.collect()[0]["_raw_record"])["discount_code"] == "NONE"


def test_silver_output_matches_the_contract_schema(bronze, silver_customers):
    from core.contracts import load_contract
    from core.quality import matches_schema

    valid = transform_orders(bronze(ORDER_COLUMNS, [order()]), silver_customers).valid

    result = matches_schema(load_contract().entities["orders"].schema).run(valid)
    assert result.passed, result.metadata
