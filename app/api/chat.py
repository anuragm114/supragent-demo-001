"""Customer-isolated chat endpoints."""

import json
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.agent.support_agent import SupportAgent
from app.agent.support_tools import SupportToolContext, list_my_orders
from app.auth.session import SessionIdentity, require_customer
from app.config import get_settings
from app.db.database import get_db
from app.llm.base import LLMConfigurationError, LLMMessage
from app.llm.factory import get_llm_provider
from app.policy.store import get_active_policy


router = APIRouter(prefix="/api", tags=["chat"])


class ChatRequest(BaseModel):
    """Incoming customer chat message payload."""

    message: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None


def _get_or_create_customer_conversation(
    conn: sqlite3.Connection,
    customer_id: str,
    conversation_id: int | None,
) -> int:
    if conversation_id is not None:
        row = conn.execute(
            """
            SELECT id FROM conversations
            WHERE id = ? AND owner_role = 'customer' AND owner_id = ?
            """,
            (conversation_id, customer_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Conversation not found for this customer.")
        return int(row["id"])

    existing = conn.execute(
        """
        SELECT id FROM conversations
        WHERE owner_role = 'customer' AND owner_id = ?
        ORDER BY id DESC LIMIT 1
        """,
        (customer_id,),
    ).fetchone()
    if existing:
        return int(existing["id"])

    cur = conn.execute(
        "INSERT INTO conversations (owner_role, owner_id, title) VALUES ('customer', ?, 'Support Chat')",
        (customer_id,),
    )
    return int(cur.lastrowid)


def load_conversation_messages(
    conn: sqlite3.Connection,
    conversation_id: int,
    include_traces: bool = True,
) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, role, content, provider, status, error_code, policy_version, policy_name, created_at
        FROM messages
        WHERE conversation_id = ?
        ORDER BY id
        """,
        (conversation_id,),
    ).fetchall()

    results: list[dict] = []
    for row in rows:
        item: dict = {
            "id": row["id"],
            "role": row["role"],
            "content": row["content"],
            "provider": row["provider"],
            "status": row["status"],
            "error_code": row["error_code"],
            "policy_version": row["policy_version"],
            "policy_name": row["policy_name"],
            "created_at": row["created_at"],
        }
        if include_traces:
            traces = conn.execute(
                """
                SELECT step_index, tool_name, tool_args_json, tool_result_json
                FROM agent_traces
                WHERE message_id = ?
                ORDER BY id
                """,
                (row["id"],),
            ).fetchall()
            item["traces"] = [
                {
                    "step_index": t["step_index"],
                    "tool_name": t["tool_name"],
                    "tool_args": json.loads(t["tool_args_json"]),
                    "tool_result": json.loads(t["tool_result_json"]),
                }
                for t in traces
            ]
        results.append(item)
    return results


@router.get("/conversations")
def list_conversations(customer: SessionIdentity = Depends(require_customer)):
    """List conversations belonging strictly to the logged-in customer."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, title, created_at
            FROM conversations
            WHERE owner_role = 'customer' AND owner_id = ?
            ORDER BY id DESC
            """,
            (customer.actor_id,),
        ).fetchall()
    return {"conversations": [dict(r) for r in rows]}


@router.post("/conversations/new")
def create_new_conversation(customer: SessionIdentity = Depends(require_customer)):
    """Start a fresh isolated conversation for the logged-in customer."""
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO conversations (owner_role, owner_id, title) VALUES ('customer', ?, 'Support Chat')",
            (customer.actor_id,),
        )
        conv_id = int(cur.lastrowid)
    return {"conversation_id": conv_id}


@router.get("/conversations/{conversation_id}/messages")
def get_conversation_messages(
    conversation_id: int,
    customer: SessionIdentity = Depends(require_customer),
):
    """Fetch messages for a conversation owned by the logged-in customer (tool traces hidden)."""
    with get_db() as conn:
        conv_id = _get_or_create_customer_conversation(conn, customer.actor_id, conversation_id)
        messages = load_conversation_messages(conn, conv_id, include_traces=False)
    return {"conversation_id": conv_id, "messages": messages}


@router.post("/chat")
async def send_chat_message(
    payload: ChatRequest,
    customer: SessionIdentity = Depends(require_customer),
):
    """Send a customer message to the SupportAgent, persisting both normal and failed turns."""
    with get_db() as conn:
        active_pol = get_active_policy(conn)
        active_ver = active_pol.version_number if active_pol else None
        active_name = active_pol.name if active_pol else ""
        conv_id = _get_or_create_customer_conversation(conn, customer.actor_id, payload.conversation_id)
        conn.execute(
            """
            INSERT INTO messages (conversation_id, role, content, provider, status, error_code, policy_version, policy_name)
            VALUES (?, 'user', ?, '', 'ok', '', ?, ?)
            """,
            (conv_id, payload.message.strip(), active_ver, active_name),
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
                INSERT INTO messages (conversation_id, role, content, provider, status, error_code, policy_version, policy_name)
                VALUES (?, 'assistant', ?, ?, 'error', 'missing_api_key', ?, ?)
                """,
                (conv_id, err_text, f"{settings.llm_provider}:unconfigured", active_ver, active_name),
            )
        return JSONResponse(
            status_code=400,
            content={"detail": err_text, "conversation_id": conv_id},
        )

    history = [LLMMessage(role=r["role"], content=r["content"]) for r in history_rows]
    agent = SupportAgent()

    try:
        result = await agent.reply(
            provider=provider,
            customer_id=customer.actor_id,
            customer_name=customer.name,
            history=history,
        )
    except Exception as exc:
        err_text = f"LLM provider error: {exc}"
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO messages (conversation_id, role, content, provider, status, error_code, policy_version, policy_name)
                VALUES (?, 'assistant', ?, ?, 'error', 'provider_error', ?, ?)
                """,
                (conv_id, err_text, f"{provider.provider_name}:{provider.model_name}", active_ver, active_name),
            )
        return JSONResponse(
            status_code=502,
            content={"detail": err_text, "conversation_id": conv_id},
        )

    with get_db() as conn:
        msg_cur = conn.execute(
            """
            INSERT INTO messages (conversation_id, role, content, provider, status, error_code, policy_version, policy_name)
            VALUES (?, 'assistant', ?, ?, 'ok', '', ?, ?)
            """,
            (conv_id, result.reply_text, f"{result.provider}:{result.model}", active_ver, active_name),
        )
        assistant_msg_id = int(msg_cur.lastrowid)
        for tr in result.traces:
            conn.execute(
                """
                INSERT INTO agent_traces (message_id, step_index, tool_name, tool_args_json, tool_result_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    assistant_msg_id,
                    tr.step_index,
                    tr.tool_name,
                    json.dumps(tr.tool_args, default=str),
                    json.dumps(tr.tool_result, default=str),
                ),
            )

    updated_orders = list_my_orders(SupportToolContext(customer_id=customer.actor_id))["orders"]
    return {
        "conversation_id": conv_id,
        "reply": result.reply_text,
        "provider": f"{result.provider}:{result.model}",
        "policy_version": active_ver,
        "policy_name": active_name,
        "orders": updated_orders,
    }
