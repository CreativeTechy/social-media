"""Under Scope against real Postgres (phase 05). Skipped unless
TEST_DATABASE_URL is set.

* visibility: owner, project member, unrelated user and reviewer for list,
  detail, thumbnail, translate, review and delete - including direct
  thumbnail access by an unrelated user and path-traversal attempts;
* quota 429 (reviewers exempt, cache hits give the use back);
* the explicit-action gate: no provider call without the check's opt-in, and
  none when the master switch is off; what was sent is recorded;
* reviewer overrides land in an append-only history;
* local-corpus claim evidence only reads articles the requester can see;
* only checks past VERIFY_STALE_MINUTES are failed as abandoned.

Background jobs run inside the TestClient request (Starlette runs
BackgroundTasks before returning), with the LLM stubbed and every provider
served from tests/fixtures/verify.
"""

from __future__ import annotations

import io
import json
import os
import socket
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import Request

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").strip(),
    reason="Set TEST_DATABASE_URL to a scratch Postgres to run integration tests - see tests/integration/README.md",
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "verify"
TABLES = """
    truncate table users, sessions, project_users, verification_requests, verification_usage,
        verification_reviews, media_assets
    restart identity cascade
"""


def _png(color=(200, 30, 30)) -> bytes:
    from PIL import Image
    img = Image.new("RGB", (32, 24), color)
    for x in range(16):
        for y in range(24):
            img.putpixel((x, y), (10, 10, 240))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200
        self.ok = True

    def json(self):
        return self._payload


class FakeHTTP:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def _serve(self, url, **kwargs):
        self.calls.append(url)
        for prefix, name in self.routes.items():
            if url.startswith(prefix):
                return FakeResponse(json.loads((FIXTURES / name).read_text(encoding="utf-8")))
        raise AssertionError(f"unexpected outbound request to {url}")

    def get(self, url, **kwargs):
        return self._serve(url, **kwargs)

    def post(self, url, **kwargs):
        return self._serve(url, **kwargs)


@pytest.fixture
def vdb(clean_db, tmp_path, monkeypatch):
    import config

    clean_db.execute(TABLES)
    monkeypatch.setattr(config, "VERIFY_STORAGE_DIR", tmp_path / "verify")
    monkeypatch.setattr(config, "VERIFY_EXTERNAL_PROVIDERS_ENABLED", False)
    monkeypatch.setattr(config, "VERIFY_DAILY_QUOTA_PER_USER", 50)
    monkeypatch.setattr(config, "VERIFY_CACHE_DAYS", 7)
    # Nothing in these tests may leave the machine (psycopg's libpq does not
    # use Python sockets; the TestClient's loop needs loopback only).
    real_connect = socket.socket.connect

    def connect(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise RuntimeError("network access attempted in an Under Scope test")
        return real_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    yield clean_db


@pytest.fixture
def client(vdb):
    import main
    from fastapi.testclient import TestClient
    from services.auth import auth, users_store

    def fake_current_user(request: Request):
        request.state.session = {"csrf_token": "test-csrf"}
        user = users_store.get_user_by_id(int(request.headers.get("X-Test-User", "0")))
        if not user:
            from fastapi import HTTPException
            raise HTTPException(status_code=401, detail="Not authenticated.")
        return user

    main.app.dependency_overrides[auth.get_current_user] = fake_current_user
    yield TestClient(main.app)
    main.app.dependency_overrides.pop(auth.get_current_user, None)


def _user(name, role):
    from services.auth import users_store
    from services.auth.permissions_store import get_role_by_name

    user = users_store.create_user(name, f"{name}@example.test", "a-long-test-password-123", get_role_by_name(role)["id"])
    return {"X-Test-User": str(user["id"]), "X-CSRF-Token": "test-csrf"}, user


def _project(db, name):
    return int(db.fetch_one("insert into projects (name, mode) values (%s, 'sentiment') returning id", (name,))["id"])


def _link(db, project_id, user):
    db.execute("insert into project_users (project_id, user_id) values (%s, %s)", (project_id, user["id"]))


def _article(db, project_id, url, title, text):
    article_id = int(db.fetch_one("insert into articles (url, title, text) values (%s, %s, %s) returning id",
                                  (url, title, text))["id"])
    db.execute("insert into article_projects (article_id, project_id) values (%s, %s)", (article_id, project_id))
    return article_id


def _summary_llm(**kwargs):
    system = kwargs["messages"][0]["content"]
    if "prepare a news item" in system:
        return '{"language": "en", "claims": [{"claim": "The harbour bridge reopened on Monday", "queries": ["harbour bridge reopened"]}]}'
    if "careful fact-checker" in system:
        return '{"verdict": "unverified", "confidence": 0.3, "reasoning": "Weak.", "citations": []}'
    return '{"summary": "Short summary."}'


@pytest.fixture
def world(vdb, client):
    """owner (operator) and member (viewer) linked to project P; outsider
    (operator) linked to nothing; reviewer (editor, verify.review)."""
    p = _project(vdb, "Port")
    q = _project(vdb, "Other")
    owner_h, owner = _user("owner", "operator")
    member_h, member = _user("member", "viewer")
    outsider_h, outsider = _user("outsider", "operator")
    reviewer_h, reviewer = _user("reviewer", "editor")
    _link(vdb, p, owner)
    _link(vdb, p, member)
    return {"p": p, "q": q, "owner": owner_h, "member": member_h, "outsider": outsider_h, "reviewer": reviewer_h,
            "owner_user": owner, "client": client, "db": vdb}


def _upload(w, headers, *, project_id=None, png=None, **form):
    data = {k: v for k, v in {"project_id": str(project_id) if project_id else None, **form}.items() if v is not None}
    with patch("services.verify.claims.llm_client.chat_completion", side_effect=_summary_llm):
        res = w["client"].post("/api/verify/media", headers=headers, data=data,
                               files={"file": ("photo.png", png or _png(), "image/png")})
    assert res.status_code == 202, res.text
    return res.json()["id"]


# --- visibility ---------------------------------------------------------------------


def test_visibility_matrix(world):
    w, c = world, world["client"]
    shared = _upload(w, w["owner"], project_id=w["p"])
    private = _upload(w, w["owner"], png=_png((0, 200, 0)))
    detail = c.get(f"/api/verify/{shared}", headers=w["owner"]).json()["verification"]
    assert detail["status"] == "success", detail
    assert detail["result"]["media"]["has_thumbnail"] is True
    assert detail["external_calls"] == []
    assert detail["use_external_providers"] is False

    def ids(headers):
        return {item["id"] for item in c.get("/api/verify", headers=headers).json()["items"]}

    assert ids(w["owner"]) == {shared, private}
    assert ids(w["member"]) == {shared}
    assert ids(w["outsider"]) == set()
    assert ids(w["reviewer"]) == {shared, private}

    for check in (shared, private):
        for path in (f"/api/verify/{check}", f"/api/verify/{check}/thumbnail"):
            assert c.get(path, headers=w["owner"]).status_code == 200
            assert c.get(path, headers=w["reviewer"]).status_code == 200
            res = c.get(path, headers=w["outsider"])
            assert res.status_code == 404
            assert res.json()["error"]["code"] == "verify.not_found"
    assert c.get(f"/api/verify/{shared}/thumbnail", headers=w["member"]).status_code == 200
    assert c.get(f"/api/verify/{private}", headers=w["member"]).status_code == 404
    assert c.get(f"/api/verify/{private}/thumbnail", headers=w["member"]).status_code == 404
    thumb = c.get(f"/api/verify/{shared}/thumbnail", headers=w["owner"])
    assert thumb.headers["content-type"] == "image/jpeg"

    # Translate: anyone who can see it; the outsider gets 404.
    with patch("services.verify.claims.llm_client.chat_completion",
               return_value=json.dumps({"summary": "ملخص قصير للنتيجة."}, ensure_ascii=False)):
        assert c.post(f"/api/verify/{shared}/translations", headers=w["member"], json={"language": "ar"}).status_code == 200
        assert c.post(f"/api/verify/{shared}/translations", headers=w["outsider"], json={"language": "ar"}).status_code == 404
    # Review: only reviewers.
    assert c.post(f"/api/verify/{shared}/review", headers=w["member"], json={"verdict": "manipulated"}).status_code == 403
    assert c.post(f"/api/verify/{shared}/review", headers=w["owner"], json={"verdict": "manipulated"}).status_code == 403
    assert c.post(f"/api/verify/{shared}/review", headers=w["reviewer"], json={"verdict": "manipulated"}).status_code == 200
    # Delete: viewer lacks verify.run, outsider can't see it, owner/reviewer may.
    assert c.delete(f"/api/verify/{shared}", headers=w["member"]).status_code == 403
    assert c.delete(f"/api/verify/{shared}", headers=w["outsider"]).status_code == 404
    assert c.delete(f"/api/verify/{private}", headers=w["reviewer"]).status_code == 200
    assert c.delete(f"/api/verify/{shared}", headers=w["owner"]).status_code == 200
    assert ids(w["owner"]) == set()


def test_project_member_with_run_permission_cannot_delete_someone_elses_check(world):
    w, c = world, world["client"]
    shared = _upload(w, w["owner"], project_id=w["p"])
    teammate_h, teammate = _user("teammate", "operator")
    _link(w["db"], w["p"], teammate)
    assert c.get(f"/api/verify/{shared}", headers=teammate_h).status_code == 200
    res = c.delete(f"/api/verify/{shared}", headers=teammate_h)
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "verify.delete_forbidden"


def test_stored_media_is_not_reachable_by_path_or_hash(world):
    import config

    w, c = world, world["client"]
    check = _upload(w, w["owner"])
    row = w["db"].fetch_one("select media_sha256 from verification_requests where id = %s", (check,))
    sha = row["media_sha256"]
    for path in (f"/api/verify/{sha}/thumbnail", "/api/verify/..%2F..%2Fbackend%2F.env/thumbnail",
                 f"/api/verify/{check}/..%2F..%2F..%2Fetc%2Fpasswd", f"/storage/verify/{sha[:2]}/{sha}.png",
                 f"/api/verify/{check}%2F..%2F{sha}/thumbnail"):
        res = c.get(path, headers=w["outsider"])
        assert res.status_code in (404, 405, 422), (path, res.status_code)
        assert not res.headers.get("content-type", "").startswith("image/")
    # A tampered thumb_path is never followed: the file is located from the hash.
    secret = Path(config.VERIFY_STORAGE_DIR).parent / "secret.txt"
    secret.write_text("secret")
    w["db"].execute("update media_assets set thumb_path = %s where sha256 = %s", (str(secret), sha))
    res = c.get(f"/api/verify/{check}/thumbnail", headers=w["owner"])
    assert res.status_code == 200 and b"secret" not in res.content
    (Path(config.VERIFY_STORAGE_DIR) / sha[:2] / f"{sha}_thumb.jpg").unlink()
    assert c.get(f"/api/verify/{check}/thumbnail", headers=w["owner"]).status_code == 404


def test_deleting_the_last_check_removes_its_media(world):
    import config

    w, c = world, world["client"]
    check = _upload(w, w["owner"])
    sha = w["db"].fetch_one("select media_sha256 from verification_requests where id = %s", (check,))["media_sha256"]
    folder = Path(config.VERIFY_STORAGE_DIR) / sha[:2]
    assert any(folder.iterdir())
    assert c.delete(f"/api/verify/{check}", headers=w["owner"]).status_code == 200
    assert not any(folder.iterdir())


def test_previous_checks_only_list_what_the_viewer_can_see(world):
    w, c = world, world["client"]
    png = _png((5, 5, 5))
    reviewer_check = _upload(w, w["reviewer"], png=png)  # nobody else can see this one
    w["db"].execute("update verification_requests set completed_at = now() - interval '30 days' where id = %s",
                    (reviewer_check,))  # past the cache window: re-analyzed, not reused
    mine = _upload(w, w["owner"], png=png, project_id=w["p"])
    result = c.get(f"/api/verify/{mine}", headers=w["owner"]).json()["verification"]["result"]
    assert result["previous_checks"] == []
    w["db"].execute("update verification_requests set project_id = %s where id = %s", (w["p"], reviewer_check))
    third = _upload(w, w["owner"], png=png, project_id=w["p"])
    seen = c.get(f"/api/verify/{third}", headers=w["member"]).json()["verification"]["result"]
    assert reviewer_check in {p["id"] for p in seen["previous_checks"]}


# --- quota ----------------------------------------------------------------------------


def test_quota_and_reviewer_exemption(world, monkeypatch):
    import config

    monkeypatch.setattr(config, "VERIFY_DAILY_QUOTA_PER_USER", 2)
    w, c = world, world["client"]
    with patch("services.verify.claims.llm_client.chat_completion", side_effect=_summary_llm):
        for _ in range(2):
            assert c.post("/api/verify/claim", headers=w["owner"],
                          json={"text": "The harbour bridge reopened on Monday"}).status_code == 202
        res = c.post("/api/verify/claim", headers=w["owner"], json={"text": "The harbour bridge reopened on Monday"})
        assert res.status_code == 429
        assert res.json()["error"] == {"code": "verify.quota_exceeded", "params": {"limit": 2}}
        # Deleting a check does not give its use back.
        first = c.get("/api/verify", headers=w["owner"]).json()["items"][0]["id"]
        assert c.delete(f"/api/verify/{first}", headers=w["owner"]).status_code == 200
        assert c.post("/api/verify/claim", headers=w["owner"],
                      json={"text": "The harbour bridge reopened on Monday"}).status_code == 429
        for _ in range(3):
            assert c.post("/api/verify/claim", headers=w["reviewer"],
                          json={"text": "The harbour bridge reopened on Monday"}).status_code == 202


def test_a_cache_hit_gives_the_quota_use_back(world):
    w, c = world, world["client"]
    png = _png((9, 90, 9))
    first = _upload(w, w["owner"], png=png)
    second = _upload(w, w["owner"], png=png)
    row = c.get(f"/api/verify/{second}", headers=w["owner"]).json()["verification"]
    assert row["cached_from"] == first
    used = c.get("/api/verify/capabilities", headers=w["owner"]).json()["limits"]["used_today"]
    assert used == 1


# --- explicit external-provider action ------------------------------------------------


def _enable_providers(monkeypatch, **extra):
    import config

    for key, value in {"VERIFY_EXTERNAL_PROVIDERS_ENABLED": True, "HIVE_API_KEY": "test-hive",
                       "GOOGLE_VISION_API_KEY": "test-vision", "VERIFY_DETECTOR_PROVIDER": "hive",
                       "VERIFY_REVERSE_SEARCH_PROVIDER": "google_vision", **extra}.items():
        monkeypatch.setattr(config, key, value)


def test_no_provider_call_without_the_requests_opt_in(world, monkeypatch):
    from services.verify import detectors, reverse_search

    _enable_providers(monkeypatch)
    http = FakeHTTP({detectors.HIVE_URL: "hive_ai_generated.json", reverse_search.VISION_URL: "vision_web_detection.json"})
    monkeypatch.setattr(detectors, "requests", http)
    monkeypatch.setattr(reverse_search, "requests", http)
    w, c = world, world["client"]

    caps = c.get("/api/verify/capabilities", headers=w["owner"]).json()
    assert caps["planned"]["media_upload"] == ["hive", "google_vision"]

    local = _upload(w, w["owner"], png=_png((1, 2, 3)))
    row = c.get(f"/api/verify/{local}", headers=w["owner"]).json()["verification"]
    assert http.calls == []
    assert row["external_calls"] == [] and row["use_external_providers"] is False
    assert set(row["result"]["unavailable"]) >= {"detector", "reverse_search"}

    external = _upload(w, w["owner"], png=_png((4, 5, 6)), use_external_providers="true")
    row = c.get(f"/api/verify/{external}", headers=w["owner"]).json()["verification"]
    assert http.calls == [detectors.HIVE_URL, reverse_search.VISION_URL]
    assert [(e["provider"], e["sent"]) for e in row["external_calls"]] == [("hive", "media"), ("google_vision", "media")]
    assert row["verdict"] == "likely_ai_generated"
    # Material is not payload-logged on the row.
    assert "test-hive" not in json.dumps(row)


def test_master_switch_off_means_no_provider_call_even_when_asked(world, monkeypatch):
    import config
    from services.verify import detectors

    _enable_providers(monkeypatch)
    monkeypatch.setattr(config, "VERIFY_EXTERNAL_PROVIDERS_ENABLED", False)
    http = FakeHTTP({})
    monkeypatch.setattr(detectors, "requests", http)
    w, c = world, world["client"]
    res = c.post("/api/verify/media", headers=w["owner"], data={"use_external_providers": "true"},
                 files={"file": ("p.png", _png(), "image/png")})
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "verify.external_unavailable"
    res = c.post("/api/verify/claim", headers=w["owner"],
                 json={"text": "The harbour bridge reopened on Monday", "use_external_providers": True})
    assert res.status_code == 409
    assert http.calls == []
    assert w["db"].fetch_one("select count(*) as n from verification_requests")["n"] == 0


def test_opted_in_claim_records_the_fact_check_call(world, monkeypatch):
    import config
    from services.verify import evidence

    monkeypatch.setattr(config, "VERIFY_EXTERNAL_PROVIDERS_ENABLED", True)
    monkeypatch.setattr(config, "GOOGLE_FACTCHECK_API_KEY", "test-factcheck")
    http = FakeHTTP({evidence.FACTCHECK_URL: "factcheck_claims.json"})
    monkeypatch.setattr(evidence, "requests", http)
    w, c = world, world["client"]
    with patch("services.verify.claims.llm_client.chat_completion", side_effect=_summary_llm):
        res = c.post("/api/verify/claim", headers=w["owner"],
                     json={"text": "The harbour bridge reopened on Monday", "use_external_providers": True})
    assert res.json()["external_providers"] == ["google_factcheck"]
    row = c.get(f"/api/verify/{res.json()['id']}", headers=w["owner"]).json()["verification"]
    assert [e["provider"] for e in row["external_calls"]] == ["google_factcheck"]
    assert row["result"]["claims"][0]["evidence"][0]["type"] == "fact_check"
    assert len(http.calls) == 1


# --- local corpus scoping -------------------------------------------------------------


def test_claim_evidence_only_reads_articles_the_requester_can_see(world):
    w, c = world, world["client"]
    visible = _article(w["db"], w["p"], "https://port.example/a", "Harbour bridge reopened",
                       "The harbour bridge reopened on Monday after repairs, the port authority said.")
    hidden = _article(w["db"], w["q"], "https://other.example/b", "Harbour bridge reopened too",
                      "Secret project text: the harbour bridge reopened on Monday.")
    with patch("services.verify.claims.llm_client.chat_completion", side_effect=_summary_llm):
        res = c.post("/api/verify/claim", headers=w["owner"], json={"text": "The harbour bridge reopened on Monday"})
        mine = c.get(f"/api/verify/{res.json()['id']}", headers=w["owner"]).json()["verification"]
        res = c.post("/api/verify/claim", headers=w["reviewer"], json={"text": "The harbour bridge reopened on Monday"})
        theirs = c.get(f"/api/verify/{res.json()['id']}", headers=w["reviewer"]).json()["verification"]
    found = {e.get("article_id") for e in mine["result"]["claims"][0]["evidence"]}
    assert found == {visible}
    assert "Secret project text" not in json.dumps(mine)
    assert {e.get("article_id") for e in theirs["result"]["claims"][0]["evidence"]} == {visible, hidden}


def test_a_claim_can_be_tied_to_a_visible_article_only(world):
    w, c = world, world["client"]
    visible = _article(w["db"], w["p"], "https://port.example/c", "t", "text")
    hidden = _article(w["db"], w["q"], "https://other.example/d", "t", "text")
    with patch("services.verify.claims.llm_client.chat_completion", side_effect=_summary_llm):
        res = c.post("/api/verify/claim", headers=w["owner"],
                     json={"text": "The harbour bridge reopened on Monday", "article_id": hidden})
        assert res.status_code == 404
        res = c.post("/api/verify/claim", headers=w["owner"],
                     json={"text": "The harbour bridge reopened on Monday", "article_id": visible})
        assert res.status_code == 202
    items = c.get(f"/api/verify?article_id={visible}", headers=w["owner"]).json()["items"]
    assert [i["id"] for i in items] == [res.json()["id"]]
    # The tool's verdict never writes the analyst's evidence assessment.
    assert w["db"].fetch_one("select count(*) as n from evidence_provenance_reviews")["n"] == 0


# --- reviewer overrides ---------------------------------------------------------------


def test_override_history_is_append_only(world):
    import psycopg

    w, c = world, world["client"]
    check = _upload(w, w["owner"], project_id=w["p"])
    assert c.post(f"/api/verify/{check}/review", headers=w["reviewer"],
                  json={"verdict": "nonsense"}).json()["error"]["code"] == "verify.invalid_review_verdict"
    c.post(f"/api/verify/{check}/review", headers=w["reviewer"], json={"verdict": "manipulated", "note": "Cropped."})
    c.post(f"/api/verify/{check}/review", headers=w["reviewer"], json={"verdict": "likely_authentic", "note": "Original."})
    body = c.post(f"/api/verify/{check}/review", headers=w["reviewer"], json={"verdict": None}).json()
    assert body["verification"]["review_verdict"] is None
    assert body["verification"]["verdict"] == "inconclusive"  # the automated verdict is untouched
    history = [(h["previous_verdict"], h["new_verdict"], h["reviewer_name"]) for h in body["review_history"]]
    assert history == [(None, "manipulated", "reviewer"), ("manipulated", "likely_authentic", "reviewer"),
                       ("likely_authentic", None, "reviewer")]
    # Members see the history too; nobody can edit or delete it.
    assert len(c.get(f"/api/verify/{check}", headers=w["member"]).json()["review_history"]) == 3
    for sql in ("update verification_reviews set note = 'x'", "delete from verification_reviews"):
        with pytest.raises(psycopg.Error):
            w["db"].execute(sql)
    # The trail outlives the check.
    assert c.delete(f"/api/verify/{check}", headers=w["owner"]).status_code == 200
    assert w["db"].fetch_one("select count(*) as n from verification_reviews where request_id = %s", (check,))["n"] == 3


# --- abandoned jobs -------------------------------------------------------------------


def test_only_stale_checks_are_failed(world, monkeypatch):
    import config
    from services.verify import verify_api

    db = world["db"]
    owner = world["owner_user"]["id"]
    monkeypatch.setattr(config, "VERIFY_STALE_MINUTES", 30)
    old = db.fetch_one("insert into verification_requests (user_id, kind, input_type, input_text, status) "
                       "values (%s, 'claim', 'text', 'x', 'running') returning id", (owner,))["id"]
    fresh = db.fetch_one("insert into verification_requests (user_id, kind, input_type, input_text, status) "
                         "values (%s, 'claim', 'text', 'x', 'running') returning id", (owner,))["id"]
    db.execute("alter table verification_requests disable trigger set_verification_requests_updated_at")
    try:
        db.execute("update verification_requests set updated_at = now() - interval '2 hours' where id = %s", (old,))
    finally:
        db.execute("alter table verification_requests enable trigger set_verification_requests_updated_at")
    verify_api.startup_housekeeping()
    rows = {r["id"]: r for r in db.fetch_all("select id, status, error_code from verification_requests")}
    assert rows[old]["status"] == "failed" and rows[old]["error_code"] == "interrupted"
    assert rows[fresh]["status"] == "running"
