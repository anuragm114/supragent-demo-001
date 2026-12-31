"""Admin Policy Builder Agent with clause decomposition and capability gap reporting."""

from pathlib import Path

from app.agent.base_harness import BaseAgentHarness, HarnessResult
from app.agent.policy_tools import PolicyToolContext, get_policy_builder_tools
from app.llm.base import BaseLLMProvider, LLMMessage
from app.policy.capabilities import ALLOWED_DECISIONS, ALLOWED_FIELDS, ALLOWED_OPERATORS


_SCHEMA_GUIDE = f"""
Structured Policy Schema & Authoring Pipeline:
1. Decompose policy documents or admin instructions into atomic clauses (`clauses` array):
   - Each clause: {{clause_index, title, source_text, intent, status ("implementable" | "partial_fallback" | "unimplementable"), linked_rule_keys, gap_details}}
2. Check capability support using `search_capabilities` (and `check_clause_implementability` when unsure):
   - action_scope values: "cancel", "refund_eligibility", "refund_approval_gate"
   - Allowed condition fields: {sorted(ALLOWED_FIELDS)}
   - Allowed condition operators: {sorted(ALLOWED_OPERATORS)}
   - Allowed outcome decisions: {sorted(ALLOWED_DECISIONS)}
   - Outcome modifiers: include_shipping (bool), amount_source ("paid" | "list_price"), refund_percent (0..100), flat_deduction (>=0), reason (str)
   - PolicySettings supports dynamic reasons via allowed_reasons (list[str]) and reason_aliases (dict[str, str]).
3. Capability Gap Detection:
   - NEVER silently drop an unsupported requirement or invent fake field names.
   - If any clause requires a missing field, operator, outcome/tool (e.g. customer.tier, photo evidence, product exchange, live carrier tracking), call `search_extension_recipes` and record it in BOTH `clauses` (status="unimplementable") AND `gap_report`:
     {{
       "has_blocking_gaps": true,
       "summary": "Clear summary of what was implemented vs what needs extension.",
       "gaps": [{{
         "clause_title": "...",
         "source_text": "...",
         "gap_category": "missing_field | missing_operator | missing_outcome | missing_tool | missing_data_source | ambiguous_rule",
         "missing_primitives": ["..."],
         "impact": "...",
         "recommended_extension": "Exact schema/capabilities/vector-tool/support-tool changes needed."
       }}]
     }}
4. Persist with `save_full_policy`:
   - When `gap_report.has_blocking_gaps` is true, `save_full_policy` automatically saves the policy as an inactive draft so the live policy stays safe, and you MUST clearly explain to the admin which clauses were compiled, which could not be implemented, and what exact extensions are needed.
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
        """Parse an uploaded policy document, detect capability gaps, and persist rules or draft."""
        ctx = PolicyToolContext(
            admin_id=admin_id,
            db_path=self.db_path,
            default_source_type="doc_upload",
        )
        prompt_msg = LLMMessage(
            role="user",
            content=(
                f"Analyze the uploaded refund policy document ('{document_name}') using the 3-stage pipeline:\n"
                f"1) Decompose it into atomic `clauses`.\n"
                f"2) Verify each clause against supported capabilities (`search_capabilities`). For any unsupported clause, call `search_extension_recipes` to document exact missing primitives and extension steps.\n"
                f"3) Persist with `save_full_policy` (raw_document=exact document text, clauses=..., gap_report=..., activate={activate}).\n"
                f"4) In your final answer, clearly report compiled rules AND any unimplementable clauses with what needs to be extended.\n\n"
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
