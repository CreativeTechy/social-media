"""Which external providers Under Scope may use, and for which check.

The product is offline-first (CLAUDE.md): nothing leaves the machine except
the configured LLM unless an operator enabled a feature. Under Scope adds a
third gate on top of the operator's: the requester must explicitly ask for
external providers on the check itself (`use_external_providers`). So a
provider receives material only when

1. VERIFY_EXTERNAL_PROVIDERS_ENABLED is on (master switch),
2. its own setting/credential is configured, and
3. the request opted in.

`available()` answers 1+2 (what the capabilities endpoint reports and what
the dashboard lists before the user opts in); `ExternalUse` answers 3 per
job and records each provider that actually received something - provider
name and the kind of material only, never the payload - onto the request's
`external_calls`.
"""

from __future__ import annotations

import importlib.util
import logging

import config

logger = logging.getLogger(__name__)

# Provider id -> what it receives. Shown to the user before they opt in and
# recorded per call; the dashboard translates the `sends` code.
PROVIDERS = {
    "sightengine": {"group": "detector", "sends": "media"},
    "hive": {"group": "detector", "sends": "media"},
    "google_vision": {"group": "reverse_search", "sends": "media"},
    "serpapi_lens": {"group": "reverse_search", "sends": "media_url"},
    "google_factcheck": {"group": "claim", "sends": "claim_queries"},
    "serpapi_web": {"group": "claim", "sends": "claim_queries"},
    "gdelt": {"group": "claim", "sends": "claim_queries"},
    "url_fetch": {"group": "fetch", "sends": "link"},
    "fxtwitter": {"group": "fetch", "sends": "link"},
    "ytdlp": {"group": "fetch", "sends": "link"},
    "page_fetch": {"group": "fetch", "sends": "found_links"},
}


def external_enabled() -> bool:
    return bool(config.VERIFY_EXTERNAL_PROVIDERS_ENABLED)


def _pick(choice: str, configured: dict[str, bool]) -> str | None:
    if choice == "none":
        return None
    if choice in configured:
        return choice if configured[choice] else None
    return next((name for name, ok in configured.items() if ok), None)


def detector_provider() -> str | None:
    """The AI-media detector in force, or None (master switch off, or none
    configured)."""
    if not external_enabled():
        return None
    return _pick(config.VERIFY_DETECTOR_PROVIDER, {
        "sightengine": bool(config.SIGHTENGINE_API_USER and config.SIGHTENGINE_API_SECRET),
        "hive": bool(config.HIVE_API_KEY),
    })


def reverse_search_provider() -> str | None:
    if not external_enabled():
        return None
    return _pick(config.VERIFY_REVERSE_SEARCH_PROVIDER, {
        "google_vision": bool(config.GOOGLE_VISION_API_KEY),
        "serpapi": bool(config.SERPAPI_API_KEY),
    })


def ytdlp_installed() -> bool:
    return importlib.util.find_spec("yt_dlp") is not None


def c2pa_installed() -> bool:
    return importlib.util.find_spec("c2pa") is not None


def available() -> dict[str, bool]:
    """Every external provider id -> usable on this deployment if a request
    opts in."""
    on = external_enabled()
    reverse = reverse_search_provider()
    detector = detector_provider()
    url_fetch = on and config.VERIFY_URL_FETCH_ENABLED
    return {
        "sightengine": detector == "sightengine",
        "hive": detector == "hive",
        "google_vision": reverse == "google_vision",
        "serpapi_lens": reverse == "serpapi",
        "google_factcheck": on and bool(config.GOOGLE_FACTCHECK_API_KEY),
        "serpapi_web": on and config.VERIFY_WEB_SEARCH_ENABLED and bool(config.SERPAPI_API_KEY),
        "gdelt": on and config.VERIFY_GDELT_ENABLED,
        "url_fetch": url_fetch,
        "fxtwitter": url_fetch and config.VERIFY_FXTWITTER_ENABLED,
        "ytdlp": url_fetch and config.VERIFY_YTDLP_ENABLED and ytdlp_installed(),
        "page_fetch": on and config.VERIFY_PAGE_FETCH_ENABLED,
    }


def planned(kind: str, input_type: str) -> list[str]:
    """The providers a check of this kind/input would send material to if the
    requester opts in - the list the confirmation shows. Lens and the link
    fetchers only apply to a check started from a link."""
    avail = available()
    if kind == "media":
        names = ["sightengine", "hive", "google_vision"]
        if input_type == "url":
            names += ["serpapi_lens", "url_fetch", "fxtwitter", "ytdlp"]
        names.append("page_fetch")
    else:
        names = ["google_factcheck", "serpapi_web", "gdelt", "page_fetch"]
    return [name for name in names if avail.get(name)]


class ExternalUse:
    """Per-job gate + recorder. `allows(name)` is True only when the request
    opted in AND the provider is available; `record(name, sent, count)` is
    called right before material is sent (so a call that then fails is still
    on the record)."""

    def __init__(self, request_id, opted_in: bool, *, recorder=None):
        self.request_id = request_id
        self.opted_in = bool(opted_in)
        self._available = available() if self.opted_in else {}
        self._recorder = recorder
        self.calls: list[dict] = []

    def allows(self, name: str) -> bool:
        return self.opted_in and bool(self._available.get(name))

    def record(self, name: str, count: int = 1) -> None:
        if not self.allows(name):  # defense in depth: never record (or send) what isn't allowed
            raise PermissionError(f"external provider {name} is not allowed for this check")
        entry = {"provider": name, "sent": PROVIDERS.get(name, {}).get("sends", "unknown"), "count": int(count)}
        self.calls.append(entry)
        if self._recorder is not None:
            try:
                self._recorder(self.request_id, entry)
            except Exception:
                logger.warning("Could not record an external provider call", exc_info=True)


class LocalOnly(ExternalUse):
    """A job with no external access at all (cache refits, tests)."""

    def __init__(self):
        super().__init__(None, False)
