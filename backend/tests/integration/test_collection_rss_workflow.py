"""Phase 03 acceptance: RSS collection -> articles -> analysis, end to end,
against real Postgres. Skipped unless TEST_DATABASE_URL is set; the crawl
tests are also skipped when Scrapy/trafilatura aren't installed
(requirements-collector.txt).

* a local HTTP server serves an RSS feed and its article page (nothing leaves
  the machine; COLLECTION_ALLOW_PRIVATE_HOSTS is set for the crawl
  subprocess only);
* the real worker (`collector.worker.run_once`) claims and crawls a run twice
  - one article, two observations, one project link;
* analysis runs through the real analysis pipeline with a deterministic model
  fixture standing in for the LLM/HF stages;
* the directly collected article matches the same record imported as JSONL
  through the document import path;
* with collection disabled, upload, analysis and reports keep working and no
  collection run can start.
"""

from __future__ import annotations

import http.server
import importlib.util
import json
import os
import socketserver
import threading

import pytest
from fastapi import Request

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").strip(),
    reason="Set TEST_DATABASE_URL to a scratch Postgres to run integration tests - see tests/integration/README.md",
)

needs_collector = pytest.mark.skipif(
    importlib.util.find_spec("scrapy") is None or importlib.util.find_spec("trafilatura") is None,
    reason="Collector extras not installed (pip install -r requirements-collector.txt)",
)

ARTICLE_TITLE = "Harbour authority reopens the northern port"
ARTICLE_PARAGRAPHS = [
    "The harbour authority reopened the northern port on Monday morning after a three-day closure "
    "caused by the storm that swept the coast late last week.",
    "Officials said container traffic would resume gradually, with priority given to vessels carrying "
    "fuel and grain that had been waiting at anchor outside the breakwater since Friday.",
    "Dock workers spent the weekend clearing debris from the quays, and engineers inspected the cranes "
    "before the first ship was allowed to berth shortly after dawn.",
    "The authority expects normal operations to return by the end of the week if the weather holds.",
]
PUBLISHED = "Mon, 30 Nov 2026 08:15:00 +0200"


def _article_html():
    body = "".join(f"<p>{p}</p>" for p in ARTICLE_PARAGRAPHS)
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{ARTICLE_TITLE}</title>
<meta name="author" content="R. Writer"></head><body>
<nav><a href="/">Home</a></nav>
<article><h1>{ARTICLE_TITLE}</h1>{body}</article>
<footer>Example Coast News</footer></body></html>"""


def _feed_xml(base):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>Example Coast News</title><link>{base}/</link><description>Local news</description>
<item><title>{ARTICLE_TITLE}</title><link>{base}/news/port-reopens</link>
<guid>{base}/news/port-reopens</guid><pubDate>{PUBLISHED}</pubDate>
<description>The northern port reopened.</description></item>
</channel></rss>"""


@pytest.fixture
def feed_server():
    """A local HTTP server for the feed and its article page."""
    state = {"base": ""}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's naming
            if self.path == "/feed.xml":
                body, ctype = _feed_xml(state["base"]).encode(), "application/rss+xml"
            elif self.path == "/news/port-reopens":
                body, ctype = _article_html().encode(), "text/html; charset=utf-8"
            elif self.path == "/robots.txt":
                body, ctype = b"User-agent: *\nAllow: /\n", "text/plain"
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    state["base"] = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state["base"]
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def cdb(clean_db):
    clean_db.execute(
        """
        truncate table sources, project_sources, collection_runs, collection_run_sources,
            collection_observations, article_origins, removed_article_projects,
            pipeline_runs, article_analyses, users, sessions, project_collection_settings,
            collection_run_screenings, collection_workers
        restart identity cascade
        """
    )
    yield clean_db


@pytest.fixture
def collection_env(monkeypatch):
    """Collection on, for this process (config) and the crawl subprocess (env)."""
    import config

    env = {
        "COLLECTION_ENABLED": "true",
        "COLLECTION_ALLOW_PRIVATE_HOSTS": "true",
        "COLLECTION_DOWNLOAD_DELAY": "0",
        "COLLECTION_ROBOTSTXT_OBEY": "false",
        "COLLECTION_MIN_TEXT_CHARS": "200",
        "COLLECTOR_HEARTBEAT_SECONDS": "1",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(config, "COLLECTION_ENABLED", True)
    monkeypatch.setattr(config, "COLLECTION_ALLOW_PRIVATE_HOSTS", True)
    monkeypatch.setattr(config, "COLLECTOR_HEARTBEAT_SECONDS", 1.0)
    # Relevance screening has its own tests (test_collection_operations.py);
    # here it would only load the embedding model.
    monkeypatch.setattr(config, "COLLECTION_RELEVANCE_SCREENING_MODE", "off")


def deterministic_analysis(article, project_context="", point_of_view=None):
    """The model fixture: what analysis would return, decided by the text
    alone so every run gives the same answer."""
    from services.articles.analysis_defaults import DEFAULT_ENRICHMENT

    text = f"{article.get('title') or ''} {article.get('text') or ''}".lower()
    sentiment = "positive" if "reopen" in text else "neutral"
    now = "2026-12-01T00:00:00+00:00"
    return {
        **DEFAULT_ENRICHMENT,
        "summary": (article.get("title") or "")[:200],
        "overall_sentiment": sentiment,
        "sentiment": sentiment,
        "sentiment_status": "ran_via_llm",
        "sentiment_model": "fixture:deterministic",
        "article_category": "event_report",
        "language": "en",
        "source_language": "en",
        "analysis_model": "fixture:deterministic",
        "analysis_status": "success",
        "analysis_error": None,
        "analysis_started_at": now,
        "analysis_finished_at": now,
        "analyzed_at": now,
        "insight_json": {"sentiment_reason": "fixture", "market_report": False},
    }


@pytest.fixture
def fixture_model(monkeypatch):
    from services.articles import reanalyze
    from services.pipeline import pipeline

    def no_screening(*args, **kwargs):
        raise RuntimeError("relevance screening is not part of this test")

    monkeypatch.setattr(reanalyze, "analyze_article", deterministic_analysis)
    monkeypatch.setattr(pipeline, "screen_project_articles", no_screening)
    monkeypatch.setattr(pipeline, "generate_idea_comparisons", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "generate_for_run", lambda *a, **k: None)
    monkeypatch.setattr(pipeline.report_predictions, "start_after_analysis", lambda *a, **k: None)


def _project(db, name):
    return int(db.fetch_one("insert into projects (name, mode) values (%s, 'sentiment') returning id", (name,))["id"])


def _feed_source(project_id, base):
    from services.collection import sources_store

    source = sources_store.create_source({"url": f"{base}/feed.xml", "name": "Example Coast News", "source_type": "rss"})
    sources_store.link_source(project_id, source["id"])
    return source


def _analyze(project_id):
    from services.pipeline.pipeline import run_analysis_pipeline
    from services.pipeline.pipeline_runs import create_pipeline_run

    run = create_pipeline_run(status="queued", stage="queued", project_id=project_id)
    run_analysis_pipeline(run["id"], project_id, "pending")
    import db as _db

    return _db.fetch_one("select * from pipeline_runs where id = %s", (run["id"],))


def _import_jsonl(db, project_id, record, tmp_path):
    """The document-import path a JSONL export takes (records.py branch)."""
    from services.documents.records import parse_records
    from services.projects import project_document_articles

    path = tmp_path / "export.jsonl"
    path.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    parsed = parse_records(path, path.name)
    assert len(parsed.records) == 1 and not parsed.errors
    doc = db.fetch_one(
        "insert into project_documents (project_id, original_filename, storage_path, status) "
        "values (%s, %s, %s, 'processed') returning id", (project_id, path.name, str(path)))
    rec = parsed.records[0]
    cand = db.fetch_one(
        "insert into project_document_articles (project_id, document_id, title, summary, body, record_metadata, status) "
        "values (%s, %s, %s, %s, %s, %s::jsonb, 'pending') returning id",
        (project_id, doc["id"], rec["title"], rec.get("summary"), rec["body"], json.dumps(rec["metadata"])))
    project_document_articles.set_status(cand["id"], "approved")
    return doc["id"]


@needs_collector
class TestRssWorkflow:
    def test_two_runs_one_article_two_observations_then_analysis(self, cdb, feed_server, collection_env, fixture_model):
        from collector import worker
        from services.collection import runs_store

        pid = _project(cdb, "Coast")
        _feed_source(pid, feed_server)

        results = []
        for _ in range(2):
            run = runs_store.create_run(pid, trigger="manual")
            done = worker.run_once(owner="test-worker")
            assert done is not None and done["id"] == run["id"], done
            results.append(done)

        first, second = results
        assert first["status"] == "success", first
        assert (first["articles_new"], first["observations"]) == (1, 1)
        assert second["status"] == "success", second
        assert (second["articles_new"], second["articles_existing"], second["observations"]) == (0, 1, 1)

        articles = cdb.fetch_all("select * from articles")
        assert len(articles) == 1
        article = articles[0]
        assert article["url"] == f"{feed_server}/news/port-reopens"
        assert article["title"] == ARTICLE_TITLE
        assert "breakwater" in article["text"]
        assert article["analysis_status"] == "pending"
        assert article["published_at"].isoformat() == "2026-11-30T06:15:00+00:00"
        assert cdb.fetch_one("select count(*) as n from collection_observations")["n"] == 2
        assert cdb.fetch_one("select count(*) as n from article_projects where article_id = %s", (article["id"],))["n"] == 1
        origin = cdb.fetch_one("select * from article_origins where article_id = %s", (article["id"],))
        assert origin["first_seen_kind"] == "collection"
        assert origin["first_seen_collection_run_id"] == first["id"]
        sources = runs_store.get_run_sources(second["id"])
        assert [s["status"] for s in sources] == ["success"]

        # Collection never starts analysis by itself.
        assert cdb.fetch_one("select count(*) as n from pipeline_runs")["n"] == 0

        analysis_run = _analyze(pid)
        assert analysis_run["status"] == "success", analysis_run
        analyzed = cdb.fetch_one("select analysis_status, sentiment from articles where id = %s", (article["id"],))
        assert analyzed == {"analysis_status": "success", "sentiment": "positive"}

        # A third collection of the same unchanged page leaves the analysis alone.
        runs_store.create_run(pid)
        third = worker.run_once(owner="test-worker")
        assert third["status"] == "success" and third["articles_new"] == 0
        still = cdb.fetch_one("select analysis_status, sentiment from articles where id = %s", (article["id"],))
        assert still == analyzed

    def test_direct_collection_matches_jsonl_import(self, cdb, feed_server, collection_env, tmp_path):
        from collector import worker
        from services.collection import runs_store

        pid = _project(cdb, "Coast")
        _feed_source(pid, feed_server)
        runs_store.create_run(pid)
        assert worker.run_once(owner="test-worker")["status"] == "success"
        fields = "url, title, text, published, published_at, published_precision, author, content_hash"
        direct = cdb.fetch_one(f"select {fields}, source_provenance from articles")

        # The same record as a scraper-app style JSONL export, imported into a
        # fresh database state through the document path.
        record = {
            "url": direct["url"],
            "title": direct["title"],
            "text": direct["text"],
            "published": direct["published"],
            "author": direct["author"],
            "publisher": direct["source_provenance"].get("publisher"),
            "source_url": f"{feed_server}/feed.xml",
        }
        cdb.execute("truncate table articles, article_projects, article_origins, collection_observations restart identity cascade")
        pid2 = _project(cdb, "Imported")
        _import_jsonl(cdb, pid2, record, tmp_path)
        imported = cdb.fetch_one(f"select {fields}, source_provenance from articles")

        for key in ("url", "title", "text", "published_at", "published_precision", "author", "content_hash"):
            assert imported[key] == direct[key], key
        # Both remember the feed the article came from.
        assert imported["source_provenance"]["collection_source_url"] == direct["source_provenance"]["collection_source_url"]
        assert cdb.fetch_one("select first_seen_kind from article_origins")["first_seen_kind"] == "upload"

    def test_cancelled_run_stays_cancelled(self, cdb, feed_server, collection_env):
        from collector import worker
        from services.collection import runs_store

        pid = _project(cdb, "Coast")
        _feed_source(pid, feed_server)
        run = runs_store.create_run(pid)
        runs_store.cancel_run(run["id"])
        # A cancelled queued run is never claimed.
        assert worker.run_once(owner="test-worker") is None
        assert runs_store.get_run(run["id"])["status"] == "cancelled"
        assert cdb.fetch_one("select count(*) as n from articles")["n"] == 0


class TestCollectionDisabled:
    @pytest.fixture
    def client(self, cdb, monkeypatch):
        import config
        import main
        from fastapi.testclient import TestClient
        from services.auth import auth, users_store

        monkeypatch.setattr(config, "COLLECTION_ENABLED", False)

        def fake_current_user(request: Request):
            request.state.session = {"csrf_token": "test-csrf"}
            return users_store.get_user_by_id(int(request.headers.get("X-Test-User", "0")))

        main.app.dependency_overrides[auth.get_current_user] = fake_current_user
        try:
            yield TestClient(main.app)
        finally:
            main.app.dependency_overrides.clear()

    def test_upload_analysis_and_reports_work_without_collection(self, cdb, client, fixture_model, tmp_path):
        from collector import crawl, worker
        from services.auth import users_store
        from services.intelligence.intelligence import get_project_intelligence
        from services.projects.projects_store import get_project

        from services.auth.permissions_store import get_role_by_name

        admin = users_store.create_user("admin1", "admin1@example.test", "a-long-test-password-123",
                                        get_role_by_name("admin")["id"])
        headers = {"X-Test-User": str(admin["id"]), "X-CSRF-Token": "test-csrf"}
        pid = _project(cdb, "Offline")

        # Upload/import still works.
        _import_jsonl(cdb, pid, {
            "url": "https://offline.example/a/1",
            "title": "Ministry reopens the coastal road",
            "text": " ".join(ARTICLE_PARAGRAPHS),
            "published": "2026-11-29T10:00:00Z",
        }, tmp_path)
        assert cdb.fetch_one("select count(*) as n from articles")["n"] == 1

        # No collection run can start, through the API or the worker.
        response = client.post("/api/collection-runs", json={"project_id": pid}, headers=headers)
        assert response.status_code == 409 and response.json()["error"] == "collection_disabled"
        assert worker.main(["--once"]) == 2
        assert crawl.main(["crawl", "no-such-run"]) == 2
        assert cdb.fetch_one("select count(*) as n from collection_runs")["n"] == 0

        # Analysis and reports still work.
        run = _analyze(pid)
        assert run["status"] == "success", run
        intel = get_project_intelligence(get_project(pid), period="all")
        assert intel, "intelligence report is empty"
        assert client.get(f"/api/projects/{pid}/intelligence?period=all", headers=headers).status_code == 200
