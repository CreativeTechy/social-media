"""Keep the suite off the real reranker model and the dedicated sentiment
call even when backend/.env turns them on; tests that exercise them patch
them in explicitly. config.py's .env loader
never overrides a variable that is already set.

Custom event types (services/events/event_types.py) are read from the
database on every structured extraction; the suite sees none unless a test
patches _load_custom itself, so analysis tests never touch a real database."""

import os

import pytest

os.environ["RERANKER_ENABLED"] = "false"
# Same for the dedicated sentiment call (analysis/news_sentiment.py): analysis
# tests mock the extraction call, and this one would otherwise reach a real
# model. Tests that exercise it patch config.SENTIMENT_LLM_ENABLED on.
os.environ["SENTIMENT_LLM_ENABLED"] = "false"
# Never start the scheduled-reports thread from a TestClient startup.
os.environ["SCHEDULED_REPORTS_ENABLED"] = "false"
# Under Scope's external providers stay off even if backend/.env enables them;
# its tests turn them on (with fake transports) where they need them.
os.environ["VERIFY_EXTERNAL_PROVIDERS_ENABLED"] = "false"
# Collection is on by default in the app (config.py), but the suite must never
# reach the network or depend on a developer's .env: everything online starts
# off, and the tests that need it patch it on.
os.environ["COLLECTION_ENABLED"] = "false"
os.environ["COLLECTION_GOOGLE_NEWS_ENABLED"] = "false"
os.environ["COLLECTION_GDELT_ENABLED"] = "false"
os.environ["PROJECT_DISCOVERY_SEARCH_ENGINES"] = ""
os.environ["PROJECT_DISCOVERY_RESOLVE_URLS"] = "false"
os.environ["PROJECT_DISCOVERY_GDELT_ENABLED"] = "false"


@pytest.fixture(autouse=True)
def _no_custom_event_types(monkeypatch):
    from services.events import event_types

    monkeypatch.setattr(event_types, "_load_custom", lambda: [])
    event_types.clear_cache()
    yield
    event_types.clear_cache()
