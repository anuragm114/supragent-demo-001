"""Tests for BaseAgentHarness and SupportAgent tool execution loop."""

from pathlib import Path

import pytest

from app.agent.support_agent import SupportAgent
from app.llm.base import BaseLLMProvider, LLMMessage, LLMResponse, ToolCall, ToolSpec


class MockSupportLLM(BaseLLMProvider):
    """Simulates multi-step tool calling for SupportAgent."""

    provider_name = "mock"
    model_name = "mock-support"

    def __init__(self) -> None:
        self.calls = 0

    async def generate(
        self,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolSpec] | None = None,
        temperature: float = 0.1,
    ) -> LLMResponse:
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="tc_1",
                        name="check_refund_eligibility",
                        arguments={
                            "order_id": "TH-1001",
                            "sku": "THROW-LIN",
                            "reason_type": "standard",
                        },
                    )
                ]
            )
        if self.calls == 2:
            return LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="tc_2",
                        name="submit_refund",
                        arguments={
                            "order_id": "TH-1001",
                            "sku": "THROW-LIN",
                            "reason_type": "standard",
                        },
                    )
                ]
            )
        return LLMResponse(
            text="Your refund of ₹2,400 for Linen Throw (TH-1001) has been processed."
        )


@pytest.mark.asyncio
async def test_support_agent_harness_executes_tools_and_records_traces(temp_db: Path):
    agent = SupportAgent(db_path=temp_db)
    provider = MockSupportLLM()
    result = await agent.reply(
        provider=provider,
        customer_id="CU-1",
        customer_name="Meera Pillai",
        history=[LLMMessage(role="user", content="Please refund TH-1001.")],
    )

    assert "2,400" in result.reply_text
    assert [t.tool_name for t in result.traces] == [
        "check_refund_eligibility",
        "submit_refund",
    ]
    assert result.traces[1].tool_result["committed"] is True
    assert result.traces[1].tool_result["total_refund"] == 2400.0
