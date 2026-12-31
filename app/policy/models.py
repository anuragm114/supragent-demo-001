"""Pydantic schemas for declarative refund policies, clause coverage, and gap reports."""

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.policy.capabilities import ALLOWED_FIELDS, ALLOWED_OPERATORS


class Condition(BaseModel):
    """Single declarative predicate evaluated against an order/item/refund context."""

    field: str
    op: Literal[
        "eq",
        "neq",
        "in",
        "not_in",
        "lt",
        "lte",
        "gt",
        "gte",
        "gt_setting",
        "lte_setting",
        "contains",
        "regex_match",
        "between",
    ]
    value: Any

    @field_validator("field")
    @classmethod
    def validate_field(cls, value: str) -> str:
        if value not in ALLOWED_FIELDS:
            raise ValueError(
                f"Unsupported condition field '{value}'. Allowed: {sorted(ALLOWED_FIELDS)}"
            )
        return value


class RuleOutcome(BaseModel):
    """Outcome applied when a policy rule matches."""

    decision: Literal["allow", "store_credit", "deny", "require_approval"]
    include_shipping: bool = False
    amount_source: Literal["paid", "list_price"] = "paid"
    refund_percent: float = Field(default=100.0, gt=0.0, le=100.0)
    flat_deduction: float = Field(default=0.0, ge=0.0)
    reason: str = Field(min_length=1)


class PolicyRule(BaseModel):
    """Structured rule persisted in SQLite and evaluated by PolicyEngine."""

    rule_key: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    description: str = ""
    action_scope: Literal["cancel", "refund_eligibility", "refund_approval_gate"]
    priority: int = Field(default=100, ge=0, le=10000)
    enabled: bool = True
    conditions: list[Condition] = Field(default_factory=list)
    outcome: RuleOutcome


class PolicySettings(BaseModel):
    """Global settings and dynamic reason taxonomy shared across rules in a policy version."""

    currency: str = "INR"
    auto_refund_max_amount: float = Field(default=5000.0, ge=0.0)
    cancellable_statuses: list[str] = Field(default_factory=lambda: ["processing"])
    refundable_statuses: list[str] = Field(default_factory=lambda: ["delivered"])
    allowed_reasons: list[str] = Field(
        default_factory=lambda: ["standard", "damaged", "wrong_item"]
    )
    reason_aliases: dict[str, str] = Field(
        default_factory=lambda: {
            "defective": "damaged",
            "broken": "damaged",
            "incorrect_item": "wrong_item",
            "wrong": "wrong_item",
            "change_of_mind": "standard",
        }
    )
    default_deny_message: str = "This request does not qualify under the current refund policy."


class PolicyClauseRecord(BaseModel):
    """Clause-level breakdown tracking implementability against engine capabilities."""

    clause_index: int = 1
    title: str
    source_text: str
    intent: str = "refund_eligibility"
    status: Literal["implementable", "partial_fallback", "unimplementable"] = "implementable"
    linked_rule_keys: list[str] = Field(default_factory=list)
    gap_details: dict[str, Any] = Field(default_factory=dict)


class CapabilityGapItem(BaseModel):
    """Structured diagnostic explaining an unimplementable or partial policy clause."""

    clause_title: str
    source_text: str
    gap_category: Literal[
        "missing_field",
        "missing_operator",
        "missing_outcome",
        "missing_tool",
        "missing_data_source",
        "ambiguous_rule",
    ]
    missing_primitives: list[str] = Field(default_factory=list)
    impact: str = ""
    recommended_extension: str


class PolicyGapReport(BaseModel):
    """Persisted report attached to a policy version authored via doc upload or chat."""

    has_blocking_gaps: bool = False
    summary: str = ""
    gaps: list[CapabilityGapItem] = Field(default_factory=list)


class PolicyBundle(BaseModel):
    """Complete active, draft, or historical policy version."""

    id: int | None = None
    version_number: int = 1
    name: str
    source_type: str = "base_bootstrap"
    raw_document: str = ""
    settings: PolicySettings
    rules: list[PolicyRule]
    clauses: list[PolicyClauseRecord] = Field(default_factory=list)
    gap_report: PolicyGapReport | None = None
    is_active: bool = True
    created_by: str = "system"
    created_at: str = ""


class EvaluationResult(BaseModel):
    """Deterministic result returned by PolicyEngine."""

    decision: Literal["allow", "store_credit", "deny", "require_approval"]
    payout_type: Literal["refund", "store_credit"] = "refund"
    action_type: Literal["refund", "cancel"]
    order_id: str
    sku: str | None = None
    item_amount: float = 0.0
    shipping_amount: float = 0.0
    total_refund: float = 0.0
    matched_rule_key: str = ""
    approval_gate_rule_key: str | None = None
    reason: str
    policy_version: int
