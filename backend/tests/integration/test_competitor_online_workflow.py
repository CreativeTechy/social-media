"""Phase 05: strata-scraper's online competitor workflow over the real router
and real Postgres. Skipped unless TEST_DATABASE_URL is set.

* every account route resolves account -> competitor -> project and answers
  404 to a user who can't see the study (owner/member see it);
* validating an account creates its collection source and links it to the
  study's project only; an existing source shared with another project is
  reused untouched; rejecting removes only this project's link (and never a
  link the project had before);
* with collection off the online routes answer 409 collection_disabled and
  make no network call; cultural analysis, accounts and the schedule work;
* discovery and cultural analysis run on recorded model replies;
* an owned account whose last runs were all empty is switched off.

`requests` fails every call and the model is a stub: nothing leaves the machine.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException, Request

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").strip(),
    reason="Set TEST_DATABASE_URL to a scratch Postgres to run integration tests - see tests/integration/README.md",
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "competitors"
REPLIES = json.loads((FIXTURES / "llm_replies.json").read_text(encoding="utf-8"))

TABLES = """
    truncate table sources, project_sources, project_collection_settings, collection_runs,
        collection_run_sources, users, sessions, competitors, competitor_accounts, business_profiles,
        cultural_analyses, competitor_discovery_runs, competitor_name_translations
    restart identity cascade
"""


@pytest.fixture
def cdb(clean_db, monkeypatch):
    import config
    from services.competitors import competitors_store

    clean_db.execute(TABLES)
    monkeypatch.setattr(config, "COLLECTION_ENABLED", True)
    for name, value in (
        ("PROJECT_DISCOVERY_SEARCH_ENGINES", []),
        ("PROJECT_DISCOVERY_RESOLVE_URLS", False),
        ("PROJECT_DISCOVERY_GDELT_ENABLED", False),
        ("PROJECT_DISCOVERY_VERIFY_X_HANDLES", False),
    ):
        monkeypatch.setattr(config, name, value)
    # The competitor embedding is a local model; not what these tests are about.
    monkeypatch.setattr(competitors_store, "_persist_competitor_embedding", lambda competitor: None)

    import requests

    def no_network(*args, **kwargs):
        raise AssertionError(f"unexpected network call: {args[:1]}")

    monkeypatch.setattr(requests, "get", no_network)
    monkeypatch.setattr(requests, "head", no_network)
    yield clean_db


@pytest.fixture
def model(monkeypatch):
    import llm_client

    calls = []
    script = {"replies": []}

    def chat_completion(**kwargs):
        calls.append(kwargs)
        responder = script["replies"]
        return responder(kwargs) if callable(responder) else responder.pop(0)

    monkeypatch.setattr(llm_client, "chat_completion", chat_completion)
    return {"calls": calls, "script": script}


@pytest.fixture
def client(cdb):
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


def _study(db, name="Acme study", mode="competitor"):
    return int(db.fetch_one("insert into projects (name, mode) values (%s, %s) returning id", (name, mode))["id"])


def _user(db, name, role, project_ids=()):
    from services.auth import users_store
    from services.auth.permissions_store import get_role_by_name

    user = users_store.create_user(name, f"{name}@example.test", "a-long-test-password-123",
                                   get_role_by_name(role)["id"])
    for pid in project_ids:
        db.execute("insert into project_users (project_id, user_id) values (%s, %s)", (pid, user["id"]))
    return {"X-Test-User": str(user["id"]), "X-CSRF-Token": "test-csrf"}


def _competitor(project_id, name="Cedar Beans", status="tracked", website="https://cedarbeans.example-lb.com"):
    from services.competitors import competitors_store

    return competitors_store.upsert_competitor(project_id, {"name": name, "website": website, "status": status,
                                                            "discovery_source": "manual"})


def _account(competitor_id, url="https://x.com/cedarbeans", platform="x", status="pending"):
    from services.competitors import competitors_store

    return competitors_store.upsert_account(competitor_id, {"platform": platform, "url": url,
                                                           "validation_status": status})


def _links(db, source_id):
    return sorted(r["project_id"] for r in db.fetch_all(
        "select project_id from project_sources where source_id = %s", (source_id,)))


class TestVisibility:
    def test_account_routes_answer_404_to_unrelated_users(self, cdb, client):
        study = _study(cdb)
        competitor = _competitor(study)
        account = _account(competitor["id"])
        member = _user(cdb, "member", "editor", [study])
        outsider = _user(cdb, "outsider", "editor")
        admin = _user(cdb, "owner", "admin")

        for headers in (member, admin):
            resp = client.get(f"/api/competitor/competitors/{competitor['id']}/accounts", headers=headers)
            assert resp.status_code == 200 and resp.json()["accounts"][0]["id"] == account["id"]

        calls = [
            ("get", f"/api/competitor/competitors/{competitor['id']}/accounts", None),
            ("post", f"/api/competitor/competitors/{competitor['id']}/accounts",
             {"platform": "x", "url": "https://x.com/other"}),
            ("post", f"/api/competitor/accounts/{account['id']}/validate", {"status": "valid"}),
            ("delete", f"/api/competitor/accounts/{account['id']}", None),
            ("get", f"/api/competitor/studies/{study}/cultural-analysis", None),
            ("get", f"/api/competitor/studies/{study}/schedule", None),
            ("post", f"/api/competitor/studies/{study}/competitors/manual", {"name": "X"}),
            ("post", f"/api/competitor/studies/{study}/discover", {}),
        ]
        for method, url, body in calls:
            resp = getattr(client, method)(url, headers=outsider, **({"json": body} if body is not None else {}))
            assert resp.status_code == 404, (method, url, resp.text)
        assert cdb.fetch_one("select validation_status from competitor_accounts where id = %s",
                             (account["id"],))["validation_status"] == "pending"

    def test_viewer_cannot_validate(self, cdb, client):
        study = _study(cdb)
        account = _account(_competitor(study)["id"])
        viewer = _user(cdb, "viewer", "viewer", [study])
        assert client.post(f"/api/competitor/accounts/{account['id']}/validate", json={"status": "valid"},
                           headers=viewer).status_code == 403


class TestAccountsToSources:
    def test_validate_links_only_the_study_and_reject_unlinks_only_it(self, cdb, client):
        study = _study(cdb)
        other = _study(cdb, "Other project", "sentiment")
        editor = _user(cdb, "ed", "editor", [study])
        account = _account(_competitor(study)["id"])

        resp = client.post(f"/api/competitor/accounts/{account['id']}/validate", json={"status": "valid"},
                           headers=editor)
        assert resp.status_code == 200, resp.text
        source_id = resp.json()["account"]["source_id"]
        source = cdb.fetch_one("select url, source_type, enabled, name from sources where id = %s", (source_id,))
        assert source["url"] == "https://x.com/cedarbeans" and source["source_type"] == "username"
        assert _links(cdb, source_id) == [study]
        assert other not in _links(cdb, source_id)

        resp = client.post(f"/api/competitor/accounts/{account['id']}/validate",
                           json={"status": "rejected", "reason": "not theirs"}, headers=editor)
        assert resp.status_code == 200 and resp.json()["account"]["source_id"] is None
        assert _links(cdb, source_id) == []
        assert cdb.fetch_one("select id from sources where id = %s", (source_id,))  # never deleted

    def test_shared_source_is_reused_untouched_and_keeps_other_links(self, cdb, client):
        from services.collection import sources_store

        study = _study(cdb)
        other = _study(cdb, "Newsroom", "sentiment")
        editor = _user(cdb, "ed", "editor", [study])
        shared = sources_store.create_source({"url": "https://x.com/cedarbeans", "name": "Newsroom's X",
                                              "source_type": "username", "enabled": False})
        sources_store.link_source(other, shared["id"])
        account = _account(_competitor(study)["id"], url="https://twitter.com/cedarbeans")

        resp = client.post(f"/api/competitor/accounts/{account['id']}/validate", json={"status": "valid"},
                           headers=editor)
        assert resp.status_code == 200, resp.text
        assert resp.json()["account"]["source_id"] == shared["id"]
        after = cdb.fetch_one("select name, enabled, source_type from sources where id = %s", (shared["id"],))
        assert after == {"name": "Newsroom's X", "enabled": False, "source_type": "username"}
        assert _links(cdb, shared["id"]) == sorted([study, other])
        assert cdb.fetch_one("select count(*) as n from sources")["n"] == 1

        client.post(f"/api/competitor/accounts/{account['id']}/validate", json={"status": "rejected"},
                    headers=editor)
        assert _links(cdb, shared["id"]) == [other]

    def test_reject_keeps_a_link_the_project_already_had(self, cdb, client):
        from services.collection import sources_store

        study = _study(cdb)
        editor = _user(cdb, "ed", "editor", [study])
        existing = sources_store.create_source({"url": "https://x.com/cedarbeans", "source_type": "username"})
        sources_store.link_source(study, existing["id"])
        account = _account(_competitor(study)["id"])
        client.post(f"/api/competitor/accounts/{account['id']}/validate", json={"status": "valid"}, headers=editor)
        client.post(f"/api/competitor/accounts/{account['id']}/validate", json={"status": "rejected"}, headers=editor)
        assert _links(cdb, existing["id"]) == [study]

    def test_manual_competitor_and_untracking(self, cdb, client):
        study = _study(cdb)
        editor = _user(cdb, "ed", "editor", [study])
        resp = client.post(f"/api/competitor/studies/{study}/competitors/manual", headers=editor, json={
            "name": "Cedar Beans", "website": "cedarbeans.example-lb.com",
            "sources": [{"platform": "linkedin", "handle": "cedar-beans", "kind": "company"},
                        {"platform": "keyword", "handle": "Cedar Beans reviews"}],
        })
        assert resp.status_code == 200, resp.text
        accounts = resp.json()["accounts"]
        assert {a["url"] for a in accounts} == {
            "https://www.linkedin.com/company/cedar-beans",
            "https://news.google.com/rss/search?q=Cedar+Beans+reviews"}
        assert all(a["validation_status"] == "valid" and a["source_id"] for a in accounts)
        bad = client.post(f"/api/competitor/studies/{study}/competitors/manual", headers=editor,
                          json={"name": "Bad", "sources": [{"platform": "telegram", "url": "not a url !!"}]})
        assert bad.status_code == 400
        assert cdb.fetch_one("select count(*) as n from competitors where name = 'Bad'")["n"] == 0

        competitor_id = resp.json()["competitor"]["id"]
        resp = client.post(f"/api/competitor/competitors/{competitor_id}/status", json={"status": "ignored"},
                           headers=editor)
        assert resp.json()["sources"]["unlinked"] == 2
        assert cdb.fetch_one("select count(*) as n from project_sources")["n"] == 0
        resp = client.post(f"/api/competitor/competitors/{competitor_id}/status", json={"status": "tracked"},
                           headers=editor)
        assert resp.json()["sources"]["linked"] == 2

    def test_list_competitors_with_accounts(self, cdb, client):
        study = _study(cdb)
        editor = _user(cdb, "ed", "editor", [study])
        competitor = _competitor(study)
        _account(competitor["id"])
        resp = client.get(f"/api/competitor/studies/{study}/competitors?include_accounts=true", headers=editor)
        row = resp.json()["competitors"][0]
        assert row["account_count"] == 1 and row["pending_account_count"] == 1 and len(row["accounts"]) == 1


class TestEdits:
    def test_rename_without_a_website_edits_the_same_row(self, cdb, client):
        study = _study(cdb)
        editor = _user(cdb, "ed", "editor", [study])
        competitor = _competitor(study, website=None)
        resp = client.put(f"/api/competitor/competitors/{competitor['id']}",
                          json={"name": "Cedar Beans Co", "aliases": ["Cedar Co"]}, headers=editor)
        assert resp.status_code == 200, resp.text
        rows = cdb.fetch_all("select id, name, aliases from competitors where project_id = %s", (study,))
        assert [(r["id"], r["name"], r["aliases"]) for r in rows] == [
            (competitor["id"], "Cedar Beans Co", ["Cedar Co"])]

    def test_edit_onto_another_competitor_is_409(self, cdb, client):
        study = _study(cdb)
        editor = _user(cdb, "ed", "editor", [study])
        _competitor(study, name="Other", website="https://other.example-lb.com")
        competitor = _competitor(study)
        resp = client.put(f"/api/competitor/competitors/{competitor['id']}",
                          json={"website": "other.example-lb.com"}, headers=editor)
        assert resp.status_code == 409 and resp.json()["error"] == "competitor_duplicate"

    def test_editing_a_valid_account_moves_its_source_link(self, cdb, client):
        study = _study(cdb)
        editor = _user(cdb, "ed", "editor", [study])
        account = _account(_competitor(study)["id"])
        old_source = client.post(f"/api/competitor/accounts/{account['id']}/validate", json={"status": "valid"},
                                 headers=editor).json()["account"]["source_id"]

        resp = client.put(f"/api/competitor/accounts/{account['id']}", json={"handle": "cedar_beans"},
                          headers=editor)
        assert resp.status_code == 200, resp.text
        edited = resp.json()["account"]
        assert edited["url"] == "https://x.com/cedar_beans" and edited["validation_status"] == "valid"
        assert edited["source_id"] and edited["source_id"] != old_source
        assert _links(cdb, old_source) == [] and _links(cdb, edited["source_id"]) == [study]

    def test_account_edit_onto_a_sibling_is_409(self, cdb, client):
        study = _study(cdb)
        editor = _user(cdb, "ed", "editor", [study])
        competitor = _competitor(study)
        _account(competitor["id"], url="https://x.com/taken")
        account = _account(competitor["id"])
        resp = client.put(f"/api/competitor/accounts/{account['id']}", json={"url": "https://x.com/taken"},
                          headers=editor)
        assert resp.status_code == 409 and resp.json()["error"] == "account_duplicate"


class TestOffline:
    def test_online_routes_answer_409_and_touch_nothing(self, cdb, client, model, monkeypatch):
        import config

        monkeypatch.setattr(config, "COLLECTION_ENABLED", False)
        # Every tier on: the 409 must come before any of them.
        monkeypatch.setattr(config, "PROJECT_DISCOVERY_SEARCH_ENGINES", ["duckduckgo"])
        monkeypatch.setattr(config, "PROJECT_DISCOVERY_RESOLVE_URLS", True)
        monkeypatch.setattr(config, "PROJECT_DISCOVERY_VERIFY_X_HANDLES", True)
        study = _study(cdb)
        competitor = _competitor(study)
        editor = _user(cdb, "ed", "editor", [study])
        for url, body in (
            (f"/api/competitor/studies/{study}/profile/scrape", {"name": "Acme", "website": "https://acme.example"}),
            (f"/api/competitor/studies/{study}/discover", {}),
            (f"/api/competitor/studies/{study}/discover-accounts", {}),
            (f"/api/competitor/competitors/{competitor['id']}/accounts/discover", {}),
        ):
            resp = client.post(url, json=body, headers=editor)
            assert resp.status_code == 409, url
            assert resp.json()["error"] == "collection_disabled"
        assert model["calls"] == []
        assert cdb.fetch_one("select count(*) as n from competitor_discovery_runs")["n"] == 0

        # The offline parts still work.
        assert client.get(f"/api/competitor/studies/{study}", headers=editor).json()["online"][
            "collection_enabled"] is False
        account = client.post(f"/api/competitor/competitors/{competitor['id']}/accounts", headers=editor,
                              json={"platform": "facebook", "url": "https://www.facebook.com/cedarbeans",
                                    "validation_status": "valid"})
        assert account.status_code == 200 and account.json()["account"]["source_id"]
        schedule = client.put(f"/api/competitor/studies/{study}/schedule", headers=editor,
                              json={"repeat_enabled": True, "repeat_interval_value": 1, "repeat_interval_unit": "days"})
        assert schedule.status_code == 200 and schedule.json()["schedule"]["repeat_enabled"] is True
        assert client.put(f"/api/competitor/studies/{study}/schedule", headers=editor,
                          json={"repeat_enabled": True, "repeat_interval_value": 1,
                                "repeat_interval_unit": "weeks"}).status_code == 400


class TestRecordedModel:
    def _profile(self, study):
        from services.competitors import business_profile_store

        business_profile_store.upsert_profile(study, {
            "name": "Acme Coffee", "website": "https://acmecoffee.example-lb.com",
            "market": "specialty coffee shops", "industry": "Food and beverage", "target_countries": ["LB"],
        })

    def test_discovery_job_with_recorded_replies(self, cdb, client, model):
        study = _study(cdb)
        self._profile(study)
        editor = _user(cdb, "ed", "editor", [study])
        operator = _user(cdb, "op", "operator", [study])

        def replies(kwargs):
            user = kwargs["messages"][-1]["content"]
            if user.startswith("Company:"):
                return REPLIES["accounts"]
            return REPLIES["discovery_global"] if "multinational" in user else REPLIES["discovery_local"]

        model["script"]["replies"] = replies
        resp = client.post(f"/api/competitor/studies/{study}/discover", json={"with_accounts": True},
                           headers=operator)
        assert resp.status_code == 200, resp.text
        run_id = resp.json()["run_id"]
        run = client.get(f"/api/competitor/studies/{study}/discover/{run_id}", headers=editor).json()["run"]
        assert run["status"] == "success", run
        assert run["discovered"] == 2
        assert {r["reason_code"] for r in run["rejected"]} == {"ownBusiness", "outsideCountries"}
        names = {r["name"] for r in cdb.fetch_all("select name from competitors where project_id = %s", (study,))}
        assert names == {"Starbucks", "Cedar Beans"}
        arabic = cdb.fetch_one("select translated_name from competitor_name_translations "
                               "where project_id = %s and locale = 'ar' and source_name = 'Cedar Beans'", (study,))
        assert arabic["translated_name"] == "سيدار بينز"
        # Suggested competitors' channels are saved but nothing is linked yet,
        # and an operator (no sources.create) never links anything.
        assert cdb.fetch_one("select count(*) as n from competitor_accounts")["n"] > 0
        assert cdb.fetch_one("select count(*) as n from project_sources")["n"] == 0
        model_linkedin = cdb.fetch_one("select count(*) as n from competitor_accounts where url like '%%made-up%%'")
        assert model_linkedin["n"] == 0
        # Only profile metadata went to the model.
        assert all("CONFIDENTIAL" not in json.dumps(c["messages"]) for c in model["calls"])

        other_editor = _user(cdb, "ed2", "editor")
        assert client.get(f"/api/competitor/studies/{study}/discover/{run_id}",
                          headers=other_editor).status_code == 404

    def test_second_discover_attaches_to_the_running_job(self, cdb, client):
        from services.competitors import discovery_runs

        study = _study(cdb)
        self._profile(study)
        editor = _user(cdb, "ed", "editor", [study])
        running, created = discovery_runs.create_run(study, "competitors", output_language="en")
        assert created
        resp = client.post(f"/api/competitor/studies/{study}/discover", json={}, headers=editor)
        assert resp.json()["run_id"] == running["id"] and resp.json()["deduplicated"] is True

    def test_cultural_analysis_route(self, cdb, client, model):
        study = _study(cdb)
        editor = _user(cdb, "ed", "editor", [study])
        assert client.post(f"/api/competitor/studies/{study}/cultural-analysis", headers=editor).json()[
            "error"] == "profile_required"
        self._profile(study)
        model["script"]["replies"] = [REPLIES["cultural_en"]]
        resp = client.post(f"/api/competitor/studies/{study}/cultural-analysis?locale=en", headers=editor)
        assert resp.status_code == 200, resp.text
        assert resp.json()["cultural_analysis"]["challenges"] == ["Currency volatility"]
        assert client.get(f"/api/competitor/studies/{study}", headers=editor).json()[
            "cultural_analysis"]["status"] == "success"


class TestDisableFailingAccounts:
    def test_three_empty_runs_reject_an_owned_account(self, cdb):
        from services.competitors import competitors_store

        study = _study(cdb)
        competitor = _competitor(study)
        x = _account(competitor["id"], status="valid")
        keyword = _account(competitor["id"], platform="keyword", url="", status="valid")
        keyword = competitors_store.upsert_account(competitor["id"], {
            "platform": "keyword", "handle": "Cedar Beans news", "validation_status": "valid"})
        x = competitors_store.get_account(x["id"])
        for status in ("empty", "empty", "empty"):
            run_id = uuid.uuid4().hex
            cdb.execute("insert into collection_runs (id, project_id, status) values (%s, %s, 'success')",
                        (run_id, study))
            for account in (x, keyword):
                cdb.execute(
                    "insert into collection_run_sources (run_id, source_key, source_id, status) values (%s, %s, %s, %s)",
                    (run_id, f"source:{account['source_id']}", account["source_id"], status))
        assert competitors_store.disable_failing_accounts(study, runs=3) == 1
        assert competitors_store.get_account(x["id"])["validation_status"] == "rejected"
        assert competitors_store.get_account(keyword["id"])["validation_status"] == "valid"
        assert competitors_store.disable_failing_accounts(study, runs=0) == 0


# --- Phase 06: names read out of uploaded documents --------------------------

def test_bulk_channel_search_skips_competitors_named_from_documents(cdb, client, monkeypatch):
    """A competitor the document analysis named (discovery_source='document')
    came out of private material: the bulk "find channels" button leaves it
    out, and only an explicit pick of its id searches for it."""
    from services.competitors import competitor_discovery, competitors_store

    study = _study(cdb)
    admin = _user(cdb, "admin-p06", "admin")
    typed = _competitor(study, name="Typed Co", website="https://typed.example-lb.com")
    from_doc = competitors_store.upsert_competitor(study, {
        "name": "Secret Partner", "website": "https://secret.example-lb.com", "status": "tracked",
        "discovery_source": "document"})
    started = []
    monkeypatch.setattr(competitor_discovery, "run_accounts_discovery_job",
                        lambda run_id, project_id, targets, *rest: started.append([t["id"] for t in targets]))

    response = client.post(f"/api/competitor/studies/{study}/discover-accounts", json={}, headers=admin)
    assert response.status_code == 200, response.text
    assert started[-1] == [typed["id"]]

    cdb.execute("delete from competitor_discovery_runs")
    response = client.post(f"/api/competitor/studies/{study}/discover-accounts",
                           json={"competitor_ids": [from_doc["id"]]}, headers=admin)
    assert response.status_code == 200, response.text
    assert started[-1] == [from_doc["id"]]


def test_a_document_read_website_is_never_auto_validated(cdb, model):
    from services.competitors import competitor_discovery

    model["script"]["replies"] = lambda kwargs: json.dumps({"accounts": [], "hashtags": [], "keywords": []})
    confirmed = competitor_discovery.discover_accounts("Typed Co", "https://typed.example-lb.com")
    unconfirmed = competitor_discovery.discover_accounts("Secret Partner", "https://secret.example-lb.com",
                                                         website_confirmed=False)
    site = lambda accounts, url: next(a for a in accounts if a["url"] == url)  # noqa: E731
    assert site(confirmed, "https://typed.example-lb.com")["validation_status"] == "valid"
    assert site(unconfirmed, "https://secret.example-lb.com")["validation_status"] == "pending"
