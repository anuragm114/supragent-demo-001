"""Google Gemini provider built on the official google-genai SDK."""

import base64
import json
import uuid

from google import genai
from google.genai import types

from app.llm.base import (
    BaseLLMProvider,
    LLMConfigurationError,
    LLMMessage,
    LLMResponse,
    ToolCall,
    ToolSpec,
)


class GeminiProvider(BaseLLMProvider):
    """Swappable LLM provider using Gemini via google-genai."""

    provider_name = "gemini"

    def __init__(self, api_key: str, model_name: str) -> None:
        if not api_key.strip():
            raise LLMConfigurationError(
                "GEMINI_API_KEY is not configured in .env. Set GEMINI_API_KEY or switch LLM_PROVIDER=grok."
            )
        self.model_name = model_name
        self._client = genai.Client(api_key=api_key)

    @staticmethod
    def _to_gemini_tools(tools: list[ToolSpec] | None) -> list[types.Tool] | None:
        if not tools:
            return None
        declarations = [
            types.FunctionDeclaration(
                name=t.name,
                description=t.description,
                parameters_json_schema=t.parameters,
            )
            for t in tools
        ]
        return [types.Tool(function_declarations=declarations)]

    @staticmethod
    def _to_gemini_contents(messages: list[LLMMessage]) -> list[types.Content]:
        contents: list[types.Content] = []
        pending_tool_parts: list[types.Part] = []

        def flush_tool_parts() -> None:
            if pending_tool_parts:
                contents.append(types.Content(role="user", parts=list(pending_tool_parts)))
                pending_tool_parts.clear()

        for msg in messages:
            if msg.role == "tool":
                try:
                    parsed = json.loads(msg.content) if msg.content else {}
                except json.JSONDecodeError:
                    parsed = {"result": msg.content}
                if not isinstance(parsed, dict):
                    parsed = {"result": parsed}
                pending_tool_parts.append(
                    types.Part.from_function_response(
                        name=msg.tool_name or "tool",
                        response=parsed,
                    )
                )
                continue

            flush_tool_parts()

            if msg.role == "user":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=msg.content)],
                    )
                )
            elif msg.role == "assistant":
                if msg.provider_parts:
                    parts = [types.Part.model_validate(p) for p in msg.provider_parts]
                else:
                    parts = []
                    if msg.content:
                        parts.append(types.Part.from_text(text=msg.content))
                    for tc in msg.tool_calls:
                        sig_bytes = (
                            base64.b64decode(tc.thought_signature)
                            if tc.thought_signature
                            else None
                        )
                        parts.append(
                            types.Part(
                                function_call=types.FunctionCall(
                                    name=tc.name,
                                    args=tc.arguments,
                                ),
                                thought_signature=sig_bytes,
                            )
                        )
                if parts:
                    contents.append(types.Content(role="model", parts=parts))

        flush_tool_parts()
        return contents

    async def generate(
        self,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolSpec] | None = None,
        temperature: float = 0.1,
    ) -> LLMResponse:
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=temperature,
            tools=self._to_gemini_tools(tools),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        response = await self._client.aio.models.generate_content(
            model=self.model_name,
            contents=self._to_gemini_contents(messages),
            config=config,
        )

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        raw_assistant_parts: list[dict] = []

        candidates = response.candidates or []
        if candidates and candidates[0].content and candidates[0].content.parts:
            for part in candidates[0].content.parts:
                raw_assistant_parts.append(part.model_dump(mode="json", exclude_none=True))
                if getattr(part, "thought", False):
                    continue
                if part.text:
                    text_parts.append(part.text)
                elif part.function_call:
                    fc = part.function_call
                    sig_bytes = getattr(part, "thought_signature", None)
                    sig_b64 = (
                        base64.b64encode(sig_bytes).decode("ascii")
                        if isinstance(sig_bytes, (bytes, bytearray))
                        else None
                    )
                    tool_calls.append(
                        ToolCall(
                            id=getattr(fc, "id", None) or f"gemini_{uuid.uuid4().hex[:10]}",
                            name=fc.name or "",
                            arguments=dict(fc.args or {}),
                            thought_signature=sig_b64,
                        )
                    )

        return LLMResponse(
            text="\n".join(text_parts).strip(),
            tool_calls=tool_calls,
            raw_assistant_parts=raw_assistant_parts,
            provider=self.provider_name,
            model=self.model_name,
        )
