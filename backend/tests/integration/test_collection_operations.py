"""Phase 04 acceptance: collection scheduling, cancellation, recovery,
partial outcomes and retries, and collection-time relevance screening,
against real Postgres and the real worker/crawl subprocess. Skipped unless
TEST_DATABASE_URL is set; crawl tests also need the collector extras.

* a scheduled run claimed by competing schedulers and workers starts once;
* a Stop mid-crawl kills the crawl and nothing lands after it;
* a worker restart recovers a run its dead predecessor left `running`, and a
  crash between "claimed" and "queued" loses no scheduled run;
* a failing source next to a working one gives a partial run whose retry
  re-collects only the failed source;
* one URL rejected for one of two projects is unlinked from that project
  only - the other keeps its link, its analysis and its evidence;
* a previously reviewed upload is never unlinked by collection screening;
* with collection disabled the worker does not run, health says so, and
  local analysis keeps working.
"""

from __future__ import annotations

import importlib.util
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import Request

from collection_support import COLLECTION_TABLES, Site, enable_collection, feed_source, project, serve

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").strip(),
    reason="Set TEST_DATABASE_URL to a scratch Postgres to run integration tests - see tests/integration/README.md",
)

needs_collector = pytest.mark.skipif(
    importlib.util.find_spec("scrapy") is None or importlib.util.find_spec("trafilatura") is None,
    reason="Collector extras not installed (pip install -r requirements-collector.txt)",
)


@pytest.fixture
def cdb(clean_db):
    clean_db.execute(COLLECTION_TABLES)
    yield clean_db


def _due_schedule(db, project_id, *, minutes_ago=5):
    db.execute(
        """
        insert into project_collection_settings
            (project_id, repeat_enabled, repeat_interval_value, repeat_interval_unit, next_run_at)
        values (%s, true, 6, 'hours', now() - make_interval(mins => %s))
        """,
        (project_id, minutes_ago),
    )


def _api_client(monkeypatch):
    import main
    from fastapi.testclient import TestClient
    from services.auth import auth, users_store

    def fake_current_user(request: Request):
        request.state.session = {"csrf_token": "test-csrf"}
        return users_store.get_user_by_id(int(request.headers.get("X-Test-User", "0")))

    main.app.dependency_overrides[auth.get_current_user] = fake_current_user
    return TestClient(main.app)


def _user(name, role):
    from services.auth import users_store
    from services.auth.permissions_store import get_role_by_name

    user = users_store.create_user(name, f"{name}@example.test", "a-long-test-password-123", get_role_by_name(role)["id"])
    return {"X-Test-User": str(user["id"]), "X-CSRF-Token": "test-csrf"}, user


# --- Scheduling -----------------------------------------------------------------

@needs_collector
class TestScheduling:
    def test_competing_claims_start_one_scheduled_run(self, cdb, monkeypatch):
        from collector import worker
        from services.collection import schedule

        enable_collection(monkeypatch)
        site = Site()
        site.add_feed("/feed.xml", [("/news/a", "Port reopens")])
        site.add_article("/news/a", "Port reopens")
        with serve(site):
            pid = project(cdb, "Coast")
            feed_source([pid], f"{site.base}/feed.xml")
            _due_schedule(cdb, pid)

            # Five schedulers race for the same due project.
            barrier = threading.Barrier(5)
            claimed = []

            def scheduler():
                barrier.wait()
                claimed.append(schedule.claim_due_project(pid))

            threads = [threading.Thread(target=scheduler) for _ in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            runs = [r for r in claimed if r]
            assert len(runs) == 1, claimed
            assert runs[0]["trigger"] == "schedule"
            assert cdb.fetch_one("select count(*) as n from collection_runs")["n"] == 1
            assert cdb.fetch_one("select next_run_at from project_collection_settings")["next_run_at"] is None

            # Two workers race for the queued run: one claims it.
            barrier2 = threading.Barrier(2)
            got = []

            def claimer(owner):
                barrier2.wait()
                got.append(worker.claim_next_run(owner))

            threads = [threading.Thread(target=claimer, args=(f"w{i}",)) for i in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            winners = [r for r in got if r]
            assert len(winners) == 1
            final = worker.execute_run(winners[0], winners[0]["claimed_by"])

        assert final["status"] == "success", final
        assert final["articles_new"] == 1
        settings = cdb.fetch_one("select * from project_collection_settings")
        assert settings["last_collection_status"] == "success"
        # Rescheduled one interval (6h) on, not immediately due again.
        assert settings["next_run_at"] > datetime.now(timezone.utc) + timedelta(hours=5)

    def test_worker_tick_queues_and_runs_a_due_project_once(self, cdb, monkeypatch):
        from collector import worker

        enable_collection(monkeypatch)
        site = Site()
        site.add_feed("/feed.xml", [("/news/a", "Port reopens")])
        site.add_article("/news/a", "Port reopens")
        with serve(site):
            pid = project(cdb, "Coast")
            feed_source([pid], f"{site.base}/feed.xml")
            _due_schedule(cdb, pid)
            first = worker.run_once("w1")
            second = worker.run_once("w2")
        assert first["status"] == "success" and first["trigger"] == "schedule"
        assert second is None  # nothing due any more, nothing queued
        assert cdb.fetch_one("select count(*) as n from collection_runs")["n"] == 1

    def test_project_without_sources_is_rescheduled_not_run(self, cdb, monkeypatch):
        from services.collection import schedule

        enable_collection(monkeypatch)
        pid = project(cdb, "Empty")
        _due_schedule(cdb, pid)
        assert schedule.claim_due_project(pid) is None
        assert cdb.fetch_one("select count(*) as n from collection_runs")["n"] == 0
        assert cdb.fetch_one("select next_run_at from project_collection_settings")["next_run_at"] > datetime.now(timezone.utc)

    def test_schedule_validation_and_reschedule_rules(self, cdb):
        from services.collection import schedule

        pid = project(cdb, "P")
        with pytest.raises(ValueError, match="repeat_interval_unit_invalid"):
            schedule.update_schedule(pid, {"repeat_enabled": True, "repeat_interval_value": 2, "repeat_interval_unit": "fortnights"})
        first = datetime(2030, 1, 1, 9, 0, tzinfo=timezone.utc)  # a Tuesday
        saved = schedule.update_schedule(pid, {
            "repeat_enabled": True, "repeat_interval_value": 1, "repeat_interval_unit": "days",
            "first_run_at": first.isoformat(), "repeat_weekdays": ["friday"],
        })
        assert saved["next_run_at"] == datetime(2030, 1, 4, 9, 0, tzinfo=timezone.utc)  # rolled to Friday
        # Saving the same cadence again does not move the pending run.
        again = schedule.update_schedule(pid, {
            "repeat_enabled": True, "repeat_interval_value": 1, "repeat_interval_unit": "days",
            "first_run_at": first.isoformat(), "repeat_weekdays": ["friday"],
        })
        assert again["next_run_at"] == saved["next_run_at"]
        off = schedule.update_schedule(pid, {"repeat_enabled": False, "repeat_interval_value": 1, "repeat_interval_unit": "days"})
        assert off["next_run_at"] is None and off["repeat_interval_value"] == 1


# --- Cancellation and recovery --------------------------------------------------

@needs_collector
class TestCancellationAndRecovery:
    def test_stop_mid_crawl_kills_it_and_nothing_lands_after(self, cdb, monkeypatch):
        from collector import worker
        from services.collection import runs_store

        enable_collection(monkeypatch)
        site = Site()
        site.add_feed("/feed.xml", [(f"/news/{i}", f"Story {i}") for i in range(3)])
        for i in range(3):
            site.add_article(f"/news/{i}", f"Story {i}", delay=6)
        with serve(site):
            pid = project(cdb, "Coast")
            feed_source([pid], f"{site.base}/feed.xml")
            run = runs_store.create_run(pid)
            result = {}
            thread = threading.Thread(target=lambda: result.setdefault("final", worker.run_once("w1")))
            thread.start()
            deadline = time.monotonic() + 60
            while not any(h.startswith("/news/") for h in site.hits) and time.monotonic() < deadline:
                time.sleep(0.2)
            assert any(h.startswith("/news/") for h in site.hits), "crawl never reached an article"
            stopped_at = time.monotonic()
            runs_store.cancel_run(run["id"])
            thread.join(60)
            assert not thread.is_alive()
            elapsed = time.monotonic() - stopped_at

        final = result["final"]
        assert final["status"] == "cancelled", final
        assert elapsed < 20, f"stop took {elapsed:.1f}s"
        assert cdb.fetch_one("select count(*) as n from collection_observations")["n"] == 0
        assert cdb.fetch_one("select count(*) as n from articles")["n"] == 0
        assert {s["status"] for s in runs_store.get_run_sources(run["id"])} == {"cancelled"}

    def test_restart_recovers_a_run_left_running_by_a_dead_worker(self, cdb, monkeypatch):
        from collector import worker
        from services.collection import runs_store

        enable_collection(monkeypatch)
        pid = project(cdb, "Coast")
        feed_source([pid], "https://feed.example.com/rss")
        run = runs_store.create_run(pid)
        cdb.execute(
            "update collection_runs set status = 'running', claimed_by = 'dead-worker', "
            "claimed_at = now() - interval '2 hours', heartbeat_at = now() - interval '2 hours' where id = %s",
            (run["id"],),
        )
        # The project is blocked until the new worker's first tick.
        with pytest.raises(runs_store.RunAlreadyActive):
            runs_store.create_run(pid)
        assert worker.run_once("fresh-worker") is None  # recovers, then finds nothing queued
        recovered = runs_store.get_run(run["id"])
        assert (recovered["status"], recovered["stage"], recovered["error"]) == ("failed", "interrupted", "interrupted")
        assert {s["status"] for s in runs_store.get_run_sources(run["id"])} == {"cancelled"}
        assert runs_store.create_run(pid)["status"] == "queued"

    def test_crash_between_claim_and_queue_loses_no_scheduled_run(self, cdb, monkeypatch):
        from services.collection import runs_store, schedule

        enable_collection(monkeypatch)
        pid = project(cdb, "Coast")
        feed_source([pid], "https://feed.example.com/rss")
        _due_schedule(cdb, pid)
        due_at = cdb.fetch_one("select next_run_at from project_collection_settings")["next_run_at"]

        def crash(*args, **kwargs):
            raise RuntimeError("worker died here")

        monkeypatch.setattr(runs_store, "create_run", crash)
        assert schedule.queue_due_runs() == []
        assert cdb.fetch_one("select next_run_at from project_collection_settings")["next_run_at"] == due_at
        monkeypatch.undo()
        enable_collection(monkeypatch)
        queued = schedule.queue_due_runs()
        assert len(queued) == 1 and queued[0]["project_id"] == pid


# --- Partial outcomes and retry -------------------------------------------------

@needs_collector
class TestPartialAndRetry:
    def test_failing_source_next_to_a_working_one_then_retry(self, cdb, monkeypatch):
        from collector import worker
        from services.collection import runs_store

        enable_collection(monkeypatch)
        site = Site()
        site.add_feed("/good.xml", [("/news/a", "Port reopens")])
        site.add_article("/news/a", "Port reopens")
        site.add("/bad.xml", "server error", status=500)
        with serve(site):
            pid = project(cdb, "Coast")
            good = feed_source([pid], f"{site.base}/good.xml", "Good")
            bad = feed_source([pid], f"{site.base}/bad.xml", "Bad")
            runs_store.create_run(pid)
            final = worker.run_once("w1")
            client = _api_client(monkeypatch)
            try:
                admin_h, _ = _user("admin1", "admin")
                viewer_h, viewer = _user("viewer1", "viewer")
                cdb.execute("insert into project_users (project_id, user_id) values (%s, %s)", (pid, viewer["id"]))
                assert client.post(f"/api/collection-runs/{final['id']}/retry", headers=viewer_h).status_code == 403
                retry = client.post(f"/api/collection-runs/{final['id']}/retry", headers=admin_h)
                assert retry.status_code == 200, retry.text
                retried = retry.json()["run"]
                again = worker.run_once("w1")
                ok_retry = client.post(f"/api/collection-runs/{again['id']}/retry", headers=admin_h)
            finally:
                import main

                main.app.dependency_overrides.clear()

        assert final["status"] == "partial", final
        by_source = {s["source_id"]: s for s in runs_store.get_run_sources(final["id"])}
        assert by_source[good["id"]]["status"] == "success"
        assert by_source[bad["id"]]["status"] == "failed"
        assert by_source[bad["id"]]["http_status"] == 500
        assert retried["retry_of"] == final["id"] and retried["source_ids"] == [bad["id"]]
        assert again["id"] == retried["id"] and again["status"] == "failed"
        assert ok_retry.status_code == 200  # a failed retry may itself be retried


# --- Relevance screening ----------------------------------------------------------

def _stub_scores(monkeypatch, decisions_by_project):
    """Replace the scorer (data-analysis's, tested on its own) with fixed
    decisions per project, so these tests exercise what collection does with
    a decision."""
    from services.articles import relevance_screening

    def fake(project_id, run_id, mode=None, article_ids=None, should_cancel=None, scope_text=None, record_run=True):
        assert record_run is False
        decision = decisions_by_project[int(project_id)]
        results = [{"article_id": int(a), "decision": decision, "included": decision != "excluded",
                    "similarity_score": 0.1, "source": "embedding", "explanation": "fixture"} for a in article_ids]
        return {"mode": "observe", "results": results}

    monkeypatch.setattr(relevance_screening, "screen_project_articles", fake)


@needs_collector
class TestCollectionScreening:
    def test_url_rejected_for_one_of_two_projects_stays_with_the_other(self, cdb, monkeypatch):
        from collector import worker
        from services.collection import runs_store
        from services.pipeline.pipeline_runs import create_pipeline_run

        enable_collection(monkeypatch, screening="enforce")
        site = Site()
        site.add_feed("/feed.xml", [("/news/a", "Port reopens")])
        site.add_article("/news/a", "Port reopens")
        with serve(site):
            p1, p2 = project(cdb, "Off-topic"), project(cdb, "Ports")
            feed_source([p1, p2], f"{site.base}/feed.xml")
            _stub_scores(monkeypatch, {p1: "excluded", p2: "accepted"})
            runs_store.create_run(p2)
            worker.run_once("w1")
            article = cdb.fetch_one("select id from articles")
            # Project 2 analyzed it and cites it as evidence.
            cdb.execute("update articles set analysis_status = 'success', sentiment = 'positive' where id = %s", (article["id"],))
            analysis_run = create_pipeline_run(status="success", stage="done", project_id=p2)
            claim = cdb.fetch_one(
                "insert into evidence_claims (project_id, run_id, source_article_id, fingerprint, claim_text) "
                "values (%s, %s, %s, 'fp', 'The port reopened') returning id",
                (p2, analysis_run["id"], article["id"]))
            cdb.execute(
                "insert into evidence_items (claim_id, article_id, relationship, passage) values (%s, %s, 'supporting', 'reopened')",
                (claim["id"], article["id"]))
            cdb.execute("update pipeline_runs set status = 'success' where id = %s", (analysis_run["id"],))
            run1 = runs_store.create_run(p1)
            final = worker.run_once("w1")

        assert final["id"] == run1["id"] and final["status"] == "success"
        links = {r["project_id"] for r in cdb.fetch_all("select project_id from article_projects where article_id = %s", (article["id"],))}
        assert links == {p2}
        assert cdb.fetch_one("select count(*) as n from removed_article_projects where project_id = %s", (p1,))["n"] == 1
        kept = cdb.fetch_one("select analysis_status, sentiment from articles where id = %s", (article["id"],))
        assert kept == {"analysis_status": "success", "sentiment": "positive"}
        assert cdb.fetch_one("select count(*) as n from evidence_items where article_id = %s", (article["id"],))["n"] == 1
        audit = cdb.fetch_one("select decision, action from collection_run_screenings where run_id = %s", (run1["id"],))
        assert audit == {"decision": "not_relevant", "action": "unlinked"}
        assert final["articles_excluded"] == 1

        # Re-collecting for project 1 does not re-link what screening removed
        # (checked through ingestion: the test server is gone).
        from services.collection.ingest import ingest_article

        source = cdb.fetch_one("select * from sources")
        run3 = runs_store.create_run(p1)
        runs_store.update_run(run3["id"], status="running")
        url = cdb.fetch_one("select url from articles")["url"]
        again = ingest_article(p1, run3["id"], {**source, "source_key": f"source:{source['id']}"},
                               {"url": url, "title": "Port reopens", "text": "x" * 400})
        assert again.link_skipped_removed and not again.linked

    def test_previously_reviewed_upload_is_protected(self, cdb, monkeypatch, tmp_path):
        import json

        from collector import worker
        from services.collection import runs_store
        from services.documents.records import parse_records
        from services.projects import project_document_articles

        enable_collection(monkeypatch, screening="enforce")
        site = Site()
        site.add_feed("/feed.xml", [("/news/a", "Port reopens")])
        site.add_article("/news/a", "Port reopens")
        with serve(site):
            pid = project(cdb, "Ports")
            # The operator uploaded and reviewed this article first.
            path = tmp_path / "upload.jsonl"
            path.write_text(json.dumps({"url": f"{site.base}/news/a", "title": "Port reopens",
                                        "text": "The port reopened. " * 30}) + "\n", encoding="utf-8")
            parsed = parse_records(path, path.name)
            doc = cdb.fetch_one("insert into project_documents (project_id, original_filename, storage_path, status) "
                                "values (%s, 'upload.jsonl', %s, 'processed') returning id", (pid, str(path)))
            rec = parsed.records[0]
            cand = cdb.fetch_one(
                "insert into project_document_articles (project_id, document_id, title, summary, body, record_metadata, status) "
                "values (%s, %s, %s, %s, %s, %s::jsonb, 'pending') returning id",
                (pid, doc["id"], rec["title"], rec.get("summary"), rec["body"], json.dumps(rec["metadata"])))
            project_document_articles.set_status(cand["id"], "approved")
            article = cdb.fetch_one("select id, text from articles")
            feed_source([pid], f"{site.base}/feed.xml")
            _stub_scores(monkeypatch, {pid: "excluded"})
            run = runs_store.create_run(pid)
            final = worker.run_once("w1")

        assert final["status"] == "success"
        assert cdb.fetch_one("select count(*) as n from article_projects where article_id = %s and project_id = %s",
                             (article["id"], pid))["n"] == 1
        assert cdb.fetch_one("select text from articles where id = %s", (article["id"],))["text"] == article["text"]
        audit = cdb.fetch_one("select decision, action, explanation from collection_run_screenings where run_id = %s", (run["id"],))
        assert audit["decision"] == "not_relevant" and audit["action"] == "protected"
        assert "uploaded_document" in audit["explanation"] or "first_seen_upload" in audit["explanation"] \
            or "document_candidate" in audit["explanation"]

    def test_human_include_decision_wins(self, cdb, monkeypatch):
        from collector import worker
        from services.collection import runs_store

        enable_collection(monkeypatch, screening="enforce")
        site = Site()
        site.add_feed("/feed.xml", [("/news/a", "Port reopens")])
        site.add_article("/news/a", "Port reopens")
        with serve(site):
            pid = project(cdb, "Ports")
            feed_source([pid], f"{site.base}/feed.xml")
            monkeypatch.setattr(__import__("config"), "COLLECTION_RELEVANCE_SCREENING_MODE", "off")
            runs_store.create_run(pid)
            worker.run_once("w1")
            article = cdb.fetch_one("select id from articles")
            cdb.execute("update article_projects set manual_relevance_override = 'include', "
                        "manual_relevance_reason = 'reviewed' where article_id = %s", (article["id"],))
            monkeypatch.setattr(__import__("config"), "COLLECTION_RELEVANCE_SCREENING_MODE", "enforce")
            _stub_scores(monkeypatch, {pid: "excluded"})
            run = runs_store.create_run(pid)
            worker.run_once("w1")
        assert cdb.fetch_one("select count(*) as n from article_projects where article_id = %s", (article["id"],))["n"] == 1
        assert cdb.fetch_one("select action from collection_run_screenings where run_id = %s", (run["id"],))["action"] == "protected"


# --- Disabled -------------------------------------------------------------------

class TestDisabled:
    def test_worker_refuses_and_health_reports_disabled(self, cdb, monkeypatch):
        import config
        from collector import worker

        monkeypatch.setattr(config, "COLLECTION_ENABLED", False)
        pid = project(cdb, "Offline")
        _due_schedule(cdb, pid)
        assert worker.main(["--once"]) == 2
        assert cdb.fetch_one("select count(*) as n from collection_runs")["n"] == 0
        client = _api_client(monkeypatch)
        try:
            h, _ = _user("admin2", "admin")
            health = client.get("/api/collection/health", headers=h)
            assert health.status_code == 200 and health.json()["status"] == "disabled"
            # Saving a schedule still works while collection is off.
            saved = client.put(f"/api/projects/{pid}/collection-schedule", headers=h,
                               json={"repeat_enabled": True, "repeat_interval_value": 1, "repeat_interval_unit": "days"})
            assert saved.status_code == 200, saved.text
        finally:
            import main

            main.app.dependency_overrides.clear()

    def test_health_reports_no_worker_then_ok(self, cdb, monkeypatch):
        from collector import worker

        enable_collection(monkeypatch)
        client = _api_client(monkeypatch)
        try:
            h, _ = _user("admin3", "admin")
            assert client.get("/api/collection/health", headers=h).json()["status"] == "no_worker"
            worker.register_worker("w-health")
            body = client.get("/api/collection/health", headers=h).json()
            assert body["status"] == "ok" and body["workers"][0]["worker_id"] == "w-health"
        finally:
            import main

            main.app.dependency_overrides.clear()
