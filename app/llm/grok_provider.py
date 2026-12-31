"""xAI Grok provider using the OpenAI-compatible chat completions REST API."""

import json
import uuid

import httpx

from app.llm.base import (
    BaseLLMProvider,
    LLMConfigurationError,
    LLMMessage,
    LLMResponse,
    ToolCall,
    ToolSpec,
)


class GrokProvider(BaseLLMProvider):
    """Swappable LLM provider calling xAI Grok over httpx."""

    provider_name = "grok"

    def __init__(
        self,
        api_key: str,
        model_name: str,
        base_url: str = "https://api.x.ai/v1",
    ) -> None:
        if not api_key.strip():
            raise LLMConfigurationError(
                "GROK_API_KEY is not configured in .env. Set GROK_API_KEY or switch LLM_PROVIDER=gemini."
            )
        self.api_key = api_key
        self.model_name = model_name
        self.base_url = base_url.rstrip("/")

    @staticmethod
    def _to_openai_tools(tools: list[ToolSpec] | None) -> list[dict] | None:
        if not tools:
            return None
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in tools
        ]

    @staticmethod
    def _to_openai_messages(system_prompt: str, messages: list[LLMMessage]) -> list[dict]:
        payload: list[dict] = [{"role": "system", "content": system_prompt}]
        for msg in messages:
            if msg.role == "user":
                payload.append({"role": "user", "content": msg.content})
            elif msg.role == "assistant":
                entry: dict = {"role": "assistant", "content": msg.content or None}
                if msg.tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments),
                            },
                        }
                        for tc in msg.tool_calls
                    ]
                payload.append(entry)
            elif msg.role == "tool":
                payload.append(
                    {
                        "role": "tool",
                        "tool_call_id": msg.tool_call_id or f"call_{uuid.uuid4().hex[:8]}",
                        "content": msg.content,
                    }
                )
        return payload

    async def generate(
        self,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolSpec] | None = None,
        temperature: float = 0.1,
    ) -> LLMResponse:
        body: dict = {
            "model": self.model_name,
            "messages": self._to_openai_messages(system_prompt, messages),
            "temperature": temperature,
        }
        openai_tools = self._to_openai_tools(tools)
        if openai_tools:
            body["tools"] = openai_tools
            body["tool_choice"] = "auto"

        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
            )
            resp.raise_for_status()
            data = resp.json()

        choice_msg = data["choices"][0]["message"]
        text = (choice_msg.get("content") or "").strip()
        tool_calls: list[ToolCall] = []

        for tc in choice_msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError:
                parsed_args = {}
            tool_calls.append(
                ToolCall(
                    id=tc.get("id") or f"grok_{uuid.uuid4().hex[:10]}",
                    name=fn.get("name", ""),
                    arguments=parsed_args if isinstance(parsed_args, dict) else {},
                )
            )

        return LLMResponse(
            text=text,
            tool_calls=tool_calls,
            provider=self.provider_name,
            model=self.model_name,
        )
