"""Shared pytest fixtures for isolated SQLite and FastAPI TestClient testing."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db.database import get_db, init_db
from app.db.seed import seed_orders_if_empty
from app.main import create_app
from app.policy.store import ensure_base_policy_loaded


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a fresh temporary SQLite DB seeded with orders.json and base policy."""
    db_file = tmp_path / "test_superagent.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("EVALS_REPORT_DIR", str(tmp_path / "evals-report"))
    monkeypatch.setenv("TEST_PASSWORD", "testpass123")
    monkeypatch.setenv("ADMIN_EMAIL", "admin@tamarindhome.local")
    monkeypatch.setenv("ADMIN_PASSWORD", "adminsecret456")
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    get_settings.cache_clear()

    init_db(db_file)
    with get_db(db_file) as conn:
        seed_orders_if_empty(conn)
        ensure_base_policy_loaded(conn)

    yield db_file
    get_settings.cache_clear()


@pytest.fixture()
def client(temp_db: Path) -> TestClient:
    """FastAPI TestClient backed by the temporary SQLite database."""
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
