"""Admin Policy Builder Agent built on BaseAgentHarness."""

from pathlib import Path

from app.agent.base_harness import BaseAgentHarness, HarnessResult
from app.agent.policy_tools import PolicyToolContext, get_policy_builder_tools
from app.llm.base import BaseLLMProvider, LLMMessage
from app.policy.models import ALLOWED_FIELDS, ALLOWED_OPERATORS


_SCHEMA_GUIDE = f"""
Structured Policy Schema Reference:
- action_scope values:
  1. "cancel": evaluated for order cancellation requests.
  2. "refund_eligibility": evaluated in ascending priority order (first match wins) for refund requests.
  3. "refund_approval_gate": evaluated AFTER an eligible refund amount is calculated (use field "refund_amount" with op "gt_setting" value "auto_refund_max_amount" or explicit numeric comparison).
- Allowed condition fields: {sorted(ALLOWED_FIELDS)}
- Allowed condition operators: {sorted(ALLOWED_OPERATORS)}
- Outcome fields:
  - decision: "allow" | "deny" | "require_approval"
  - include_shipping: boolean (default false)
  - amount_source: "paid" | "list_price" (default "paid")
  - refund_percent: number > 0 and <= 100 (default 100.0)
  - reason: clear explanation string
- Important: Always preserve safety guardrails (status checks, duplicate refund checks if appropriate) unless the admin explicitly asks to change them.
""".strip()


class PolicyBuilderAgent:
    """Creates and updates persisted store policies from uploaded docs or admin chat."""

    def __init__(self, db_path: Path | None = None, base_config_path: Path | None = None) -> None:
        self.db_path = db_path
        self.harness = BaseAgentHarness(base_config_path=base_config_path)
        self.tools = get_policy_builder_tools()

    def build_system_prompt(self) -> str:
        preamble = self.harness.config["policy_builder_preamble"]
        return f"{preamble}\n\n{_SCHEMA_GUIDE}"

    async def chat(
        self,
        provider: BaseLLMProvider,
        admin_id: str,
        history: list[LLMMessage],
    ) -> HarnessResult:
        """Process an admin policy-authoring chat turn."""
        ctx = PolicyToolContext(
            admin_id=admin_id,
            db_path=self.db_path,
            default_source_type="admin_chat",
        )
        return await self.harness.run(
            provider=provider,
            system_prompt=self.build_system_prompt(),
            messages=history,
            tools=self.tools,
            context=ctx,
        )

    async def build_from_document(
        self,
        provider: BaseLLMProvider,
        admin_id: str,
        document_name: str,
        document_text: str,
        activate: bool = True,
    ) -> HarnessResult:
        """Parse an uploaded policy document into structured SQLite rules via save_full_policy."""
        ctx = PolicyToolContext(
            admin_id=admin_id,
            db_path=self.db_path,
            default_source_type="doc_upload",
        )
        prompt_msg = LLMMessage(
            role="user",
            content=(
                f"Please parse the following uploaded refund policy document ('{document_name}') into a complete, "
                f"valid PolicySettings + ordered PolicyRule list, and persist it using `save_full_policy` "
                f"(set raw_document to the exact uploaded document text, and activate={activate}).\n\n"
                f"Document Content:\n```\n{document_text}\n```"
            ),
        )
        return await self.harness.run(
            provider=provider,
            system_prompt=self.build_system_prompt(),
            messages=[prompt_msg],
            tools=self.tools,
            context=ctx,
        )
