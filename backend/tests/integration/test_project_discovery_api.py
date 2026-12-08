"""Phase 04: discovery routes, accepting suggestions, the default source pack
and source diagnostics over the real router and real Postgres. Skipped unless
TEST_DATABASE_URL is set. The model is a stub and every discovery tier stays
off, so nothing here reaches the network."""

from __future__ import annotations

import os

import pytest
from fastapi import HTTPException, Request

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").strip(),
    reason="Set TEST_DATABASE_URL to a scratch Postgres to run integration tests - see tests/integration/README.md",
)

METADATA_REPLY = (
    '{"target_audience": "Port watchers", "hashtags": ["#BeirutPort"], '
    '"keywords": ["port tender", "port cranes"], "usernames": ["@PortOfBeirut"]}'
)
RECALL_REPLY = (
    '{"suggested_sources": [{"kind": "rss", "value": "https://feeds.example-lb.com/port.xml", '
    '"title": "Port feed", "reason": "Port news."}]}'
)


@pytest.fixture
def ddb(clean_db, monkeypatch):
    import config
    from services.projects import projects_store

    clean_db.execute(
        """
        truncate table sources, project_sources, project_collection_settings, collection_runs,
            collection_run_sources, users, sessions
        restart identity cascade
        """
    )
    monkeypatch.setattr(config, "COLLECTION_ENABLED", True)
    for name, value in (
        ("PROJECT_DISCOVERY_SEARCH_ENGINES", []),
        ("PROJECT_DISCOVERY_RESOLVE_URLS", False),
        ("PROJECT_DISCOVERY_GDELT_ENABLED", False),
        ("PROJECT_DISCOVERY_VERIFY_X_HANDLES", False),
    ):
        monkeypatch.setattr(config, name, value)
    # The project embedding is a local model; not what these tests are about.
    monkeypatch.setattr(projects_store, "_persist_project_embedding", lambda project: {})

    import requests

    def no_network(*args, **kwargs):
        raise AssertionError("unexpected network call")

    monkeypatch.setattr(requests, "get", no_network)
    monkeypatch.setattr(requests, "head", no_network)
    yield clean_db


@pytest.fixture
def model(monkeypatch):
    import llm_client

    replies = []
    calls = []

    def chat_completion(**kwargs):
        calls.append(kwargs)
        return replies.pop(0)

    monkeypatch.setattr(llm_client, "chat_completion", chat_completion)
    return {"replies": replies, "calls": calls}


@pytest.fixture
def client(ddb):
    from fastapi.testclient import TestClient

    import main
    from services.auth import auth, users_store

    def fake_current_user(request: Request):
        user_id = request.headers.get("X-Test-User")
        if not user_id:
            raise HTTPException(status_code=401)
        request.state.session = {"csrf_token": "test-csrf"}
        return users_store.get_user_by_id(int(user_id))

    main.app.dependency_overrides[auth.get_current_user] = fake_current_user
    try:
        yield TestClient(main.app)
    finally:
        main.app.dependency_overrides.clear()


def _project(db, name, **fields):
    cols = ["name", "mode", *fields]
    vals = [name, "sentiment", *fields.values()]
    return int(db.fetch_one(
        f"insert into projects ({', '.join(cols)}) values ({', '.join(['%s'] * len(cols))}) returning id", tuple(vals)
    )["id"])


def _role(name, keys):
    from services.auth import permissions_store

    role = permissions_store.get_role_by_name(name)
    if role:
        permissions_store.set_role_permissions(role["id"], keys)
        return role["id"]
    return permissions_store.create_role(name, "test role", keys)["id"]


def _user(db, name, role, project_ids=()):
    from services.auth import users_store
    from services.auth.permissions_store import get_role_by_name

    user = users_store.create_user(name, f"{name}@example.test", "a-long-test-password-123", get_role_by_name(role)["id"])
    for pid in project_ids:
        db.execute("insert into project_users (project_id, user_id) values (%s, %s)", (pid, user["id"]))
    return {"X-Test-User": str(user["id"]), "X-CSRF-Token": "test-csrf"}


DISCOVERY_ROUTES = ("metadata", "sources", "keywords", "hashtags", "accounts", "accept")


class TestGating:
    def test_every_discovery_route_answers_409_when_collection_is_off(self, ddb, client, monkeypatch):
        import config

        monkeypatch.setattr(config, "COLLECTION_ENABLED", False)
        pid = _project(ddb, "Port")
        h = _user(ddb, "ed1", "editor", [pid])
        for route in DISCOVERY_ROUTES:
            resp = client.post(f"/api/projects/{pid}/discovery/{route}", json={}, headers=h)
            assert resp.status_code == 409, route
            assert resp.json()["error"] == "collection_disabled"

    def test_permission_and_visibility(self, ddb, client, model):
        visible, hidden = _project(ddb, "Visible"), _project(ddb, "Hidden")
        viewer = _user(ddb, "viewer1", "viewer", [visible])
        editor = _user(ddb, "ed2", "editor", [visible])

        # viewer lacks projects.update
        assert client.post(f"/api/projects/{visible}/discovery/metadata", json={}, headers=viewer).status_code == 403
        # editor can't reach a project it isn't linked to
        for route in DISCOVERY_ROUTES:
            assert client.post(f"/api/projects/{hidden}/discovery/{route}", json={}, headers=editor).status_code == 404, route
        assert client.post(f"/api/projects/{hidden}/collection-sources/defaults", headers=editor).status_code == 404
        assert client.get(f"/api/projects/{hidden}/collection-sources/defaults", headers=editor).status_code == 404
        assert model["calls"] == []

    def test_accepting_sources_needs_source_permissions(self, ddb, client):
        pid = _project(ddb, "Port")
        _role("discovery_terms_only", ["projects.view", "projects.update"])
        h = _user(ddb, "terms1", "discovery_terms_only", [pid])
        refused = client.post(f"/api/projects/{pid}/discovery/accept",
                              json={"sources": [{"url": "https://feeds.example-lb.com/port.xml"}]}, headers=h)
        assert refused.status_code == 403
        assert ddb.fetch_one("select count(*) as n from sources")["n"] == 0
        ok = client.post(f"/api/projects/{pid}/discovery/accept", json={"keywords": ["port"]}, headers=h)
        assert ok.status_code == 200
        assert ok.json()["added"]["keywords"] == ["port"]


class TestDiscovery:
    def test_metadata_and_sources_suggest_without_writing(self, ddb, client, model):
        pid = _project(ddb, "Beirut Port", description="Port reconstruction")
        h = _user(ddb, "ed3", "editor", [pid])
        model["replies"].extend([METADATA_REPLY, RECALL_REPLY, METADATA_REPLY])

        meta = client.post(f"/api/projects/{pid}/discovery/metadata", json={}, headers=h)
        assert meta.status_code == 200
        assert meta.json()["suggestions"]["keywords"] == ["port tender", "port cranes"]
        assert meta.json()["suggestions"]["pending_usernames"] == [{"username": "@PortOfBeirut", "reason": "unchecked"}]

        sources = client.post(f"/api/projects/{pid}/discovery/sources", json={}, headers={**h, "Accept-Language": "ar"})
        assert sources.status_code == 200
        suggestion = sources.json()["discovery"]["suggestions"][0]
        assert suggestion["url"] == "https://feeds.example-lb.com/port.xml" and suggestion["verified"] is False

        # unsaved edits from the form are used for the draft
        accounts = client.post(f"/api/projects/{pid}/discovery/accounts",
                               json={"project": {"usernames": ["@PortOfBeirut"]}}, headers=h)
        assert accounts.json()["discovery"]["pending"] == []

        assert ddb.fetch_one("select count(*) as n from sources")["n"] == 0
        assert ddb.fetch_one("select keywords from projects where id = %s", (pid,))["keywords"] in (None, [])
        assert "Arabic" in model["calls"][1]["messages"][0]["content"]

    def test_accept_creates_and_links_sources_idempotently(self, ddb, client):
        pid = _project(ddb, "Beirut Port", keywords='["port"]')
        other = _project(ddb, "Other")
        h = _user(ddb, "ed4", "editor", [pid, other])
        from services.collection import sources_store

        existing = sources_store.create_source({"url": "https://news.example-lb.com/rss.xml", "name": "Kept name"})
        body = {
            "keywords": ["Port", "port tender"],
            "hashtags": ["BeirutPort"],
            "usernames": ["https://x.com/PortOfBeirut"],
            "target_audience": "Port watchers",
            "sources": [
                {"url": "https://feeds.example-lb.com/port.xml?utm_source=x", "name": "Port feed", "source_type": "rss"},
                {"url": "https://news.example-lb.com/rss.xml", "name": "Renamed?", "source_type": "rss"},
                {"url": "https://forum.example.org/t/beirut-port", "source_type": "web", "settings": {"note": "forum"}},
                {"url": ""},
            ],
        }
        first = client.post(f"/api/projects/{pid}/discovery/accept", json=body, headers=h)
        assert first.status_code == 200, first.text
        data = first.json()
        assert data["added"] == {"keywords": ["port tender"], "hashtags": ["#BeirutPort"], "usernames": ["@PortOfBeirut"]}
        assert data["project"]["target_audience"] == "Port watchers"
        assert len(data["sources"]["created"]) == 2
        assert data["sources"]["existing"] == [existing["id"]]
        assert len(data["sources"]["linked"]) == 3
        assert data["sources"]["skipped"] == [{"url": "", "error": "source_url_required"}]
        assert {s["url"] for s in data["project_sources"]} == {
            "https://feeds.example-lb.com/port.xml", "https://news.example-lb.com/rss.xml", "https://forum.example.org/t/beirut-port",
        }
        assert sources_store.get_source(existing["id"])["name"] == "Kept name"
        forum = ddb.fetch_one("select source_type, settings from sources where url = %s", ("https://forum.example.org/t/beirut-port",))
        assert forum["source_type"] == "web"
        assert forum["settings"] == {"note": "forum", "discovered": True}

        second = client.post(f"/api/projects/{pid}/discovery/accept", json=body, headers=h).json()
        assert second["added"] == {"keywords": [], "hashtags": [], "usernames": []}
        assert second["sources"]["created"] == [] and second["sources"]["linked"] == []
        assert len(second["sources"]["already_linked"]) == 3
        assert ddb.fetch_one("select count(*) as n from sources")["n"] == 3
        assert ddb.fetch_one("select count(*) as n from project_sources")["n"] == 3
        project = ddb.fetch_one("select keywords, hashtags, usernames from projects where id = %s", (pid,))
        assert project["keywords"] == ["port", "port tender"]
        assert project["usernames"] == ["@PortOfBeirut"]
        # the other project is untouched
        assert ddb.fetch_one("select count(*) as n from project_sources where project_id = %s", (other,))["n"] == 0


class TestDefaultSources:
    def test_default_pack_is_opt_in_and_idempotent(self, ddb, client):
        from services.collection import default_sources

        pack = default_sources.load_default_sources()
        pid = _project(ddb, "Port")
        h = _user(ddb, "ed5", "editor", [pid])

        status = client.get(f"/api/projects/{pid}/collection-sources/defaults", headers=h).json()
        assert status == {"uses_default_sources": None, "total": len(pack), "linked": 0}

        first = client.post(f"/api/projects/{pid}/collection-sources/defaults", headers=h)
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["created"] == len(pack) and body["newly_linked"] == len(pack) and body["skipped"] == []
        assert body["linked"] == len(pack)
        assert body["uses_default_sources"] is True

        again = client.post(f"/api/projects/{pid}/collection-sources/defaults", headers=h).json()
        assert again["created"] == 0 and again["newly_linked"] == 0 and again["already_linked"] == len(pack)
        assert ddb.fetch_one("select count(*) as n from sources")["n"] == len(pack)
        assert ddb.fetch_one("select uses_default_sources from project_collection_settings where project_id = %s",
                             (pid,))["uses_default_sources"] is True

        # A second project reuses the same sources rather than duplicating them.
        p2 = _project(ddb, "Second")
        _user(ddb, "ed6", "editor", [p2])
        admin = _user(ddb, "admin1", "admin")
        assert client.post(f"/api/projects/{p2}/collection-sources/defaults", headers=admin).json()["created"] == 0
        assert ddb.fetch_one("select count(*) as n from sources")["n"] == len(pack)

    def test_viewer_cannot_apply_defaults(self, ddb, client):
        pid = _project(ddb, "Port")
        h = _user(ddb, "viewer2", "viewer", [pid])
        assert client.post(f"/api/projects/{pid}/collection-sources/defaults", headers=h).status_code == 403
        assert client.get("/api/sources/defaults", headers=h).status_code == 200


class TestDiagnostics:
    def _run(self, db, run_id, project_id, source, status, **extra):
        db.execute(
            "insert into collection_runs (id, project_id, project_name, status, stage, created_at) "
            "values (%s, %s, 'p', 'partial', 'done', now() - %s * interval '1 minute')",
            (run_id, project_id, extra.pop("age", 0)),
        )
        db.execute(
            """
            insert into collection_run_sources (run_id, source_key, source_id, source_url, source_type, status,
                http_status, network_blocked, fetch_note, error, articles_new, finished_at)
            values (%s, %s, %s, %s, 'rss', %s, %s, %s, %s, %s, %s, now() - %s * interval '1 minute')
            """,
            (run_id, f"source:{source['id']}", source["id"], source["url"], status, extra.get("http_status"),
             extra.get("network_blocked", False), extra.get("fetch_note"), extra.get("error"),
             extra.get("articles_new", 0), extra.get("finished_age", 0)),
        )

    def test_diagnostics_hide_other_projects_runs(self, ddb, client):
        from services.collection import sources_store

        visible, hidden = _project(ddb, "Visible"), _project(ddb, "Hidden")
        source = sources_store.create_source({"url": "https://feed.example.com/rss", "name": "Feed"})
        self._run(ddb, "run-visible-old", visible, source, "success", articles_new=3, age=30, finished_age=30)
        self._run(ddb, "run-visible-new", visible, source, "failed", http_status=503, fetch_note="Service unavailable",
                  error="http_error", age=10, finished_age=10)
        self._run(ddb, "run-hidden", hidden, source, "failed", network_blocked=True, age=1, finished_age=1)
        viewer = _user(ddb, "viewer3", "viewer", [visible])
        admin = _user(ddb, "admin2", "admin")

        seen = client.get(f"/api/sources/{source['id']}/diagnostics", headers=viewer)
        assert seen.status_code == 200
        body = seen.json()
        assert [r["run_id"] for r in body["diagnostics"]] == ["run-visible-new", "run-visible-old"]
        assert body["diagnostics"][0]["http_status"] == 503
        assert body["summary"]["consecutive_failures"] == 1
        assert body["summary"]["network_blocked"] == 0
        assert body["summary"]["articles_new"] == 3

        outcomes = client.get("/api/sources/last-outcomes", headers=viewer).json()["outcomes"]
        assert outcomes[str(source["id"])]["run_id"] == "run-visible-new"

        everything = client.get(f"/api/sources/{source['id']}/diagnostics", headers=admin).json()
        assert [r["run_id"] for r in everything["diagnostics"]][0] == "run-hidden"
        assert everything["summary"]["network_blocked"] == 1
        assert client.get("/api/sources/last-outcomes", headers=admin).json()["outcomes"][str(source["id"])]["run_id"] == "run-hidden"

        assert client.get("/api/sources/999999/diagnostics", headers=viewer).status_code == 404
