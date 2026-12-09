"""One way to call the competitor model, shared by the competitor workflow's
newer modules (discovery, accounts, website profile, cultural analysis).

Routes every call through `config.COMPETITOR_LLM_*` - the
COMPETITOR_ANALYSIS_LLM_PROVIDER override, else the app-wide provider - the
same way document_analysis.py and competitor_analysis.py do, so the
competitor provider setting applies to the whole workflow. Looked up through
the `llm_client` module at call time so tests can stub
`llm_client.chat_completion`.
"""

from __future__ import annotations

import json

import config


def strip_fences(text: str) -> str:
    text = str(text or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1] if "\n" in text else text
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def chat(messages: list[dict], *, temperature: float = 0.1, max_tokens: int = 4000,
         timeout: float | None = None, json_mode: bool = False) -> str:
    import llm_client

    return llm_client.chat_completion(
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        json_mode=json_mode,
        model=config.COMPETITOR_LLM_CHAT_MODEL,
        api_key=config.COMPETITOR_LLM_API_KEY,
        base_url=config.COMPETITOR_LLM_CHAT_BASE_URL,
        api_style=config.COMPETITOR_LLM_API_STYLE,
        reasoning_effort=config.COMPETITOR_LLM_REASONING_EFFORT,
        api_key_env_name=config.COMPETITOR_LLM_API_KEY_ENV_NAME,
    )


def chat_json(messages: list[dict], **kwargs):
    """The reply parsed as JSON. Raises llm_client.LLMError / ValueError."""
    return json.loads(strip_fences(chat(messages, **kwargs)))


def model_name() -> str:
    return config.COMPETITOR_LLM_CHAT_MODEL or config.LLM_CHAT_MODEL
