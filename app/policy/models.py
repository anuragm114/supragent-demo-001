"""Pydantic schemas for declarative refund policies and evaluation results."""

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


ALLOWED_OPERATORS = {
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
}

ALLOWED_FIELDS = {
    "order.id",
    "order.status",
    "order.delivered_days_ago",
    "order.shipping_paid",
    "order.shipping_refunded",
    "item.sku",
    "item.name",
    "item.list_price",
    "item.paid",
    "item.final_sale",
    "item.already_refunded",
    "reason_type",
    "refund_amount",
}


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
    ]
    value: Any

    @field_validator("field")
    @classmethod
    def validate_field(cls, value: str) -> str:
        if value not in ALLOWED_FIELDS:
            raise ValueError(f"Unsupported condition field '{value}'. Allowed: {sorted(ALLOWED_FIELDS)}")
        return value


class RuleOutcome(BaseModel):
    """Outcome applied when a policy rule matches."""

    decision: Literal["allow", "deny", "require_approval"]
    include_shipping: bool = False
    amount_source: Literal["paid", "list_price"] = "paid"
    refund_percent: float = Field(default=100.0, gt=0.0, le=100.0)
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
    """Global settings shared across rules in a policy version."""

    currency: str = "INR"
    auto_refund_max_amount: float = Field(default=5000.0, ge=0.0)
    cancellable_statuses: list[str] = Field(default_factory=lambda: ["processing"])
    refundable_statuses: list[str] = Field(default_factory=lambda: ["delivered"])
    default_deny_message: str = "This request does not qualify under the current refund policy."


class PolicyBundle(BaseModel):
    """Complete active or historical policy version."""

    id: int | None = None
    version_number: int = 1
    name: str
    source_type: str = "base_bootstrap"
    raw_document: str = ""
    settings: PolicySettings
    rules: list[PolicyRule]
    is_active: bool = True
    created_by: str = "system"
    created_at: str = ""


class EvaluationResult(BaseModel):
    """Deterministic result returned by PolicyEngine."""

    decision: Literal["allow", "deny", "require_approval"]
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
