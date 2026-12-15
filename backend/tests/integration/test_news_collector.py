"""Phase 04: the AI News Collector as a step of a collection run, against
real Postgres. Skipped unless TEST_DATABASE_URL is set.

No test here touches the network or a real model. Search results and pages
are recorded fixtures (fixtures/news_collector/) served by a fake
`requests.get` that refuses any other URL; DNS and sockets are blocked
outright; the worker LLM is a stubbed `llm_client.chat_completion` returning
recorded replies (fixtures/news_collector/llm_replies.json); candidate
screening gets deterministic embeddings.
"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import Request

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").strip(),
    reason="Set TEST_DATABASE_URL to a scratch Postgres to run integration tests - see tests/integration/README.md",
)

FIXTURES = Path(__file__).parent / "fixtures" / "news_collector"
REPLIES = json.loads((FIXTURES / "llm_replies.json").read_text(encoding="utf-8"))
TARGET_DAY = "2026-11-30"
TOPICS = [{
    "key": "beirut_port",
    "label": "Port of Beirut",
    "description": "Operations, labour disputes, reconstruction and trade at the Port of Beirut.",
    "max_share": 1.0,
    "queries": {"en": ["Beirut port strike"], "ar": ["إضراب مرفأ بيروت"]},
}]
PAGES = {
    "https://wire.example.com/world/2026/11/30/beirut-port-strike": "article_port_strike_wire.html",
    "https://regional.example.org/news/port-strike-day-one": "article_port_strike_regional.html",
    "https://business.example.com/economy/beirut-silos": "article_port_grain.html",
}


class FakeResponse:
    def __init__(self, url, body: bytes, status=200):
        self.url = url
        self.status_code = status
        self.content = body
        self.text = body.decode("utf-8")
        self.ok = status < 400

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return json.loads(self.text)


class RecordedWeb:
    """Serves the recorded fixtures; anything else is a test failure."""

    def __init__(self):
        self.requests: list[str] = []

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True, **_):
        self.requests.append(url)
        parsed = urlparse(url)
        if parsed.netloc == "news.google.com" and parsed.path == "/rss/search":
            lang = parse_qs(parsed.query).get("hl", ["en-US"])[0]
            name = "google_news_ar.xml" if lang == "ar" else "google_news_en.xml"
            return FakeResponse(url, (FIXTURES / name).read_bytes())
        if url in PAGES:
            return FakeResponse(url, (FIXTURES / PAGES[url]).read_bytes())
        if parsed.netloc.endswith(".example.net"):
            return FakeResponse(url, b"<html><body>Not found</body></html>", status=404)
        raise AssertionError(f"unexpected network request: {url}")

    def post(self, url, *args, **kwargs):
        raise AssertionError(f"unexpected network POST: {url}")


class RecordedLLM:
    """Stands in for llm_client.chat_completion with recorded replies."""

    def __init__(self, on_call=None):
        self.calls: list[str] = []
        self.on_call = on_call

    def __call__(self, *, messages, **kwargs):
        system, user = messages[0]["content"], messages[-1]["content"]
        if "plan web searches" in system:
            step, reply = "planner", REPLIES["planner"]
        elif "news editor sorting search results" in system:
            step, reply = "triage", REPLIES["triage"]
        elif "check a list of news events for duplicates" in system:
            step, reply = "dedupe", REPLIES["dedupe"]
        elif "write one entry" in system:
            step = "writer"
            reply = REPLIES["writer"]["silos" if "grain silos" in user else "strike"]
        else:
            raise AssertionError(f"unexpected LLM prompt: {system[:80]!r}")
        self.calls.append(step)
        if self.on_call:
            self.on_call(step)
        return json.dumps(reply)


def _fake_embeddings(texts, role="passage"):
    """Port/strike/silo text points one way, everything else the other -
    so the football result is clearly off-topic."""
    out = []
    for text in texts:
        on_topic = any(word in (text or "").lower() for word in ("port", "beirut", "silo"))
        out.append({"embedding_json": [1.0, 0.0] if on_topic else [0.0, 1.0]})
    return out


@pytest.fixture
def ncdb(clean_db):
    clean_db.execute(
        """
        truncate table sources, project_sources, collection_runs, collection_run_sources,
            collection_observations, article_origins, removed_article_projects, collection_run_screenings,
            project_collection_settings, news_collector_runs, news_collector_steps,
            news_collector_candidates, news_collector_items, users, sessions
        restart identity cascade
        """
    )
    yield clean_db


@pytest.fixture
def offline(monkeypatch):
    """Collection on, the fake web and LLM installed, and the real network
    unreachable."""
    import config
    import llm_client
    import requests
    from services.news_collector import retrieval, screening

    def no_network(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    web = RecordedWeb()
    monkeypatch.setattr(requests, "get", web.get)
    monkeypatch.setattr(requests, "post", web.post)
    llm = RecordedLLM()
    monkeypatch.setattr(llm_client, "chat_completion", llm)
    monkeypatch.setattr(screening, "get_embeddings", _fake_embeddings)
    # The SSRF guard resolves DNS; the recorded hosts are public by fiat.
    monkeypatch.setattr("services.news_collector.fetcher.is_url_safe", lambda url: url.startswith("https://"))
    monkeypatch.setattr(retrieval, "GOOGLE_NEWS_MIN_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(config, "COLLECTION_ENABLED", True)
    monkeypatch.setattr(config, "NEWS_COLLECTOR_MAX_DAYS_BACK", 100000)
    monkeypatch.setattr(config, "NEWS_COLLECTOR_REFRESH_HOURS", 6)
    monkeypatch.setattr(config, "NEWS_COLLECTOR_RELEVANCE_SCREENING_MODE", "enforce")
    for flag in ("NEWS_COLLECTOR_GDELT", "NEWS_COLLECTOR_DEEPSEEK_SEARCH", "NEWS_COLLECTOR_DEEPSEEK_FETCH_FALLBACK",
                 "NEWS_COLLECTOR_YAHOO_FINANCE"):
        monkeypatch.setattr(config, flag, False)
    monkeypatch.setattr(config, "NEWS_COLLECTOR_DISCOVERY_PROVIDER", "off")
    monkeypatch.setattr(config, "NEWS_COLLECTOR_GOOGLE_NEWS", True)
    return {"web": web, "llm": llm}


def _project(db, name="Beirut desk"):
    return int(db.fetch_one("insert into projects (name, mode) values (%s, 'sentiment') returning id", (name,))["id"])


def _enable(project_id, **overrides):
    from services.news_collector import settings_store

    payload = {"enabled": True, "language": "en", "count": 5, "timezone": "Asia/Beirut", "topics": TOPICS}
    payload.update(overrides)
    # Saved directly: the API validates the date against "today".
    settings = settings_store.validate(payload)
    settings["news_collector_date"] = None
    import db
    from psycopg.types.json import Jsonb

    db.execute(
        """
        insert into project_collection_settings (project_id, news_collector_enabled, news_collector_language,
            news_collector_count, news_collector_timezone, news_collector_topics)
        values (%s, %s, %s, %s, %s, %s)
        on conflict (project_id) do update set news_collector_enabled = excluded.news_collector_enabled,
            news_collector_language = excluded.news_collector_language,
            news_collector_count = excluded.news_collector_count,
            news_collector_timezone = excluded.news_collector_timezone,
            news_collector_topics = excluded.news_collector_topics
        """,
        (project_id, settings["news_collector_enabled"], settings["news_collector_language"],
         settings["news_collector_count"], settings["news_collector_timezone"], Jsonb(settings["news_collector_topics"])),
    )


def _run(db, project_id, **options):
    from services.collection import runs_store
    from psycopg.types.json import Jsonb

    # One active run per project: finish the previous one, as the worker would.
    previous = runs_store.active_run_for_project(project_id, include_stale=True)
    if previous:
        runs_store.update_run(previous["id"], status="success", stage="done")
    run = runs_store.create_run(project_id)
    opts = {"crawl": False, "news_collector": True, "target_date": TARGET_DAY, **options}
    db.execute("update collection_runs set status = 'running', stage = 'collect', options = %s where id = %s",
               (Jsonb(opts), run["id"]))
    return db.fetch_one("select * from collection_runs where id = %s", (run["id"],))


def _never():
    return False


class TestNewsCollectorStep:
    def test_full_run_screens_triages_and_saves_with_provenance(self, ncdb, offline):
        from services.news_collector.collection_step import run_news_collector_step

        pid = _project(ncdb)
        _enable(pid)
        run = _run(ncdb, pid)

        summary = run_news_collector_step(run, should_cancel=_never)

        assert summary["status"] == "success", summary
        assert summary["reason"] == "fewer_than_requested"
        assert summary["candidates"] == 4  # the off-day result never became a candidate
        assert summary["screened"] == 4 and summary["dropped"] == 1
        assert (summary["saved"], summary["articles_new"], summary["articles_existing"]) == (2, 2, 0)
        assert summary["error"] is None
        assert offline["llm"].calls.count("writer") == 2
        # The football event names only a screened-out candidate, so triage
        # keeps two events - which is when dedupe runs.
        assert offline["llm"].calls.count("dedupe") == 1
        # The sports page was screened out, so it was never fetched.
        assert not any("sports.example.net" in url for url in offline["web"].requests)

        briefing = ncdb.fetch_one("select * from news_collector_runs where collection_run_id = %s", (run["id"],))
        assert briefing["status"] == "success" and briefing["screening_mode"] == "enforce"
        assert briefing["target_date"].isoformat() == TARGET_DAY and briefing["language"] == "en"
        steps = {row["step"]: row for row in ncdb.fetch_all(
            "select step, status, detail from news_collector_steps where news_collector_run_id = %s", (briefing["id"],))}
        assert steps["indicators"]["status"] == "skipped"
        for name in ("plan", "retrieve", "screen", "triage", "select", "fetch", "write", "save"):
            assert steps[name]["status"] == "success", name
        assert steps["screen"]["detail"]["dropped"] == 1

        candidates = ncdb.fetch_all(
            "select candidate_id, url, screening_decision, included, event_id, selected "
            "from news_collector_candidates where news_collector_run_id = %s order by candidate_id", (briefing["id"],))
        assert [c["candidate_id"] for c in candidates] == [1, 2, 3, 4]
        sports = candidates[2]
        assert sports["screening_decision"] == "not_relevant" and sports["included"] is False
        assert sports["event_id"] is None
        assert candidates[0]["selected"] and candidates[0]["event_id"] == candidates[1]["event_id"]

        screenings = ncdb.fetch_all(
            "select subject, decision, included, action, url from collection_run_screenings where run_id = %s "
            "order by id", (run["id"],))
        assert len(screenings) == 4 and {s["subject"] for s in screenings} == {"briefing_candidate"}
        dropped = [s for s in screenings if s["action"] == "dropped"]
        assert len(dropped) == 1 and dropped[0]["url"] == "https://sports.example.net/football/late-goal"
        assert dropped[0]["decision"] == "not_relevant" and dropped[0]["included"] is False

        items = ncdb.fetch_all(
            "select i.rank, i.kind, i.outcome, a.id, a.url, a.title, a.source_url, a.analysis_status, "
            "a.published_precision, a.source_provenance from news_collector_items i "
            "join articles a on a.id = i.article_id where i.news_collector_run_id = %s order by i.rank",
            (briefing["id"],))
        assert [item["rank"] for item in items] == [1, 2]
        first = items[0]
        assert first["url"] == ("https://wire.example.com/world/2026/11/30/beirut-port-strike"
                                f"#strata-briefing-20261130-en")
        assert first["title"].startswith("Beirut port workers strike")
        assert first["analysis_status"] == "pending" and first["published_precision"] == "exact"
        assert first["source_url"] == f"news-collector://project/{pid}"
        assert first["source_provenance"]["collection_platform"] == "news_collector"
        assert first["source_provenance"]["publisher"] == "Wire Example"

        # Observations, provenance and the project link, like any collected article.
        for item in items:
            obs = ncdb.fetch_all("select * from collection_observations where article_id = %s", (item["id"],))
            assert len(obs) == 1
            assert obs[0]["source_key"] == "news_collector" and obs[0]["source_type"] == "news_collector"
            meta = obs[0]["origin_metadata"]["news_collector"]
            assert meta["briefing_id"] == briefing["id"] and meta["target_date"] == TARGET_DAY
            origin = ncdb.fetch_one("select * from article_origins where article_id = %s", (item["id"],))
            assert origin["first_seen_kind"] == "collection"
            assert origin["first_seen_collection_run_id"] == run["id"]
            assert ncdb.fetch_one("select 1 as ok from article_projects where article_id = %s and project_id = %s",
                                  (item["id"], pid))
        strike_obs = ncdb.fetch_one("select origin_metadata from collection_observations where article_id = %s",
                                    (first["id"],))
        assert sorted(strike_obs["origin_metadata"]["news_collector"]["source_urls"]) == sorted([
            "https://wire.example.com/world/2026/11/30/beirut-port-strike",
            "https://regional.example.org/news/port-strike-day-one",
        ])

        source_row = ncdb.fetch_one(
            "select * from collection_run_sources where run_id = %s and source_key = 'news_collector'", (run["id"],))
        assert source_row["status"] == "success" and source_row["source_type"] == "news_collector"
        assert source_row["articles_new"] == 2 and source_row["observations"] == 2
        assert source_row["content_filtered"] == 1
        counts = ncdb.fetch_one("select articles_new, observations from collection_runs where id = %s", (run["id"],))
        assert (counts["articles_new"], counts["observations"]) == (2, 2)

    def test_second_call_for_the_same_run_is_a_no_op(self, ncdb, offline):
        from services.news_collector.collection_step import run_news_collector_step

        pid = _project(ncdb)
        _enable(pid)
        run = _run(ncdb, pid)
        first = run_news_collector_step(run, should_cancel=_never)
        calls, requests_made = len(offline["llm"].calls), len(offline["web"].requests)

        again = run_news_collector_step(run, should_cancel=_never)

        assert again == first
        assert len(offline["llm"].calls) == calls and len(offline["web"].requests) == requests_made
        assert ncdb.fetch_one("select count(*)::int as n from news_collector_runs")["n"] == 1
        assert ncdb.fetch_one("select count(*)::int as n from collection_observations")["n"] == 2

    def test_rerun_after_an_interrupted_attempt_converges(self, ncdb, offline):
        from services.news_collector.collection_step import run_news_collector_step

        pid = _project(ncdb)
        _enable(pid)
        run = _run(ncdb, pid)
        run_news_collector_step(run, should_cancel=_never)
        # As if the worker died after saving: the briefing never closed.
        ncdb.execute("update news_collector_runs set status = 'running' where collection_run_id = %s", (run["id"],))

        summary = run_news_collector_step(run, should_cancel=_never)

        assert summary["status"] == "success"
        assert (summary["saved"], summary["articles_new"]) == (2, 2)
        briefing = ncdb.fetch_one("select attempt from news_collector_runs where collection_run_id = %s", (run["id"],))
        assert briefing["attempt"] == 2
        # Same articles, same observations: re-saving was a no-op in ingestion.
        assert ncdb.fetch_one("select count(*)::int as n from articles")["n"] == 2
        assert ncdb.fetch_one("select count(*)::int as n from collection_observations")["n"] == 2
        assert ncdb.fetch_one("select count(*)::int as n from news_collector_items")["n"] == 2
        # The screening audit is per attempt, not appended twice.
        assert ncdb.fetch_one(
            "select count(*)::int as n from collection_run_screenings where run_id = %s", (run["id"],))["n"] == 4

    def test_a_recent_briefing_for_the_same_day_is_reused_unless_forced(self, ncdb, offline):
        from services.news_collector.collection_step import run_news_collector_step

        pid = _project(ncdb)
        _enable(pid)
        run_news_collector_step(_run(ncdb, pid), should_cancel=_never)
        calls = len(offline["llm"].calls)

        reused = run_news_collector_step(_run(ncdb, pid), should_cancel=_never)
        assert (reused["status"], reused["reason"]) == ("skipped", "recent_success")
        assert len(offline["llm"].calls) == calls

        forced = run_news_collector_step(_run(ncdb, pid, force=True), should_cancel=_never)
        assert forced["status"] == "success"
        # Same pages, same day and language: the articles already exist.
        assert (forced["articles_new"], forced["articles_existing"]) == (0, 2)

    def test_cancellation_between_steps(self, ncdb, offline):
        from services.news_collector.collection_step import run_news_collector_step

        pid = _project(ncdb)
        _enable(pid)
        run = _run(ncdb, pid)
        cancelled = {"flag": False}
        offline["llm"].on_call = lambda step: cancelled.update(flag=cancelled["flag"] or step == "triage")

        summary = run_news_collector_step(run, should_cancel=lambda: cancelled["flag"])

        assert (summary["status"], summary["reason"]) == ("cancelled", "cancelled")
        assert summary["saved"] == 0
        assert "writer" not in offline["llm"].calls
        assert not any(url in PAGES for url in offline["web"].requests)  # never got to fetch
        briefing = ncdb.fetch_one("select id, status from news_collector_runs where collection_run_id = %s", (run["id"],))
        assert briefing["status"] == "cancelled"
        steps = {r["step"]: r["status"] for r in ncdb.fetch_all(
            "select step, status from news_collector_steps where news_collector_run_id = %s", (briefing["id"],))}
        assert steps["triage"] == "success" and "fetch" not in steps and "save" not in steps
        assert ncdb.fetch_one("select count(*)::int as n from articles")["n"] == 0
        source_row = ncdb.fetch_one(
            "select status from collection_run_sources where run_id = %s and source_key = 'news_collector'", (run["id"],))
        assert source_row["status"] == "cancelled"

    def test_an_unusable_model_stops_before_searching(self, ncdb, offline, monkeypatch):
        import llm_client
        from llm_client import LLMAuthError
        from services.news_collector.collection_step import run_news_collector_step

        calls = []

        def unauthorized(**kwargs):
            calls.append(kwargs)
            raise LLMAuthError("401 Unauthorized")

        monkeypatch.setattr(llm_client, "chat_completion", unauthorized)
        pid = _project(ncdb)
        _enable(pid)
        run = _run(ncdb, pid)

        summary = run_news_collector_step(run, should_cancel=_never)

        assert (summary["status"], summary["reason"]) == ("failed", "llm_unusable")
        assert len(calls) == 1  # the planner; nothing searched, screened or triaged for it
        assert offline["web"].requests == []
        briefing = ncdb.fetch_one("select id, note from news_collector_runs where collection_run_id = %s", (run["id"],))
        assert "llm_auth_error" in briefing["note"] and "401 Unauthorized" not in briefing["note"]
        steps = {r["step"]: (r["status"], r["detail"]) for r in ncdb.fetch_all(
            "select step, status, detail from news_collector_steps where news_collector_run_id = %s", (briefing["id"],))}
        assert steps["plan"][0] == "success"
        for name in ("retrieve", "screen", "triage", "select", "fetch", "write", "save"):
            assert steps[name][0] == "skipped", name
        source_row = ncdb.fetch_one(
            "select status from collection_run_sources where run_id = %s and source_key = 'news_collector'", (run["id"],))
        assert source_row["status"] == "failed"

    def test_cancelled_before_it_starts(self, ncdb, offline):
        from services.news_collector.collection_step import run_news_collector_step

        pid = _project(ncdb)
        _enable(pid)
        summary = run_news_collector_step(_run(ncdb, pid), should_cancel=lambda: True)
        assert summary["status"] == "cancelled"
        assert offline["llm"].calls == [] and offline["web"].requests == []


class TestDisabled:
    def test_collection_disabled_skips_without_network(self, ncdb, offline, monkeypatch):
        import config
        from services.news_collector.collection_step import run_news_collector_step

        monkeypatch.setattr(config, "COLLECTION_ENABLED", False)
        pid = _project(ncdb)
        _enable(pid)
        summary = run_news_collector_step(_run(ncdb, pid), should_cancel=_never)

        assert (summary["status"], summary["reason"]) == ("skipped", "collection_disabled")
        assert offline["web"].requests == [] and offline["llm"].calls == []
        assert ncdb.fetch_one("select count(*)::int as n from articles")["n"] == 0

    def test_project_not_enabled_skips_without_network(self, ncdb, offline):
        from services.news_collector.collection_step import run_news_collector_step

        pid = _project(ncdb)
        _enable(pid, enabled=False)
        run = _run(ncdb, pid)
        summary = run_news_collector_step(run, should_cancel=_never)

        assert (summary["status"], summary["reason"]) == ("skipped", "project_not_enabled")
        assert offline["web"].requests == [] and offline["llm"].calls == []
        row = ncdb.fetch_one(
            "select status, fetch_note from collection_run_sources where run_id = %s and source_key = 'news_collector'",
            (run["id"],))
        assert row["status"] == "skipped" and "not enabled" in row["fetch_note"]

    def test_project_without_settings_row_is_not_enabled(self, ncdb, offline):
        from services.news_collector.collection_step import run_news_collector_step

        pid = _project(ncdb)
        summary = run_news_collector_step(_run(ncdb, pid), should_cancel=_never)
        assert (summary["status"], summary["reason"]) == ("skipped", "project_not_enabled")
        assert offline["web"].requests == []

    def test_run_that_did_not_ask_for_it_records_nothing(self, ncdb, offline):
        from services.news_collector.collection_step import run_news_collector_step

        pid = _project(ncdb)
        _enable(pid)
        run = _run(ncdb, pid, news_collector=False)
        summary = run_news_collector_step(run, should_cancel=_never)
        assert (summary["status"], summary["reason"]) == ("skipped", "not_requested")
        assert ncdb.fetch_one("select count(*)::int as n from news_collector_runs")["n"] == 0

    def test_ingestion_refuses_the_pseudo_source_in_a_run_without_it(self, ncdb, offline):
        from services.collection.ingest import IngestionError, ingest_article
        from services.news_collector.runner import pseudo_source

        pid = _project(ncdb)
        run = _run(ncdb, pid, news_collector=False)
        with pytest.raises(IngestionError) as excinfo:
            ingest_article(pid, run["id"], pseudo_source(pid),
                           {"url": "https://wire.example.com/x#strata-briefing-20261130-en", "title": "T", "text": "Body"})
        assert excinfo.value.code == "source_not_linked"


class TestNewsCollectorApi:
    @pytest.fixture
    def client(self, ncdb):
        from fastapi.testclient import TestClient

        import main
        from services.auth import auth, users_store

        def fake_current_user(request: Request):
            user_id = request.headers.get("X-Test-User")
            if not user_id:
                from fastapi import HTTPException
                raise HTTPException(status_code=401)
            request.state.session = {"csrf_token": "test-csrf"}
            return users_store.get_user_by_id(int(user_id))

        main.app.dependency_overrides[auth.get_current_user] = fake_current_user
        try:
            yield TestClient(main.app)
        finally:
            main.app.dependency_overrides.clear()

    def _user(self, name, role, project_ids=()):
        import db
        from services.auth import users_store
        from services.auth.permissions_store import get_role_by_name

        user = users_store.create_user(name, f"{name}@example.test", "a-long-test-password-123",
                                       get_role_by_name(role)["id"])
        for pid in project_ids:
            db.execute("insert into project_users (project_id, user_id) values (%s, %s)", (pid, user["id"]))
        return {"X-Test-User": str(user["id"]), "X-CSRF-Token": "test-csrf"}

    def test_history_detail_and_settings(self, ncdb, offline, client):
        from services.news_collector.collection_step import run_news_collector_step

        visible, hidden = _project(ncdb, "Visible"), _project(ncdb, "Hidden")
        _enable(visible)
        _enable(hidden)
        run_news_collector_step(_run(ncdb, visible), should_cancel=_never)
        run_news_collector_step(_run(ncdb, hidden), should_cancel=_never)
        viewer = self._user("viewer_nc", "viewer", [visible])
        editor = self._user("editor_nc", "editor", [visible])

        history = client.get(f"/api/projects/{visible}/news-collector/runs", headers=viewer)
        assert history.status_code == 200
        runs = history.json()["runs"]
        assert len(runs) == 1 and runs[0]["status"] == "success" and history.json()["total"] == 1
        detail = client.get(f"/api/news-collector/runs/{runs[0]['id']}", headers=viewer).json()
        assert [step["step"] for step in detail["steps"]][:2] == ["indicators", "plan"]
        assert len(detail["candidates"]) == 4 and len(detail["screenings"]) == 4
        assert [item["article_id"] for item in detail["items"]] and detail["items"][0]["published_date"].startswith(TARGET_DAY)

        hidden_briefing = ncdb.fetch_one(
            "select id from news_collector_runs where project_id = %s", (hidden,))["id"]
        assert client.get(f"/api/projects/{hidden}/news-collector/runs", headers=viewer).status_code == 404
        assert client.get(f"/api/news-collector/runs/{hidden_briefing}", headers=viewer).status_code == 404
        assert client.get(f"/api/projects/{hidden}/news-collector/settings", headers=viewer).status_code == 404
        assert client.get("/api/news-collector/runs/999999", headers=viewer).status_code == 404

        settings = client.get(f"/api/projects/{visible}/news-collector/settings", headers=viewer).json()
        assert settings["settings"]["news_collector_enabled"] is True
        assert settings["defaults"]["topics"]  # the template, for the editor
        # Viewers read; only projects.update may change settings.
        assert client.put(f"/api/projects/{visible}/news-collector/settings", json={"count": 7},
                          headers=viewer).status_code == 403
        saved = client.put(f"/api/projects/{visible}/news-collector/settings",
                           json={"count": 7, "language": "ar", "topics": None}, headers=editor)
        assert saved.status_code == 200
        body = saved.json()["settings"]
        assert (body["news_collector_count"], body["news_collector_language"], body["news_collector_topics"]) == (7, "ar", None)
        assert client.put(f"/api/projects/{visible}/news-collector/settings", json={"count": 0},
                          headers=editor).json() == {"error": "invalid_count"}
        assert client.put(f"/api/projects/{hidden}/news-collector/settings", json={"count": 7},
                          headers=editor).status_code == 404

    def test_day_view_and_export(self, ncdb, offline, client):
        from services.news_collector.collection_step import run_news_collector_step

        visible, hidden = _project(ncdb, "Visible"), _project(ncdb, "Hidden")
        _enable(visible)
        _enable(hidden)
        run_news_collector_step(_run(ncdb, visible), should_cancel=_never)
        viewer = self._user("viewer_day", "viewer", [visible])

        # No day given: the newest day that saved anything.
        day = client.get(f"/api/projects/{visible}/news-collector", headers=viewer)
        assert day.status_code == 200, day.text
        body = day.json()
        assert (body["date"], body["language"]) == (TARGET_DAY, "en")
        assert body["run"]["status"] == "success"
        assert [item["rank"] for item in body["items"]] == [1, 2]
        first = body["items"][0]
        assert first["topic"] == "beirut_port" and first["topic_label"] == "Port of Beirut"
        assert first["source_url"] == "https://wire.example.com/world/2026/11/30/beirut-port-strike"
        assert first["published_date"].startswith(TARGET_DAY) and first["article_id"]
        assert body["days"] == [{"date": TARGET_DAY, "language": "en", "items_saved": 2}]

        # A later briefing for the same day that saved nothing doesn't hide it.
        ncdb.execute(
            "insert into news_collector_runs (collection_run_id, project_id, status, stage, target_date, language, "
            "items_saved, started_at) select id, %s, 'empty', 'done', %s, 'en', 0, now() + interval '1 hour' "
            "from collection_runs where project_id = %s limit 1 on conflict do nothing",
            (visible, TARGET_DAY, visible))
        again = client.get(f"/api/projects/{visible}/news-collector", params={"date": TARGET_DAY, "language": "en"},
                           headers=viewer).json()
        assert again["run"]["id"] == body["run"]["id"]

        compact = client.get(f"/api/projects/{visible}/news-collector",
                             params={"date": TARGET_DAY, "language": "en", "format": "compact"}, headers=viewer).json()
        assert len(compact) == 2
        for item in compact:
            assert set(item) == {"title", "text", "published_date", "source_url", "topic", "topic_label"}
            assert item["source_url"].startswith("https://") and "#" not in item["source_url"]

        other = client.get(f"/api/projects/{visible}/news-collector", params={"date": "2026-11-29", "language": "ar"},
                           headers=viewer).json()
        assert other["run"] is None and other["items"] == [] and other["date"] == "2026-11-29"
        assert client.get(f"/api/projects/{visible}/news-collector", params={"date": "yesterday"},
                          headers=viewer).json() == {"error": "invalid_date"}
        assert client.get(f"/api/projects/{visible}/news-collector", params={"language": "fr"},
                          headers=viewer).json() == {"error": "invalid_language"}
        assert client.get(f"/api/projects/{visible}/news-collector", params={"format": "csv"},
                          headers=viewer).json() == {"error": "invalid_format"}
        assert client.get(f"/api/projects/{hidden}/news-collector", headers=viewer).status_code == 404

    def test_workflow(self, ncdb, offline, client):
        visible, hidden = _project(ncdb, "Visible"), _project(ncdb, "Hidden")
        _enable(visible)
        viewer = self._user("viewer_wf", "viewer", [visible])

        template = client.get("/api/news-collector/workflow", headers=viewer)
        assert template.status_code == 200
        body = template.json()
        assert body["project_enabled"] is None and body["topics_source"] == "template"
        assert [stage["key"] for stage in body["stages"]] == [
            "indicators", "plan", "retrieve", "screen", "triage", "select", "fetch", "write", "validate", "save"]
        assert {prompt["key"] for prompt in body["prompts"]} == {
            "indicator_extract", "indicator_writer", "discovery", "planner", "triage", "dedupe", "writer"}
        assert all(prompt["text"] for prompt in body["prompts"])

        project = client.get("/api/news-collector/workflow", params={"project_id": visible}, headers=viewer).json()
        assert project["project_enabled"] is True and project["topics_source"] == "project"
        assert [topic["key"] for topic in project["topics"]] == ["beirut_port"]
        assert (project["language"], project["count"]) == ("en", 5)
        # Names only: no key, base URL or endpoint anywhere in the answer.
        flat = json.dumps(project)
        for secret in ("api_key", "base_url", "http://", "https://api."):
            assert secret not in flat

        assert client.get("/api/news-collector/workflow", params={"project_id": hidden},
                          headers=viewer).status_code == 404


class TestThroughTheWorker:
    """The acceptance path: a queued collection run that asks only for the
    News Collector is claimed and executed by the real worker, against the
    recorded responses, and lands like any other run."""

    def test_worker_runs_the_step_and_closes_the_run(self, ncdb, offline, monkeypatch):
        import config
        from collector import worker
        from services.collection import runs_store

        monkeypatch.setattr(config, "COLLECTION_RELEVANCE_SCREENING_MODE", "off")
        monkeypatch.setattr(config, "COLLECTOR_SCHEDULER_ENABLED", False)
        pid = _project(ncdb)
        _enable(pid)
        run = runs_store.create_run(pid, options={"news_collector": True, "target_date": TARGET_DAY})
        assert run["options"]["crawl"] is False

        final = worker.run_once("w-news")

        assert final["id"] == run["id"]
        assert final["status"] == "success", final
        sources = runs_store.get_run_sources(run["id"])
        assert [(s["source_key"], s["status"]) for s in sources] == [("news_collector", "success")]
        # The step's own row is kept, not overwritten by the worker.
        assert sources[0]["content_filtered"] == 1
        assert final["articles_new"] == 2 and final["sources_succeeded"] == 1
        linked = ncdb.fetch_one(
            "select count(*) as n from article_projects ap join article_origins o on o.article_id = ap.article_id "
            "where ap.project_id = %s and o.first_seen_kind = 'collection'", (pid,))
        assert linked["n"] == 2
        assert offline["llm"].calls.count("writer") == 2

    def test_worker_with_collection_disabled_never_reaches_the_step(self, ncdb, offline, monkeypatch):
        import config
        from collector import worker
        from services.collection import runs_store

        pid = _project(ncdb)
        _enable(pid)
        runs_store.create_run(pid, options={"news_collector": True, "target_date": TARGET_DAY})
        monkeypatch.setattr(config, "COLLECTION_ENABLED", False)

        assert worker.main(["--once"]) == worker.EXIT_DISABLED
        assert offline["web"].requests == [] and offline["llm"].calls == []
