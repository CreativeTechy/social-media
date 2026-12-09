"""Phase 05 acceptance: a competitor finding drawn from an approved document
article and collected articles, against real Postgres. Skipped unless
TEST_DATABASE_URL is set.

The model is a stub (one canned card), relevance screening keeps everything,
and nothing here touches the network: collected articles go in through the
real ingestion contract (services/collection/ingest.ingest_article), the
same path the collection worker uses.
"""

from __future__ import annotations

import json
import os

import pytest
from fastapi import Request

from collection_support import COLLECTION_TABLES

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").strip(),
    reason="Set TEST_DATABASE_URL to a scratch Postgres to run integration tests - see tests/integration/README.md",
)

LONG = (
    "Cafe Younes opened its third roastery in Hamra this week, the company said, adding forty jobs "
    "and a training lab for baristas. The opening follows two years of expansion across Beirut, and "
    "rivals said the move puts pressure on independent cafes that buy roasted beans wholesale. "
    "Cafe Younes did not disclose the investment, but suppliers described it as its largest yet. "
    "Analysts expect the new site to supply hotels and restaurants across the city within months. "
)
# A different story about the same company (jobs, not the opening), so story
# grouping keeps it apart from LONG.
JOBS = (
    "Cafe Younes is hiring forty roasters and delivery drivers, according to a job board listing "
    "published on Tuesday. Recruiters said wages start above the sector average and include health "
    "cover, a rare offer in Lebanon's hospitality market since the currency collapse. Labour groups "
    "welcomed the move but warned that smaller cafes cannot match it. The company runs a training "
    "programme with a vocational school in Tripoli and plans a second intake in the spring. "
)


@pytest.fixture
def cdb(clean_db):
    clean_db.execute(COLLECTION_TABLES)
    yield clean_db


@pytest.fixture
def offline(monkeypatch):
    """Deterministic model, screening that keeps everything, no idea extraction."""
    from services.competitors import competitor_analysis

    calls = []

    def fake_chat(*, messages, **kwargs):
        calls.append(messages[-1]["content"])
        return json.dumps({
            "headline": "Cafe Younes expands roasting",
            "whats_up": "A third roastery opened in Hamra.",
            "impact": "More pressure on wholesale bean prices.",
            "impact_level": "high",
            "confidence": 0.7,
            "confidence_reason": "Two outlets and an industry report.",
            "actions": [],
            "signals": ["expansion"],
        })

    def keep_all(project_id, run_id, article_ids, scope_text, **kwargs):
        return {"included_ids": list(article_ids), "screened": len(article_ids), "included": len(article_ids),
                "excluded": 0, "needs_review": 0, "mode": "observe"}

    monkeypatch.setattr(competitor_analysis, "chat_completion", fake_chat)
    monkeypatch.setattr(competitor_analysis, "screen_project_articles", keep_all)
    monkeypatch.setattr(competitor_analysis, "_competitor_embedding_map", lambda competitors: {})
    monkeypatch.setattr(competitor_analysis, "extract_frequent_ideas_for_documents", lambda *a, **k: None)
    monkeypatch.setattr(competitor_analysis, "_regenerate_idea_comparisons", lambda *a, **k: None)
    return calls


@pytest.fixture
def api(monkeypatch):
    import main
    from fastapi.testclient import TestClient
    from services.auth import auth, users_store
    from services.auth.permissions_store import get_role_by_name

    def fake_current_user(request: Request):
        request.state.session = {"csrf_token": "test-csrf"}
        return users_store.get_user_by_id(int(request.headers.get("X-Test-User", "0")))

    main.app.dependency_overrides[auth.get_current_user] = fake_current_user

    def headers_for(name, role):
        user = users_store.create_user(name, f"{name}@example.test", "a-long-test-password-123",
                                       get_role_by_name(role)["id"])
        return {"X-Test-User": str(user["id"]), "X-CSRF-Token": "test-csrf"}, user

    try:
        yield TestClient(main.app), headers_for
    finally:
        main.app.dependency_overrides.clear()


def _study(db):
    pid = int(db.fetch_one(
        "insert into projects (name, mode) values ('Coffee market', 'competitor') returning id")["id"])
    from services.competitors import competitors_store

    competitor = competitors_store.upsert_competitor(pid, {"name": "Cafe Younes", "website": "https://cafeyounes.example"})
    db.execute("update competitors set status = 'tracked' where id = %s", (competitor["id"],))
    return pid, int(competitor["id"])


def _document_article(db, pid, filename="industry-report.pdf"):
    """An uploaded competitor document whose one candidate is approved."""
    from services.competitors import competitor_document_articles

    doc = db.fetch_one(
        "insert into competitor_documents (project_id, original_filename, storage_path, status, articles_status) "
        "values (%s, %s, 'x/industry-report.pdf', 'processed', 'ready') returning id", (pid, filename))
    candidate = db.fetch_one(
        "insert into competitor_document_articles (document_id, project_id, title, summary, body) "
        "values (%s, %s, 'Industry report: Cafe Younes roasting capacity', 'Capacity doubled.', %s) returning id",
        (doc["id"], pid, "Industry analysts note Cafe Younes doubled roasting capacity in 2026, ahead of every other Beirut chain."))
    approved = competitor_document_articles.set_status(int(candidate["id"]), "approved")
    return int(doc["id"]), int(approved["article_id"])


def _collect(db, pid, items, feed=("https://beirut-news.example/feed.xml", "Beirut News")):
    """Ingest `items` [(url, title)] from one feed through the real collection
    contract. Articles from one feed share its publisher, i.e. one origin."""
    from services.collection import runs_store, sources_store
    from services.collection.ingest import ingest_article

    source = sources_store.create_source({"url": feed[0], "name": feed[1], "source_type": "rss"})
    sources_store.link_source(pid, source["id"])
    run = runs_store.create_run(pid)
    runs_store.update_run(run["id"], status="running", stage="collect")
    ids = []
    for url, title in items:
        result = ingest_article(pid, run["id"], source, {
            # Jobs items tell a different story; the rest are the opening.
            "url": url, "title": title, "text": JOBS if "jobs" in url else LONG, "summary": title,
            "published": "2026-12-01T09:00:00+02:00",
        })
        ids.append(int(result.article_id))
    runs_store.update_run(run["id"], status="success", stage="done")
    return run["id"], ids


def _analyze(client, headers, pid, **body):
    response = client.post(f"/api/competitor/studies/{pid}/analyze", headers=headers,
                           json={"scope": "all", "include_collected": True, **body})
    assert response.status_code == 200, response.text
    run = client.get(f"/api/competitor/studies/{pid}/analyze/{response.json()['run_id']}", headers=headers)
    assert run.json()["run"]["status"] == "success", run.json()
    findings = client.get(f"/api/competitor/studies/{pid}/findings", headers=headers).json()["findings"]
    assert findings, json.dumps({k: run.json()["run"].get(k) for k in ("logs", "validation", "skipped", "generated")},
                                default=str)[:3000]
    return findings[0]


class TestCollectedEvidence:
    def test_finding_from_a_document_and_collected_sources_counts_independent_origins(self, cdb, offline, api):
        client, headers_for = api
        admin, _ = headers_for("lead", "admin")
        pid, _competitor = _study(cdb)
        _doc_id, doc_article = _document_article(cdb, pid)
        run_id, (collected_a, collected_b) = _collect(cdb, pid, [
            ("https://beirut-news.example/business/cafe-younes-third-roastery", "Cafe Younes opens third roastery"),
            ("https://beirut-news.example/economy/cafe-younes-jobs", "Cafe Younes roastery adds forty jobs"),
        ])

        scope = client.get(f"/api/competitor/studies/{pid}/analysis-scope", headers=admin).json()
        assert scope["collected_articles"] == 2

        finding = _analyze(client, admin, pid)

        cited = {c["article_id"]: c for c in finding["evidence"]}
        assert set(cited) == {doc_article, collected_a, collected_b}
        assert cited[doc_article]["origin"]["kind"] == "upload"
        assert cited[doc_article]["scope"]["kinds"] == ["document"]
        assert cited[doc_article]["review"]["document_status"] == "approved"
        assert cited[collected_a]["origin"]["kind"] == "collection"
        assert cited[collected_a]["origin"]["collection_run_id"] == run_id
        assert cited[collected_a]["scope"]["kinds"] == ["collection"]
        assert cited[collected_a]["scope"]["collection_run_ids"] == [run_id]
        assert cited[collected_a]["review"]["linked_to_project"] is True
        # Two articles from one outlet are one origin; the report is another.
        assert cited[collected_a]["origin_key"] == cited[collected_b]["origin_key"]
        assert cited[doc_article]["origin_key"] != cited[collected_a]["origin_key"]
        assert finding["independent_origins"] == 2

        # Open both kinds of citation.
        citations = client.get(f"/api/competitor/findings/{finding['id']}/citations", headers=admin).json()
        assert citations["independent_origins"] == 2
        for citation in citations["citations"]:
            assert citation["exists"] and citation["still_eligible"], citation
            assert citation["open"] == f"/articles/{citation['article_id']}"
            page = client.get(f"/api/articles/{citation['article_id']}/analysis", headers=admin)
            assert page.status_code == 200, page.text

        # The run recorded that it used collected articles.
        runs = client.get(f"/api/competitor/studies/{pid}/analysis-runs", headers=admin).json()["runs"]
        assert runs[0]["include_collected"] is True

    def test_without_the_flag_only_documents_are_used(self, cdb, offline, api):
        client, headers_for = api
        admin, _ = headers_for("lead", "admin")
        pid, _ = _study(cdb)
        _doc_id, doc_article = _document_article(cdb, pid)
        _collect(cdb, pid, [("https://beirut-news.example/business/cafe-younes-third-roastery",
                             "Cafe Younes opens third roastery")])

        finding = _analyze(client, admin, pid, include_collected=False)

        assert [c["article_id"] for c in finding["evidence"]] == [doc_article]
        assert finding["independent_origins"] == 1

    def test_an_excluded_collected_article_drops_out_and_its_old_citation_says_so(self, cdb, offline, api):
        client, headers_for = api
        admin, _ = headers_for("lead", "admin")
        pid, _ = _study(cdb)
        _document_article(cdb, pid)
        _run, (collected_a,) = _collect(cdb, pid, [
            ("https://beirut-news.example/business/cafe-younes-third-roastery", "Cafe Younes opens third roastery"),
        ])
        _run, (collected_b,) = _collect(cdb, pid, [
            ("https://other-outlet.example/cafe-younes-jobs", "Cafe Younes roastery adds forty jobs"),
        ], feed=("https://other-outlet.example/rss", "Other Outlet"))
        first = _analyze(client, admin, pid)
        assert first["independent_origins"] == 3

        cdb.execute("update article_projects set manual_relevance_override = 'exclude' "
                    "where project_id = %s and article_id = %s", (pid, collected_b))
        second = _analyze(client, admin, pid)

        assert collected_b not in {c["article_id"] for c in second["evidence"]}
        assert second["independent_origins"] == 2
        old = client.get(f"/api/competitor/findings/{first['id']}/citations", headers=admin).json()
        by_id = {c["article_id"]: c for c in old["citations"]}
        assert by_id[collected_b]["exists"] is True
        assert by_id[collected_b]["still_eligible"] is False
        assert by_id[collected_b]["current"]["review"]["relevance_override"] == "exclude"
        # The snapshot keeps what it was when cited.
        assert by_id[collected_b]["cited"]["review"]["relevance_override"] is None

    def test_a_rejected_mirror_stays_excluded_after_resync_even_when_also_collected(self, cdb, offline, api):
        from services.competitors import competitor_document_articles
        from services.competitors.project_document_bridge import sync_project_documents_into_competitor_evidence

        client, headers_for = api
        admin, _ = headers_for("lead", "admin")
        pid, _ = _study(cdb)
        _document_article(cdb, pid)
        _run, (collected,) = _collect(cdb, pid, [
            ("https://beirut-news.example/business/cafe-younes-third-roastery", "Cafe Younes opens third roastery"),
        ])
        # The same article also arrives as an approved project-document article
        # (an operator uploaded a clipping file), which the bridge mirrors.
        pdoc = cdb.fetch_one(
            "insert into project_documents (project_id, original_filename, storage_path, status, articles_status) "
            "values (%s, 'clippings.jsonl', 'x/clippings.jsonl', 'processed', 'ready') returning id", (pid,))
        cdb.execute(
            "insert into project_document_articles (document_id, project_id, title, body, status, article_id) "
            "values (%s, %s, 'Cafe Younes opens third roastery', %s, 'approved', %s)",
            (pdoc["id"], pid, LONG, collected))
        sync_project_documents_into_competitor_evidence(pid)
        mirror = cdb.fetch_one(
            "select cda.id, cda.status from competitor_document_articles cda "
            "join competitor_documents d on d.id = cda.document_id "
            "where d.source_project_document_id = %s", (pdoc["id"],))
        assert mirror["status"] == "approved"

        # The analyst rejects the mirrored candidate, then the bridge re-syncs.
        competitor_document_articles.set_status(int(mirror["id"]), "rejected")
        sync_project_documents_into_competitor_evidence(pid)
        again = cdb.fetch_one("select status from competitor_document_articles where id = %s", (mirror["id"],))
        assert again["status"] == "rejected"

        finding = _analyze(client, admin, pid)

        assert collected not in {c["article_id"] for c in finding["evidence"]}
        scope = client.get(f"/api/competitor/studies/{pid}/analysis-scope", headers=admin).json()
        assert scope["collected_articles"] == 0

    def test_citations_are_hidden_from_users_outside_the_study(self, cdb, offline, api):
        client, headers_for = api
        admin, _ = headers_for("lead", "admin")
        outsider, _ = headers_for("outsider", "viewer")
        pid, _ = _study(cdb)
        _document_article(cdb, pid)
        finding = _analyze(client, admin, pid)

        response = client.get(f"/api/competitor/findings/{finding['id']}/citations", headers=outsider)
        assert response.status_code == 404
