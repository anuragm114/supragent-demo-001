"""Tests for PolicyBuilderAgent clause decomposition and capability gap detection."""

from pathlib import Path

import pytest

from app.agent.policy_agent import PolicyBuilderAgent
from app.db.database import get_db
from app.llm.base import BaseLLMProvider, LLMMessage, LLMResponse, ToolCall, ToolSpec
from app.policy.store import get_active_policy, get_policy_by_version


class GapDetectingMockLLM(BaseLLMProvider):
    """Simulates PolicyBuilderAgent checking capabilities, extension recipes, and saving a draft with gaps."""

    provider_name = "mock"
    model_name = "mock-gap-detector"

    def __init__(self) -> None:
        self.step = 0

    async def generate(
        self,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolSpec] | None = None,
        temperature: float = 0.1,
    ) -> LLMResponse:
        self.step += 1
        if self.step == 1:
            return LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="search_capabilities",
                        arguments={"query": "VIP customer tier and photo proof evidence"},
                    ),
                    ToolCall(
                        id="c2",
                        name="search_extension_recipes",
                        arguments={"query": "vip tier photo proof upload"},
                    ),
                ]
            )
        if self.step == 2:
            return LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c3",
                        name="save_full_policy",
                        arguments={
                            "name": "VIP & Photo Policy",
                            "raw_document": (
                                "# VIP Policy\n"
                                "1. Standard returns allowed within 20 days.\n"
                                "2. VIP Gold customers get 60-day returns with photo proof."
                            ),
                            "settings": {"currency": "INR", "auto_refund_max_amount": 5000.0},
                            "rules": [
                                {
                                    "rule_key": "std_20d",
                                    "name": "20-day standard return",
                                    "action_scope": "refund_eligibility",
                                    "priority": 10,
                                    "enabled": True,
                                    "conditions": [
                                        {"field": "order.status", "op": "eq", "value": "delivered"},
                                        {"field": "order.delivered_days_ago", "op": "lte", "value": 20},
                                    ],
                                    "outcome": {
                                        "decision": "allow",
                                        "reason": "Eligible within 20 days.",
                                    },
                                }
                            ],
                            "clauses": [
                                {
                                    "clause_index": 1,
                                    "title": "Standard 20-day window",
                                    "source_text": "1. Standard returns allowed within 20 days.",
                                    "intent": "refund_eligibility",
                                    "status": "implementable",
                                    "linked_rule_keys": ["std_20d"],
                                },
                                {
                                    "clause_index": 2,
                                    "title": "VIP Gold & Photo Proof",
                                    "source_text": "2. VIP Gold customers get 60-day returns with photo proof.",
                                    "intent": "refund_eligibility",
                                    "status": "unimplementable",
                                    "linked_rule_keys": [],
                                    "gap_details": {"missing": ["customer.tier", "evidence.provided"]},
                                },
                            ],
                            "gap_report": {
                                "has_blocking_gaps": True,
                                "summary": "1 clause compiled; 1 clause requires customer.tier and photo evidence extensions.",
                                "gaps": [
                                    {
                                        "clause_title": "VIP Gold & Photo Proof",
                                        "source_text": "2. VIP Gold customers get 60-day returns with photo proof.",
                                        "gap_category": "missing_field",
                                        "missing_primitives": [
                                            "customer.tier",
                                            "evidence.provided / request_evidence tool",
                                        ],
                                        "impact": "Cannot distinguish VIP customers or verify uploaded photos.",
                                        "recommended_extension": "Add tier column to customers and attachment upload tool.",
                                    }
                                ],
                            },
                            "activate": True,
                        },
                    )
                ]
            )
        return LLMResponse(
            text="Saved as inactive draft v2 because VIP Gold tier and photo proof require schema/tool extensions."
        )


@pytest.mark.asyncio
async def test_policy_agent_holds_draft_and_reports_capability_gaps(temp_db: Path):
    agent = PolicyBuilderAgent(db_path=temp_db)
    provider = GapDetectingMockLLM()

    result = await agent.build_from_document(
        provider=provider,
        admin_id="admin@tamarindhome.local",
        document_name="vip_photo_policy.md",
        document_text="# VIP Policy\n1. Standard returns allowed within 20 days.\n2. VIP Gold customers get 60-day returns with photo proof.",
        activate=True,
    )

    assert "draft v2" in result.reply_text.lower()
    assert [t.tool_name for t in result.traces] == [
        "search_capabilities",
        "search_extension_recipes",
        "save_full_policy",
    ]
    assert result.traces[2].tool_result["held_as_draft_due_to_gaps"] is True

    with get_db(temp_db) as conn:
        # Live production policy remains v1!
        active = get_active_policy(conn)
        assert active is not None
        assert active.version_number == 1

        # Draft v2 is persisted with clauses, gap_report, and unsupported chunk tag
        draft = get_policy_by_version(conn, 2)
        assert draft is not None
        assert draft.is_active is False
        assert len(draft.clauses) == 2
        assert draft.clauses[1].status == "unimplementable"
        assert draft.gap_report is not None
        assert draft.gap_report.has_blocking_gaps is True
        assert "customer.tier" in draft.gap_report.gaps[0].missing_primitives

        chunk_row = conn.execute(
            "SELECT enforcement_status FROM policy_chunks WHERE version_id = ? AND title = ?",
            (draft.id, "VIP Gold & Photo Proof"),
        ).fetchone()
        assert chunk_row is not None
        assert chunk_row["enforcement_status"] == "unsupported"
