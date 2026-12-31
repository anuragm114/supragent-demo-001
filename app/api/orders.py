"""Customer-isolated order endpoints."""

from fastapi import APIRouter, Depends

from app.agent.support_tools import SupportToolContext, list_my_orders
from app.auth.session import SessionIdentity, require_customer


router = APIRouter(prefix="/api", tags=["orders"])


@router.get("/orders")
def get_my_orders(customer: SessionIdentity = Depends(require_customer)):
    """Return all orders belonging to the authenticated customer."""
    return list_my_orders(SupportToolContext(customer_id=customer.actor_id))
