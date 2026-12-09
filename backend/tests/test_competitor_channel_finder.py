"""channel_finder (ported from strata-scraper's test_channel_finder.py) and
competitor_discovery.discover_accounts, against recorded pages and stubbed
seams. Real network access fails the test."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

import config
from services.competitors import channel_finder, competitor_discovery
from services.projects import project_discovery_web as web

FIXTURES = Path(__file__).parent / "fixtures" / "competitors"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError(f"unexpected network call: {args[:1]}")

    import requests

    monkeypatch.setattr(requests, "get", refuse)
    monkeypatch.setattr(requests, "head", refuse)
    for name, value in (
        ("PROJECT_DISCOVERY_SEARCH_ENGINES", []),
        ("PROJECT_DISCOVERY_RESOLVE_URLS", False),
        ("PROJECT_DISCOVERY_VERIFY_X_HANDLES", False),
    ):
        monkeypatch.setattr(config, name, value)


class TestClassify:
    def test_profile_urls_are_canonicalised(self):
        cases = {
            "https://twitter.com/acme": ("x", "https://x.com/acme", "acme"),
            "https://www.linkedin.com/company/acme-corp/": ("linkedin", "https://www.linkedin.com/company/acme-corp", "acme-corp"),
            "https://m.facebook.com/acme": ("facebook", "https://www.facebook.com/acme", "acme"),
            "https://instagram.com/acme.official": ("instagram", "https://www.instagram.com/acme.official", "acme.official"),
            "https://www.threads.net/@acme": ("threads", "https://www.threads.com/@acme", "acme"),
        }
        for url, expected in cases.items():
            assert channel_finder.classify_social_url(url) == expected, url

    def test_posts_share_links_and_personal_profiles_are_rejected(self):
        for url in (
            "https://x.com/acme/status/123", "https://x.com/intent/tweet?text=hi", "https://x.com/share",
            "https://www.linkedin.com/in/someone", "https://www.facebook.com/sharer/sharer.php?u=x",
            "https://www.facebook.com/groups/acme", "https://www.instagram.com/p/abc123/",
            "https://www.threads.com/@acme/post/abc", "https://example.com/acme", "",
        ):
            assert channel_finder.classify_social_url(url) is None, url


class TestNameMatch:
    def test_handle_matching_the_name_is_strong(self):
        assert channel_finder.name_match_strength(["McDonald's"], "McDonalds") == 2

    def test_domain_stem_can_match_the_handle(self):
        assert channel_finder.domain_stem("https://www.mcdonalds.co.uk/") == "mcdonalds"
        assert channel_finder.name_match_strength(["Golden Arches"], "mcdonalds_uk", stem="mcdonalds") == 2

    def test_title_only_match_is_weak_and_unrelated_is_none(self):
        assert channel_finder.name_match_strength(["Acme Foods"], "xk29vq", title="Acme Foods - Home") == 1
        assert channel_finder.name_match_strength(["Acme Foods"], "randomuser", "Other", "") == 0

    def test_short_brand_inside_long_handle_needs_page_text(self):
        assert channel_finder.name_match_strength(["Apple"], "applebeesrestaurantsgroup") == 0


class TestWebsiteChannels:
    def test_extracts_profiles_from_a_recorded_homepage(self):
        html = (FIXTURES / "acme_home.html").read_text(encoding="utf-8")
        channels = channel_finder.website_social_channels(
            "https://acmecoffee.example-lb.com", ["Acme Coffee"],
            fetch=lambda url: html if url == "https://acmecoffee.example-lb.com" else "")
        by_platform = {c["platform"]: c["handle"] for c in channels}
        assert by_platform == {"x": "acmecoffee", "facebook": "acmecoffee", "instagram": "acmecoffee"}
        assert all(c["validation_status"] == "valid" for c in channels)

    def test_no_website_means_no_fetch(self):
        fetch = MagicMock()
        assert channel_finder.website_social_channels("", ["Acme"], fetch=fetch) == []
        fetch.assert_not_called()

    def test_default_fetch_is_off_without_url_fetching(self):
        # PROJECT_DISCOVERY_RESOLVE_URLS off: the real fetch returns "" and
        # never reaches requests (which would fail this test).
        assert channel_finder.website_social_channels("https://acme.example", ["Acme"]) == []


class TestSearchChannels:
    def test_matching_hit_is_valid_and_title_only_hit_is_pending(self):
        def search(query):
            if "linkedin.com/company" in query:
                return [{"url": "https://www.linkedin.com/company/acme-foods", "title": "Acme Foods", "snippet": ""},
                        {"url": "https://www.linkedin.com/in/jane", "title": "Jane at Acme Foods", "snippet": ""}]
            if "instagram.com" in query:
                return [{"url": "https://www.instagram.com/zz_9921", "title": "Acme Foods (@zz_9921)",
                         "snippet": "Acme Foods"}]
            if "threads.com" in query:
                return [{"url": "https://www.threads.com/@someoneelse", "title": "Unrelated", "snippet": "nothing"}]
            return []

        by_platform = {c["platform"]: c for c in
                       channel_finder.search_social_channels(["Acme Foods"], "https://acmefoods.com", search)}
        assert by_platform["linkedin"]["validation_status"] == "valid"
        assert by_platform["instagram"]["validation_status"] == "pending"
        assert "threads" not in by_platform

    def test_search_failure_yields_nothing(self):
        def search(query):
            raise RuntimeError("blocked")

        assert channel_finder.search_social_channels(["Acme"], "", search) == []


class TestVerifyXHandle:
    def _resp(self, status, payload=None):
        resp = MagicMock(status_code=status, ok=status < 400)
        resp.json.return_value = payload or {}
        return resp

    def test_off_means_unknown_and_no_request(self):
        assert channel_finder.verify_x_handle("acme", ["Acme"]) == {"state": "unknown", "name_match": False}

    def test_states_when_on(self, monkeypatch):
        monkeypatch.setattr(config, "PROJECT_DISCOVERY_VERIFY_X_HANDLES", True)
        monkeypatch.setattr(web, "_get", lambda url, **kw: self._resp(404))
        assert channel_finder.verify_x_handle("nope", ["Acme"])["state"] == "missing"
        payload = {"user": {"screen_name": "acme", "name": "Acme Foods", "description": ""}}
        monkeypatch.setattr(web, "_get", lambda url, **kw: self._resp(200, payload))
        assert channel_finder.verify_x_handle("acme", ["Acme Foods"]) == {"state": "ok", "name_match": True}

        def down(url, **kw):
            raise OSError("down")

        monkeypatch.setattr(web, "_get", down)
        assert channel_finder.verify_x_handle("acme", ["Acme"])["state"] == "unknown"


class TestDiscoverAccounts:
    def _run(self, monkeypatch, model_accounts, x_check, **kwargs):
        website = [{"platform": "linkedin", "url": "https://www.linkedin.com/company/acme", "handle": "acme",
                    "confidence": 1.0, "origin": "website", "validation_status": "valid",
                    "validation_reason": "Linked from the company's own website."}]
        monkeypatch.setattr(channel_finder, "website_social_channels", lambda *a, **k: website)
        monkeypatch.setattr(competitor_discovery, "_ask_for_accounts", lambda *a, **k: model_accounts)
        monkeypatch.setattr(channel_finder, "verify_x_handle", x_check)
        return competitor_discovery.discover_accounts("Acme", "https://acme.com", **kwargs)

    def test_model_social_handles_are_ignored_but_website_ones_kept(self, monkeypatch):
        accounts = self._run(monkeypatch, [
            {"platform": "linkedin", "url": "https://www.linkedin.com/company/made-up", "confidence": 0.9},
            {"platform": "instagram", "url": "https://www.instagram.com/made_up", "confidence": 0.9},
        ], lambda *a, **k: {"state": "ok", "name_match": True})
        urls = {a["url"] for a in accounts}
        assert "https://www.linkedin.com/company/acme" in urls
        assert "https://www.linkedin.com/company/made-up" not in urls
        assert not [a for a in accounts if a["platform"] == "instagram"]

    def test_model_x_handle_is_checked(self, monkeypatch):
        checks = {"ghost": {"state": "missing", "name_match": False},
                  "acme": {"state": "ok", "name_match": True},
                  "acmefan": {"state": "ok", "name_match": False}}
        accounts = self._run(monkeypatch, [
            {"platform": "x", "url": f"https://x.com/{h}", "confidence": 0.8} for h in checks
        ], lambda handle, *a, **k: checks[handle])
        assert {a["handle"]: a["validation_status"] for a in accounts if a["platform"] == "x"} == {
            "acme": "valid", "acmefan": "pending"}

    def test_arabic_name_adds_arabic_keywords(self, monkeypatch):
        accounts = self._run(monkeypatch, [], lambda *a, **k: {"state": "ok", "name_match": True},
                             arabic_name="أكمي")
        handles = {a["handle"] for a in accounts if a["platform"] == "keyword"}
        assert {"أكمي", "أكمي أخبار", "Acme reviews"} <= handles

    def test_review_sites_swap_yelp_outside_yelp_markets(self):
        assert "yelp.com" in competitor_discovery.review_sites(["US"])
        sites = competitor_discovery.review_sites(["LB"])
        assert "yelp.com" not in sites and "tripadvisor.com" in sites

    def test_every_tier_off_reaches_nothing_but_the_model(self, monkeypatch):
        calls = []
        monkeypatch.setattr(competitor_discovery, "_ask_for_accounts", lambda *a, **k: calls.append(a) or [])
        accounts = competitor_discovery.discover_accounts("Acme", "https://acme.com")
        assert len(calls) == 1
        # Homepage + the fixed keyword set; no feed guess, no social, no reviews.
        assert {a["platform"] for a in accounts} == {"news", "keyword"}
