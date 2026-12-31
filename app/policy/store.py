"""SQLite policy version store, base config loader, and zero-downtime hot reloader."""

import json
from pathlib import Path
import sqlite3
from typing import Any

import yaml

from app.config import get_settings
from app.policy.models import (
    PolicyBundle,
    PolicyClauseRecord,
    PolicyGapReport,
    PolicyRule,
    PolicySettings,
)
from app.policy.vector_store import index_policy_chunks


def load_base_config_yaml(config_path: Path | None = None) -> dict[str, Any]:
    """Load the base harness and policy YAML file."""
    settings = get_settings()
    target = config_path or settings.resolve_path(settings.base_config_path)
    if not target.exists():
        return {}
    return yaml.safe_load(target.read_text(encoding="utf-8")) or {}


def load_harness_config(config_path: Path | None = None) -> dict[str, Any]:
    """Return base harness settings (max_tool_steps, temperature, preambles)."""
    raw = load_base_config_yaml(config_path)
    harness = raw.get("harness", {})
    return {
        "max_tool_steps": int(harness.get("max_tool_steps", 6)),
        "temperature": float(harness.get("temperature", 0.1)),
        "support_preamble": str(
            harness.get(
                "support_preamble",
                "You are a helpful customer support assistant. Always use tools to verify facts.",
            )
        ).strip(),
        "policy_builder_preamble": str(
            harness.get(
                "policy_builder_preamble",
                "You are an Admin Policy Builder assistant. Convert admin requests into validated policy rules.",
            )
        ).strip(),
    }


def load_base_policy_defaults(
    config_path: Path | None = None,
    doc_path: Path | None = None,
) -> tuple[str, str, PolicySettings, list[PolicyRule]]:
    """Load base policy settings, rules, and raw markdown doc from disk."""
    settings = get_settings()
    raw = load_base_config_yaml(config_path)
    policy_cfg = raw.get("policy", {})

    doc_file = doc_path or settings.resolve_path(settings.base_policy_doc_path)
    raw_doc = doc_file.read_text(encoding="utf-8") if doc_file.exists() else ""

    name = str(policy_cfg.get("name", "Base Refund Policy"))
    p_settings = PolicySettings.model_validate(policy_cfg.get("settings", {}))
    p_rules = [PolicyRule.model_validate(r) for r in policy_cfg.get("rules", [])]
    return name, raw_doc, p_settings, p_rules


def _row_to_bundle(conn: sqlite3.Connection, version_row: sqlite3.Row) -> PolicyBundle:
    rule_rows = conn.execute(
        """
        SELECT rule_key, name, description, action_scope, priority, enabled, conditions_json, outcome_json
        FROM policy_rules
        WHERE version_id = ?
        ORDER BY action_scope, priority, id
        """,
        (version_row["id"],),
    ).fetchall()

    rules = [
        PolicyRule.model_validate(
            {
                "rule_key": r["rule_key"],
                "name": r["name"],
                "description": r["description"],
                "action_scope": r["action_scope"],
                "priority": r["priority"],
                "enabled": bool(r["enabled"]),
                "conditions": json.loads(r["conditions_json"]),
                "outcome": json.loads(r["outcome_json"]),
            }
        )
        for r in rule_rows
    ]

    clause_rows = conn.execute(
        """
        SELECT clause_index, title, source_text, intent, status, linked_rule_keys_json, gap_details_json
        FROM policy_clauses
        WHERE version_id = ?
        ORDER BY clause_index, id
        """,
        (version_row["id"],),
    ).fetchall()

    clauses = [
        PolicyClauseRecord.model_validate(
            {
                "clause_index": c["clause_index"],
                "title": c["title"],
                "source_text": c["source_text"],
                "intent": c["intent"],
                "status": c["status"],
                "linked_rule_keys": json.loads(c["linked_rule_keys_json"] or "[]"),
                "gap_details": json.loads(c["gap_details_json"] or "{}"),
            }
        )
        for c in clause_rows
    ]

    gap_row = conn.execute(
        "SELECT has_blocking_gaps, summary, gaps_json FROM policy_gap_reports WHERE version_id = ?",
        (version_row["id"],),
    ).fetchone()
    gap_report = (
        PolicyGapReport.model_validate(
            {
                "has_blocking_gaps": bool(gap_row["has_blocking_gaps"]),
                "summary": gap_row["summary"],
                "gaps": json.loads(gap_row["gaps_json"] or "[]"),
            }
        )
        if gap_row
        else None
    )

    return PolicyBundle(
        id=version_row["id"],
        version_number=version_row["version_number"],
        name=version_row["name"],
        source_type=version_row["source_type"],
        raw_document=version_row["raw_document"],
        settings=PolicySettings.model_validate_json(version_row["settings_json"]),
        rules=rules,
        clauses=clauses,
        gap_report=gap_report,
        is_active=bool(version_row["is_active"]),
        created_by=version_row["created_by"],
        created_at=version_row["created_at"],
    )


def get_active_policy(conn: sqlite3.Connection) -> PolicyBundle | None:
    """Fetch the currently active policy bundle from SQLite."""
    row = conn.execute(
        "SELECT * FROM policy_versions WHERE is_active = 1 ORDER BY version_number DESC LIMIT 1"
    ).fetchone()
    if not row:
        return None
    return _row_to_bundle(conn, row)


def get_policy_by_version(conn: sqlite3.Connection, version_number: int) -> PolicyBundle | None:
    """Fetch a specific policy version by version_number."""
    row = conn.execute(
        "SELECT * FROM policy_versions WHERE version_number = ?",
        (version_number,),
    ).fetchone()
    if not row:
        return None
    return _row_to_bundle(conn, row)


def list_policy_versions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return metadata for all persisted policy versions."""
    rows = conn.execute(
        """
        SELECT pv.id, pv.version_number, pv.name, pv.source_type, pv.is_active, pv.created_by, pv.created_at,
               (SELECT COUNT(*) FROM policy_rules pr WHERE pr.version_id = pv.id) AS rule_count,
               (SELECT COUNT(*) FROM policy_chunks pc WHERE pc.version_id = pv.id) AS chunk_count,
               COALESCE((SELECT pgr.has_blocking_gaps FROM policy_gap_reports pgr WHERE pgr.version_id = pv.id), 0) AS has_blocking_gaps,
               (SELECT COUNT(*) FROM refunds r WHERE r.policy_version = pv.version_number OR r.finalized_policy_version = pv.version_number) AS refund_count,
               (SELECT COUNT(*) FROM orders o WHERE o.cancelled_policy_version = pv.version_number) AS cancel_count,
               (SELECT COUNT(*) FROM messages m JOIN conversations cv ON cv.id = m.conversation_id
                WHERE cv.owner_role = 'customer' AND m.role = 'assistant' AND m.policy_version = pv.version_number) AS chat_turn_count
        FROM policy_versions pv
        ORDER BY pv.version_number DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def create_policy_version(
    conn: sqlite3.Connection,
    name: str,
    source_type: str,
    raw_document: str,
    settings: PolicySettings,
    rules: list[PolicyRule],
    created_by: str = "admin",
    activate: bool = True,
    clauses: list[PolicyClauseRecord] | None = None,
    gap_report: PolicyGapReport | None = None,
) -> PolicyBundle:
    """Validate, persist, and optionally activate a new policy version, clauses, gap report, and vector index."""
    validated_settings = PolicySettings.model_validate(settings)
    validated_rules = [PolicyRule.model_validate(r) for r in rules]
    validated_clauses = [PolicyClauseRecord.model_validate(c) for c in (clauses or [])]
    validated_gap_report = (
        PolicyGapReport.model_validate(gap_report) if gap_report is not None else None
    )

    seen_keys: set[str] = set()
    for rule in validated_rules:
        if rule.rule_key in seen_keys:
            raise ValueError(f"Duplicate rule_key '{rule.rule_key}' in policy version.")
        seen_keys.add(rule.rule_key)

    max_ver = conn.execute("SELECT COALESCE(MAX(version_number), 0) FROM policy_versions").fetchone()[0]
    next_ver = int(max_ver) + 1

    if activate:
        conn.execute("UPDATE policy_versions SET is_active = 0 WHERE is_active = 1")

    cursor = conn.execute(
        """
        INSERT INTO policy_versions (version_number, name, source_type, raw_document, settings_json, is_active, created_by)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            next_ver,
            name.strip() or f"Policy v{next_ver}",
            source_type,
            raw_document,
            validated_settings.model_dump_json(),
            1 if activate else 0,
            created_by,
        ),
    )
    version_id = int(cursor.lastrowid)

    for rule in validated_rules:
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

    for idx, cl in enumerate(validated_clauses, start=1):
        conn.execute(
            """
            INSERT INTO policy_clauses (version_id, clause_index, title, source_text, intent, status, linked_rule_keys_json, gap_details_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                cl.clause_index or idx,
                cl.title,
                cl.source_text,
                cl.intent,
                cl.status,
                json.dumps(cl.linked_rule_keys),
                json.dumps(cl.gap_details),
            ),
        )

    if validated_gap_report is not None:
        conn.execute(
            """
            INSERT INTO policy_gap_reports (version_id, has_blocking_gaps, summary, gaps_json)
            VALUES (?, ?, ?, ?)
            """,
            (
                version_id,
                1 if validated_gap_report.has_blocking_gaps else 0,
                validated_gap_report.summary,
                json.dumps([g.model_dump() for g in validated_gap_report.gaps]),
            ),
        )

    index_policy_chunks(
        conn,
        version_id,
        raw_document,
        validated_settings,
        validated_rules,
        clauses=validated_clauses or None,
    )

    created = get_policy_by_version(conn, next_ver)
    assert created is not None
    return created


def activate_policy_version(conn: sqlite3.Connection, version_number: int) -> PolicyBundle:
    """Atomically switch the active policy version without restarting the server."""
    row = conn.execute(
        "SELECT id FROM policy_versions WHERE version_number = ?",
        (version_number,),
    ).fetchone()
    if not row:
        raise ValueError(f"Policy version {version_number} does not exist.")

    conn.execute("UPDATE policy_versions SET is_active = 0 WHERE is_active = 1")
    conn.execute("UPDATE policy_versions SET is_active = 1 WHERE id = ?", (row["id"],))
    bundle = get_policy_by_version(conn, version_number)
    assert bundle is not None
    return bundle


def ensure_base_policy_loaded(
    conn: sqlite3.Connection,
    config_path: Path | None = None,
    doc_path: Path | None = None,
) -> PolicyBundle | None:
    """Bootstrap active policy from base config/doc only if no active policy exists yet."""
    active = get_active_policy(conn)
    if active is not None:
        return active

    existing_count = conn.execute("SELECT COUNT(*) FROM policy_versions").fetchone()[0]
    if existing_count > 0:
        latest_ver = conn.execute("SELECT MAX(version_number) FROM policy_versions").fetchone()[0]
        return activate_policy_version(conn, int(latest_ver))

    name, raw_doc, p_settings, p_rules = load_base_policy_defaults(config_path, doc_path)
    if not p_rules and not raw_doc.strip():
        return None

    return create_policy_version(
        conn=conn,
        name=name,
        source_type="base_bootstrap",
        raw_document=raw_doc,
        settings=p_settings,
        rules=p_rules,
        created_by="system",
        activate=True,
    )


def reset_policy_to_base(
    conn: sqlite3.Connection,
    created_by: str = "admin",
    config_path: Path | None = None,
    doc_path: Path | None = None,
) -> PolicyBundle:
    """Create and activate a fresh policy version from the base YAML/Markdown files."""
    name, raw_doc, p_settings, p_rules = load_base_policy_defaults(config_path, doc_path)
    return create_policy_version(
        conn=conn,
        name=name,
        source_type="base_bootstrap",
        raw_document=raw_doc,
        settings=p_settings,
        rules=p_rules,
        created_by=created_by,
        activate=True,
    )
