"""Phase 06: API enforcement across every module of the unified service.

One user, linked to one project, holding every permission but not full
access, calls every GET route of the app against a second project they are
not linked to. Nothing about that project may come back: a route either
refuses (403/404/400/409/422) or answers without the hidden project's data.
The hidden rows all carry the marker HIDDEN_MARKER, so a leak anywhere in a
response body - a title, a run message, a project name - is caught without
knowing each route's response shape.

Also the read side of the unified Runs view, the article origin filter, and
one login (a real /api/auth/login session cookie, no dependency override)
reaching every module.

Skipped unless TEST_DATABASE_URL is set.
"""

from __future__ import annotations

import os
import re

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").strip(),
    reason="Set TEST_DATABASE_URL to a scratch Postgres to run integration tests - see tests/integration/README.md",
)

from collection_support import COLLECTION_TABLES  # noqa: E402

HIDDEN_MARKER = "ZZHIDDENMARKER"
PASSWORD = "a-long-test-password-123"

# Routes that legitimately answer the same for everyone (no project data).
GLOBAL_ROUTES = {
    "/", "/api/health", "/api/auth/me", "/api/permissions", "/api/roles", "/api/settings",
    "/api/event-types", "/api/admin/event-types", "/api/users", "/api/users/linkable",
    "/api/verify/capabilities", "/api/sources/defaults",
}


@pytest.fixture
def world(clean_db):
    db = clean_db
    db.execute(COLLECTION_TABLES)
    db.execute("delete from roles where name = 'everything-but-admin'")

    from services.auth import permissions_store, users_store
    from services.collection import runs_store, sources_store
    from services.pipeline.pipeline_runs import create_pipeline_run, update_pipeline_run

    def project(name, mode="sentiment"):
        return int(db.fetch_one("insert into projects (name, mode) values (%s, %s) returning id", (name, mode))["id"])

    def article(project_id, url, title, source_url):
        row = db.fetch_one(
            """insert into articles (url, title, text, summary, source, source_url, analysis_status, published)
               values (%s, %s, %s, %s, %s, %s, 'success', '2026-11-30T08:00:00Z') returning id""",
            (url, title, f"{title} body text.", f"{title} summary.", title, source_url),
        )
        db.execute("insert into article_projects (article_id, project_id) values (%s, %s)", (row["id"], project_id))
        return int(row["id"])

    visible = project("Visible project")
    hidden = project(f"{HIDDEN_MARKER} project")
    hidden_study = project(f"{HIDDEN_MARKER} study", mode="competitor")

    visible_doc_article = article(visible, "https://a.example/visible-doc", "Visible upload",
                                  "document://project-document/1")
    hidden_article = article(hidden, "https://a.example/hidden", f"{HIDDEN_MARKER} article",
                             "document://project-document/2")

    source = sources_store.create_source({"url": "https://feed.example.com/rss", "name": "Feed", "source_type": "rss"})
    sources_store.link_source(visible, source["id"])
    sources_store.link_source(hidden, source["id"])

    from services.collection.ingest import ingest_article

    visible_crun = runs_store.create_run(visible)
    runs_store.update_run(visible_crun["id"], status="running", stage="collect")
    collected = ingest_article(visible, visible_crun["id"], source, {
        "url": "https://news.example.com/collected", "title": "Collected story",
        "text": "Collected story body. " * 20, "published": "2026-11-30T08:15:00+02:00",
    })
    hidden_crun = runs_store.create_run(hidden)
    runs_store.update_run(hidden_crun["id"], status="running", stage="collect", message=HIDDEN_MARKER)

    visible_arun = create_pipeline_run(project_id=visible, status="success", stage="done", message="visible run")
    hidden_arun = create_pipeline_run(project_id=hidden, status="success", stage="done", message=HIDDEN_MARKER)
    update_pipeline_run(hidden_arun["id"], message=HIDDEN_MARKER)

    hidden_doc = db.fetch_one(
        "insert into project_documents (project_id, original_filename, storage_path) values (%s, %s, %s) returning id",
        (hidden, f"{HIDDEN_MARKER}.pdf", "nowhere/hidden.pdf"),
    )["id"]

    role = permissions_store.create_role("everything-but-admin", "test", [
        row["key"] for row in db.fetch_all("select key from permissions")
    ])
    role_id = role["id"] if isinstance(role, dict) else role
    member = users_store.create_user("member", "member@example.test", PASSWORD, role_id)
    db.execute("insert into project_users (project_id, user_id) values (%s, %s)", (visible, member["id"]))
    admin = users_store.create_user("boss", "boss@example.test", PASSWORD,
                                    permissions_store.get_role_by_name("admin")["id"])
    return {
        "db": db, "visible": visible, "hidden": hidden, "hidden_study": hidden_study,
        "visible_doc_article": visible_doc_article, "hidden_article": hidden_article,
        "collected_article": collected.article_id,
        "visible_crun": visible_crun["id"], "hidden_crun": hidden_crun["id"],
        "visible_arun": visible_arun["id"], "hidden_arun": hidden_arun["id"],
        "hidden_doc": int(hidden_doc), "member": member, "admin": admin,
    }


def _login(username):
    from fastapi.testclient import TestClient

    import main

    # https: the session cookie is Secure by default (COOKIE_SECURE).
    client = TestClient(main.app, base_url="https://testserver")
    response = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    csrf = client.cookies.get("strata_csrf")
    if csrf:
        client.headers["X-CSRF-Token"] = csrf
    return client


def _fill(path: str, w: dict) -> str:
    """Substitute each path parameter with the hidden project's matching id."""
    project = w["hidden_study"] if path.startswith("/api/competitor/") else w["hidden"]
    run = w["hidden_crun"] if path.startswith("/api/collection-runs/") else w["hidden_arun"]
    values = {
        "project_id": project, "article_id": w["hidden_article"], "run_id": run,
        "document_id": w["hidden_doc"],
    }
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), 999999)), path)


def test_every_get_route_hides_an_unlinked_project(world):
    from fastapi.routing import APIRoute

    import main

    client = _login("member")
    leaks, permissive = [], []
    for route in main.app.routes:
        if not isinstance(route, APIRoute) or "GET" not in route.methods or route.path in GLOBAL_ROUTES:
            continue
        path = _fill(route.path, world)
        response = client.get(path)
        body = response.text
        if response.status_code == 200 and HIDDEN_MARKER in body:
            leaks.append(f"{route.path} -> {path}")
        if "{project_id}" in route.path and response.status_code == 200:
            permissive.append(route.path)
    assert not leaks, "hidden project data returned by:\n" + "\n".join(leaks)
    assert not permissive, "hidden project answered 200 by:\n" + "\n".join(permissive)


def test_unscoped_lists_and_counts_cover_only_visible_projects(world):
    client = _login("member")
    articles = client.get("/api/articles?limit=100").json()
    assert {a["id"] for a in articles["articles"]} == {world["visible_doc_article"], world["collected_article"]}
    assert articles["total"] == 2
    runs = client.get("/api/pipeline-runs?limit=100").json()["runs"]
    assert {r["id"] for r in runs} == {world["visible_arun"]}
    assert client.get("/api/articles/stats").json().get("total") in (2, None)
    exported = client.get("/api/articles/export").text
    assert HIDDEN_MARKER not in exported and "Visible upload" in exported
    assert client.get(f"/api/articles/{world['hidden_article']}/analysis").status_code == 404
    assert client.get(f"/api/articles/{world['visible_doc_article']}/analysis").status_code == 200


def test_admin_still_sees_every_project(world):
    client = _login("boss")
    ids = {a["id"] for a in client.get("/api/articles?limit=100").json()["articles"]}
    assert world["hidden_article"] in ids
    assert world["hidden_arun"] in {r["id"] for r in client.get("/api/pipeline-runs?limit=100").json()["runs"]}


def test_article_origin_filter(world):
    client = _login("member")
    p = world["visible"]

    def ids(origin):
        response = client.get(f"/api/articles?project_id={p}&origin={origin}&limit=100")
        assert response.status_code == 200, response.text
        return {a["id"] for a in response.json()["articles"]}

    assert ids("collected") == {world["collected_article"]}
    assert ids("document") == {world["visible_doc_article"]}
    assert client.get(f"/api/articles?project_id={p}&origin=nonsense").status_code == 400
    rows = client.get(f"/api/articles?project_id={p}&limit=100").json()["articles"]
    assert {r["id"]: r.get("origin") for r in rows} == {
        world["visible_doc_article"]: "document", world["collected_article"]: "collected",
    }
    # Unscoped listing filters by origin too, still within visible projects.
    assert {a["id"] for a in client.get("/api/articles?origin=document&limit=100").json()["articles"]} == {
        world["visible_doc_article"]}
    exported = client.get(f"/api/articles/export?project_id={p}&origin=collected").text.strip().splitlines()
    assert len(exported) == 1 and "Collected story" in exported[0]


def test_one_login_reaches_every_module(world):
    """The same session cookie, nothing else, opens each module's read API."""
    client = _login("member")
    p = world["visible"]
    for path in (
        "/api/auth/me", "/api/projects", f"/api/projects/{p}/intelligence", "/api/articles",
        f"/api/projects/{p}/sources", "/api/pipeline-runs", "/api/runs", "/api/collection-runs",
        "/api/sources", "/api/collection/health", f"/api/projects/{p}/news-collector/runs",
        "/api/verify", "/api/competitor/studies", f"/api/projects/{p}/map", f"/api/projects/{p}/incidents",
        "/api/admin/report-schedules", "/api/settings", f"/api/projects/{p}/reports/predictions",
    ):
        response = client.get(path)
        assert response.status_code == 200, f"{path}: {response.status_code} {response.text[:200]}"
    client.post("/api/auth/logout")
    assert client.get("/api/articles").status_code == 401


def test_runs_view_keeps_colliding_ids_apart(world):
    """An analysis run and a collection run with the same id: both listed,
    each linking to its own detail page; stopping one leaves the other."""
    from services.collection import runs_store
    from services.pipeline.pipeline_runs import create_pipeline_run, get_pipeline_run

    db = world["db"]
    p = int(db.fetch_one("insert into projects (name, mode) values ('Collide', 'sentiment') returning id")["id"])
    db.execute("insert into project_users (project_id, user_id) values (%s, %s)", (p, world["member"]["id"]))
    same = "c0ffee00c0ffee00c0ffee00c0ffee00"
    create_pipeline_run(run_id=same, project_id=p, status="running", stage="analyze", message="the analysis one")
    crun = runs_store.create_run(p, run_id=same)
    runs_store.update_run(crun["id"], status="running", stage="collect", message="the collection one")

    client = _login("member")
    listed = [r for r in client.get(f"/api/runs?project_id={p}").json()["runs"] if r["id"] == same]
    assert {(r["kind"], r["detail_path"]) for r in listed} == {
        ("analysis", f"/pipeline-runs/{same}"), ("collection", f"/collection-runs/{same}"),
    }
    assert all(r["can_stop"] for r in listed)

    lookup = client.get(f"/api/runs/lookup/{same}").json()
    assert lookup["ambiguous"] is True and {m["kind"] for m in lookup["matches"]} == {"analysis", "collection"}

    # Each typed detail route answers with its own kind.
    assert client.get(f"/api/pipeline-runs/{same}").json()["run"]["message"] == "the analysis one"
    assert client.get(f"/api/collection-runs/{same}").json()["run"]["message"] == "the collection one"

    # Stopping the collection run leaves the analysis run running, and back.
    assert client.post(f"/api/collection-runs/{same}/stop").status_code == 200
    assert runs_store.get_run(same)["status"] == "cancelled"
    assert get_pipeline_run(same)["status"] == "running"
    assert client.post(f"/api/pipeline-runs/{same}/stop").status_code == 200
    assert get_pipeline_run(same)["status"] == "cancelled"
    after = {r["kind"]: r for r in client.get(f"/api/runs?project_id={p}").json()["runs"] if r["id"] == same}
    assert after["analysis"]["status"] == after["collection"]["status"] == "cancelled"
    assert not after["analysis"]["can_stop"] and not after["collection"]["can_stop"]


def test_runs_view_respects_kind_permissions_and_visibility(world):
    from services.auth import users_store
    from services.auth.permissions_store import create_role

    db = world["db"]
    db.execute("delete from roles where name = 'analysis-only'")
    role = create_role("analysis-only", "test", ["pipeline.view", "articles.view", "projects.view"])
    role_id = role["id"] if isinstance(role, dict) else role
    analyst = users_store.create_user("analyst", "analyst@example.test", PASSWORD, role_id)
    db.execute("insert into project_users (project_id, user_id) values (%s, %s)", (world["visible"], analyst["id"]))

    client = _login("analyst")
    body = client.get("/api/runs").json()
    assert body["kinds"] == ["analysis"]
    assert {(r["kind"], r["id"]) for r in body["runs"]} == {("analysis", world["visible_arun"])}
    assert client.get("/api/runs?kind=collection").status_code == 403
    assert client.get(f"/api/runs/lookup/{world['visible_crun']}").status_code == 404
    assert client.get(f"/api/runs/lookup/{world['hidden_arun']}").status_code == 404
    assert client.get(f"/api/runs?project_id={world['hidden']}").status_code == 404

    member = _login("member")
    kinds = {(r["kind"], r["id"]) for r in member.get("/api/runs").json()["runs"]}
    assert kinds == {("analysis", world["visible_arun"]), ("collection", world["visible_crun"])}
