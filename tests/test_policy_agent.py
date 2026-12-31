"""Tests for PolicyBuilderAgent creating and updating policies via doc upload and chat."""

from pathlib import Path

import pytest

from app.agent.policy_agent import PolicyBuilderAgent
from app.db.database import get_db
from app.llm.base import BaseLLMProvider, LLMMessage, LLMResponse, ToolCall, ToolSpec
from app.policy.store import get_active_policy


class ScriptedPolicyLLM(BaseLLMProvider):
    """Deterministic mock LLM returning pre-scripted tool calls."""

    provider_name = "mock"
    model_name = "mock-policy-model"

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)

    async def generate(
        self,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolSpec] | None = None,
        temperature: float = 0.1,
    ) -> LLMResponse:
        return self._responses.pop(0)


@pytest.mark.asyncio
async def test_policy_builder_from_uploaded_document(temp_db: Path):
    mock_provider = ScriptedPolicyLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_1",
                        name="save_full_policy",
                        arguments={
                            "name": "Festive 45-Day Policy",
                            "raw_document": "# Festive Policy\n1. Returns accepted within 45 days.",
                            "settings": {"currency": "INR", "auto_refund_max_amount": 8000.0},
                            "rules": [
                                {
                                    "rule_key": "festive_45d",
                                    "name": "45-day return window",
                                    "action_scope": "refund_eligibility",
                                    "priority": 10,
                                    "enabled": True,
                                    "conditions": [
                                        {"field": "order.status", "op": "eq", "value": "delivered"},
                                        {"field": "order.delivered_days_ago", "op": "lte", "value": 45},
                                    ],
                                    "outcome": {
                                        "decision": "allow",
                                        "include_shipping": False,
                                        "amount_source": "paid",
                                        "refund_percent": 100.0,
                                        "reason": "Eligible under Festive 45-Day Policy.",
                                    },
                                }
                            ],
                            "activate": True,
                        },
                    )
                ]
            ),
            LLMResponse(text="Saved and activated Festive 45-Day Policy as version 2."),
        ]
    )

    agent = PolicyBuilderAgent(db_path=temp_db)
    result = await agent.build_from_document(
        provider=mock_provider,
        admin_id="admin@tamarindhome.local",
        document_name="festive.md",
        document_text="# Festive Policy\n1. Returns accepted within 45 days.",
    )

    assert "version 2" in result.reply_text
    assert len(result.traces) == 1
    assert result.traces[0].tool_name == "save_full_policy"

    with get_db(temp_db) as conn:
        active = get_active_policy(conn)
        assert active is not None
        assert active.version_number == 2
        assert active.settings.auto_refund_max_amount == 8000.0
        assert active.rules[0].rule_key == "festive_45d"


@pytest.mark.asyncio
async def test_policy_builder_via_admin_chat(temp_db: Path):
    mock_provider = ScriptedPolicyLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_settings",
                        name="update_policy_settings",
                        arguments={"auto_refund_max_amount": 9500.0, "activate": True},
                    )
                ]
            ),
            LLMResponse(text="Updated auto-refund threshold to ₹9,500."),
        ]
    )

    agent = PolicyBuilderAgent(db_path=temp_db)
    result = await agent.chat(
        provider=mock_provider,
        admin_id="admin@tamarindhome.local",
        history=[LLMMessage(role="user", content="Raise the approval limit to 9500.")],
    )

    assert "9,500" in result.reply_text
    with get_db(temp_db) as conn:
        active = get_active_policy(conn)
        assert active is not None
        assert active.settings.auto_refund_max_amount == 9500.0
