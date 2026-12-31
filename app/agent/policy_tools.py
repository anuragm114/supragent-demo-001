"""Admin-only policy authoring, capability discovery, and gap-detection tools."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.agent.base_harness import ToolDefinition
from app.db.database import get_db
from app.llm.base import ToolSpec
from app.policy.capabilities import get_capabilities_summary
from app.policy.models import (
    PolicyClauseRecord,
    PolicyGapReport,
    PolicyRule,
    PolicySettings,
)
from app.policy.store import (
    activate_policy_version,
    create_policy_version,
    ensure_base_policy_loaded,
    get_active_policy,
    list_policy_versions,
)
from app.policy.vector_store import (
    search_capabilities_index,
    search_extension_recipes_index,
)


@dataclass(frozen=True)
class PolicyToolContext:
    """Verified admin context injected into policy-authoring tools."""

    admin_id: str
    db_path: Path | None = None
    default_source_type: str = "admin_chat"


def get_active_policy_tool(ctx: PolicyToolContext) -> dict[str, Any]:
    """Return the currently active policy version, settings, rules, and raw document."""
    with get_db(ctx.db_path) as conn:
        policy = get_active_policy(conn) or ensure_base_policy_loaded(conn)
        if policy is None:
            return {"active": False, "message": "No policy exists yet. You can create one from scratch."}
        return {"active": True, "policy": policy.model_dump()}


def list_policy_versions_tool(ctx: PolicyToolContext) -> dict[str, Any]:
    """List all saved policy versions."""
    with get_db(ctx.db_path) as conn:
        versions = list_policy_versions(conn)
    return {"versions": versions}


def search_capabilities_tool(ctx: PolicyToolContext, query: str, top_k: int = 6) -> dict[str, Any]:
    """Vector-like search across supported fields, operators, and outcomes."""
    hits = search_capabilities_index(query=query, top_k=max(1, min(int(top_k), 12)))
    return {
        "matches": hits,
        "all_capabilities": get_capabilities_summary(),
    }


def search_extension_recipes_tool(ctx: PolicyToolContext, query: str, top_k: int = 3) -> dict[str, Any]:
    """Vector-like search over developer extension blueprints for unsupported policy concepts."""
    hits = search_extension_recipes_index(query=query, top_k=max(1, min(int(top_k), 6)))
    return {"recipes": hits}


def check_clause_implementability_tool(
    ctx: PolicyToolContext,
    rule_candidate: dict[str, Any],
) -> dict[str, Any]:
    """Validate a candidate PolicyRule against the CapabilityRegistry and return exact schema gaps if invalid."""
    try:
        validated = PolicyRule.model_validate(rule_candidate)
        return {"implementable": True, "validated_rule": validated.model_dump()}
    except Exception as exc:
        hints = search_extension_recipes_index(str(rule_candidate), top_k=2)
        return {
            "implementable": False,
            "validation_error": str(exc),
            "extension_hints": hints,
        }


def _load_or_blank(conn) -> tuple[str, str, PolicySettings, list[PolicyRule]]:
    active = get_active_policy(conn)
    if active is None:
        return "Custom Refund Policy", "", PolicySettings(), []
    return active.name, active.raw_document, active.settings, list(active.rules)


def save_full_policy(
    ctx: PolicyToolContext,
    name: str,
    settings: dict[str, Any],
    rules: list[dict[str, Any]],
    raw_document: str = "",
    clauses: list[dict[str, Any]] | None = None,
    gap_report: dict[str, Any] | None = None,
    activate: bool = True,
) -> dict[str, Any]:
    """Validate and persist a complete policy version with optional clause breakdown & gap report."""
    validated_settings = PolicySettings.model_validate(settings)
    validated_rules = [PolicyRule.model_validate(r) for r in rules]
    validated_clauses = [PolicyClauseRecord.model_validate(c) for c in (clauses or [])]
    validated_gap = PolicyGapReport.model_validate(gap_report) if gap_report is not None else None

    # Hold as inactive draft whenever blocking capability gaps exist so active rules stay safe.
    held_as_draft = False
    effective_activate = activate
    if validated_gap is not None and validated_gap.has_blocking_gaps and activate:
        effective_activate = False
        held_as_draft = True

    with get_db(ctx.db_path) as conn:
        bundle = create_policy_version(
            conn=conn,
            name=name,
            source_type=ctx.default_source_type,
            raw_document=raw_document,
            settings=validated_settings,
            rules=validated_rules,
            created_by=ctx.admin_id,
            activate=effective_activate,
            clauses=validated_clauses or None,
            gap_report=validated_gap,
        )
    return {
        "saved": True,
        "version_number": bundle.version_number,
        "is_active": bundle.is_active,
        "held_as_draft_due_to_gaps": held_as_draft,
        "rule_count": len(bundle.rules),
        "clause_count": len(bundle.clauses),
        "has_blocking_gaps": bool(bundle.gap_report and bundle.gap_report.has_blocking_gaps),
        "policy": bundle.model_dump(),
    }


def upsert_policy_rule(
    ctx: PolicyToolContext,
    rule_key: str,
    name: str,
    action_scope: str,
    priority: int,
    outcome: dict[str, Any],
    conditions: list[dict[str, Any]] | None = None,
    description: str = "",
    enabled: bool = True,
    activate: bool = True,
) -> dict[str, Any]:
    """Add or update a single structured rule and persist a new active policy version."""
    new_rule = PolicyRule.model_validate(
        {
            "rule_key": rule_key,
            "name": name,
            "description": description,
            "action_scope": action_scope,
            "priority": priority,
            "enabled": enabled,
            "conditions": conditions or [],
            "outcome": outcome,
        }
    )

    with get_db(ctx.db_path) as conn:
        p_name, raw_doc, p_settings, rules = _load_or_blank(conn)
        updated_rules = [r for r in rules if r.rule_key != new_rule.rule_key]
        updated_rules.append(new_rule)
        bundle = create_policy_version(
            conn=conn,
            name=p_name,
            source_type=ctx.default_source_type,
            raw_document=raw_doc,
            settings=p_settings,
            rules=updated_rules,
            created_by=ctx.admin_id,
            activate=activate,
        )
    return {
        "saved": True,
        "version_number": bundle.version_number,
        "rule_key": new_rule.rule_key,
        "rule_count": len(bundle.rules),
    }


def delete_policy_rule(
    ctx: PolicyToolContext,
    rule_key: str,
    activate: bool = True,
) -> dict[str, Any]:
    """Delete a rule by rule_key and persist a new active policy version."""
    with get_db(ctx.db_path) as conn:
        p_name, raw_doc, p_settings, rules = _load_or_blank(conn)
        remaining = [r for r in rules if r.rule_key != rule_key]
        if len(remaining) == len(rules):
            return {"error": f"Rule '{rule_key}' was not found in the active policy."}
        bundle = create_policy_version(
            conn=conn,
            name=p_name,
            source_type=ctx.default_source_type,
            raw_document=raw_doc,
            settings=p_settings,
            rules=remaining,
            created_by=ctx.admin_id,
            activate=activate,
        )
    return {
        "deleted": True,
        "version_number": bundle.version_number,
        "rule_count": len(bundle.rules),
    }


def update_policy_settings(
    ctx: PolicyToolContext,
    currency: str | None = None,
    auto_refund_max_amount: float | None = None,
    cancellable_statuses: list[str] | None = None,
    refundable_statuses: list[str] | None = None,
    allowed_reasons: list[str] | None = None,
    reason_aliases: dict[str, str] | None = None,
    default_deny_message: str | None = None,
    activate: bool = True,
) -> dict[str, Any]:
    """Update global policy settings (including dynamic reason taxonomy) and persist a new active version."""
    with get_db(ctx.db_path) as conn:
        p_name, raw_doc, p_settings, rules = _load_or_blank(conn)
        data = p_settings.model_dump()
        if currency is not None:
            data["currency"] = currency
        if auto_refund_max_amount is not None:
            data["auto_refund_max_amount"] = float(auto_refund_max_amount)
        if cancellable_statuses is not None:
            data["cancellable_statuses"] = cancellable_statuses
        if refundable_statuses is not None:
            data["refundable_statuses"] = refundable_statuses
        if allowed_reasons is not None:
            data["allowed_reasons"] = allowed_reasons
        if reason_aliases is not None:
            data["reason_aliases"] = reason_aliases
        if default_deny_message is not None:
            data["default_deny_message"] = default_deny_message

        bundle = create_policy_version(
            conn=conn,
            name=p_name,
            source_type=ctx.default_source_type,
            raw_document=raw_doc,
            settings=PolicySettings.model_validate(data),
            rules=rules,
            created_by=ctx.admin_id,
            activate=activate,
        )
    return {
        "saved": True,
        "version_number": bundle.version_number,
        "settings": bundle.settings.model_dump(),
    }


def rollback_policy_version(ctx: PolicyToolContext, version_number: int) -> dict[str, Any]:
    """Activate an existing historical or draft policy version."""
    with get_db(ctx.db_path) as conn:
        bundle = activate_policy_version(conn, version_number=int(version_number))
    return {
        "activated": True,
        "version_number": bundle.version_number,
        "name": bundle.name,
    }


def get_policy_builder_tools() -> list[ToolDefinition]:
    """Return all policy authoring, capability search, and gap-reporting tools for PolicyBuilderAgent."""
    return [
        ToolDefinition(
            spec=ToolSpec(
                name="get_active_policy",
                description="Inspect the currently active policy settings, structured rules, clauses, gap report, and raw policy document.",
                parameters={"type": "object", "properties": {}, "required": []},
            ),
            handler=get_active_policy_tool,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="list_policy_versions",
                description="List all persisted policy versions (active, drafts, and historical).",
                parameters={"type": "object", "properties": {}, "required": []},
            ),
            handler=list_policy_versions_tool,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="search_capabilities",
                description="Search supported PolicyEngine fields, operators, and outcome actions to check whether a policy concept can be implemented.",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "top_k": {"type": "integer"},
                    },
                    "required": ["query"],
                },
            ),
            handler=search_capabilities_tool,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="search_extension_recipes",
                description="Search developer extension blueprints explaining what DB columns, fields, outcomes, or tools must be added for an unsupported policy clause.",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "top_k": {"type": "integer"},
                    },
                    "required": ["query"],
                },
            ),
            handler=search_extension_recipes_tool,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="check_clause_implementability",
                description="Dry-run validate a candidate PolicyRule object against the engine schema before saving.",
                parameters={
                    "type": "object",
                    "properties": {
                        "rule_candidate": {"type": "object"},
                    },
                    "required": ["rule_candidate"],
                },
            ),
            handler=check_clause_implementability_tool,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="save_full_policy",
                description=(
                    "Validate and persist a complete policy (settings, rules, clauses, gap_report, raw_document). "
                    "If gap_report.has_blocking_gaps is true, it is automatically saved as an inactive draft so the live policy stays safe."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "settings": {"type": "object"},
                        "rules": {"type": "array", "items": {"type": "object"}},
                        "raw_document": {"type": "string"},
                        "clauses": {"type": "array", "items": {"type": "object"}},
                        "gap_report": {"type": "object"},
                        "activate": {"type": "boolean"},
                    },
                    "required": ["name", "settings", "rules"],
                },
            ),
            handler=save_full_policy,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="upsert_policy_rule",
                description="Add or replace a single structured rule in the policy and persist a new version.",
                parameters={
                    "type": "object",
                    "properties": {
                        "rule_key": {"type": "string"},
                        "name": {"type": "string"},
                        "description": {"type": "string"},
                        "action_scope": {
                            "type": "string",
                            "enum": ["cancel", "refund_eligibility", "refund_approval_gate"],
                        },
                        "priority": {"type": "integer"},
                        "enabled": {"type": "boolean"},
                        "conditions": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "field": {"type": "string"},
                                    "op": {"type": "string"},
                                    "value": {},
                                },
                                "required": ["field", "op", "value"],
                            },
                        },
                        "outcome": {
                            "type": "object",
                            "properties": {
                                "decision": {
                                    "type": "string",
                                    "enum": ["allow", "store_credit", "deny", "require_approval"],
                                },
                                "include_shipping": {"type": "boolean"},
                                "amount_source": {"type": "string", "enum": ["paid", "list_price"]},
                                "refund_percent": {"type": "number"},
                                "flat_deduction": {"type": "number"},
                                "reason": {"type": "string"},
                            },
                            "required": ["decision", "reason"],
                        },
                        "activate": {"type": "boolean"},
                    },
                    "required": ["rule_key", "name", "action_scope", "priority", "outcome"],
                },
            ),
            handler=upsert_policy_rule,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="delete_policy_rule",
                description="Delete an existing rule by rule_key and persist a new policy version.",
                parameters={
                    "type": "object",
                    "properties": {
                        "rule_key": {"type": "string"},
                        "activate": {"type": "boolean"},
                    },
                    "required": ["rule_key"],
                },
            ),
            handler=delete_policy_rule,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="update_policy_settings",
                description="Update global policy settings such as auto_refund_max_amount, allowed_reasons, reason_aliases, or currency.",
                parameters={
                    "type": "object",
                    "properties": {
                        "currency": {"type": "string"},
                        "auto_refund_max_amount": {"type": "number"},
                        "cancellable_statuses": {"type": "array", "items": {"type": "string"}},
                        "refundable_statuses": {"type": "array", "items": {"type": "string"}},
                        "allowed_reasons": {"type": "array", "items": {"type": "string"}},
                        "reason_aliases": {"type": "object"},
                        "default_deny_message": {"type": "string"},
                        "activate": {"type": "boolean"},
                    },
                    "required": [],
                },
            ),
            handler=update_policy_settings,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="rollback_policy_version",
                description="Switch the active policy back to a specific saved version_number.",
                parameters={
                    "type": "object",
                    "properties": {"version_number": {"type": "integer"}},
                    "required": ["version_number"],
                },
            ),
            handler=rollback_policy_version,
        ),
    ]
