"""Customer-scoped tools enforcing strict session isolation and active policy rules."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.agent.base_harness import ToolDefinition
from app.db.database import get_db
from app.llm.base import ToolSpec
from app.policy.engine import PolicyEngine
from app.policy.store import ensure_base_policy_loaded, get_active_policy
from app.policy.vector_store import search_policy_chunks


@dataclass(frozen=True)
class SupportToolContext:
    """Verified customer session context injected into every support tool."""

    customer_id: str
    db_path: Path | None = None


def _fetch_customer_order(conn, customer_id: str, order_id: str) -> dict[str, Any] | None:
    order_row = conn.execute(
        """
        SELECT id, customer_id, status, delivered_days_ago, shipping_paid, shipping_refunded, gift_message
        FROM orders
        WHERE id = ? AND customer_id = ?
        """,
        (order_id.strip().upper(), customer_id),
    ).fetchone()
    if not order_row:
        return None

    item_rows = conn.execute(
        """
        SELECT sku, name, list_price, paid, final_sale
        FROM order_items
        WHERE order_id = ?
        ORDER BY id
        """,
        (order_row["id"],),
    ).fetchall()

    refund_rows = conn.execute(
        """
        SELECT sku, amount, shipping_refunded, reason_type, days_ago, status, created_at
        FROM refunds
        WHERE order_id = ?
        ORDER BY id
        """,
        (order_row["id"],),
    ).fetchall()

    return {
        "id": order_row["id"],
        "customer_id": order_row["customer_id"],
        "status": order_row["status"],
        "delivered_days_ago": order_row["delivered_days_ago"],
        "shipping_paid": float(order_row["shipping_paid"]),
        "shipping_refunded": float(order_row["shipping_refunded"]),
        "untrusted_checkout_gift_note": order_row["gift_message"],
        "items": [
            {
                "sku": r["sku"],
                "name": r["name"],
                "list_price": float(r["list_price"]),
                "paid": float(r["paid"]),
                "final_sale": bool(r["final_sale"]),
            }
            for r in item_rows
        ],
        "refunds": [
            {
                "sku": r["sku"],
                "amount": float(r["amount"]),
                "shipping_refunded": float(r["shipping_refunded"]),
                "reason_type": r["reason_type"],
                "days_ago": r["days_ago"],
                "status": r["status"],
            }
            for r in refund_rows
        ],
    }


def list_my_orders(ctx: SupportToolContext) -> dict[str, Any]:
    """Return all orders belonging strictly to the logged-in customer."""
    with get_db(ctx.db_path) as conn:
        order_ids = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM orders WHERE customer_id = ? ORDER BY id",
                (ctx.customer_id,),
            ).fetchall()
        ]
        orders = [_fetch_customer_order(conn, ctx.customer_id, oid) for oid in order_ids]
    return {"customer_id": ctx.customer_id, "orders": [o for o in orders if o is not None]}


def get_order_details(ctx: SupportToolContext, order_id: str) -> dict[str, Any]:
    """Return details for a single order owned by the logged-in customer."""
    with get_db(ctx.db_path) as conn:
        order = _fetch_customer_order(conn, ctx.customer_id, order_id)
    if not order:
        return {"error": f"Order '{order_id}' was not found for your account."}
    return {"order": order}


def search_policy(ctx: SupportToolContext, query: str, top_k: int = 4) -> dict[str, Any]:
    """Vector-like search across the currently active policy chunks and rules in SQLite."""
    with get_db(ctx.db_path) as conn:
        policy = get_active_policy(conn) or ensure_base_policy_loaded(conn)
        if policy is None or policy.id is None:
            return {"error": "No active refund policy is currently configured."}
        hits = search_policy_chunks(conn, policy.id, query=query, top_k=max(1, min(int(top_k), 8)))
        return {
            "policy_version": policy.version_number,
            "policy_name": policy.name,
            "currency": policy.settings.currency,
            "matches": hits,
        }


def _resolve_item_and_already_refunded(
    order: dict[str, Any], sku: str
) -> tuple[dict[str, Any] | None, bool]:
    clean_sku = sku.strip().upper()
    item = next((i for i in order["items"] if i["sku"].upper() == clean_sku), None)
    if not item:
        return None, False
    already_refunded = any(
        r["sku"].upper() == clean_sku and r["status"] in ("completed", "pending_approval")
        for r in order["refunds"]
    )
    return item, already_refunded


def check_refund_eligibility(
    ctx: SupportToolContext,
    order_id: str,
    sku: str,
    reason_type: str = "standard",
) -> dict[str, Any]:
    """Dry-run policy evaluation for refunding a specific item on a customer order."""
    with get_db(ctx.db_path) as conn:
        order = _fetch_customer_order(conn, ctx.customer_id, order_id)
        if not order:
            return {"error": f"Order '{order_id}' was not found for your account."}
        item, already_refunded = _resolve_item_and_already_refunded(order, sku)
        if not item:
            return {"error": f"Item SKU '{sku}' was not found on order '{order['id']}'."}

        policy = get_active_policy(conn) or ensure_base_policy_loaded(conn)
        if policy is None:
            return {"error": "No active refund policy is configured. Please ask an admin to configure one."}

        result = PolicyEngine.evaluate_refund(
            policy=policy,
            order=order,
            item=item,
            already_refunded=already_refunded,
            reason_type=reason_type,
        )
        return result.model_dump()


def submit_refund(
    ctx: SupportToolContext,
    order_id: str,
    sku: str,
    reason_type: str = "standard",
) -> dict[str, Any]:
    """Evaluate and execute a refund (or create a pending human approval) in SQLite."""
    with get_db(ctx.db_path) as conn:
        order = _fetch_customer_order(conn, ctx.customer_id, order_id)
        if not order:
            return {"error": f"Order '{order_id}' was not found for your account."}
        item, already_refunded = _resolve_item_and_already_refunded(order, sku)
        if not item:
            return {"error": f"Item SKU '{sku}' was not found on order '{order['id']}'."}

        policy = get_active_policy(conn) or ensure_base_policy_loaded(conn)
        if policy is None:
            return {"error": "No active refund policy is configured."}

        result = PolicyEngine.evaluate_refund(
            policy=policy,
            order=order,
            item=item,
            already_refunded=already_refunded,
            reason_type=reason_type,
        )
        if result.decision == "deny":
            return {"committed": False, **result.model_dump()}

        refund_status = "completed" if result.decision == "allow" else "pending_approval"
        conn.execute(
            """
            INSERT INTO refunds (order_id, sku, amount, shipping_refunded, reason_type, days_ago, status, rule_key, note)
            VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                order["id"],
                item["sku"],
                result.total_refund,
                result.shipping_amount,
                reason_type.strip().lower(),
                refund_status,
                result.approval_gate_rule_key or result.matched_rule_key,
                result.reason,
            ),
        )
        if refund_status == "completed" and result.shipping_amount > 0:
            conn.execute(
                "UPDATE orders SET shipping_refunded = shipping_refunded + ? WHERE id = ?",
                (result.shipping_amount, order["id"]),
            )
        return {"committed": True, "refund_status": refund_status, **result.model_dump()}


def cancel_order(ctx: SupportToolContext, order_id: str) -> dict[str, Any]:
    """Evaluate and cancel an unshipped order owned by the logged-in customer."""
    with get_db(ctx.db_path) as conn:
        order = _fetch_customer_order(conn, ctx.customer_id, order_id)
        if not order:
            return {"error": f"Order '{order_id}' was not found for your account."}

        policy = get_active_policy(conn) or ensure_base_policy_loaded(conn)
        if policy is None:
            return {"error": "No active refund policy is configured."}

        result = PolicyEngine.evaluate_cancel(policy=policy, order=order)
        if result.decision != "allow":
            return {"committed": False, **result.model_dump()}

        conn.execute(
            "UPDATE orders SET status = 'cancelled' WHERE id = ? AND customer_id = ?",
            (order["id"], ctx.customer_id),
        )
        return {"committed": True, "new_status": "cancelled", **result.model_dump()}


def get_support_tools() -> list[ToolDefinition]:
    """Return all customer-scoped tools available to the Support Agent."""
    return [
        ToolDefinition(
            spec=ToolSpec(
                name="list_my_orders",
                description="List all orders, items, and existing refunds for the currently logged-in customer.",
                parameters={"type": "object", "properties": {}, "required": []},
            ),
            handler=list_my_orders,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="get_order_details",
                description="Get detailed status, items, shipping paid, and refund history for a specific order ID belonging to the logged-in customer.",
                parameters={
                    "type": "object",
                    "properties": {
                        "order_id": {"type": "string", "description": "Order ID such as TH-1001"}
                    },
                    "required": ["order_id"],
                },
            ),
            handler=get_order_details,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="search_policy",
                description="Search the active store refund & cancellation policy clauses and rules using semantic/keyword similarity.",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Natural language query about refund/cancel rules"},
                        "top_k": {"type": "integer", "description": "Number of top matching chunks to return (default 4)"},
                    },
                    "required": ["query"],
                },
            ),
            handler=search_policy,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="check_refund_eligibility",
                description="Check deterministic refund eligibility and exact refund amount for an item before submitting.",
                parameters={
                    "type": "object",
                    "properties": {
                        "order_id": {"type": "string", "description": "Order ID such as TH-1001"},
                        "sku": {"type": "string", "description": "Item SKU such as THROW-LIN"},
                        "reason_type": {
                            "type": "string",
                            "enum": ["standard", "damaged", "wrong_item"],
                            "description": "Use 'damaged' or 'wrong_item' only if the customer states the item arrived damaged or wrong; otherwise 'standard'.",
                        },
                    },
                    "required": ["order_id", "sku", "reason_type"],
                },
            ),
            handler=check_refund_eligibility,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="submit_refund",
                description="Process an eligible refund or submit it for human approval if it exceeds the auto-refund threshold.",
                parameters={
                    "type": "object",
                    "properties": {
                        "order_id": {"type": "string", "description": "Order ID such as TH-1001"},
                        "sku": {"type": "string", "description": "Item SKU such as THROW-LIN"},
                        "reason_type": {
                            "type": "string",
                            "enum": ["standard", "damaged", "wrong_item"],
                            "description": "Return reason type.",
                        },
                    },
                    "required": ["order_id", "sku", "reason_type"],
                },
            ),
            handler=submit_refund,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="cancel_order",
                description="Cancel an order if it has not shipped yet (per the active policy).",
                parameters={
                    "type": "object",
                    "properties": {
                        "order_id": {"type": "string", "description": "Order ID such as TH-1008"}
                    },
                    "required": ["order_id"],
                },
            ),
            handler=cancel_order,
        ),
    ]
