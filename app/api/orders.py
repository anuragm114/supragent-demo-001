"""Customer-isolated order and refund-decision notification endpoints."""

from fastapi import APIRouter, Depends, HTTPException

from app.agent.support_tools import SupportToolContext, list_my_orders
from app.auth.session import SessionIdentity, require_customer
from app.db.database import get_db


router = APIRouter(prefix="/api", tags=["orders"])


@router.get("/orders")
def get_my_orders(customer: SessionIdentity = Depends(require_customer)):
    """Return all orders belonging to the authenticated customer."""
    return list_my_orders(SupportToolContext(customer_id=customer.actor_id))


@router.get("/notifications")
def get_customer_notifications(customer: SessionIdentity = Depends(require_customer)):
    """Poll for admin-reviewed refund decisions not yet acknowledged by this customer."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT r.id, r.order_id, r.sku, r.amount, r.payout_type, r.status,
                   r.finalized_policy_version, r.finalized_policy_name,
                   r.reviewed_by, r.reviewed_at
            FROM refunds r
            JOIN orders o ON o.id = r.order_id
            WHERE o.customer_id = ?
              AND r.reviewed_at IS NOT NULL
              AND r.customer_notified = 0
              AND r.status IN ('completed', 'rejected')
            ORDER BY r.id DESC
            """,
            (customer.actor_id,),
        ).fetchall()
    return {"notifications": [dict(r) for r in rows]}


@router.post("/notifications/{refund_id}/ack")
def acknowledge_customer_notification(
    refund_id: int,
    customer: SessionIdentity = Depends(require_customer),
):
    """Mark an admin-reviewed refund notification as read for the logged-in customer."""
    with get_db() as conn:
        cur = conn.execute(
            """
            UPDATE refunds
            SET customer_notified = 1
            WHERE id = ?
              AND order_id IN (SELECT id FROM orders WHERE customer_id = ?)
            """,
            (refund_id, customer.actor_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Notification not found for this customer.")
    return {"acknowledged": True, "refund_id": refund_id}
