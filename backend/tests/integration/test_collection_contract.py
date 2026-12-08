"""Phase 02: collection persistence, the ingestion contract and access control,
against real Postgres. Skipped unless TEST_DATABASE_URL is set.

Covers the acceptance list in the phase brief: concurrent and retried
ingestion, one URL in two projects, a pending duplicate of an analyzed
article, upload-then-crawl, retained provenance and review decisions,
unchanged historical analysis, unauthorized project access, and a
scraper-format JSONL record through the existing document import path.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
from fastapi import Request

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").strip(),
    reason="Set TEST_DATABASE_URL to a scratch Postgres to run integration tests - see tests/integration/README.md",
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def cdb(clean_db):
    clean_db.execute(
        """
        truncate table sources, project_sources, collection_runs, collection_run_sources,
            collection_observations, article_origins, removed_article_projects,
            pipeline_runs, article_analyses, users, sessions
        restart identity cascade
        """
    )
    yield clean_db


def _project(db, name):
    return int(db.fetch_one("insert into projects (name, mode) values (%s, 'sentiment') returning id", (name,))["id"])


def _source(db, project_ids, url="https://feed.example.com/rss", name="Example Feed"):
    from services.collection import sources_store

    source = sources_store.create_source({"url": url, "name": name, "source_type": "rss"})
    for pid in project_ids:
        sources_store.link_source(pid, source["id"])
    return source


def _run(project_id):
    from services.collection import runs_store

    # A project has at most one active run (collection_runs_one_active_per_project):
    # finish the previous one, as the worker would have, before starting the next.
    previous = runs_store.active_run_for_project(project_id, include_stale=True)
    if previous:
        runs_store.update_run(previous["id"], status="success", stage="done")
    run = runs_store.create_run(project_id)
    runs_store.update_run(run["id"], status="running", stage="collect")
    return run


def _item(url="https://news.example.com/a/1", **extra):
    return {
        "url": url,
        "title": "Port reopens after storm",
        "text": "The port reopened on Monday after the storm passed.",
        "summary": "Port reopened.",
        "author": "R. Writer",
        "published": "2026-11-30T08:15:00+02:00",
        "published_timezone": "Asia/Beirut",
        "publisher": "Example News",
        "origin_metadata": {"guid": "abc-1", "feed_title": "Example Feed"},
        **extra,
    }


class TestIngestionContract:
    def test_new_article_gets_identity_link_observation_and_first_seen(self, cdb):
        from services.collection.ingest import ingest_article

        pid = _project(cdb, "P1")
        source = _source(cdb, [pid])
        run = _run(pid)

        result = ingest_article(pid, run["id"], source, _item())

        assert result.outcome == "new" and result.linked
        article = cdb.fetch_one(
            "select url, source_url, analysis_status, published_at, published_precision, author, source_provenance "
            "from articles where id = %s", (result.article_id,))
        assert article["analysis_status"] == "pending"
        assert article["source_url"] == source["url"]
        assert article["published_precision"] == "exact"
        assert article["published_at"].isoformat() == "2026-11-30T06:15:00+00:00"
        assert article["source_provenance"]["collection_source_url"] == source["url"]
        assert article["source_provenance"]["publisher"] == "Example News"
        origin = cdb.fetch_one("select * from article_origins where article_id = %s", (result.article_id,))
        assert origin["first_seen_kind"] == "collection"
        assert origin["first_seen_collection_run_id"] == run["id"]
        obs = cdb.fetch_all("select * from collection_observations where article_id = %s", (result.article_id,))
        assert len(obs) == 1
        assert obs[0]["published_timezone"] == "Asia/Beirut"
        assert obs[0]["origin_metadata"]["guid"] == "abc-1"
        counts = cdb.fetch_one("select articles_new, observations, articles_linked from collection_runs where id = %s", (run["id"],))
        assert (counts["articles_new"], counts["observations"], counts["articles_linked"]) == (1, 1, 1)

    def test_retried_ingestion_is_a_no_op(self, cdb):
        from services.collection.ingest import ingest_article

        pid = _project(cdb, "P1")
        source = _source(cdb, [pid])
        run = _run(pid)
        first = ingest_article(pid, run["id"], source, _item())
        retry = ingest_article(pid, run["id"], source, _item())

        assert retry.outcome == "duplicate_in_run"
        assert retry.article_id == first.article_id
        assert cdb.fetch_one("select count(*) as n from collection_observations")["n"] == 1
        counts = cdb.fetch_one("select items_seen, observations from collection_runs where id = %s", (run["id"],))
        assert (counts["items_seen"], counts["observations"]) == (1, 1)

    def test_concurrent_ingestion_of_one_url_yields_one_article(self, cdb):
        from services.collection.ingest import ingest_article

        # Four projects collect the same feed at once: one active run each.
        pids = [_project(cdb, f"P{n}") for n in range(1, 5)]
        source = _source(cdb, pids)
        runs = [_run(pid) for pid in pids]
        results, errors = [], []

        def worker(pid, run_id):
            try:
                for _ in range(3):  # each run also retries its own delivery
                    results.append(ingest_article(pid, run_id, source, _item()))
            except Exception as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(pid, run["id"])) for pid, run in zip(pids, runs)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        assert cdb.fetch_one("select count(*) as n from articles")["n"] == 1
        assert len({r.article_id for r in results}) == 1
        assert sum(r.outcome == "new" for r in results) == 1
        # One observation per run, retries collapsed; one link per project.
        assert cdb.fetch_one("select count(*) as n from collection_observations")["n"] == 4
        assert cdb.fetch_one("select count(*) as n from article_projects")["n"] == 4

    def test_one_url_in_two_projects(self, cdb):
        from services.collection.ingest import ingest_article

        p1, p2 = _project(cdb, "P1"), _project(cdb, "P2")
        source = _source(cdb, [p1, p2])
        r1, r2 = _run(p1), _run(p2)
        a = ingest_article(p1, r1["id"], source, _item())
        b = ingest_article(p2, r2["id"], source, _item())

        assert a.article_id == b.article_id
        assert (a.outcome, b.outcome) == ("new", "existing")
        links = cdb.fetch_all("select project_id from article_projects where article_id = %s order by project_id", (a.article_id,))
        assert [row["project_id"] for row in links] == [p1, p2]
        obs = cdb.fetch_all("select project_id, collection_run_id from collection_observations order by id")
        assert [(o["project_id"], o["collection_run_id"]) for o in obs] == [(p1, r1["id"]), (p2, r2["id"])]
        # First-seen stays with the project/run that saw it first.
        origin = cdb.fetch_one("select first_seen_project_id from article_origins where article_id = %s", (a.article_id,))
        assert origin["first_seen_project_id"] == p1

    def test_pending_duplicate_of_analyzed_article_keeps_analysis_and_history(self, cdb):
        from services.collection.ingest import ingest_article

        pid = _project(cdb, "P1")
        source = _source(cdb, [pid])
        first = ingest_article(pid, _run(pid)["id"], source, _item())
        # Analysis succeeded, with a run snapshot in article_analyses.
        cdb.execute(
            "update articles set analysis_status = 'success', sentiment = 'negative', summary = 'Analyzed summary', "
            "topics = '[\"ports\"]'::jsonb where id = %s", (first.article_id,))
        cdb.execute(
            "insert into pipeline_runs (id, project_id, status, stage) values ('an-1', %s, 'success', 'done')", (pid,))
        cdb.execute(
            "insert into article_analyses (run_id, article_id, sentiment) values ('an-1', %s, 'negative')",
            (first.article_id,))
        before = cdb.fetch_one("select * from articles where id = %s", (first.article_id,))

        changed = _item(text="The port reopened on Monday after the storm passed. Updated with new details.")
        again = ingest_article(pid, _run(pid)["id"], source, changed)

        after = cdb.fetch_one("select * from articles where id = %s", (first.article_id,))
        assert again.outcome == "existing" and again.content_changed
        for column in ("analysis_status", "sentiment", "summary", "topics", "text", "title", "content_hash"):
            assert after[column] == before[column], column
        snapshot = cdb.fetch_all("select run_id, sentiment from article_analyses where article_id = %s", (first.article_id,))
        assert [(s["run_id"], s["sentiment"]) for s in snapshot] == [("an-1", "negative")]
        obs = cdb.fetch_all("select content_changed from collection_observations where article_id = %s order by id", (first.article_id,))
        assert [o["content_changed"] for o in obs] == [False, True]

    def test_upload_then_crawl_of_the_same_url(self, cdb):
        from services.articles.analysis_defaults import DEFAULT_ENRICHMENT
        from services.articles.store import save_articles
        from services.collection.ingest import ingest_article

        pid = _project(cdb, "P1")
        url = "https://news.example.com/a/uploaded"
        # The shape project_document_articles._materialize() writes for an
        # approved record whose JSON carried a real url.
        save_articles([{
            **DEFAULT_ENRICHMENT, "url": url, "source": "export.jsonl",
            "source_url": "document://project-document/9", "title": "Uploaded title", "text": "Uploaded body",
            "analysis_status": "pending", "analysis_error": None,
        }], project_id=pid)
        article = cdb.fetch_one("select id from articles where url = %s", (url,))
        source = _source(cdb, [pid])
        result = ingest_article(pid, _run(pid)["id"], source, _item(url=url, title="Crawled title"))

        assert result.article_id == article["id"] and result.outcome == "existing"
        row = cdb.fetch_one("select source_url, title from articles where id = %s", (article["id"],))
        assert row == {"source_url": "document://project-document/9", "title": "Uploaded title"}
        origin = cdb.fetch_one("select first_seen_kind from article_origins where article_id = %s", (article["id"],))
        assert origin["first_seen_kind"] == "upload"
        assert cdb.fetch_one("select count(*) as n from articles")["n"] == 1

    def test_review_decisions_and_removals_are_retained(self, cdb):
        from services.articles.store import remove_article_from_project
        from services.collection.ingest import ingest_article

        p1, p2 = _project(cdb, "P1"), _project(cdb, "P2")
        source = _source(cdb, [p1, p2])
        a = ingest_article(p1, _run(p1)["id"], source, _item())
        ingest_article(p2, _run(p2)["id"], source, _item())
        cdb.execute(
            "update article_projects set manual_relevance_override = 'exclude', manual_relevance_reason = 'off topic' "
            "where article_id = %s and project_id = %s", (a.article_id, p1))
        remove_article_from_project(p2, a.article_id, actor="tester")

        r1 = ingest_article(p1, _run(p1)["id"], source, _item())
        r2 = ingest_article(p2, _run(p2)["id"], source, _item())

        link = cdb.fetch_one(
            "select manual_relevance_override, manual_relevance_reason from article_projects "
            "where article_id = %s and project_id = %s", (a.article_id, p1))
        assert link == {"manual_relevance_override": "exclude", "manual_relevance_reason": "off topic"}
        assert not r1.linked
        assert r2.link_skipped_removed and not r2.linked
        assert cdb.fetch_one(
            "select 1 as x from article_projects where article_id = %s and project_id = %s", (a.article_id, p2)) is None

    def test_scope_is_enforced(self, cdb):
        from services.collection.ingest import IngestionError, ingest_article
        from services.collection import runs_store

        p1, p2 = _project(cdb, "P1"), _project(cdb, "P2")
        source = _source(cdb, [p1])
        run = _run(p1)
        with pytest.raises(IngestionError) as exc:
            ingest_article(p2, run["id"], source, _item())
        assert exc.value.code == "run_project_mismatch"
        other_run = _run(p2)
        with pytest.raises(IngestionError) as exc:
            ingest_article(p2, other_run["id"], source, _item())
        assert exc.value.code == "source_not_linked"
        runs_store.update_run(run["id"], status="success")
        with pytest.raises(IngestionError) as exc:
            ingest_article(p1, run["id"], source, _item())
        assert exc.value.code == "run_not_active"
        assert cdb.fetch_one("select count(*) as n from articles")["n"] == 0

    def test_collection_and_analysis_run_ids_are_independent(self, cdb):
        from services.collection import runs_store
        from services.pipeline.pipeline_runs import get_pipeline_run

        pid = _project(cdb, "P1")
        _source(cdb, [pid])
        cdb.execute("insert into pipeline_runs (id, project_id, status, stage) values ('same-id', %s, 'success', 'done')", (pid,))
        runs_store.create_run(pid, run_id="same-id")
        assert get_pipeline_run("same-id")["status"] == "success"
        assert runs_store.get_run("same-id")["status"] == "queued"


class TestJsonlCompatibility:
    def test_scraper_format_record_goes_through_document_import(self, cdb, tmp_path):
        from services.documents.records import parse_records
        from services.projects import project_document_articles

        pid = _project(cdb, "P1")
        fixture = FIXTURES / "strata_scraper_export.jsonl"
        parsed = parse_records(fixture, fixture.name)
        assert len(parsed.records) == 2 and not parsed.errors

        doc = cdb.fetch_one(
            "insert into project_documents (project_id, original_filename, storage_path, status) "
            "values (%s, 'strata_scraper_export.jsonl', %s, 'processed') returning id", (pid, str(fixture)))
        ids = []
        for record in parsed.records:
            row = cdb.fetch_one(
                "insert into project_document_articles (project_id, document_id, title, summary, body, record_metadata, status) "
                "values (%s, %s, %s, %s, %s, %s::jsonb, 'pending') returning id",
                (pid, doc["id"], record["title"], record.get("summary"), record["body"], json.dumps(record["metadata"])))
            ids.append(row["id"])
        for candidate_id in ids:
            project_document_articles.set_status(candidate_id, "approved")

        rows = cdb.fetch_all("select url, source_run_snapshot, source_provenance, published_at from articles order by url")
        assert len(rows) == 2
        first = rows[0]
        assert first["source_run_snapshot"]["id"] == "7f3c2a9e5b8d4e1f9a0b1c2d3e4f5a6b"
        assert first["source_provenance"]["collection_source_url"] == "https://www.example-news.com/feed/"
        assert first["published_at"] is not None
        origins = cdb.fetch_all("select first_seen_kind from article_origins")
        assert {o["first_seen_kind"] for o in origins} == {"upload"}

    def test_export_carries_portable_origin_without_local_ids(self, cdb):
        from services.collection import portable
        from services.collection.ingest import ingest_article

        pid = _project(cdb, "P1")
        source = _source(cdb, [pid])
        run = _run(pid)
        result = ingest_article(pid, run["id"], source, _item())
        origin = portable.collection_origins([result.article_id])[result.article_id]
        assert origin == {
            "first_seen_kind": "collection",
            "first_seen_at": origin["first_seen_at"],
            "collection_run_id": run["id"],
            "source_url": source["url"],
            "source_type": "rss",
        }
        assert not any(key.endswith("_id") and key != "collection_run_id" for key in origin)
        # And it parses back on import.
        assert portable.parse_portable_origin(json.loads(json.dumps(origin)))["collection_run_id"] == run["id"]


class TestAccessControl:
    """Server-side visibility over the real router, with real roles."""

    @pytest.fixture
    def client(self, cdb):
        from fastapi.testclient import TestClient

        import main
        from services.auth import auth, users_store

        def fake_current_user(request: Request):
            user_id = request.headers.get("X-Test-User")
            if not user_id:
                from fastapi import HTTPException
                raise HTTPException(status_code=401)
            # A session with a known CSRF token, so a 403 below is the
            # permission check and never a missing CSRF header.
            request.state.session = {"csrf_token": "test-csrf"}
            return users_store.get_user_by_id(int(user_id))

        main.app.dependency_overrides[auth.get_current_user] = fake_current_user
        try:
            yield TestClient(main.app)
        finally:
            main.app.dependency_overrides.clear()

    def _user(self, cdb, name, role):
        from services.auth import users_store
        from services.auth.permissions_store import get_role_by_name

        return users_store.create_user(name, f"{name}@example.test", "a-long-test-password-123", get_role_by_name(role)["id"])

    def test_unlinked_user_cannot_see_project_runs_or_provenance(self, cdb, client):
        from services.collection.ingest import ingest_article

        p1, p2 = _project(cdb, "Visible"), _project(cdb, "Hidden")
        source = _source(cdb, [p1, p2])
        visible_run, hidden_run = _run(p1), _run(p2)
        hidden_only = ingest_article(p2, hidden_run["id"], source, _item(url="https://news.example.com/hidden"))
        ingest_article(p1, visible_run["id"], source, _item())
        viewer = self._user(cdb, "viewer1", "viewer")
        cdb.execute("insert into project_users (project_id, user_id) values (%s, %s)", (p1, viewer["id"]))
        h = {"X-Test-User": str(viewer["id"]), "X-CSRF-Token": "test-csrf"}

        assert client.get(f"/api/collection-runs/{visible_run['id']}", headers=h).status_code == 200
        assert client.get(f"/api/collection-runs/{hidden_run['id']}", headers=h).status_code == 404
        assert client.get(f"/api/collection-runs/{hidden_run['id']}/articles", headers=h).status_code == 404
        listed = client.get("/api/collection-runs", headers=h).json()["runs"]
        assert {r["id"] for r in listed} == {visible_run["id"]}
        assert client.get(f"/api/collection-runs?project_id={p2}", headers=h).status_code == 404
        assert client.get(f"/api/projects/{p2}/collection-sources", headers=h).status_code == 404
        assert client.get(f"/api/articles/{hidden_only.article_id}/collection-provenance", headers=h).status_code == 404
        sources = client.get("/api/sources", headers=h).json()["sources"]
        assert sources[0]["project_ids"] == [p1]

    def test_permissions_gate_actions(self, cdb, client):
        viewer = self._user(cdb, "viewer2", "viewer")
        h = {"X-Test-User": str(viewer["id"]), "X-CSRF-Token": "test-csrf"}
        # viewer has sources.view but not sources.create
        assert client.get("/api/sources", headers=h).status_code == 200
        assert client.post("/api/sources", json={"url": "https://x.example/rss"}, headers=h).status_code == 403

    def test_admin_sees_everything(self, cdb, client):
        p1 = _project(cdb, "Any")
        _source(cdb, [p1])
        run = _run(p1)
        admin = self._user(cdb, "admin1", "admin")
        assert client.get(f"/api/collection-runs/{run['id']}", headers={"X-Test-User": str(admin["id"])}).status_code == 200
