"""Jinja2 UI page routes for customer simulator and admin console."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.agent.support_tools import SupportToolContext, list_my_orders
from app.auth.session import get_optional_identity
from app.config import BASE_DIR
from app.db.database import get_db
from app.llm.factory import get_provider_summary
from app.policy.store import ensure_base_policy_loaded, get_active_policy, list_policy_versions


router = APIRouter(tags=["ui"])
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


@router.get("/", response_class=HTMLResponse)
def customer_chat_page(request: Request):
    """Render the customer chat simulator (redirects to /login if unauthenticated)."""
    identity = get_optional_identity(request)
    if not identity:
        return RedirectResponse(url="/login", status_code=303)
    if identity.role == "admin":
        return RedirectResponse(url="/admin", status_code=303)

    orders_data = list_my_orders(SupportToolContext(customer_id=identity.actor_id))["orders"]
    with get_db() as conn:
        policy = get_active_policy(conn) or ensure_base_policy_loaded(conn)

    return templates.TemplateResponse(
        request=request,
        name="chat.html",
        context={
            "customer": identity,
            "orders": orders_data,
            "provider_info": get_provider_summary(),
            "policy": policy.model_dump() if policy else None,
        },
    )


@router.get("/admin", response_class=HTMLResponse)
def admin_dashboard_page(request: Request):
    """Render the admin console (redirects to /admin/login if not authenticated as admin)."""
    identity = get_optional_identity(request)
    if not identity or identity.role != "admin":
        return RedirectResponse(url="/admin/login", status_code=303)

    with get_db() as conn:
        policy = get_active_policy(conn) or ensure_base_policy_loaded(conn)
        versions = list_policy_versions(conn)

    return templates.TemplateResponse(
        request=request,
        name="admin.html",
        context={
            "admin": identity,
            "provider_info": get_provider_summary(),
            "policy": policy.model_dump() if policy else None,
            "versions": versions,
        },
    )
