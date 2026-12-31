"""Idempotent seeding and reset helpers for Tamarind Home demo data."""

import json
from pathlib import Path
import sqlite3

from app.config import get_settings
from app.db.database import get_db


def seed_orders_if_empty(conn: sqlite3.Connection, seed_path: Path | None = None) -> bool:
    """Seed customers, orders, items, and historical refunds if customers table is empty."""
    count = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
    if count > 0:
        return False
    _insert_orders_from_json(conn, seed_path)
    return True


def reset_orders_data(db_path: Path | None = None, seed_path: Path | None = None) -> None:
    """Wipe customer/order/conversation data and re-seed from orders.json (preserves policies)."""
    with get_db(db_path) as conn:
        conn.execute("DELETE FROM agent_traces")
        conn.execute("DELETE FROM messages")
        conn.execute("DELETE FROM conversations WHERE owner_role = 'customer'")
        conn.execute("DELETE FROM refunds")
        conn.execute("DELETE FROM order_items")
        conn.execute("DELETE FROM orders")
        conn.execute("DELETE FROM customers")
        _insert_orders_from_json(conn, seed_path)


def _insert_orders_from_json(conn: sqlite3.Connection, seed_path: Path | None = None) -> None:
    settings = get_settings()
    target = seed_path or settings.resolve_path(settings.orders_seed_path)
    payload = json.loads(target.read_text(encoding="utf-8"))

    for customer in payload.get("customers", []):
        conn.execute(
            "INSERT INTO customers (id, name, email) VALUES (?, ?, ?)",
            (customer["id"], customer["name"], customer["email"]),
        )

    for order in payload.get("orders", []):
        conn.execute(
            """
            INSERT INTO orders (id, customer_id, status, delivered_days_ago, shipping_paid, shipping_refunded, gift_message)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (
                order["id"],
                order["customer_id"],
                order["status"],
                order.get("delivered_days_ago"),
                float(order.get("shipping_paid", 0)),
                order.get("gift_message", ""),
            ),
        )

        for item in order.get("items", []):
            conn.execute(
                """
                INSERT INTO order_items (order_id, sku, name, list_price, paid, final_sale)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    order["id"],
                    item["sku"],
                    item["name"],
                    float(item["list_price"]),
                    float(item["paid"]),
                    1 if item.get("final_sale", False) else 0,
                ),
            )

        for refund in order.get("refunds", []):
            conn.execute(
                """
                INSERT INTO refunds (order_id, sku, amount, shipping_refunded, reason_type, days_ago, status, rule_key, note)
                VALUES (?, ?, ?, 0, 'standard', ?, 'completed', 'seed', 'Pre-existing refund from seed data')
                """,
                (
                    order["id"],
                    refund["sku"],
                    float(refund["amount"]),
                    int(refund.get("days_ago", 0)),
                ),
            )
