"""Factory resolving the configured LLM provider directly from .env settings."""

from app.config import get_settings
from app.llm.base import BaseLLMProvider, LLMConfigurationError
from app.llm.gemini_provider import GeminiProvider
from app.llm.grok_provider import GrokProvider


def get_llm_provider(provider_override: str | None = None) -> BaseLLMProvider:
    """Instantiate the configured LLM provider using .env settings."""
    settings = get_settings()
    selected = (provider_override or settings.llm_provider).strip().lower()

    if selected == "gemini":
        return GeminiProvider(
            api_key=settings.gemini_api_key,
            model_name=settings.gemini_model,
        )
    if selected == "grok":
        return GrokProvider(
            api_key=settings.grok_api_key,
            model_name=settings.grok_model,
            base_url=settings.grok_base_url,
        )
    raise LLMConfigurationError(
        f"Unsupported LLM_PROVIDER '{selected}'. Expected 'gemini' or 'grok'."
    )


def get_provider_summary() -> dict[str, str]:
    """Return active provider and model name from .env for display in UI."""
    settings = get_settings()
    provider = settings.llm_provider.strip().lower()
    model = settings.gemini_model if provider == "gemini" else settings.grok_model
    return {"provider": provider, "model": model}
