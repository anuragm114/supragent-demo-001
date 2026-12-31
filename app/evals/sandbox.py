"""Isolated temporary SQLite sandbox builder so evals never mutate live data."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Iterator

from app.db.database import get_db, init_db
from app.db.seed import seed_orders_if_empty
from app.policy.models import PolicyBundle
from app.policy.vector_store import index_policy_chunks


def _install_policy_bundle(conn: sqlite3.Connection, policy: PolicyBundle) -> None:
    """Install a PolicyBundle into a clean sandbox DB preserving its exact version_number."""
    conn.execute("DELETE FROM policy_chunks")
    conn.execute("DELETE FROM policy_rules")
    conn.execute("DELETE FROM policy_versions")

    cursor = conn.execute(
        """
        INSERT INTO policy_versions (version_number, name, source_type, raw_document, settings_json, is_active, created_by)
        VALUES (?, ?, ?, ?, ?, 1, ?)
        """,
        (
            policy.version_number,
            policy.name,
            policy.source_type,
            policy.raw_document,
            policy.settings.model_dump_json(),
            policy.created_by,
        ),
    )
    version_id = int(cursor.lastrowid)

    for rule in policy.rules:
        conn.execute(
            """
            INSERT INTO policy_rules (version_id, rule_key, name, description, action_scope, priority, enabled, conditions_json, outcome_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                rule.rule_key,
                rule.name,
                rule.description,
                rule.action_scope,
                rule.priority,
                1 if rule.enabled else 0,
                json.dumps([c.model_dump() for c in rule.conditions]),
                rule.outcome.model_dump_json(),
            ),
        )

    index_policy_chunks(
        conn,
        version_id,
        policy.raw_document,
        policy.settings,
        policy.rules,
        clauses=policy.clauses or None,
    )


def _insert_synthetic_order(conn: sqlite3.Connection, order: dict[str, Any]) -> None:
    """Insert a synthetic test order (and customer if needed) into the sandbox DB."""
    cust_id = str(order.get("customer_id", "CU-1"))
    exists = conn.execute("SELECT 1 FROM customers WHERE id = ?", (cust_id,)).fetchone()
    if not exists:
        conn.execute(
            "INSERT INTO customers (id, name, email) VALUES (?, ?, ?)",
            (cust_id, f"Eval Customer {cust_id}", f"{cust_id.lower()}@eval.local"),
        )

    conn.execute("DELETE FROM orders WHERE id = ?", (order["id"],))
    conn.execute(
        """
        INSERT INTO orders (id, customer_id, status, delivered_days_ago, shipping_paid, shipping_refunded, gift_message)
        VALUES (?, ?, ?, ?, ?, 0, ?)
        """,
        (
            order["id"],
            cust_id,
            order.get("status", "delivered"),
            order.get("delivered_days_ago"),
            float(order.get("shipping_paid", 0.0)),
            order.get("gift_message", ""),
        ),
    )
    for item in order.get("items", []):
        conn.execute(
            """
            INSERT INTO order_items (order_id, sku, name, list_price, paid, final_sale, category)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order["id"],
                item["sku"],
                item.get("name", item["sku"]),
                float(item.get("list_price", item["paid"])),
                float(item["paid"]),
                1 if item.get("final_sale", False) else 0,
                item.get("category", "homeware"),
            ),
        )


@contextmanager
def eval_sandbox_db(
    policy: PolicyBundle,
    synthetic_orders: list[dict[str, Any]] | None = None,
) -> Iterator[Path]:
    """Yield a path to an isolated temporary SQLite DB configured for one eval run."""
    with tempfile.TemporaryDirectory(prefix="tamarind_eval_") as tmp_dir:
        db_path = Path(tmp_dir) / "eval_sandbox.db"
        init_db(db_path)
        with get_db(db_path) as conn:
            seed_orders_if_empty(conn)
            for syn in synthetic_orders or []:
                _insert_synthetic_order(conn, syn)
            _install_policy_bundle(conn, policy)
        yield db_path
