"""Admin-only endpoints for refund approvals, manual policy CRUD, doc upload, and policy chat."""

import json
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from app.agent.policy_agent import PolicyBuilderAgent
from app.agent.support_tools import SupportToolContext, list_my_orders
from app.api.chat import load_conversation_messages
from app.auth.session import SessionIdentity, require_admin
from app.config import get_settings
from app.db.database import get_db
from app.db.seed import reset_orders_data
from app.evals.loader import list_available_suites
from app.evals.models import EvalRunRequest
from app.evals.runner import run_evals
from app.evals.store import format_report_markdown, get_eval_run, list_eval_runs
from app.llm.base import LLMConfigurationError, LLMMessage
from app.llm.factory import get_llm_provider
from app.policy.capabilities import get_capabilities_summary
from app.policy.models import PolicyRule, PolicySettings
from app.policy.store import (
    activate_policy_version,
    create_policy_version,
    ensure_base_policy_loaded,
    get_active_policy,
    get_policy_by_version,
    list_policy_versions,
    reset_policy_to_base,
)


router = APIRouter(prefix="/api/admin", tags=["admin"])


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]


class SavePolicyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    raw_document: str = ""
    settings: PolicySettings
    rules: list[PolicyRule]
    activate: bool = True


class AdminChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=6000)


@router.get("/notifications")
def get_admin_notifications(admin: SessionIdentity = Depends(require_admin)):
    """Poll endpoint returning pending refund approvals needing admin action."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT r.id, r.order_id, r.sku, r.amount, r.reason_type, r.policy_version, r.created_at,
                   o.customer_id, c.name AS customer_name
            FROM refunds r
            JOIN orders o ON o.id = r.order_id
            JOIN customers c ON c.id = o.customer_id
            WHERE r.status = 'pending_approval'
            ORDER BY r.id DESC
            """
        ).fetchall()
    items = [dict(r) for r in rows]
    return {"pending_count": len(items), "pending_items": items}


@router.get("/approvals")
def list_refund_approvals(admin: SessionIdentity = Depends(require_admin)):
    """List pending and recent refund approval requests across all orders with policy audit trail."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT r.id, r.order_id, r.sku, r.amount, r.shipping_refunded, r.reason_type,
                   r.status, r.payout_type, r.rule_key, r.policy_version, r.policy_name,
                   r.matched_rule_key, r.approval_gate_rule_key,
                   r.finalized_policy_version, r.finalized_policy_name,
                   r.note, r.reviewed_by, r.reviewed_at, r.created_at,
                   o.customer_id, c.name AS customer_name, c.email AS customer_email
            FROM refunds r
            JOIN orders o ON o.id = r.order_id
            JOIN customers c ON c.id = o.customer_id
            ORDER BY CASE WHEN r.status = 'pending_approval' THEN 0 ELSE 1 END, r.id DESC
            """
        ).fetchall()
    return {"approvals": [dict(r) for r in rows]}


@router.post("/approvals/{refund_id}/decide")
def decide_refund_approval(
    refund_id: int,
    payload: ApprovalDecisionRequest,
    admin: SessionIdentity = Depends(require_admin),
):
    """Approve or reject a pending refund request and record the policy active at finalization."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM refunds WHERE id = ?",
            (refund_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Refund request not found.")
        if row["status"] != "pending_approval":
            raise HTTPException(
                status_code=400,
                detail=f"Refund request is already '{row['status']}'.",
            )

        active_policy = get_active_policy(conn) or ensure_base_policy_loaded(conn)
        finalized_ver = (
            active_policy.version_number if active_policy else row["policy_version"]
        )
        finalized_name = (
            active_policy.name if active_policy else (row["policy_name"] or "")
        )

        new_status = "completed" if payload.decision == "approve" else "rejected"
        conn.execute(
            """
            UPDATE refunds
            SET status = ?,
                reviewed_by = ?,
                reviewed_at = datetime('now'),
                finalized_policy_version = ?,
                finalized_policy_name = ?
            WHERE id = ?
            """,
            (new_status, admin.email, finalized_ver, finalized_name, refund_id),
        )
        if new_status == "completed" and float(row["shipping_refunded"]) > 0:
            conn.execute(
                "UPDATE orders SET shipping_refunded = shipping_refunded + ? WHERE id = ?",
                (float(row["shipping_refunded"]), row["order_id"]),
            )
    return {
        "refund_id": refund_id,
        "status": new_status,
        "initiated_policy_version": row["policy_version"],
        "finalized_policy_version": finalized_ver,
        "finalized_policy_name": finalized_name,
    }


@router.get("/policy/capabilities")
def get_policy_capabilities(admin: SessionIdentity = Depends(require_admin)):
    """Return the machine-readable capability manifest and known extension blueprints."""
    return get_capabilities_summary()


def _get_latest_policy_version(conn) -> dict | None:
    versions = list_policy_versions(conn)
    if not versions:
        return None
    bundle = get_policy_by_version(conn, int(versions[0]["version_number"]))
    return bundle.model_dump() if bundle else None


@router.get("/policy")
def get_admin_policy(admin: SessionIdentity = Depends(require_admin)):
    """Return active policy bundle, latest version (incl. any draft), and version history."""
    with get_db() as conn:
        active = get_active_policy(conn) or ensure_base_policy_loaded(conn)
        versions = list_policy_versions(conn)
        latest = _get_latest_policy_version(conn)
    return {
        "active_policy": active.model_dump() if active else None,
        "latest_policy": latest,
        "versions": versions,
    }


@router.post("/policy/save")
def save_manual_policy(
    payload: SavePolicyRequest,
    admin: SessionIdentity = Depends(require_admin),
):
    """Save manually edited settings/rules as a new persisted policy version."""
    try:
        with get_db() as conn:
            bundle = create_policy_version(
                conn=conn,
                name=payload.name,
                source_type="manual_edit",
                raw_document=payload.raw_document,
                settings=payload.settings,
                rules=payload.rules,
                created_by=admin.email,
                activate=payload.activate,
            )
            versions = list_policy_versions(conn)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"saved": True, "active_policy": bundle.model_dump(), "versions": versions}


@router.post("/policy/upload")
async def upload_policy_document(
    file: UploadFile = File(...),
    activate: bool = Form(True),
    admin: SessionIdentity = Depends(require_admin),
):
    """Upload a policy document (.md/.txt) and build persisted rules via PolicyBuilderAgent."""
    try:
        provider = get_llm_provider()
    except LLMConfigurationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    raw_bytes = await file.read()
    try:
        doc_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="Policy document must be UTF-8 text (.md or .txt).") from exc

    if not doc_text.strip():
        raise HTTPException(status_code=400, detail="Uploaded policy document is empty.")

    agent = PolicyBuilderAgent()
    try:
        result = await agent.build_from_document(
            provider=provider,
            admin_id=admin.email,
            document_name=file.filename or "uploaded-policy.md",
            document_text=doc_text,
            activate=activate,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Policy Builder Agent error: {exc}") from exc

    with get_db() as conn:
        active = get_active_policy(conn)
        versions = list_policy_versions(conn)
        latest = _get_latest_policy_version(conn)

    return {
        "reply": result.reply_text,
        "traces": [
            {
                "step_index": t.step_index,
                "tool_name": t.tool_name,
                "tool_args": t.tool_args,
                "tool_result": t.tool_result,
            }
            for t in result.traces
        ],
        "active_policy": active.model_dump() if active else None,
        "latest_policy": latest,
        "versions": versions,
    }


def _get_or_create_admin_conversation(conn) -> int:
    row = conn.execute(
        "SELECT id FROM conversations WHERE owner_role = 'admin' AND owner_id = 'admin' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row:
        return int(row["id"])
    cur = conn.execute(
        "INSERT INTO conversations (owner_role, owner_id, title) VALUES ('admin', 'admin', 'Policy Builder Chat')"
    )
    return int(cur.lastrowid)


@router.get("/policy/chat/history")
def get_admin_policy_chat_history(admin: SessionIdentity = Depends(require_admin)):
    """Return admin Policy Builder chat history."""
    with get_db() as conn:
        conv_id = _get_or_create_admin_conversation(conn)
        messages = load_conversation_messages(conn, conv_id)
    return {"conversation_id": conv_id, "messages": messages}


@router.post("/policy/chat/clear")
def clear_admin_policy_chat(admin: SessionIdentity = Depends(require_admin)):
    """Start a fresh admin Policy Builder chat."""
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO conversations (owner_role, owner_id, title) VALUES ('admin', 'admin', 'Policy Builder Chat')"
        )
        conv_id = int(cur.lastrowid)
    return {"conversation_id": conv_id}


@router.post("/policy/chat")
async def admin_policy_chat(
    payload: AdminChatRequest,
    admin: SessionIdentity = Depends(require_admin),
):
    """Chat with the PolicyBuilderAgent, persisting both normal and failed turns."""
    with get_db() as conn:
        conv_id = _get_or_create_admin_conversation(conn)
        conn.execute(
            """
            INSERT INTO messages (conversation_id, role, content, provider, status, error_code)
            VALUES (?, 'user', ?, '', 'ok', '')
            """,
            (conv_id, payload.message.strip()),
        )
        history_rows = conn.execute(
            """
            SELECT role, content
            FROM messages
            WHERE conversation_id = ? AND status = 'ok'
            ORDER BY id
            """,
            (conv_id,),
        ).fetchall()

    settings = get_settings()
    try:
        provider = get_llm_provider()
    except LLMConfigurationError as exc:
        err_text = str(exc)
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO messages (conversation_id, role, content, provider, status, error_code)
                VALUES (?, 'assistant', ?, ?, 'error', 'missing_api_key')
                """,
                (conv_id, err_text, f"{settings.llm_provider}:unconfigured"),
            )
        return JSONResponse(status_code=400, content={"detail": err_text, "conversation_id": conv_id})

    history = [LLMMessage(role=r["role"], content=r["content"]) for r in history_rows]
    agent = PolicyBuilderAgent()

    try:
        result = await agent.chat(provider=provider, admin_id=admin.email, history=history)
    except Exception as exc:
        err_text = f"Policy Builder Agent error: {exc}"
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO messages (conversation_id, role, content, provider, status, error_code)
                VALUES (?, 'assistant', ?, ?, 'error', 'provider_error')
                """,
                (conv_id, err_text, f"{provider.provider_name}:{provider.model_name}"),
            )
        return JSONResponse(status_code=502, content={"detail": err_text, "conversation_id": conv_id})

    with get_db() as conn:
        msg_cur = conn.execute(
            """
            INSERT INTO messages (conversation_id, role, content, provider, status, error_code)
            VALUES (?, 'assistant', ?, ?, 'ok', '')
            """,
            (conv_id, result.reply_text, f"{result.provider}:{result.model}"),
        )
        msg_id = int(msg_cur.lastrowid)
        for tr in result.traces:
            conn.execute(
                """
                INSERT INTO agent_traces (message_id, step_index, tool_name, tool_args_json, tool_result_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    tr.step_index,
                    tr.tool_name,
                    json.dumps(tr.tool_args, default=str),
                    json.dumps(tr.tool_result, default=str),
                ),
            )
        active = get_active_policy(conn)
        versions = list_policy_versions(conn)
        latest = _get_latest_policy_version(conn)

    return {
        "reply": result.reply_text,
        "provider": f"{result.provider}:{result.model}",
        "traces": [
            {
                "step_index": t.step_index,
                "tool_name": t.tool_name,
                "tool_args": t.tool_args,
                "tool_result": t.tool_result,
            }
            for t in result.traces
        ],
        "active_policy": active.model_dump() if active else None,
        "latest_policy": latest,
        "versions": versions,
    }


@router.get("/policy/versions/{version_number}")
def get_policy_version_details(
    version_number: int,
    admin: SessionIdentity = Depends(require_admin),
):
    """Inspect a policy version along with orders, refunds, and customer chats handled under it."""
    with get_db() as conn:
        bundle = get_policy_by_version(conn, version_number=version_number)
        if bundle is None:
            raise HTTPException(status_code=404, detail=f"Policy version {version_number} not found.")

        refund_rows = conn.execute(
            """
            SELECT r.id, r.order_id, r.sku, r.amount, r.shipping_refunded, r.reason_type,
                   r.status, r.payout_type, r.policy_version, r.policy_name,
                   r.matched_rule_key, r.approval_gate_rule_key,
                   r.finalized_policy_version, r.finalized_policy_name,
                   r.note, r.reviewed_by, r.reviewed_at, r.created_at,
                   o.customer_id, c.name AS customer_name, c.email AS customer_email
            FROM refunds r
            JOIN orders o ON o.id = r.order_id
            JOIN customers c ON c.id = o.customer_id
            WHERE r.policy_version = ? OR r.finalized_policy_version = ?
            ORDER BY r.id DESC
            """,
            (version_number, version_number),
        ).fetchall()

        refunds_activity = []
        for r in refund_rows:
            item = dict(r)
            init_match = item["policy_version"] == version_number
            final_match = item["finalized_policy_version"] == version_number
            if init_match and final_match:
                item["involvement"] = "initiated_and_finalized"
            elif init_match:
                item["involvement"] = "initiated"
            else:
                item["involvement"] = "finalized"
            refunds_activity.append(item)

        cancelled_rows = conn.execute(
            """
            SELECT o.id AS order_id, o.customer_id, c.name AS customer_name,
                   o.status, o.cancelled_policy_version, o.cancelled_policy_name, o.cancelled_rule_key
            FROM orders o
            JOIN customers c ON c.id = o.customer_id
            WHERE o.cancelled_policy_version = ?
            ORDER BY o.id
            """,
            (version_number,),
        ).fetchall()
        cancelled_orders = [dict(r) for r in cancelled_rows]

        msg_rows = conn.execute(
            """
            SELECT m.id, m.conversation_id, m.content, m.provider, m.status, m.error_code,
                   m.policy_version, m.policy_name, m.created_at,
                   cv.owner_id AS customer_id, c.name AS customer_name
            FROM messages m
            JOIN conversations cv ON cv.id = m.conversation_id
            JOIN customers c ON c.id = cv.owner_id
            WHERE cv.owner_role = 'customer'
              AND m.role = 'assistant'
              AND m.policy_version = ?
            ORDER BY m.id DESC
            """,
            (version_number,),
        ).fetchall()

        chat_activity = []
        for m in msg_rows:
            user_prompt_row = conn.execute(
                """
                SELECT content, created_at
                FROM messages
                WHERE conversation_id = ? AND role = 'user' AND id < ?
                ORDER BY id DESC LIMIT 1
                """,
                (m["conversation_id"], m["id"]),
            ).fetchone()
            traces = conn.execute(
                """
                SELECT step_index, tool_name, tool_args_json, tool_result_json
                FROM agent_traces
                WHERE message_id = ?
                ORDER BY id
                """,
                (m["id"],),
            ).fetchall()
            chat_activity.append(
                {
                    "message_id": m["id"],
                    "conversation_id": m["conversation_id"],
                    "customer_id": m["customer_id"],
                    "customer_name": m["customer_name"],
                    "user_prompt": user_prompt_row["content"] if user_prompt_row else "",
                    "assistant_reply": m["content"],
                    "provider": m["provider"],
                    "status": m["status"],
                    "error_code": m["error_code"],
                    "created_at": m["created_at"],
                    "traces": [
                        {
                            "step_index": t["step_index"],
                            "tool_name": t["tool_name"],
                            "tool_args": json.loads(t["tool_args_json"]),
                            "tool_result": json.loads(t["tool_result_json"]),
                        }
                        for t in traces
                    ],
                }
            )

    return {
        "policy": bundle.model_dump(),
        "refunds_activity": refunds_activity,
        "cancelled_orders": cancelled_orders,
        "chat_activity": chat_activity,
    }


@router.post("/policy/versions/{version_number}/activate")
def activate_version(
    version_number: int,
    admin: SessionIdentity = Depends(require_admin),
):
    """Switch active policy to a saved version (zero-downtime rollback/switch)."""
    try:
        with get_db() as conn:
            bundle = activate_policy_version(conn, version_number=version_number)
            versions = list_policy_versions(conn)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"active_policy": bundle.model_dump(), "versions": versions}


@router.post("/policy/reset-base")
def reset_to_base_policy(admin: SessionIdentity = Depends(require_admin)):
    """Re-create and activate a policy version from base policy_config.yaml and refund-policy.md."""
    with get_db() as conn:
        bundle = reset_policy_to_base(conn, created_by=admin.email)
        versions = list_policy_versions(conn)
    return {"active_policy": bundle.model_dump(), "versions": versions}


@router.post("/reset-orders")
def admin_reset_demo_orders(admin: SessionIdentity = Depends(require_admin)):
    """Reset demo customers, orders, refunds, and customer chats from orders.json."""
    reset_orders_data()
    return {"reset": True}


@router.get("/overview")
def admin_overview(admin: SessionIdentity = Depends(require_admin)):
    """Return bird's-eye KPIs, customer summaries, and all orders with items and refunds."""
    with get_db() as conn:
        customer_rows = conn.execute("SELECT id, name, email FROM customers ORDER BY id").fetchall()
        order_rows = conn.execute(
            """
            SELECT o.id, o.customer_id, c.name AS customer_name, c.email AS customer_email,
                   o.status, o.delivered_days_ago, o.shipping_paid, o.shipping_refunded, o.gift_message,
                   o.cancelled_policy_version, o.cancelled_policy_name, o.cancelled_rule_key
            FROM orders o
            JOIN customers c ON c.id = o.customer_id
            ORDER BY o.id
            """
        ).fetchall()
        item_rows = conn.execute(
            "SELECT order_id, sku, name, list_price, paid, final_sale FROM order_items ORDER BY id"
        ).fetchall()
        refund_rows = conn.execute(
            """
            SELECT id, order_id, sku, amount, shipping_refunded, reason_type, status, payout_type,
                   policy_version, policy_name, matched_rule_key, approval_gate_rule_key,
                   finalized_policy_version, finalized_policy_name, created_at
            FROM refunds ORDER BY id DESC
            """
        ).fetchall()
        conv_counts = {
            r["owner_id"]: r["cnt"]
            for r in conn.execute(
                "SELECT owner_id, COUNT(*) AS cnt FROM conversations WHERE owner_role = 'customer' GROUP BY owner_id"
            ).fetchall()
        }

        failed_turns = conn.execute(
            """
            SELECT COUNT(*) FROM messages m
            JOIN conversations cv ON cv.id = m.conversation_id
            WHERE cv.owner_role = 'customer' AND m.status = 'error'
            """
        ).fetchone()[0]

    items_by_order: dict[str, list[dict]] = {}
    for item in item_rows:
        items_by_order.setdefault(item["order_id"], []).append(
            {
                "sku": item["sku"],
                "name": item["name"],
                "list_price": float(item["list_price"]),
                "paid": float(item["paid"]),
                "final_sale": bool(item["final_sale"]),
            }
        )

    refunds_by_order: dict[str, list[dict]] = {}
    for ref in refund_rows:
        refunds_by_order.setdefault(ref["order_id"], []).append(
            {
                "id": ref["id"],
                "sku": ref["sku"],
                "amount": float(ref["amount"]),
                "shipping_refunded": float(ref["shipping_refunded"]),
                "reason_type": ref["reason_type"],
                "status": ref["status"],
                "payout_type": ref["payout_type"],
                "policy_version": ref["policy_version"],
                "policy_name": ref["policy_name"],
                "matched_rule_key": ref["matched_rule_key"],
                "approval_gate_rule_key": ref["approval_gate_rule_key"],
                "finalized_policy_version": ref["finalized_policy_version"],
                "finalized_policy_name": ref["finalized_policy_name"],
                "created_at": ref["created_at"],
            }
        )

    orders_by_status = {"processing": 0, "shipped": 0, "delivered": 0, "cancelled": 0}
    orders: list[dict] = []
    customer_stats: dict[str, dict] = {
        c["id"]: {
            "id": c["id"],
            "name": c["name"],
            "email": c["email"],
            "order_count": 0,
            "conversation_count": int(conv_counts.get(c["id"], 0)),
            "statuses": {"processing": 0, "shipped": 0, "delivered": 0, "cancelled": 0},
            "total_paid": 0.0,
            "completed_refunds": 0,
            "completed_refund_amount": 0.0,
            "pending_approvals": 0,
        }
        for c in customer_rows
    }

    pending_count = 0
    pending_amount = 0.0
    completed_count = 0
    completed_amount = 0.0

    for o in order_rows:
        st = o["status"]
        orders_by_status[st] = orders_by_status.get(st, 0) + 1
        o_items = items_by_order.get(o["id"], [])
        o_refunds = refunds_by_order.get(o["id"], [])
        o_paid = sum(i["paid"] for i in o_items)

        orders.append(
            {
                "id": o["id"],
                "customer_id": o["customer_id"],
                "customer_name": o["customer_name"],
                "customer_email": o["customer_email"],
                "status": st,
                "delivered_days_ago": o["delivered_days_ago"],
                "shipping_paid": float(o["shipping_paid"]),
                "shipping_refunded": float(o["shipping_refunded"]),
                "gift_message": o["gift_message"],
                "cancelled_policy_version": o["cancelled_policy_version"],
                "cancelled_policy_name": o["cancelled_policy_name"],
                "cancelled_rule_key": o["cancelled_rule_key"],
                "items": o_items,
                "refunds": o_refunds,
            }
        )

        cs = customer_stats.get(o["customer_id"])
        if cs:
            cs["order_count"] += 1
            cs["statuses"][st] = cs["statuses"].get(st, 0) + 1
            cs["total_paid"] = round(cs["total_paid"] + o_paid, 2)
            for r in o_refunds:
                if r["status"] == "completed":
                    cs["completed_refunds"] += 1
                    cs["completed_refund_amount"] = round(cs["completed_refund_amount"] + r["amount"], 2)
                    completed_count += 1
                    completed_amount = round(completed_amount + r["amount"], 2)
                elif r["status"] == "pending_approval":
                    cs["pending_approvals"] += 1
                    pending_count += 1
                    pending_amount = round(pending_amount + r["amount"], 2)

    return {
        "summary": {
            "total_customers": len(customer_rows),
            "total_orders": len(orders),
            "orders_by_status": orders_by_status,
            "pending_approvals_count": pending_count,
            "pending_approvals_amount": pending_amount,
            "completed_refunds_count": completed_count,
            "completed_refunds_amount": completed_amount,
            "total_customer_conversations": sum(conv_counts.values()),
            "failed_chat_turns": int(failed_turns),
        },
        "customers": list(customer_stats.values()),
        "orders": orders,
    }


@router.get("/chats")
def admin_list_customer_chats(
    customer_id: str | None = None,
    admin: SessionIdentity = Depends(require_admin),
):
    """List customer conversations with message counts, previews, and customer order status summary."""
    with get_db() as conn:
        query = """
            SELECT cv.id, cv.owner_id AS customer_id, cv.title, cv.created_at,
                   c.name AS customer_name, c.email AS customer_email,
                   (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = cv.id) AS message_count,
                   (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = cv.id AND m.status = 'error') AS error_count,
                   (SELECT m.content FROM messages m WHERE m.conversation_id = cv.id ORDER BY m.id DESC LIMIT 1) AS last_message,
                   (SELECT m.role FROM messages m WHERE m.conversation_id = cv.id ORDER BY m.id DESC LIMIT 1) AS last_role,
                   (SELECT m.status FROM messages m WHERE m.conversation_id = cv.id ORDER BY m.id DESC LIMIT 1) AS last_status,
                   (SELECT m.created_at FROM messages m WHERE m.conversation_id = cv.id ORDER BY m.id DESC LIMIT 1) AS last_message_at
            FROM conversations cv
            JOIN customers c ON c.id = cv.owner_id
            WHERE cv.owner_role = 'customer'
        """
        params: tuple = ()
        if customer_id:
            query += " AND cv.owner_id = ?"
            params = (customer_id,)
        query += " ORDER BY COALESCE(last_message_at, cv.created_at) DESC, cv.id DESC"

        rows = conn.execute(query, params).fetchall()
        customers = [
            dict(r)
            for r in conn.execute("SELECT id, name, email FROM customers ORDER BY id").fetchall()
        ]

    chats = [dict(r) for r in rows]
    return {"chats": chats, "customers": customers}


@router.get("/chats/{conversation_id}")
def admin_get_customer_chat_detail(
    conversation_id: int,
    admin: SessionIdentity = Depends(require_admin),
):
    """Return full transcript, agent traces, and order status overview for one customer conversation."""
    with get_db() as conn:
        conv = conn.execute(
            """
            SELECT cv.id, cv.owner_id AS customer_id, cv.title, cv.created_at,
                   c.name AS customer_name, c.email AS customer_email
            FROM conversations cv
            JOIN customers c ON c.id = cv.owner_id
            WHERE cv.id = ? AND cv.owner_role = 'customer'
            """,
            (conversation_id,),
        ).fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="Customer conversation not found.")

        messages = load_conversation_messages(conn, conversation_id)

    orders = list_my_orders(SupportToolContext(customer_id=conv["customer_id"]))["orders"]
    return {
        "conversation": dict(conv),
        "messages": messages,
        "orders": orders,
    }


@router.get("/evals/options")
def admin_eval_options(admin: SessionIdentity = Depends(require_admin)):
    """Return selectable eval suites, policy versions, and customer chats for replay."""
    with get_db() as conn:
        versions = list_policy_versions(conn)
        chats = [
            dict(r)
            for r in conn.execute(
                """
                SELECT cv.id, cv.owner_id AS customer_id, c.name AS customer_name,
                       (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = cv.id) AS message_count,
                       (SELECT m.content FROM messages m WHERE m.conversation_id = cv.id AND m.role = 'user' ORDER BY m.id LIMIT 1) AS first_prompt
                FROM conversations cv
                JOIN customers c ON c.id = cv.owner_id
                WHERE cv.owner_role = 'customer'
                ORDER BY cv.id DESC
                """
            ).fetchall()
        ]
    return {
        "suites": list_available_suites(),
        "versions": versions,
        "chats": chats,
    }


@router.post("/evals/run")
async def admin_run_evals(
    payload: EvalRunRequest,
    admin: SessionIdentity = Depends(require_admin),
):
    """Execute deterministic or E2E policy evals in an isolated sandbox and persist the report."""
    try:
        report = await run_evals(payload, triggered_by=admin.email)
    except (ValueError, LLMConfigurationError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Eval execution error: {exc}") from exc
    return report.model_dump()


@router.get("/evals/runs")
def admin_list_eval_runs(admin: SessionIdentity = Depends(require_admin)):
    """List recent saved eval runs."""
    with get_db() as conn:
        runs = list_eval_runs(conn)
    return {"runs": runs}


@router.get("/evals/runs/{run_id}")
def admin_get_eval_run(
    run_id: int,
    admin: SessionIdentity = Depends(require_admin),
):
    """Return full persisted EvalReport for one run."""
    with get_db() as conn:
        report = get_eval_run(conn, run_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Eval run not found.")
    return report.model_dump()


@router.get("/evals/runs/{run_id}/export")
def admin_export_eval_run(
    run_id: int,
    format: Literal["json", "markdown"] = "markdown",
    admin: SessionIdentity = Depends(require_admin),
):
    """Download a persisted EvalReport in Markdown or JSON format."""
    with get_db() as conn:
        report = get_eval_run(conn, run_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Eval run not found.")

    if format == "json":
        return Response(
            content=report.model_dump_json(indent=2),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="eval_run_{run_id}.json"'},
        )
    return Response(
        content=format_report_markdown(report),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="eval_run_{run_id}.md"'},
    )
