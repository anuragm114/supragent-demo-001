"""Machine-readable registry of supported PolicyEngine fields, operators, outcomes, and extension recipes."""

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml


EXTENSION_CATALOG_PATH = Path(__file__).resolve().parent / "extension_catalog.yaml"


@dataclass(frozen=True)
class FieldCapability:
    path: str
    value_type: str
    description: str


@dataclass(frozen=True)
class OperatorCapability:
    name: str
    description: str


@dataclass(frozen=True)
class OutcomeCapability:
    decision: str
    description: str
    tool_name: str
    modifiers: tuple[str, ...]


SUPPORTED_FIELDS: tuple[FieldCapability, ...] = (
    FieldCapability("order.id", "string", "Order identifier such as TH-1001."),
    FieldCapability("order.status", "string", "Order fulfillment status: processing, shipped, delivered, or cancelled."),
    FieldCapability("order.delivered_days_ago", "number", "Days elapsed since delivery (null if not delivered)."),
    FieldCapability("order.shipping_paid", "number", "Shipping fee paid by the customer on the order."),
    FieldCapability("order.shipping_refunded", "number", "Shipping amount already refunded on the order."),
    FieldCapability("order.items_total_paid", "number", "Sum of paid amounts across all items in the order."),
    FieldCapability("order.item_count", "number", "Total number of item lines in the order."),
    FieldCapability("item.sku", "string", "Item SKU code such as LAMP-FLR or THROW-LIN."),
    FieldCapability("item.name", "string", "Item display name."),
    FieldCapability("item.category", "string", "Item product category (default 'homeware')."),
    FieldCapability("item.list_price", "number", "Catalogue list price of the item."),
    FieldCapability("item.paid", "number", "Actual price paid by the customer for the item."),
    FieldCapability("item.final_sale", "boolean", "Whether the item was marked final sale."),
    FieldCapability("item.already_refunded", "boolean", "Whether this SKU already has a completed or pending refund."),
    FieldCapability("reason_type", "string", "Normalized customer return reason (e.g. standard, damaged, wrong_item, or configured custom reasons)."),
    FieldCapability("refund_amount", "number", "Computed total refund amount evaluated in refund_approval_gate rules."),
)

SUPPORTED_OPERATORS: tuple[OperatorCapability, ...] = (
    OperatorCapability("eq", "Exact equality (actual == value)."),
    OperatorCapability("neq", "Inequality (actual != value)."),
    OperatorCapability("in", "Membership in a list of values."),
    OperatorCapability("not_in", "Non-membership in a list of values."),
    OperatorCapability("lt", "Numeric less than (<)."),
    OperatorCapability("lte", "Numeric less than or equal (<=)."),
    OperatorCapability("gt", "Numeric greater than (>)."),
    OperatorCapability("gte", "Numeric greater than or equal (>=)."),
    OperatorCapability("gt_setting", "Numeric greater than a PolicySettings threshold field (e.g. auto_refund_max_amount)."),
    OperatorCapability("lte_setting", "Numeric less than or equal to a PolicySettings threshold field."),
    OperatorCapability("contains", "Case-insensitive substring match."),
    OperatorCapability("regex_match", "Case-insensitive regular expression search."),
    OperatorCapability("between", "Inclusive numeric range [min, max]."),
)

SUPPORTED_OUTCOMES: tuple[OutcomeCapability, ...] = (
    OutcomeCapability(
        decision="allow",
        description="Approve refund (or order cancellation in cancel scope) for automatic execution.",
        tool_name="submit_refund / cancel_order",
        modifiers=("include_shipping", "amount_source", "refund_percent", "flat_deduction"),
    ),
    OutcomeCapability(
        decision="store_credit",
        description="Issue store credit instead of a cash refund (supports percentage/flat deduction and shipping).",
        tool_name="submit_refund (payout_type=store_credit)",
        modifiers=("include_shipping", "amount_source", "refund_percent", "flat_deduction"),
    ),
    OutcomeCapability(
        decision="deny",
        description="Deny the refund or cancellation request with an explanation.",
        tool_name="none",
        modifiers=(),
    ),
    OutcomeCapability(
        decision="require_approval",
        description="Escalate an eligible refund into pending_approval for human admin review.",
        tool_name="pending_approval queue",
        modifiers=(),
    ),
)

ALLOWED_FIELDS: set[str] = {f.path for f in SUPPORTED_FIELDS}
ALLOWED_OPERATORS: set[str] = {o.name for o in SUPPORTED_OPERATORS}
ALLOWED_DECISIONS: set[str] = {o.decision for o in SUPPORTED_OUTCOMES}


def load_extension_catalog(catalog_path: Path | None = None) -> list[dict[str, Any]]:
    """Load documented extension blueprints for unsupported policy concepts."""
    target = catalog_path or EXTENSION_CATALOG_PATH
    if not target.exists():
        return []
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    return list(raw.get("extensions", []))


def get_capabilities_summary() -> dict[str, Any]:
    """Return a JSON-serializable summary of all supported engine capabilities."""
    return {
        "fields": [asdict(f) for f in SUPPORTED_FIELDS],
        "operators": [asdict(o) for o in SUPPORTED_OPERATORS],
        "outcomes": [asdict(o) for o in SUPPORTED_OUTCOMES],
        "action_scopes": ["cancel", "refund_eligibility", "refund_approval_gate"],
        "known_extension_blueprints": load_extension_catalog(),
    }
