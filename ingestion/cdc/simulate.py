"""Simulate operational activity in Postgres ``ops`` so the CDC feed has changes (Module 8 demo).

One transaction applies, with valid data under the contract and the Silver rules:

- new orders (``pending``) with their items and a ``pending`` payment;
- some pending orders complete, the most recent first (those of earlier simulations, so the demo's revenue
  shows up today): the order becomes ``completed``, its payment ``paid``, and a shipment is created;
- some shipments are delivered, the most recent first, never later than now;
- one pending order is cancelled and its payment row is deleted (a CDC delete);
- a few customers change city (updates of a parent entity, which incremental Silver must follow).

Run it inside a container: ``python -m ingestion.cdc.simulate --orders 25``.
"""

import argparse
import random
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List, Sequence

from core.config import postgres_dsn

CENT = Decimal("0.01")
TAX_RATES = {"US": "0.07", "CA": "0.13", "MX": "0.16", "CO": "0.19", "ES": "0.21", "BR": "0.17", "AR": "0.21", "CL": "0.19"}
SHIPPING = ("0.00", "4.99", "6.99", "8.99", "10.99")
PAYMENT_METHODS = ("credit_card", "debit_card", "paypal", "bank_transfer", "wallet")
CARRIERS = ("DHL", "FedEx", "UPS", "USPS", "Servientrega", "Correos")
CITIES = {"US": "Austin", "CA": "Montreal", "MX": "Guadalajara", "CO": "Cali", "ES": "Valencia", "BR": "Recife", "AR": "Rosario", "CL": "Valparaiso"}

# Parameters: now, limit. Orders created in this transaction (order_timestamp = now) stay pending.
PENDING_TO_COMPLETE_SQL = (
    "SELECT o.order_id, c.country FROM ops.orders o JOIN ops.customers c USING (customer_id) "
    "WHERE o.order_status = 'pending' AND o.order_timestamp < %s "
    "ORDER BY o.order_timestamp DESC, o.order_id DESC LIMIT %s"
)
# Parameters: now, now, limit. Delivered three days after shipping, or now if that is still in the future.
DELIVER_SHIPMENTS_SQL = (
    "UPDATE ops.shipments SET shipment_status = 'delivered', "
    "delivery_timestamp = least(shipment_timestamp + interval '3 days', %s) "
    "WHERE shipment_id IN (SELECT shipment_id FROM ops.shipments WHERE shipment_status = 'shipped' "
    "AND shipment_timestamp < %s ORDER BY shipment_timestamp DESC, shipment_id DESC LIMIT %s)"
)


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def next_id(cursor: Any, table: str, column: str, prefix: str, digits: int) -> int:
    cursor.execute(f"SELECT max(substring({column} from {len(prefix) + 1})::bigint) FROM ops.{table}")
    return (cursor.fetchone()[0] or 0) + 1


def build_order(
    rng: random.Random, order_number: int, item_number: int, customer: Sequence[Any], products: List[Sequence[Any]], now: datetime
) -> Dict[str, Any]:
    """An order with items whose amounts satisfy the Silver rules (line totals, subtotal, total)."""
    customer_id, country = customer
    items = []
    for offset, (product_id, unit_price) in enumerate(rng.sample(products, rng.randint(1, 3))):
        quantity = rng.randint(1, 4)
        gross = money(Decimal(unit_price) * quantity)
        discount = money(gross * Decimal(rng.choice(("0", "0", "0.05", "0.10"))))
        items.append(
            {
                "order_item_id": f"ITEM{item_number + offset:08d}",
                "product_id": product_id,
                "quantity": quantity,
                "unit_price": Decimal(unit_price),
                "discount_amount": discount,
                "line_total": money(gross - discount),
            }
        )
    subtotal = money(sum((item["line_total"] for item in items), Decimal("0")))
    tax = money(subtotal * Decimal(TAX_RATES.get(country, "0.10")))
    shipping = Decimal(rng.choice(SHIPPING))
    return {
        "order_id": f"ORD{order_number:08d}",
        "customer_id": customer_id,
        "order_timestamp": now,
        "subtotal_amount": subtotal,
        "tax_amount": tax,
        "shipping_amount": shipping,
        "total_amount": money(subtotal + tax + shipping),
        "payment_method": rng.choice(PAYMENT_METHODS),
        "items": items,
    }


def simulate(orders: int, completions: int, deliveries: int, seed: int) -> Dict[str, int]:
    import psycopg2

    rng = random.Random(seed)
    # Postgres TIMESTAMP columns hold UTC wall time, like the generator's.
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    counts = {"orders_created": 0, "orders_completed": 0, "shipments_delivered": 0, "orders_cancelled": 0, "customers_moved": 0}
    with psycopg2.connect(postgres_dsn()) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT customer_id, country FROM ops.customers WHERE is_active ORDER BY customer_id")
        customers = cursor.fetchall()
        cursor.execute("SELECT product_id, unit_price::text FROM ops.products WHERE is_active ORDER BY product_id")
        products = cursor.fetchall()
        order_number = next_id(cursor, "orders", "order_id", "ORD", 8)
        item_number = next_id(cursor, "order_items", "order_item_id", "ITEM", 8)
        payment_number = next_id(cursor, "payments", "payment_id", "PAY", 8)
        shipment_number = next_id(cursor, "shipments", "shipment_id", "SHP", 8)

        for _ in range(orders):
            order = build_order(rng, order_number, item_number, rng.choice(customers), products, now)
            cursor.execute(
                "INSERT INTO ops.orders VALUES (%s, %s, %s, 'pending', 'USD', %s, %s, %s, %s, %s)",
                (order["order_id"], order["customer_id"], order["order_timestamp"], order["subtotal_amount"],
                 order["tax_amount"], order["shipping_amount"], order["total_amount"], order["payment_method"]),
            )
            for item in order["items"]:
                cursor.execute(
                    "INSERT INTO ops.order_items VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (item["order_item_id"], order["order_id"], item["product_id"], item["quantity"], item["unit_price"],
                     item["discount_amount"], item["line_total"]),
                )
            cursor.execute(
                "INSERT INTO ops.payments VALUES (%s, %s, %s, %s, 'pending', %s, 'USD')",
                (f"PAY{payment_number:08d}", order["order_id"], now + timedelta(minutes=1), order["payment_method"],
                 order["total_amount"]),
            )
            order_number += 1
            item_number += len(order["items"])
            payment_number += 1
            counts["orders_created"] += 1

        # Complete pending orders: payment paid, shipment created.
        cursor.execute(PENDING_TO_COMPLETE_SQL, (now, completions))
        for order_id, country in cursor.fetchall():
            cursor.execute("UPDATE ops.orders SET order_status = 'completed' WHERE order_id = %s", (order_id,))
            cursor.execute(
                "UPDATE ops.payments SET payment_status = 'paid', payment_timestamp = greatest(payment_timestamp, %s) "
                "WHERE order_id = %s AND payment_status = 'pending'",
                (now, order_id),
            )
            cursor.execute(
                "INSERT INTO ops.shipments VALUES (%s, %s, %s, NULL, 'shipped', %s, %s)",
                (f"SHP{shipment_number:08d}", order_id, now, rng.choice(CARRIERS), country),
            )
            shipment_number += 1
            counts["orders_completed"] += 1

        # Deliver shipped shipments.
        cursor.execute(DELIVER_SHIPMENTS_SQL, (now, now, deliveries))
        counts["shipments_delivered"] = cursor.rowcount

        # Cancel one older pending order without a shipment, and delete its payment (a delete in the feed).
        cursor.execute(
            "SELECT o.order_id FROM ops.orders o WHERE o.order_status = 'pending' AND o.order_timestamp < %s "
            "AND NOT EXISTS (SELECT 1 FROM ops.shipments s WHERE s.order_id = o.order_id) ORDER BY o.order_id DESC LIMIT 1",
            (now,),
        )
        row = cursor.fetchone()
        if row:
            cursor.execute("UPDATE ops.orders SET order_status = 'cancelled' WHERE order_id = %s", row)
            cursor.execute("DELETE FROM ops.payments WHERE order_id = %s", row)
            counts["orders_cancelled"] = 1

        # A few customers move to another city in their country.
        for customer_id, country in rng.sample(customers, min(3, len(customers))):
            cursor.execute("UPDATE ops.customers SET city = %s WHERE customer_id = %s", (CITIES[country], customer_id))
            counts["customers_moved"] += 1
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply simulated operational changes to Postgres ops (CDC demo).")
    parser.add_argument("--orders", type=int, default=25, help="New pending orders, with items and payments.")
    parser.add_argument("--completions", type=int, default=15, help="Pending orders to complete and ship.")
    parser.add_argument("--deliveries", type=int, default=10, help="Shipped shipments to deliver.")
    parser.add_argument("--seed", type=int, default=None, help="Random seed (default: different every run).")
    args = parser.parse_args()
    print(simulate(args.orders, args.completions, args.deliveries, args.seed if args.seed is not None else random.randrange(1 << 30)))


if __name__ == "__main__":
    main()
