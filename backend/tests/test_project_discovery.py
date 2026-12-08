"""Project discovery (phase 04) against recorded search pages, a recorded
GDELT reply and recorded model replies. No test reaches the network or a real
model: `requests` is made to fail outright, the model is a stub, and every
outbound seam is stubbed per test."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from services.collection import default_sources
from services.projects import project_discovery as pd
from services.projects import project_discovery_web as web

FIXTURES = Path(__file__).parent / "fixtures" / "project_discovery"
REPLIES = json.loads((FIXTURES / "llm_replies.json").read_text(encoding="utf-8"))

PROJECT = {
    "id": None,
    "name": "Beirut Port",
    "description": "Tracking the reconstruction of the port of Beirut",
    "location": "Beirut",
    "keywords": ["port tender"],
    "hashtags": [],
    "usernames": [],
    # Not metadata: must never reach a prompt or a request.
    "embedding_json": [0.1, 0.2],
    "document_text": "CONFIDENTIAL UPLOADED TEXT",
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Every tier off (the shipped defaults), any real HTTP call fails the
    test, and the model is a recording stub."""
    for name, value in (
        ("PROJECT_DISCOVERY_SEARCH_ENGINES", []),
        ("PROJECT_DISCOVERY_RESOLVE_URLS", False),
        ("PROJECT_DISCOVERY_GDELT_ENABLED", False),
        ("PROJECT_DISCOVERY_VERIFY_X_HANDLES", False),
        ("PROJECT_DISCOVERY_MAX_SOURCES", 10),
    ):
        monkeypatch.setattr(config, name, value)

    def no_network(*args, **kwargs):
        raise AssertionError(f"unexpected network call: {args[:1]}")

    import requests

    monkeypatch.setattr(requests, "get", no_network)
    monkeypatch.setattr(requests, "head", no_network)
    monkeypatch.setattr(requests, "post", no_network)
    # _annotate() reads existing sources; no database in these tests.
    monkeypatch.setattr(pd.db, "fetch_all", lambda *a, **k: [])


@pytest.fixture
def model(monkeypatch):
    calls = []
    state = SimpleNamespace(replies=[], calls=calls, fail=False)

    def chat_completion(**kwargs):
        calls.append(kwargs)
        if state.fail:
            import llm_client

            raise llm_client.LLMConnectionError("model server down")
        return state.replies.pop(0)

    import llm_client

    monkeypatch.setattr(llm_client, "chat_completion", chat_completion)
    return state


def _all_prompt_text(calls) -> str:
    return "\n".join(m["content"] for call in calls for m in call["messages"])


# --- parsers ------------------------------------------------------------------

def test_parses_recorded_duckduckgo_page():
    html = (FIXTURES / "duckduckgo.html").read_text(encoding="utf-8")
    results = web.parse_duckduckgo(html, "beirut port", limit=10)
    assert [r["url"] for r in results] == [
        "https://www.reddit.com/r/lebanon/comments/abc123/port_rebuild",
        "https://news.example-lb.com/port",
        "https://duckduckgo.com/?q=beirut+port",
        "https://x.com/PortOfBeirut",
    ]
    assert results[0]["title"] == "Port rebuild discussion : r/lebanon"
    assert "port reconstruction" in results[0]["snippet"]
    assert results[0]["source"] == "duckduckgo"


def test_parses_recorded_bing_page():
    html = (FIXTURES / "bing.html").read_text(encoding="utf-8")
    results = web.parse_bing(html, "beirut port")
    assert [r["url"] for r in results] == [
        "https://feeds.example-lb.com/port.xml",
        "https://forum.example.org/t/beirut-port",
    ]
    assert results[0]["title"] == "Port news feed"
    assert results[1]["snippet"] == "Forum thread on the reconstruction tender."


def test_bing_is_the_fallback_when_duckduckgo_returns_nothing(monkeypatch):
    monkeypatch.setattr(config, "PROJECT_DISCOVERY_SEARCH_ENGINES", ["duckduckgo", "bing"])
    pages = {"duckduckgo": "", "bing": (FIXTURES / "bing.html").read_text(encoding="utf-8")}
    asked = []
    monkeypatch.setattr(web, "fetch_search_page", lambda engine, q: asked.append(engine) or pages[engine])
    assert [r["source"] for r in web.search_web("port")] == ["bing", "bing"]
    assert asked == ["duckduckgo", "bing"]


def test_web_search_off_means_no_search_at_all(monkeypatch):
    monkeypatch.setattr(web, "fetch_search_page", lambda *a: pytest.fail("searched with search off"))
    assert web.search_web_many(["port"]) == []


@pytest.mark.parametrize("url,expected", [
    ("https://example.com/feed", "rss"),
    ("https://example.com/news.xml", "rss"),
    ("https://www.reddit.com/r/lebanon", "reddit"),
    ("https://t.me/s/channel", "telegram"),
    ("https://www.linkedin.com/company/acme", "linkedin"),
    ("https://www.threads.net/@acme", "threads"),
    ("https://www.facebook.com/acme", "facebook"),
    ("https://www.instagram.com/acme", "instagram"),
    ("https://x.com/acme/status/123", "tweet"),
    ("https://x.com/hashtag/acme", "hashtag"),
    ("https://twitter.com/acme", "username"),
    ("https://example.com/page", "web"),
])
def test_infers_source_type_from_url(url, expected):
    assert pd.infer_source_type(url) == expected


# --- metadata -----------------------------------------------------------------

def test_metadata_sends_only_project_metadata_and_marks_handles_pending(model):
    model.replies = [REPLIES["metadata"]]
    result = pd.suggest_metadata(PROJECT, "en")

    assert result["source"] == "llm"
    assert result["target_audience"].startswith("Shipping analysts")
    assert result["hashtags"] == ["#BeirutPort", "#مرفأ_بيروت"]
    assert "مرفأ بيروت" in result["keywords"]
    # fxtwitter checks are off: nothing is confirmed, every handle is pending.
    assert result["usernames"] == []
    assert [p["username"] for p in result["pending_usernames"]] == ["@PortOfBeirut", "@LebanonPorts", "@notahandle"]
    assert {p["reason"] for p in result["pending_usernames"]} == {"unchecked"}
    assert result["grounded"] is False

    prompt = _all_prompt_text(model.calls)
    assert "Beirut Port" in prompt and "port tender" in prompt
    assert "CONFIDENTIAL" not in prompt and "0.1" not in prompt
    assert model.calls[0]["json_mode"] is True


def test_metadata_falls_back_to_heuristic_when_the_model_is_down(model):
    model.fail = True
    result = pd.suggest_metadata(PROJECT, "en")
    assert result["source"] == "heuristic"
    assert "llm_unavailable" in result["warnings"]
    assert "beirut" in result["keywords"]
    assert result["usernames"] == [] and result["pending_usernames"] == []


def test_metadata_rejects_prose_in_the_wrong_language(model):
    model.replies = [REPLIES["metadata_wrong_language"]]
    result = pd.suggest_metadata(PROJECT, "ar")
    assert result["target_audience"].startswith("المتابعون")
    assert result["keywords"] == ["port tender"]


def test_metadata_needs_a_name():
    with pytest.raises(ValueError, match="project_name_required"):
        pd.suggest_metadata({"name": " "}, "en")


def test_metadata_grounded_in_search_and_verified_handles(model, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_DISCOVERY_SEARCH_ENGINES", ["duckduckgo"])
    monkeypatch.setattr(config, "PROJECT_DISCOVERY_VERIFY_X_HANDLES", True)
    ddg = (FIXTURES / "duckduckgo.html").read_text(encoding="utf-8")
    monkeypatch.setattr(web, "fetch_search_page", lambda engine, q: ddg)
    accounts = {
        "PortOfBeirut": (200, {"user": {"screen_name": "PortOfBeirut", "name": "Port of Beirut"}}),
        "LebanonPorts": (200, {"user": {"screen_name": "LebanonPorts", "name": "Lebanese Ports Authority"}}),
        "notahandle": (404, {}),
    }

    def fake_get(url, **kwargs):
        status, body = accounts[url.rsplit("/", 1)[-1]]
        return SimpleNamespace(status_code=status, ok=status < 400, json=lambda: body)

    monkeypatch.setattr(web, "_get", fake_get)
    model.replies = [REPLIES["metadata"]]
    result = pd.suggest_metadata(PROJECT, "en")

    assert result["grounded"] is True
    assert "Web search results" in _all_prompt_text(model.calls)
    assert result["usernames"] == ["@PortOfBeirut"]  # name match
    assert result["pending_usernames"] == [{"username": "@LebanonPorts", "reason": "not_matched"}]


def test_discover_terms_leaves_out_what_the_project_has(model):
    model.replies = [REPLIES["metadata"]]
    result = pd.discover_terms(PROJECT, "keywords", "en")
    assert "port tender" not in result["suggestions"]
    assert "Beirut port reconstruction" in result["suggestions"]

    model.replies = [REPLIES["metadata"]]
    accounts = pd.discover_terms({**PROJECT, "usernames": ["portofbeirut"]}, "accounts", "en")
    assert [p["username"] for p in accounts["pending"]] == ["@LebanonPorts", "@notahandle"]

    with pytest.raises(ValueError):
        pd.discover_terms(PROJECT, "emails", "en")


# --- sources ------------------------------------------------------------------

def test_sources_from_model_recall_are_unverified_with_every_tier_off(model):
    model.replies = [REPLIES["recall"]]
    result = pd.discover_sources({**PROJECT, "usernames": ["@PortOfBeirut"]}, "en")
    by_url = {s["url"]: s for s in result["suggestions"]}

    assert result["grounded"] is False
    assert result["tiers"] == {"search": False, "resolve": False, "gdelt": False, "verify_handles": False}
    assert by_url["https://x.com/PortOfBeirut"]["source_type"] == "username"
    assert by_url["https://x.com/PortOfBeirut"]["origin"] == "project"
    assert by_url["https://feeds.example-lb.com/port.xml"]["source_type"] == "rss"
    assert by_url["https://reddit.com/r/lebanon"]["source_type"] == "reddit"
    assert by_url["https://news.example-lb.com"]["source_type"] == "web"
    # An English-interface reason in Arabic is replaced by a fallback.
    assert by_url["https://news.example-lb.com"]["reason"] == "Resolved from an AI domain suggestion."
    assert not any("bing.com" in url for url in by_url)
    assert all(s["verified"] is False for s in result["suggestions"])
    assert all(s["existing_source_id"] is None and s["linked"] is False for s in result["suggestions"])
    assert "CONFIDENTIAL" not in _all_prompt_text(model.calls)


def test_grounded_sources_use_only_search_result_urls(model, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_DISCOVERY_SEARCH_ENGINES", ["duckduckgo"])
    ddg = (FIXTURES / "duckduckgo.html").read_text(encoding="utf-8")
    monkeypatch.setattr(web, "fetch_search_page", lambda engine, q: ddg)
    model.replies = [REPLIES["grounded_picks"]]

    result = pd.discover_sources(PROJECT, "en")

    assert result["grounded"] is True
    assert [s["url"] for s in result["suggestions"]] == [
        "https://www.reddit.com/r/lebanon/comments/abc123/port_rebuild",
        "https://news.example-lb.com/port",
    ]
    assert result["suggestions"][0]["reason"] == "Residents discuss the rebuild."
    prompt = _all_prompt_text(model.calls)
    assert "duckduckgo.com/?q" not in prompt  # search engine pages never offered


def test_resolution_swaps_a_site_for_its_feed_and_drops_dead_links(model, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_DISCOVERY_RESOLVE_URLS", True)
    model.replies = [REPLIES["recall"]]
    reachable = {
        "https://feeds.example-lb.com/port.xml": "application/rss+xml",
        "https://reddit.com/r/lebanon": "text/html",
    }
    monkeypatch.setattr(web, "lightweight_fetch", lambda url: (
        {"url": url, "content_type": reachable[url], "status_code": 200} if url in reachable else None))
    feeds = {"https://news.example-lb.com": ["https://news.example-lb.com/rss.xml"]}
    monkeypatch.setattr(web, "discover_feed_urls", lambda url: feeds.get(url, []))

    result = pd.discover_sources(PROJECT, "en")
    by_url = {s["url"]: s for s in result["suggestions"]}
    assert set(by_url) == {
        "https://feeds.example-lb.com/port.xml", "https://reddit.com/r/lebanon", "https://news.example-lb.com/rss.xml",
    }
    assert by_url["https://news.example-lb.com/rss.xml"]["source_type"] == "rss"
    assert by_url["https://reddit.com/r/lebanon"]["source_type"] == "reddit"
    assert all(s["verified"] for s in result["suggestions"])


def test_gdelt_suggests_feeds_of_busy_publishers(model, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_DISCOVERY_GDELT_ENABLED", True)
    model.replies = ['{"suggested_sources": []}']
    recorded = json.loads((FIXTURES / "gdelt_artlist.json").read_text(encoding="utf-8"))
    seen = {}

    def fake_get(url, params=None, **kwargs):
        seen["url"], seen["params"] = url, params
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: recorded)

    monkeypatch.setattr(web, "_get", fake_get)
    feeds = {"https://example-lb.com": ["https://example-lb.com/feed"], "https://example-ar.com": ["https://example-ar.com/rss"]}
    monkeypatch.setattr(web, "discover_feed_urls", lambda url: feeds.get(url, []))

    result = pd.discover_sources(PROJECT, "en")
    assert seen["url"] == web.GDELT_DOC_URL
    assert seen["params"]["query"] == '"port tender"'
    gdelt = [s for s in result["suggestions"] if s["origin"] == "gdelt"]
    assert [s["url"] for s in gdelt] == ["https://example-lb.com/feed", "https://example-ar.com/rss"]
    assert gdelt[0]["reason"].startswith("Published 2 recent article")


def test_unsafe_redirects_are_never_followed(monkeypatch):
    monkeypatch.setattr(config, "COLLECTION_ALLOW_PRIVATE_HOSTS", False)
    monkeypatch.setattr(web, "is_url_safe", lambda url: "internal" not in url)
    asked = []

    def fake_head(url, **kwargs):
        asked.append(url)
        return SimpleNamespace(status_code=302, headers={"Location": "http://internal.local/admin"})

    monkeypatch.setattr(web, "_head", fake_head)
    monkeypatch.setattr(web, "_get", lambda url, **k: asked.append(url) or pytest.fail("followed into a private host"))
    assert web.lightweight_fetch("https://public.example.com/") is None
    assert asked == ["https://public.example.com/"]


def test_feed_links_are_read_from_a_page(monkeypatch):
    page = '<html><head><link rel="alternate" type="application/rss+xml" href="/feed.xml"></head></html>'
    monkeypatch.setattr(web, "fetch_page_html", lambda url: page)
    assert web.discover_feed_urls("https://example.com/news") == ["https://example.com/feed.xml"]


# --- accept helpers / default pack -----------------------------------------------

def test_merge_terms_never_duplicates():
    assert pd.merge_terms(["Port", "#A"], ["port", "Ships"], kind="keywords") == ["Port", "#A", "Ships"]
    assert pd.merge_terms(["#Beirut"], ["beirut", "#Port"], kind="hashtags") == ["#Beirut", "#Port"]
    assert pd.merge_terms(["@acme"], ["https://x.com/ACME", "other"], kind="usernames") == ["@acme", "@other"]


def test_default_pack_ships_unique_rss_feeds():
    pack = default_sources.load_default_sources()
    assert len(pack) > 100
    assert len({s["url"] for s in pack}) == len(pack)
    assert {s["source_type"] for s in pack} == {"rss"}
    assert all(s["url"].startswith("https://") for s in pack)
