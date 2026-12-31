"""FastAPI application entry point for Tamarind Home Refund Agent."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
import uvicorn

from app.api import admin, chat, orders, ui
from app.auth import routes as auth_routes
from app.config import BASE_DIR, get_settings
from app.db.database import get_db, init_db
from app.db.seed import seed_orders_if_empty
from app.policy.store import ensure_base_policy_loaded


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize SQLite schema, seed sample orders if empty, and load base policy."""
    init_db()
    with get_db() as conn:
        seed_orders_if_empty(conn)
        ensure_base_policy_loaded(conn)
    yield


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application."""
    app = FastAPI(
        title="Tamarind Home Refund Policy Agent",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")
    app.include_router(auth_routes.router)
    app.include_router(ui.router)
    app.include_router(orders.router)
    app.include_router(chat.router)
    app.include_router(admin.router)
    return app


app = create_app()


if __name__ == "__main__":
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=True,
    )
