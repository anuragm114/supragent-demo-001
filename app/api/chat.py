"""Customer-isolated chat endpoints."""

import json
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.agent.support_agent import SupportAgent
from app.agent.support_tools import SupportToolContext, list_my_orders
from app.auth.session import SessionIdentity, require_customer
from app.db.database import get_db
from app.llm.base import LLMConfigurationError, LLMMessage
from app.llm.factory import get_llm_provider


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


def load_conversation_messages(conn: sqlite3.Connection, conversation_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, role, content, provider, created_at
        FROM messages
        WHERE conversation_id = ?
        ORDER BY id
        """,
        (conversation_id,),
    ).fetchall()

    results: list[dict] = []
    for row in rows:
        traces = conn.execute(
            """
            SELECT step_index, tool_name, tool_args_json, tool_result_json
            FROM agent_traces
            WHERE message_id = ?
            ORDER BY id
            """,
            (row["id"],),
        ).fetchall()
        results.append(
            {
                "id": row["id"],
                "role": row["role"],
                "content": row["content"],
                "provider": row["provider"],
                "created_at": row["created_at"],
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
    """Fetch messages and traces for a conversation owned by the logged-in customer."""
    with get_db() as conn:
        conv_id = _get_or_create_customer_conversation(conn, customer.actor_id, conversation_id)
        messages = load_conversation_messages(conn, conv_id)
    return {"conversation_id": conv_id, "messages": messages}


@router.post("/chat")
async def send_chat_message(
    payload: ChatRequest,
    customer: SessionIdentity = Depends(require_customer),
):
    """Send a customer message to the SupportAgent and persist reply + traces."""
    try:
        provider = get_llm_provider()
    except LLMConfigurationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with get_db() as conn:
        conv_id = _get_or_create_customer_conversation(conn, customer.actor_id, payload.conversation_id)
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content, provider) VALUES (?, 'user', ?, '')",
            (conv_id, payload.message.strip()),
        )
        history_rows = conn.execute(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id",
            (conv_id,),
        ).fetchall()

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
        raise HTTPException(status_code=502, detail=f"LLM provider error: {exc}") from exc

    with get_db() as conn:
        msg_cur = conn.execute(
            "INSERT INTO messages (conversation_id, role, content, provider) VALUES (?, 'assistant', ?, ?)",
            (conv_id, result.reply_text, f"{result.provider}:{result.model}"),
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
        "traces": [
            {
                "step_index": tr.step_index,
                "tool_name": tr.tool_name,
                "tool_args": tr.tool_args,
                "tool_result": tr.tool_result,
            }
            for tr in result.traces
        ],
        "orders": updated_orders,
    }
