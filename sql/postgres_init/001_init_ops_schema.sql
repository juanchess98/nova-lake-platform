-- Operational source schema for NovaLake (future CDC source, Module 8).
-- Column names, order, types, and nullability must match metadata/datasets.yaml.
-- tests/test_contracts.py enforces this, so update both files together.
-- Postgres runs init scripts only on an empty data volume: use `run_job reset` after changing this file.

CREATE SCHEMA IF NOT EXISTS ops;

CREATE TABLE IF NOT EXISTS ops.customers (
    customer_id TEXT NOT NULL,
    email TEXT NOT NULL,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    country TEXT NOT NULL,
    city TEXT NOT NULL,
    signup_date DATE NOT NULL,
    customer_segment TEXT NOT NULL,
    is_active BOOLEAN NOT NULL,
    PRIMARY KEY (customer_id)
);

CREATE TABLE IF NOT EXISTS ops.products (
    product_id TEXT NOT NULL,
    product_name TEXT NOT NULL,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    brand TEXT NOT NULL,
    unit_price NUMERIC(12,2) NOT NULL,
    cost NUMERIC(12,2) NOT NULL,
    created_at TIMESTAMP NOT NULL,
    is_active BOOLEAN NOT NULL,
    PRIMARY KEY (product_id)
);

CREATE TABLE IF NOT EXISTS ops.orders (
    order_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    order_timestamp TIMESTAMP NOT NULL,
    order_status TEXT NOT NULL,
    currency TEXT NOT NULL,
    subtotal_amount NUMERIC(12,2) NOT NULL,
    tax_amount NUMERIC(12,2) NOT NULL,
    shipping_amount NUMERIC(12,2) NOT NULL,
    total_amount NUMERIC(12,2) NOT NULL,
    payment_method TEXT NOT NULL,
    PRIMARY KEY (order_id),
    FOREIGN KEY (customer_id) REFERENCES ops.customers (customer_id)
);

CREATE TABLE IF NOT EXISTS ops.order_items (
    order_item_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    unit_price NUMERIC(12,2) NOT NULL,
    discount_amount NUMERIC(12,2) NOT NULL,
    line_total NUMERIC(12,2) NOT NULL,
    PRIMARY KEY (order_item_id),
    FOREIGN KEY (order_id) REFERENCES ops.orders (order_id),
    FOREIGN KEY (product_id) REFERENCES ops.products (product_id)
);

CREATE TABLE IF NOT EXISTS ops.payments (
    payment_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    payment_timestamp TIMESTAMP NOT NULL,
    payment_method TEXT NOT NULL,
    payment_status TEXT NOT NULL,
    payment_amount NUMERIC(12,2) NOT NULL,
    currency TEXT NOT NULL,
    PRIMARY KEY (payment_id),
    FOREIGN KEY (order_id) REFERENCES ops.orders (order_id)
);

CREATE TABLE IF NOT EXISTS ops.shipments (
    shipment_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    shipment_timestamp TIMESTAMP NOT NULL,
    delivery_timestamp TIMESTAMP,
    shipment_status TEXT NOT NULL,
    carrier TEXT NOT NULL,
    shipping_country TEXT NOT NULL,
    PRIMARY KEY (shipment_id),
    FOREIGN KEY (order_id) REFERENCES ops.orders (order_id)
);
