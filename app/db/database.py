"""SQLite connection management and schema initialization."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Iterator

from app.config import get_settings


SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def get_db_path() -> Path:
    """Return resolved path to the SQLite database file."""
    settings = get_settings()
    db_path = settings.resolve_path(settings.database_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path


def create_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection configured with Row factory and foreign keys."""
    target = db_path or get_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def get_db(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a managed SQLite connection committing on success and rolling back on error."""
    conn = create_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


_MIGRATIONS: list[tuple[str, str, str]] = [
    ("orders", "cancelled_policy_version", "ALTER TABLE orders ADD COLUMN cancelled_policy_version INTEGER NULL"),
    ("orders", "cancelled_policy_name", "ALTER TABLE orders ADD COLUMN cancelled_policy_name TEXT NOT NULL DEFAULT ''"),
    ("orders", "cancelled_rule_key", "ALTER TABLE orders ADD COLUMN cancelled_rule_key TEXT NOT NULL DEFAULT ''"),
    ("order_items", "category", "ALTER TABLE order_items ADD COLUMN category TEXT NOT NULL DEFAULT 'homeware'"),
    ("refunds", "payout_type", "ALTER TABLE refunds ADD COLUMN payout_type TEXT NOT NULL DEFAULT 'refund'"),
    ("refunds", "policy_version", "ALTER TABLE refunds ADD COLUMN policy_version INTEGER NULL"),
    ("refunds", "policy_name", "ALTER TABLE refunds ADD COLUMN policy_name TEXT NOT NULL DEFAULT ''"),
    ("refunds", "matched_rule_key", "ALTER TABLE refunds ADD COLUMN matched_rule_key TEXT NOT NULL DEFAULT ''"),
    ("refunds", "approval_gate_rule_key", "ALTER TABLE refunds ADD COLUMN approval_gate_rule_key TEXT NOT NULL DEFAULT ''"),
    ("refunds", "finalized_policy_version", "ALTER TABLE refunds ADD COLUMN finalized_policy_version INTEGER NULL"),
    ("refunds", "finalized_policy_name", "ALTER TABLE refunds ADD COLUMN finalized_policy_name TEXT NOT NULL DEFAULT ''"),
    ("refunds", "customer_notified", "ALTER TABLE refunds ADD COLUMN customer_notified INTEGER NOT NULL DEFAULT 0"),
    ("messages", "status", "ALTER TABLE messages ADD COLUMN status TEXT NOT NULL DEFAULT 'ok'"),
    ("messages", "error_code", "ALTER TABLE messages ADD COLUMN error_code TEXT NOT NULL DEFAULT ''"),
    ("messages", "policy_version", "ALTER TABLE messages ADD COLUMN policy_version INTEGER NULL"),
    ("messages", "policy_name", "ALTER TABLE messages ADD COLUMN policy_name TEXT NOT NULL DEFAULT ''"),
    ("policy_chunks", "chunk_type", "ALTER TABLE policy_chunks ADD COLUMN chunk_type TEXT NOT NULL DEFAULT 'clause'"),
    ("policy_chunks", "action_scope", "ALTER TABLE policy_chunks ADD COLUMN action_scope TEXT NOT NULL DEFAULT 'general'"),
    ("policy_chunks", "enforcement_status", "ALTER TABLE policy_chunks ADD COLUMN enforcement_status TEXT NOT NULL DEFAULT 'enforced'"),
    ("policy_chunks", "linked_rule_keys_json", "ALTER TABLE policy_chunks ADD COLUMN linked_rule_keys_json TEXT NOT NULL DEFAULT '[]'"),
    ("policy_chunks", "dense_vector_json", "ALTER TABLE policy_chunks ADD COLUMN dense_vector_json TEXT NOT NULL DEFAULT '[]'"),
]


def _apply_migrations(conn: sqlite3.Connection) -> None:
    """Safely add new columns to existing SQLite tables if missing."""
    for table, column, ddl in _MIGRATIONS:
        existing_cols = {
            row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in existing_cols:
            conn.execute(ddl)


def init_db(db_path: Path | None = None) -> None:
    """Create all database tables and apply non-destructive column migrations."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with get_db(db_path) as conn:
        conn.executescript(schema_sql)
        _apply_migrations(conn)
