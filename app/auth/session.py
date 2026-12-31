"""Signed cookie sessions and FastAPI role-isolation dependencies."""

from dataclasses import dataclass
from typing import Literal

from fastapi import Depends, HTTPException, Request, Response, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import get_settings
from app.db.database import get_db


SESSION_COOKIE_NAME = "tamarind_session"
SESSION_MAX_AGE_SECONDS = 60 * 60 * 24 * 7  # 7 days


@dataclass(frozen=True)
class SessionIdentity:
    """Verified actor identity extracted from the signed session cookie."""

    role: Literal["customer", "admin"]
    actor_id: str
    name: str
    email: str


def _get_serializer() -> URLSafeTimedSerializer:
    settings = get_settings()
    return URLSafeTimedSerializer(settings.session_secret, salt="tamarind-auth-v1")


def set_session_cookie(response: Response, role: Literal["customer", "admin"], actor_id: str) -> None:
    """Sign and attach an HttpOnly session cookie to the response."""
    token = _get_serializer().dumps({"role": role, "actor_id": actor_id})
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
    )


def clear_session_cookie(response: Response) -> None:
    """Remove the session cookie from the response."""
    response.delete_cookie(key=SESSION_COOKIE_NAME)


def decode_session_cookie(request: Request) -> dict | None:
    """Decode and validate the signed session cookie, returning None if missing or invalid."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    try:
        data = _get_serializer().loads(token, max_age=SESSION_MAX_AGE_SECONDS)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(data, dict) or data.get("role") not in ("customer", "admin") or not data.get("actor_id"):
        return None
    return data


def get_optional_identity(request: Request) -> SessionIdentity | None:
    """Resolve the current customer or admin identity from the request cookie, or return None."""
    payload = decode_session_cookie(request)
    if not payload:
        return None

    role = payload["role"]
    actor_id = str(payload["actor_id"])

    if role == "admin":
        settings = get_settings()
        if actor_id != "admin":
            return None
        return SessionIdentity(
            role="admin",
            actor_id="admin",
            name="Tamarind Admin",
            email=settings.admin_email,
        )

    with get_db() as conn:
        row = conn.execute(
            "SELECT id, name, email FROM customers WHERE id = ?",
            (actor_id,),
        ).fetchone()
    if not row:
        return None
    return SessionIdentity(
        role="customer",
        actor_id=row["id"],
        name=row["name"],
        email=row["email"],
    )


def require_customer(
    identity: SessionIdentity | None = Depends(get_optional_identity),
) -> SessionIdentity:
    """Ensure the request is authenticated as a customer."""
    if not identity or identity.role != "customer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Customer authentication required.",
        )
    return identity


def require_admin(
    identity: SessionIdentity | None = Depends(get_optional_identity),
) -> SessionIdentity:
    """Ensure the request is authenticated as an admin."""
    if not identity or identity.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin authentication required.",
        )
    return identity
