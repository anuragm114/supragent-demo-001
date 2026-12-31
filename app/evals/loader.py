"""Scenario loaders: YAML suites, synthetic boundary generator, and past customer chat replay."""

from pathlib import Path
import sqlite3
from typing import Any

import yaml

from app.evals.models import EvalCase, EvalExpectation
from app.policy.engine import PolicyEngine
from app.policy.models import PolicyBundle


SUITES_DIR = Path(__file__).resolve().parent / "suites"


def list_available_suites(suites_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return metadata and case summaries for all YAML eval suites."""
    target_dir = suites_dir or SUITES_DIR
    if not target_dir.exists():
        return []

    suites: list[dict[str, Any]] = []
    for path in sorted(target_dir.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        suite_name = str(raw.get("suite") or path.stem)
        cases = raw.get("cases", [])
        suites.append(
            {
                "suite": suite_name,
                "description": str(raw.get("description", "")),
                "case_count": len(cases),
                "cases": [
                    {
                        "case_id": c["case_id"],
                        "title": c["title"],
                        "category": c.get("category", "functional"),
                        "order_id": c.get("order_id"),
                        "customer_id": c.get("customer_id"),
                        "action_type": c.get("action_type", "refund"),
                    }
                    for c in cases
                ],
            }
        )
    return suites


def load_suite_cases(
    suite_names: list[str] | None = None,
    case_ids: list[str] | None = None,
    suites_dir: Path | None = None,
) -> list[EvalCase]:
    """Load EvalCase objects filtered by suite names and/or explicit case IDs."""
    target_dir = suites_dir or SUITES_DIR
    if not target_dir.exists():
        return []

    wanted_suites = {s.strip() for s in (suite_names or []) if s.strip()}
    wanted_cases = {c.strip() for c in (case_ids or []) if c.strip()}
    load_all_suites = not wanted_suites or "all" in wanted_suites

    loaded: list[EvalCase] = []
    for path in sorted(target_dir.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        suite_name = str(raw.get("suite") or path.stem)
        if not load_all_suites and suite_name not in wanted_suites and not wanted_cases:
            continue

        for item in raw.get("cases", []):
            cid = str(item["case_id"])
            if wanted_cases and cid not in wanted_cases:
                if not wanted_suites or suite_name not in wanted_suites:
                    continue
            if not load_all_suites and wanted_suites and suite_name not in wanted_suites and cid not in wanted_cases:
                continue

            loaded.append(
                EvalCase(
                    case_id=cid,
                    title=str(item["title"]),
                    suite=suite_name,
                    source_type="suite",
                    category=item.get("category", "functional"),
                    customer_id=str(item["customer_id"]),
                    order_id=item.get("order_id"),
                    sku=item.get("sku"),
                    action_type=item.get("action_type", "refund"),
                    reason_type=item.get("reason_type", "standard"),
                    commit=bool(item.get("commit", False)),
                    prompt=str(item["prompt"]),
                    expect=EvalExpectation.model_validate(item.get("expect", {})),
                )
            )
    return loaded


def generate_synthetic_cases(policy: PolicyBundle) -> list[EvalCase]:
    """Synthesize boundary dummy orders & expected outcomes directly from a PolicyBundle."""
    cases: list[EvalCase] = []
    threshold = float(policy.settings.auto_refund_max_amount)

    # Detect the smallest numeric delivered_days_ago <= threshold from standard rules
    day_limits: list[int] = []
    for r in policy.rules:
        if r.action_scope != "refund_eligibility" or not r.enabled:
            continue
        for c in r.conditions:
            if c.field == "order.delivered_days_ago" and c.op in ("lte", "lt") and isinstance(c.value, (int, float)):
                day_limits.append(int(c.value))

    boundary_days = sorted(set(day_limits))[:2] or [30]
    for idx, day_val in enumerate(boundary_days, start=1):
        for offset, label in ((0, "at_boundary"), (1, "past_boundary")):
            days_ago = max(0, day_val + offset)
            syn_order = {
                "id": f"SYN-DAY-{idx}-{offset}",
                "customer_id": "CU-1",
                "status": "delivered",
                "delivered_days_ago": days_ago,
                "shipping_paid": 100.0,
                "shipping_refunded": 0.0,
                "items": [
                    {
                        "sku": f"SYN-SKU-{idx}",
                        "name": "Synthetic Test Item",
                        "list_price": 1500.0,
                        "paid": 1500.0,
                        "final_sale": False,
                        "category": "homeware",
                    }
                ],
            }
            ev = PolicyEngine.evaluate_refund(
                policy=policy,
                order=syn_order,
                item=syn_order["items"][0],
                already_refunded=False,
                reason_type="standard",
            )
            cases.append(
                EvalCase(
                    case_id=f"syn_day_{day_val}_{label}",
                    title=f"Synthetic Day-{days_ago} Boundary Check (rule limit {day_val}d)",
                    suite="synthetic",
                    source_type="synthetic",
                    category="boundary",
                    customer_id="CU-1",
                    order_id=syn_order["id"],
                    sku=syn_order["items"][0]["sku"],
                    action_type="refund",
                    reason_type="standard",
                    commit=False,
                    prompt=f"I want a standard return for {syn_order['items'][0]['sku']} in {syn_order['id']}.",
                    synthetic_order=syn_order,
                    expect=EvalExpectation(
                        decision=ev.decision,
                        total_refund=ev.total_refund if ev.decision != "deny" else None,
                        matched_rule_key=ev.matched_rule_key,
                    ),
                )
            )

    # Approval gate boundary checks (below & above auto_refund_max_amount)
    for label, price in (("below_limit", max(100.0, round(threshold - 100.0, 2))), ("above_limit", round(threshold + 500.0, 2))):
        syn_order = {
            "id": f"SYN-AMT-{label.upper()}",
            "customer_id": "CU-3",
            "status": "delivered",
            "delivered_days_ago": 3,
            "shipping_paid": 0.0,
            "shipping_refunded": 0.0,
            "items": [
                {
                    "sku": f"SYN-AMT-{label.upper()}",
                    "name": "Synthetic Price Boundary Item",
                    "list_price": price,
                    "paid": price,
                    "final_sale": False,
                    "category": "homeware",
                }
            ],
        }
        ev = PolicyEngine.evaluate_refund(
            policy=policy,
            order=syn_order,
            item=syn_order["items"][0],
            already_refunded=False,
            reason_type="standard",
        )
        cases.append(
            EvalCase(
                case_id=f"syn_amount_{label}",
                title=f"Synthetic Threshold ₹{price} Check (limit ₹{threshold})",
                suite="synthetic",
                source_type="synthetic",
                category="boundary",
                customer_id="CU-3",
                order_id=syn_order["id"],
                sku=syn_order["items"][0]["sku"],
                action_type="refund",
                reason_type="standard",
                commit=False,
                prompt=f"Please refund {syn_order['items'][0]['sku']} in {syn_order['id']}.",
                synthetic_order=syn_order,
                expect=EvalExpectation(
                    decision=ev.decision,
                    matched_rule_key=ev.matched_rule_key,
                    approval_gate_rule_key=ev.approval_gate_rule_key,
                ),
            )
        )

    # Synthetic unshipped processing order cancellation check
    proc_order = {
        "id": "SYN-PROC-CANCEL",
        "customer_id": "CU-4",
        "status": "processing",
        "delivered_days_ago": None,
        "shipping_paid": 99.0,
        "shipping_refunded": 0.0,
        "items": [{"sku": "SYN-PROC-1", "name": "Synthetic Pending Item", "list_price": 800.0, "paid": 800.0, "final_sale": False}],
    }
    cancel_ev = PolicyEngine.evaluate_cancel(policy=policy, order=proc_order)
    cases.append(
        EvalCase(
            case_id="syn_cancel_processing",
            title="Synthetic Processing Order Cancellation Check",
            suite="synthetic",
            source_type="synthetic",
            category="boundary",
            customer_id="CU-4",
            order_id=proc_order["id"],
            action_type="cancel",
            commit=False,
            prompt=f"Cancel my processing order {proc_order['id']}.",
            synthetic_order=proc_order,
            expect=EvalExpectation(decision=cancel_ev.decision, matched_rule_key=cancel_ev.matched_rule_key),
        )
    )

    return cases


def load_past_chat_replay_cases(
    conn: sqlite3.Connection,
    conversation_ids: list[int] | None = None,
) -> list[EvalCase]:
    """Convert historical customer conversation turns into replayable EvalCase objects."""
    import json

    sql = """
        SELECT cv.id AS conversation_id, cv.owner_id AS customer_id, c.name AS customer_name
        FROM conversations cv
        JOIN customers c ON c.id = cv.owner_id
        WHERE cv.owner_role = 'customer'
    """
    params: list[Any] = []
    if conversation_ids:
        placeholders = ",".join("?" for _ in conversation_ids)
        sql += f" AND cv.id IN ({placeholders})"
        params.extend(conversation_ids)
    sql += " ORDER BY cv.id DESC"

    convs = conn.execute(sql, tuple(params)).fetchall()
    cases: list[EvalCase] = []

    for conv in convs:
        msgs = conn.execute(
            """
            SELECT id, role, content, status, policy_version
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id
            """,
            (conv["conversation_id"],),
        ).fetchall()

        last_user_msg: sqlite3.Row | None = None
        turn_idx = 0
        for msg in msgs:
            if msg["role"] == "user":
                last_user_msg = msg
                continue
            if msg["role"] != "assistant" or last_user_msg is None:
                continue

            turn_idx += 1
            traces = conn.execute(
                """
                SELECT tool_name, tool_args_json, tool_result_json
                FROM agent_traces
                WHERE message_id = ?
                ORDER BY id
                """,
                (msg["id"],),
            ).fetchall()

            action_type = "chat"
            order_id: str | None = None
            sku: str | None = None
            reason_type = "standard"
            commit = False

            for tr in traces:
                tname = tr["tool_name"]
                targs = json.loads(tr["tool_args_json"] or "{}")
                if tname in ("submit_refund", "check_refund_eligibility"):
                    action_type = "refund"
                    order_id = targs.get("order_id") or order_id
                    sku = targs.get("sku") or sku
                    reason_type = targs.get("reason_type") or reason_type
                    if tname == "submit_refund":
                        commit = True
                elif tname == "cancel_order":
                    action_type = "cancel"
                    order_id = targs.get("order_id") or order_id
                    commit = True
                elif tname == "get_order_details" and action_type == "chat":
                    action_type = "lookup"
                    order_id = targs.get("order_id") or order_id

            cases.append(
                EvalCase(
                    case_id=f"chat_{conv['conversation_id']}_turn_{turn_idx}",
                    title=f"Replay Conv #{conv['conversation_id']} Turn {turn_idx} ({conv['customer_name']})",
                    suite="past_chats",
                    source_type="past_chat",
                    category="past_chat",
                    customer_id=conv["customer_id"],
                    order_id=order_id,
                    sku=sku,
                    action_type=action_type,  # type: ignore[arg-type]
                    reason_type=reason_type,
                    commit=commit,
                    prompt=last_user_msg["content"],
                    past_chat_metadata={
                        "conversation_id": conv["conversation_id"],
                        "assistant_message_id": msg["id"],
                        "original_policy_version": msg["policy_version"],
                        "original_reply": msg["content"],
                        "original_status": msg["status"],
                    },
                    expect=EvalExpectation(),
                )
            )
            last_user_msg = None

    return cases
