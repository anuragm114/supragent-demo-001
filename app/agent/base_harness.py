"""Base agent harness loaded from base config and shared across agents."""

from collections.abc import Callable
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

from app.llm.base import BaseLLMProvider, LLMMessage, ToolSpec
from app.policy.store import load_harness_config


@dataclass(frozen=True)
class ToolDefinition:
    """Pairs a provider-facing ToolSpec with a local Python handler."""

    spec: ToolSpec
    handler: Callable[..., Any]


@dataclass
class ToolTrace:
    """Recorded tool execution trace step for observability."""

    step_index: int
    tool_name: str
    tool_args: dict[str, Any]
    tool_result: Any


@dataclass
class HarnessResult:
    """Final output and trace metadata from one BaseAgentHarness run."""

    reply_text: str
    traces: list[ToolTrace] = field(default_factory=list)
    provider: str = ""
    model: str = ""


class BaseAgentHarness:
    """Reusable minimalist tool-calling loop configured from base policy_config.yaml."""

    def __init__(
        self,
        max_tool_steps: int | None = None,
        temperature: float | None = None,
        base_config_path: Path | None = None,
    ) -> None:
        cfg = load_harness_config(base_config_path)
        self.max_tool_steps = (
            max_tool_steps if max_tool_steps is not None else cfg["max_tool_steps"]
        )
        self.temperature = (
            temperature if temperature is not None else cfg["temperature"]
        )
        self.config = cfg

    async def run(
        self,
        provider: BaseLLMProvider,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolDefinition],
        context: Any,
    ) -> HarnessResult:
        """Run the bounded tool-calling loop and return final response plus traces."""
        working_messages = list(messages)
        tool_map = {t.spec.name: t.handler for t in tools}
        specs = [t.spec for t in tools]
        traces: list[ToolTrace] = []

        for step in range(self.max_tool_steps):
            response = await provider.generate(
                system_prompt=system_prompt,
                messages=working_messages,
                tools=specs,
                temperature=self.temperature,
            )

            if not response.tool_calls:
                return HarnessResult(
                    reply_text=response.text or "I could not generate a response.",
                    traces=traces,
                    provider=response.provider or provider.provider_name,
                    model=response.model or provider.model_name,
                )

            working_messages.append(
                LLMMessage(
                    role="assistant",
                    content=response.text,
                    tool_calls=response.tool_calls,
                    provider_parts=response.raw_assistant_parts,
                )
            )

            for tc in response.tool_calls:
                handler = tool_map.get(tc.name)
                if handler is None:
                    result: Any = {"error": f"Unknown tool '{tc.name}'."}
                else:
                    try:
                        result = handler(context, **tc.arguments)
                    except Exception as exc:
                        result = {"error": f"Tool '{tc.name}' failed: {exc}"}

                traces.append(
                    ToolTrace(
                        step_index=step + 1,
                        tool_name=tc.name,
                        tool_args=tc.arguments,
                        tool_result=result,
                    )
                )

                serialized = (
                    result if isinstance(result, str) else json.dumps(result, default=str)
                )
                working_messages.append(
                    LLMMessage(
                        role="tool",
                        content=serialized,
                        tool_call_id=tc.id,
                        tool_name=tc.name,
                    )
                )

        # Final synthesis turn with tools disabled if max_tool_steps reached
        final_resp = await provider.generate(
            system_prompt=system_prompt,
            messages=working_messages,
            tools=[],
            temperature=self.temperature,
        )
        return HarnessResult(
            reply_text=final_resp.text or "Reached maximum tool steps without a final answer.",
            traces=traces,
            provider=final_resp.provider or provider.provider_name,
            model=final_resp.model or provider.model_name,
        )
