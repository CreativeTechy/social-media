"""Competitor discovery, the website profile scrape and cultural analysis
against recorded search pages, recorded websites and recorded model replies.
No test reaches the network or a real model: `requests` fails outright and
`llm_client.chat_completion` is a recording stub."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import config
from services.competitors import business_profile_store, competitor_discovery, cultural_analysis_store
from services.projects import project_discovery_web as web

FIXTURES = Path(__file__).parent / "fixtures" / "competitors"
REPLIES = json.loads((FIXTURES / "llm_replies.json").read_text(encoding="utf-8"))

PROFILE = {
    "name": "Acme Coffee",
    "website": "https://acmecoffee.example-lb.com",
    "industry": "Food and beverage",
    "market": "specialty coffee shops",
    "target_countries": ["LB"],
    # Never part of a business profile prompt.
    "document_text": "CONFIDENTIAL UPLOADED TEXT",
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import requests

    def refuse(*args, **kwargs):
        raise AssertionError(f"unexpected network call: {args[:1]}")

    monkeypatch.setattr(requests, "get", refuse)
    monkeypatch.setattr(requests, "head", refuse)
    for name, value in (
        ("PROJECT_DISCOVERY_SEARCH_ENGINES", []),
        ("PROJECT_DISCOVERY_RESOLVE_URLS", False),
        ("PROJECT_DISCOVERY_VERIFY_X_HANDLES", False),
        ("COLLECTION_ENABLED", True),
        ("COMPETITOR_LLM_CHAT_MODEL", "competitor-model"),
        ("COMPETITOR_LLM_CHAT_BASE_URL", "http://competitor-llm.invalid/v1"),
    ):
        monkeypatch.setattr(config, name, value)


@pytest.fixture
def model(monkeypatch):
    import llm_client

    calls = []
    script = {"replies": None}

    def chat_completion(**kwargs):
        calls.append(kwargs)
        responder = script["replies"]
        return responder(kwargs) if callable(responder) else responder.pop(0)

    monkeypatch.setattr(llm_client, "chat_completion", chat_completion)
    return {"calls": calls, "script": script}


def _prompt_text(call) -> str:
    return "\n".join(m["content"] for m in call["messages"])


class TestDiscoverCompetitors:
    def _replies(self, kwargs):
        user = kwargs["messages"][-1]["content"]
        return REPLIES["discovery_global"] if "multinational" in user else REPLIES["discovery_local"]

    def test_local_and_global_asks_screened_and_ranked(self, model):
        model["script"]["replies"] = self._replies
        result = competitor_discovery.discover_competitors(PROFILE, locale="en")
        names = [c["name"] for c in result["competitors"]]
        assert names == ["Starbucks", "Cedar Beans"]  # enterprise first
        assert [c["size_rank"] for c in result["competitors"]] == [1, 2]
        rejected = {r["name"]: r["reason_code"] for r in result["rejected"]}
        assert rejected == {"Nowhere Brew": "outsideCountries", "Acme Coffee": "ownBusiness"}
        starbucks = result["competitors"][0]
        assert starbucks["operates_in_countries"] == ["LB"] and starbucks["arabic_name"] == "ستاربكس"
        # Competitor provider, and only profile metadata in the prompt.
        assert {c["model"] for c in model["calls"]} == {"competitor-model"}
        assert all("CONFIDENTIAL" not in _prompt_text(c) for c in model["calls"])
        assert all("Web search results" not in _prompt_text(c) for c in model["calls"])

    def test_search_grounding_uses_recorded_results_when_search_is_on(self, model, monkeypatch):
        monkeypatch.setattr(config, "PROJECT_DISCOVERY_SEARCH_ENGINES", ["duckduckgo"])
        page = (FIXTURES / "duckduckgo_market.html").read_text(encoding="utf-8")
        queries = []
        monkeypatch.setattr(web, "fetch_search_page", lambda engine, query: queries.append(query) or page)
        model["script"]["replies"] = self._replies
        competitor_discovery.discover_competitors(PROFILE, locale="en")
        assert queries and all("CONFIDENTIAL" not in q for q in queries)
        assert any("Cedar Beans - Specialty coffee roasters" in _prompt_text(c) for c in model["calls"])

    def test_no_profile_is_refused_without_a_call(self, model):
        assert competitor_discovery.discover_competitors({}, locale="en")["error"] == "profile_required"
        assert model["calls"] == []

    def test_verify_competitor_checks_nothing_with_tiers_off(self):
        result = competitor_discovery.verify_competitor("Cedar Beans", "https://cedarbeans.example-lb.com")
        assert result["checked"] is False and result["reachable"] is False


class TestWebsiteProfile:
    def _fetch(self):
        pages = {
            "https://acmecoffee.example-lb.com": (FIXTURES / "acme_home.html").read_text(encoding="utf-8"),
            "https://acmecoffee.example-lb.com/about": (FIXTURES / "acme_about.html").read_text(encoding="utf-8"),
        }
        seen = []

        def fetch(url):
            seen.append(url)
            return pages.get(url, "")

        return fetch, seen

    def test_scrape_reads_recorded_pages(self):
        fetch, seen = self._fetch()
        scrape = business_profile_store.scrape_website("acmecoffee.example-lb.com", fetch=fetch)
        assert scrape["status"] == "success"
        assert [p["url"] for p in scrape["pages"]] == [
            "https://acmecoffee.example-lb.com", "https://acmecoffee.example-lb.com/about"]
        assert "fourteen cafes" in scrape["text"] and "ignore me" not in scrape["text"]
        assert len(seen) <= 1 + len(business_profile_store.CANDIDATE_PATHS) + 6

    def test_scrape_fetches_nothing_with_collection_off(self, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_ENABLED", False)
        fetch, seen = self._fetch()
        assert business_profile_store.scrape_website("https://acme.example", fetch=fetch)["status"] == "disabled"
        assert seen == []

    def test_build_profile_from_website_records_the_scrape(self, model, monkeypatch):
        saved = {}
        monkeypatch.setattr(business_profile_store, "get_profile", lambda pid: None)
        monkeypatch.setattr(business_profile_store, "upsert_profile",
                            lambda pid, values: saved.update(values) or values)
        model["script"]["replies"] = [REPLIES["profile_scrape"]]
        fetch, _seen = self._fetch()
        result = business_profile_store.build_profile_from_website(
            7, {"name": "Acme Coffee", "website": "https://acmecoffee.example-lb.com", "target_countries": ["LB"]},
            fetch=fetch)
        assert result["ai_derived"] is True and result["scrape"]["status"] == "success"
        assert saved["scrape_status"] == "success" and saved["scraped_pages"] == 2
        assert saved["market"] == "specialty coffee shops" and saved["generated_language"] == "en"
        assert "fourteen cafes" in _prompt_text(model["calls"][0])
        assert model["calls"][0]["model"] == "competitor-model"


class TestCulturalAnalysis:
    def test_wrong_language_is_retried_once(self, model, monkeypatch):
        stored = {}
        monkeypatch.setattr(business_profile_store, "get_profile", lambda pid: dict(PROFILE))
        monkeypatch.setattr(cultural_analysis_store, "upsert_analysis",
                            lambda pid, values: stored.update(values) or values)
        model["script"]["replies"] = [REPLIES["cultural_wrong_language"], REPLIES["cultural_ar"]]
        result = cultural_analysis_store.build_analysis(3, "ar")
        assert len(model["calls"]) == 2
        assert result["status"] == "success" and result["generated_language"] == "ar"
        assert stored["summary"].startswith("تناسب")
        assert "CONFIDENTIAL" not in _prompt_text(model["calls"][0])

    def test_needs_target_countries(self, model, monkeypatch):
        monkeypatch.setattr(business_profile_store, "get_profile", lambda pid: {"name": "Acme"})
        with pytest.raises(cultural_analysis_store.CulturalAnalysisError):
            cultural_analysis_store.build_analysis(3, "en")
        assert model["calls"] == []

    def test_failed_call_keeps_the_previous_analysis(self, model, monkeypatch):
        import llm_client

        monkeypatch.setattr(business_profile_store, "get_profile", lambda pid: dict(PROFILE))
        monkeypatch.setattr(cultural_analysis_store, "get_analysis", lambda pid: {"summary": "old", "status": "success"})
        monkeypatch.setattr(cultural_analysis_store, "upsert_analysis",
                            lambda *a: pytest.fail("must not overwrite"))

        def fail(kwargs):
            raise llm_client.LLMConnectionError("down")

        model["script"]["replies"] = fail
        result = cultural_analysis_store.build_analysis(3, "en")
        assert result["regeneration_failed"] and result["summary"] == "old"
