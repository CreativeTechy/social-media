"""Offline test doubles for the collector tests: recorded responses replayed
through a fake `requests` transport, and a fixture that turns every
provider gate off (whatever backend/.env says). Nothing here touches the
network - an unexpected request fails the test."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import requests

FIXTURES = Path(__file__).parent / "fixtures" / "collector"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str):
    return json.loads(fixture_text(name))


class FakeHttp:
    """Routes requests.Session.request calls to recorded responses by method
    and URL prefix; records every call."""

    def __init__(self):
        self.routes: list[tuple[str, str, dict]] = []
        self.calls: list[dict] = []

    def add(self, method: str, url_prefix: str, *, json_body=None, text=None, status=200, headers=None):
        self.routes.append((method.upper(), url_prefix,
                            {"json_body": json_body, "text": text, "status": status, "headers": headers or {}}))
        return self

    def __call__(self, session, method, url, **kwargs):
        self.calls.append({"method": method.upper(), "url": url, **kwargs})
        for route_method, prefix, spec in self.routes:
            if route_method == method.upper() and url.startswith(prefix):
                response = requests.models.Response()
                response.status_code = spec["status"]
                response.reason = "OK" if spec["status"] < 400 else "Error"
                response.url = url
                body = json.dumps(spec["json_body"]) if spec["json_body"] is not None else (spec["text"] or "")
                response._content = body.encode("utf-8")
                response.encoding = "utf-8"
                response.headers.update(spec["headers"])
                return response
        raise AssertionError(f"Unexpected network call: {method} {url}")


@pytest.fixture
def fake_http(monkeypatch, providers_off):
    fake = FakeHttp()

    def request(session, method, url, **kwargs):
        return fake(session, method, url, **kwargs)

    monkeypatch.setattr(requests.sessions.Session, "request", request)
    return fake


@pytest.fixture(autouse=True)
def providers_off(monkeypatch):
    """Every provider gate off and every credential empty, and no real
    network: a test turns on exactly what it exercises."""
    import config
    from collector.providers import apify_common, gdelt

    for name in ("COLLECTION_GOOGLE_NEWS_ENABLED", "COLLECTION_GDELT_ENABLED", "COLLECTION_X_ENABLED",
                 "COLLECTION_TELEGRAM_ENABLED", "COLLECTION_REDDIT_PUBLIC_ENABLED"):
        monkeypatch.setattr(config, name, False)
    for name in ("APIFY_API_TOKEN", "REDDIT_OAUTH_CLIENT_ID", "REDDIT_OAUTH_CLIENT_SECRET",
                 "SCRAPE_PROXY_URL", "REDDIT_PROXY_URL", "TELEGRAM_PROXY_URL"):
        monkeypatch.setattr(config, name, "")
    monkeypatch.setattr(config, "GDELT_SOURCE_COUNTRIES", [])
    monkeypatch.setattr(config, "GDELT_SOURCE_LANGUAGES", [])
    monkeypatch.setattr(config, "COLLECTION_MAX_ITEMS_PER_SOURCE", 100)
    monkeypatch.setattr(config, "COLLECTION_MIN_TEXT_CHARS", 300)
    monkeypatch.setattr(gdelt, "MIN_REQUEST_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(apify_common, "POLL_INTERVAL_SECONDS", 0.0)

    def no_network(session, method, url, **kwargs):
        raise AssertionError(f"Unexpected network call: {method} {url}")

    monkeypatch.setattr(requests.sessions.Session, "request", no_network)
    yield


_PARAGRAPHS = [
    "The harbour authority reopened the northern port on Monday morning after a three-day closure "
    "caused by the storm that swept the coast late last week.",
    "Officials said container traffic would resume gradually, with priority given to vessels carrying "
    "fuel and grain that had been waiting at anchor outside the breakwater since Friday.",
    "Dock workers spent the weekend clearing debris from the quays, and engineers inspected the cranes "
    "before the first ship was allowed to berth shortly after dawn.",
]

ARTICLE_HTML = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
    "<title>Harbour authority reopens the northern port</title>"
    '<meta property="article:published_time" content="2026-11-30">'
    '<meta name="author" content="R. Writer"></head><body>'
    "<article><h1>Harbour authority reopens the northern port</h1>"
    + "".join(f"<p>{p}</p>" for p in _PARAGRAPHS)
    + "</article></body></html>"
)
