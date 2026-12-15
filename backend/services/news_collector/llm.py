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
from llm_client import (
    LLMAuthError,
    LLMConfigError,
    LLMConnectionError,
    LLMEndpointNotFoundError,
    LLMError,
    LLMQuotaError,
)

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

# Failures every later call would hit too: the key, the endpoint, the account
# or the model server is wrong, not this one request. The same set
# services/articles/analysis_defaults.FATAL_ANALYSIS_ERRORS stops a run on.
FATAL_ERRORS = (LLMAuthError, LLMConfigError, LLMConnectionError, LLMEndpointNotFoundError, LLMQuotaError)


class BudgetExceeded(Exception):
    """NEWS_COLLECTOR_MAX_LLM_CALLS reached - the collector keeps what it has."""


class LLMUnusable(RuntimeError):
    """The worker LLM failed in a way every later call would repeat (bad key,
    wrong endpoint, model server down, no credit). The briefing stops at the
    next step instead of searching and screening for minutes to feed calls
    that cannot succeed; whatever was already written is still saved."""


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
        self.fatal_error: LLMError | None = None
        self._lock = threading.Lock()
        # Injectable for tests; production uses llm_client.chat_completion,
        # looked up at call time so a test can stub the module attribute.
        self._completion = completion

    def reserve(self):
        """Count a call made outside json_call (e.g. a discovery call)."""
        self._reserve()

    def raise_if_unusable(self):
        """Raise LLMUnusable once a call has failed in a way the rest would too."""
        exc = self.fatal_error
        if exc is None:
            return
        if config.NEWS_COLLECTOR_LLM_BASE_URL:
            hint = "check NEWS_COLLECTOR_LLM_BASE_URL, NEWS_COLLECTOR_LLM_API_KEY and NEWS_COLLECTOR_LLM_MODEL"
        else:
            hint = f"check the {config.LLM_PROVIDER} endpoint, credentials and model (LLM_PROVIDER)"
        # user_message, not the exception text: the note is shown in the UI,
        # and `detail` may carry raw provider output.
        raise LLMUnusable(f"The News Collector's model is unusable ({exc.code}): {exc.user_message} - {hint}.")

    def _reserve(self):
        with self._lock:
            if self.fatal_error is not None:
                # Fail the remaining calls without another round trip.
                raise self.fatal_error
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
        try:
            text = completion(
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=0.2,
                max_tokens=max_tokens,
                timeout=timeout or config.NEWS_COLLECTOR_LLM_TIMEOUT_SECONDS,
                json_mode=True,
                **{key: value for key, value in overrides.items() if value is not None},
            )
        except FATAL_ERRORS as exc:
            with self._lock:
                if self.fatal_error is None:
                    self.fatal_error = exc
                    logger.error("news collector: model unusable (%s), stopping at the next step", exc.code)
            raise
        parsed = parse_json_object(text)
        if parsed is None:
            # Length only: a reply may quote fetched page text.
            logger.warning("news collector: model reply was not a JSON object (%d chars)", len(text or ""))
        return parsed


__all__ = ["NewsCollectorLLM", "BudgetExceeded", "LLMError", "LLMUnusable", "FATAL_ERRORS", "parse_json_object"]
