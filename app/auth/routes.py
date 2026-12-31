"""Login and logout routes for customer simulator and admin console."""

import hmac

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth.session import clear_session_cookie, get_optional_identity, set_session_cookie
from app.config import BASE_DIR, get_settings
from app.db.database import get_db


router = APIRouter()
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


def _list_customers() -> list[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT id, name, email FROM customers ORDER BY id").fetchall()
    return [dict(r) for r in rows]


@router.get("/login", response_class=HTMLResponse)
def customer_login_page(request: Request):
    """Render the customer login page."""
    identity = get_optional_identity(request)
    if identity and identity.role == "customer":
        return RedirectResponse(url="/", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "customers": _list_customers(),
            "error": None,
        },
    )


@router.post("/login")
def customer_login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
):
    """Authenticate any seeded customer with the shared test password."""
    settings = get_settings()
    clean_email = email.strip().lower()

    with get_db() as conn:
        customer = conn.execute(
            "SELECT id, name, email FROM customers WHERE LOWER(email) = ?",
            (clean_email,),
        ).fetchone()

    password_ok = hmac.compare_digest(password, settings.test_password)
    if not customer or not password_ok:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "customers": _list_customers(),
                "error": "Invalid customer email or test password.",
            },
            status_code=401,
        )

    response = RedirectResponse(url="/", status_code=303)
    set_session_cookie(response, role="customer", actor_id=customer["id"])
    return response


@router.get("/admin/login", response_class=HTMLResponse)
def admin_login_page(request: Request):
    """Render the separate admin login page."""
    identity = get_optional_identity(request)
    if identity and identity.role == "admin":
        return RedirectResponse(url="/admin", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="admin_login.html",
        context={"error": None},
    )


@router.post("/admin/login")
def admin_login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
):
    """Authenticate the admin using ADMIN_EMAIL and ADMIN_PASSWORD from .env."""
    settings = get_settings()
    email_ok = hmac.compare_digest(email.strip().lower(), settings.admin_email.strip().lower())
    password_ok = hmac.compare_digest(password, settings.admin_password)

    if not (email_ok and password_ok):
        return templates.TemplateResponse(
            request=request,
            name="admin_login.html",
            context={"error": "Invalid admin email or password."},
            status_code=401,
        )

    response = RedirectResponse(url="/admin", status_code=303)
    set_session_cookie(response, role="admin", actor_id="admin")
    return response


@router.post("/logout")
def logout(request: Request):
    """Clear the session cookie and redirect to the appropriate login page."""
    identity = get_optional_identity(request)
    target = "/admin/login" if (identity and identity.role == "admin") else "/login"
    response = RedirectResponse(url=target, status_code=303)
    clear_session_cookie(response)
    return response
