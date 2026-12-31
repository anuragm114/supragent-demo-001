"""Abstract base class and normalized message/tool types for LLM providers."""

from abc import ABC, abstractmethod
from typing import Any, Literal

from pydantic import BaseModel, Field


class ToolSpec(BaseModel):
    """Provider-agnostic tool/function schema definition."""

    name: str
    description: str
    parameters: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}, "required": []}
    )


class ToolCall(BaseModel):
    """Normalized tool invocation emitted by an LLM."""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    thought_signature: str | None = None


class LLMMessage(BaseModel):
    """Normalized conversation message exchanged with any LLM provider."""

    role: Literal["user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    tool_name: str | None = None
    provider_parts: list[dict[str, Any]] = Field(default_factory=list)


class LLMResponse(BaseModel):
    """Normalized output from a provider generation call."""

    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    raw_assistant_parts: list[dict[str, Any]] = Field(default_factory=list)
    provider: str = ""
    model: str = ""


class LLMConfigurationError(RuntimeError):
    """Raised when the configured LLM provider is missing credentials or invalid."""


class BaseLLMProvider(ABC):
    """Interface implemented by every swappable LLM provider (Gemini, Grok, mock)."""

    provider_name: str
    model_name: str

    @abstractmethod
    async def generate(
        self,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolSpec] | None = None,
        temperature: float = 0.1,
    ) -> LLMResponse:
        """Generate a single assistant turn (text and/or tool calls)."""
