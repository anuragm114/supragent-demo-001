"""Deterministic rule evaluator executing persisted PolicyBundle rules."""

import re
from typing import Any

from app.policy.models import EvaluationResult, PolicyBundle, PolicyRule, PolicySettings


def _resolve_field(context: dict[str, Any], field_path: str) -> Any:
    current: Any = context
    for part in field_path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _compare(actual: Any, op: str, target: Any, settings: PolicySettings) -> bool:
    if op == "eq":
        return actual == target
    if op == "neq":
        return actual != target
    if op == "in":
        return isinstance(target, (list, tuple, set)) and actual in target
    if op == "not_in":
        return isinstance(target, (list, tuple, set)) and actual not in target
    if op == "contains":
        return actual is not None and str(target).lower() in str(actual).lower()
    if op == "regex_match":
        if actual is None:
            return False
        try:
            return bool(re.search(str(target), str(actual), re.IGNORECASE))
        except re.error:
            return False
    if op == "between":
        if actual is None or not isinstance(target, (list, tuple)) or len(target) != 2:
            return False
        low, high = float(target[0]), float(target[1])
        return low <= float(actual) <= high

    if op in ("lt", "lte", "gt", "gte", "gt_setting", "lte_setting"):
        if actual is None:
            return False
        threshold = (
            getattr(settings, str(target), None)
            if op in ("gt_setting", "lte_setting")
            else target
        )
        if threshold is None:
            return False
        actual_num = float(actual)
        target_num = float(threshold)
        if op == "lt":
            return actual_num < target_num
        if op in ("lte", "lte_setting"):
            return actual_num <= target_num
        if op in ("gt", "gt_setting"):
            return actual_num > target_num
        if op == "gte":
            return actual_num >= target_num

    return False


def _rule_matches(rule: PolicyRule, context: dict[str, Any], settings: PolicySettings) -> bool:
    if not rule.enabled:
        return False
    for cond in rule.conditions:
        actual = _resolve_field(context, cond.field)
        if not _compare(actual, cond.op, cond.value, settings):
            return False
    return True


def _first_matching_rule(
    rules: list[PolicyRule],
    scope: str,
    context: dict[str, Any],
    settings: PolicySettings,
) -> PolicyRule | None:
    scoped = sorted(
        (r for r in rules if r.action_scope == scope and r.enabled),
        key=lambda r: r.priority,
    )
    for rule in scoped:
        if _rule_matches(rule, context, settings):
            return rule
    return None


def normalize_reason(raw_reason: str, settings: PolicySettings) -> str:
    """Normalize a reason using policy-configured aliases and allowed_reasons."""
    cleaned = raw_reason.strip().lower().replace(" ", "_")
    mapped = settings.reason_aliases.get(cleaned, cleaned)
    if mapped in settings.allowed_reasons:
        return mapped
    return "standard" if "standard" in settings.allowed_reasons else (
        settings.allowed_reasons[0] if settings.allowed_reasons else mapped
    )


class PolicyEngine:
    """Evaluates cancellation and refund requests against an active PolicyBundle."""

    @staticmethod
    def evaluate_cancel(policy: PolicyBundle, order: dict[str, Any]) -> EvaluationResult:
        """Evaluate whether an order can be cancelled under the active policy."""
        enriched_order = {
            **order,
            "items_total_paid": round(sum(float(i["paid"]) for i in order.get("items", [])), 2),
            "item_count": len(order.get("items", [])),
        }
        context = {"order": enriched_order}
        matched = _first_matching_rule(policy.rules, "cancel", context, policy.settings)

        if matched is None:
            can_cancel = enriched_order.get("status") in policy.settings.cancellable_statuses
            return EvaluationResult(
                decision="allow" if can_cancel else "deny",
                action_type="cancel",
                order_id=order["id"],
                matched_rule_key="settings_fallback",
                reason=(
                    "Order is eligible for cancellation."
                    if can_cancel
                    else policy.settings.default_deny_message
                ),
                policy_version=policy.version_number,
            )

        return EvaluationResult(
            decision="allow" if matched.outcome.decision in ("allow", "store_credit") else "deny",
            action_type="cancel",
            order_id=order["id"],
            matched_rule_key=matched.rule_key,
            reason=matched.outcome.reason,
            policy_version=policy.version_number,
        )

    @staticmethod
    def evaluate_refund(
        policy: PolicyBundle,
        order: dict[str, Any],
        item: dict[str, Any],
        already_refunded: bool,
        reason_type: str = "standard",
    ) -> EvaluationResult:
        """Evaluate item refund eligibility, compute amount/payout_type, and apply approval gates."""
        normalized_reason = normalize_reason(reason_type, policy.settings)

        enriched_order = {
            **order,
            "items_total_paid": round(sum(float(i["paid"]) for i in order.get("items", [])), 2),
            "item_count": len(order.get("items", [])),
        }
        enriched_item = {
            **item,
            "category": item.get("category", "homeware"),
            "final_sale": bool(item.get("final_sale", False)),
            "already_refunded": bool(already_refunded),
        }
        context: dict[str, Any] = {
            "order": enriched_order,
            "item": enriched_item,
            "reason_type": normalized_reason,
            "refund_amount": 0.0,
        }

        matched = _first_matching_rule(
            policy.rules, "refund_eligibility", context, policy.settings
        )
        if matched is None or matched.outcome.decision == "deny":
            return EvaluationResult(
                decision="deny",
                action_type="refund",
                order_id=order["id"],
                sku=item["sku"],
                matched_rule_key=matched.rule_key if matched else "no_matching_rule",
                reason=(
                    matched.outcome.reason
                    if matched
                    else policy.settings.default_deny_message
                ),
                policy_version=policy.version_number,
            )

        base_price = float(
            enriched_item["list_price"]
            if matched.outcome.amount_source == "list_price"
            else enriched_item["paid"]
        )
        gross_item = base_price * (matched.outcome.refund_percent / 100.0)
        item_amount = round(max(0.0, gross_item - float(matched.outcome.flat_deduction)), 2)

        shipping_amount = 0.0
        if matched.outcome.include_shipping:
            remaining_shipping = float(order.get("shipping_paid", 0.0)) - float(
                order.get("shipping_refunded", 0.0)
            )
            shipping_amount = round(max(0.0, remaining_shipping), 2)

        total_refund = round(item_amount + shipping_amount, 2)
        payout_type = "store_credit" if matched.outcome.decision == "store_credit" else "refund"
        context["refund_amount"] = total_refund

        gate = _first_matching_rule(
            policy.rules, "refund_approval_gate", context, policy.settings
        )
        if gate is not None and gate.outcome.decision == "require_approval":
            return EvaluationResult(
                decision="require_approval",
                payout_type=payout_type,
                action_type="refund",
                order_id=order["id"],
                sku=item["sku"],
                item_amount=item_amount,
                shipping_amount=shipping_amount,
                total_refund=total_refund,
                matched_rule_key=matched.rule_key,
                approval_gate_rule_key=gate.rule_key,
                reason=f"{matched.outcome.reason} {gate.outcome.reason}",
                policy_version=policy.version_number,
            )

        return EvaluationResult(
            decision=matched.outcome.decision,
            payout_type=payout_type,
            action_type="refund",
            order_id=order["id"],
            sku=item["sku"],
            item_amount=item_amount,
            shipping_amount=shipping_amount,
            total_refund=total_refund,
            matched_rule_key=matched.rule_key,
            reason=matched.outcome.reason,
            policy_version=policy.version_number,
        )
