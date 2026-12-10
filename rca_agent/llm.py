"""LLM factory: one OpenAI-compatible client covers OpenAI, DeepSeek, Gemini,
GLM and Ollama. Empty provider => None => deterministic heuristic brain."""

from __future__ import annotations

import logging

from rca_agent.config import Settings

logger = logging.getLogger(__name__)

PROVIDER_DEFAULTS = {
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini"),
    "deepseek": ("https://api.deepseek.com/v1", "deepseek-chat"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "gemini-2.0-flash"),
    "glm": ("https://open.bigmodel.cn/api/paas/v4/", "glm-4-flash"),
    "ollama": ("http://localhost:11434/v1", "llama3.1"),
}


def make_chat_model(settings: Settings):
    """Return a langchain ChatOpenAI wired to the configured provider, or None
    when no provider is configured (heuristic dry-run mode)."""
    provider = settings.llm_provider
    if not provider or provider == "none":
        return None
    if provider not in PROVIDER_DEFAULTS:
        raise ValueError(
            f"Unknown LLM_PROVIDER '{provider}'. "
            f"Choose one of: {', '.join(PROVIDER_DEFAULTS)} (or leave empty for heuristic mode)."
        )
    base_url, default_model = PROVIDER_DEFAULTS[provider]
    model_name = settings.llm_model or default_model
    try:
        from langchain_openai import ChatOpenAI
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "LLM_PROVIDER is set but langchain-openai is not installed. Run: pip install langchain-openai"
        ) from exc

    api_key = settings.llm_api_key or "not-needed"  # ollama needs a non-empty placeholder
    kwargs = dict(model=model_name, temperature=settings.llm_temperature, api_key=api_key)
    url = settings.llm_base_url or base_url
    if url:
        kwargs["base_url"] = url
    logger.info("LLM brain: provider=%s model=%s", provider, model_name)
    return ChatOpenAI(**kwargs)
