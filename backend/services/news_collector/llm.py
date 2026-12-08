"""The news collector's "worker" LLM: small JSON-in, JSON-out calls under a budget.

Every news collector step asks for one short JSON object, which is what lets a
small model (a Qwen on Ollama or vLLM) run them. By default the worker is the
app-wide provider (LLM_PROVIDER); NEWS_COLLECTOR_LLM_BASE_URL points the
collector alone at another OpenAI-compatible endpoint. Provider differences
stay in llm_client.
"""

from __future__ import annotations

import json
import logging
import re
import threading

import config
import llm_client
from llm_client import LLMError

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class BudgetExceeded(Exception):
    """NEWS_COLLECTOR_MAX_LLM_CALLS reached - the collector keeps what it has."""


def parse_json_object(text: str):
    """Best-effort parse of a model reply into a JSON object.

    JSON mode guarantees syntax on hosted providers, but a small local model
    may still wrap the object in a code fence or a sentence, so fall back to
    the outermost {...} span.
    """
    cleaned = _FENCE_RE.sub("", (text or "").strip())
    try:
        value = json.loads(cleaned)
    except ValueError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            value = json.loads(cleaned[start:end + 1])
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


class NewsCollectorLLM:
    """Counts calls against the budget; safe to share across worker threads."""

    def __init__(self, max_calls: int | None = None, completion=None):
        self.max_calls = (config.NEWS_COLLECTOR_MAX_LLM_CALLS or 60) if max_calls is None else max_calls
        self.calls = 0
        self._lock = threading.Lock()
        # Injectable for tests; production uses llm_client.chat_completion,
        # looked up at call time so a test can stub the module attribute.
        self._completion = completion

    def reserve(self):
        """Count a call made outside json_call (e.g. a discovery call)."""
        self._reserve()

    def _reserve(self):
        with self._lock:
            if self.calls >= self.max_calls:
                raise BudgetExceeded(f"LLM call budget of {self.max_calls} reached")
            self.calls += 1

    def _overrides(self) -> dict:
        if not config.NEWS_COLLECTOR_LLM_BASE_URL:
            return {"model": config.NEWS_COLLECTOR_LLM_MODEL or None}
        return {
            "model": config.NEWS_COLLECTOR_LLM_MODEL or "qwen3:4b",
            "api_key": config.NEWS_COLLECTOR_LLM_API_KEY,
            "base_url": config.NEWS_COLLECTOR_LLM_BASE_URL,
            "api_style": "chat_completions",
            "api_key_env_name": "NEWS_COLLECTOR_LLM_API_KEY",
        }

    def _is_qwen(self, overrides) -> bool:
        return "qwen" in str(overrides.get("model") or config.LLM_CHAT_MODEL or "").lower()

    def json_call(self, system: str, user: str, *, max_tokens: int = 900, timeout: int | None = None):
        """One call; returns the parsed object or None if it isn't usable JSON.

        Raises BudgetExceeded once the budget is spent and lets LLMError
        propagate so the caller can decide whether the step is optional.
        """
        self._reserve()
        overrides = self._overrides()
        if self._is_qwen(overrides):
            # Qwen3's soft switch: answer directly instead of spending the
            # budget on a <think> block every step here would throw away.
            user = f"{user}\n/no_think"
        completion = self._completion or llm_client.chat_completion
        text = completion(
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.2,
            max_tokens=max_tokens,
            timeout=timeout or config.NEWS_COLLECTOR_LLM_TIMEOUT_SECONDS,
            json_mode=True,
            **{key: value for key, value in overrides.items() if value is not None},
        )
        parsed = parse_json_object(text)
        if parsed is None:
            # Length only: a reply may quote fetched page text.
            logger.warning("news collector: model reply was not a JSON object (%d chars)", len(text or ""))
        return parsed


__all__ = ["NewsCollectorLLM", "BudgetExceeded", "LLMError", "parse_json_object"]
