"""Customer Support Agent built on BaseAgentHarness."""

from pathlib import Path

from app.agent.base_harness import BaseAgentHarness, HarnessResult
from app.agent.support_tools import SupportToolContext, get_support_tools
from app.db.database import get_db
from app.llm.base import BaseLLMProvider, LLMMessage
from app.policy.store import ensure_base_policy_loaded, get_active_policy


class SupportAgent:
    """Handles customer order, refund, and cancellation conversations."""

    def __init__(self, db_path: Path | None = None, base_config_path: Path | None = None) -> None:
        self.db_path = db_path
        self.harness = BaseAgentHarness(base_config_path=base_config_path)
        self.tools = get_support_tools()

    def build_system_prompt(self, customer_name: str, customer_id: str) -> str:
        """Assemble system prompt dynamically from base preamble and active SQLite policy."""
        with get_db(self.db_path) as conn:
            policy = get_active_policy(conn) or ensure_base_policy_loaded(conn)

        preamble = self.harness.config["support_preamble"]
        if policy is None:
            policy_section = (
                "No refund policy is currently configured. Politely inform the customer to contact an admin."
            )
        else:
            raw_doc = policy.raw_document.strip() or "(No raw policy document attached; use search_policy and evaluation tools.)"
            policy_section = (
                f"Active Policy: {policy.name} (Version {policy.version_number}, Currency: {policy.settings.currency}, "
                f"Auto-refund threshold: {policy.settings.auto_refund_max_amount})\n"
                f"Policy Summary:\n{raw_doc}"
            )

        return (
            f"{preamble}\n\n"
            f"Authenticated Customer: {customer_name} (ID: {customer_id})\n"
            f"Important: Only inspect or act on orders belonging to this authenticated customer.\n\n"
            f"{policy_section}"
        )

    async def reply(
        self,
        provider: BaseLLMProvider,
        customer_id: str,
        customer_name: str,
        history: list[LLMMessage],
    ) -> HarnessResult:
        """Generate an assistant reply for the authenticated customer."""
        system_prompt = self.build_system_prompt(customer_name=customer_name, customer_id=customer_id)
        ctx = SupportToolContext(customer_id=customer_id, db_path=self.db_path)
        return await self.harness.run(
            provider=provider,
            system_prompt=system_prompt,
            messages=history,
            tools=self.tools,
            context=ctx,
        )
