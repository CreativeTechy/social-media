"""Editing a competitor and one of its channels in place (the Competitors
page's Edit buttons): competitors_store.update_competitor/update_account and
their PUT routes."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from fastapi.testclient import TestClient

import main
from services.auth import auth
from services.competitors import competitors_store

STORE = "services.competitors.competitors_store"
API = "services.competitors.competitor_api"

COMPETITOR = {
    "id": 7, "project_id": 5, "name": "Cedar Beans", "website": None, "domain": None,
    "description": None, "country": None, "aliases": [], "operates_in_countries": [],
}
ACCOUNT = {
    "id": 11, "competitor_id": 7, "platform": "x", "handle": "cedarbeans", "url": "https://x.com/cedarbeans",
    "confidence": 0.8, "validation_status": "pending", "validation_reason": None,
    "source_id": None, "owns_project_link": False,
}


class UpdateCompetitorTests(unittest.TestCase):
    def test_renames_by_id_instead_of_upserting_a_second_row(self):
        updated = {**COMPETITOR, "name": "Cedar Beans Co"}
        with patch(f"{STORE}.get_competitor", return_value=COMPETITOR), \
             patch(f"{STORE}.db.fetch_one", side_effect=[None, updated]) as fetch_one, \
             patch(f"{STORE}._persist_competitor_embedding") as embed, \
             patch(f"{STORE}.upsert_competitor") as upsert:
            row = competitors_store.update_competitor(7, {"name": " Cedar Beans Co "})

        self.assertEqual(row["name"], "Cedar Beans Co")
        upsert.assert_not_called()
        sql, params = fetch_one.call_args_list[1].args
        self.assertIn("update competitors set name = %s", sql)
        self.assertIn("where id = %s", sql)
        self.assertEqual(params, ("Cedar Beans Co", 7))
        embed.assert_called_once_with(updated)

    def test_website_sets_domain_and_gets_a_scheme(self):
        with patch(f"{STORE}.get_competitor", return_value=COMPETITOR), \
             patch(f"{STORE}.db.fetch_one", side_effect=[None, COMPETITOR]) as fetch_one, \
             patch(f"{STORE}._persist_competitor_embedding") as embed:
            competitors_store.update_competitor(7, {"website": "www.cedarbeans.com"})

        sql, params = fetch_one.call_args_list[1].args
        self.assertIn("website = %s, domain = %s", sql)
        self.assertEqual(params, ("https://www.cedarbeans.com", "cedarbeans.com", 7))
        embed.assert_not_called()  # the identity text didn't change

    def test_a_clash_with_another_competitor_is_refused(self):
        with patch(f"{STORE}.get_competitor", return_value=COMPETITOR), \
             patch(f"{STORE}.db.fetch_one", return_value={"id": 9}) as fetch_one:
            with self.assertRaises(competitors_store.CompetitorEditError) as caught:
                competitors_store.update_competitor(7, {"website": "https://other.com"})

        self.assertEqual(str(caught.exception), "competitor_duplicate")
        self.assertEqual(fetch_one.call_count, 1)  # nothing written

    def test_empty_name_and_unknown_country_are_refused(self):
        with patch(f"{STORE}.get_competitor", return_value=COMPETITOR):
            with self.assertRaises(competitors_store.CompetitorEditError) as caught:
                competitors_store.update_competitor(7, {"name": "  "})
            self.assertEqual(str(caught.exception), "competitor_name_required")
            with self.assertRaises(competitors_store.CompetitorEditError) as caught:
                competitors_store.update_competitor(7, {"country": "ZZ"})
            self.assertEqual(str(caught.exception), "country_invalid")

    def test_clearing_the_country_is_allowed(self):
        with patch(f"{STORE}.get_competitor", return_value={**COMPETITOR, "country": "LB"}), \
             patch(f"{STORE}.db.fetch_one", side_effect=[None, COMPETITOR]) as fetch_one:
            competitors_store.update_competitor(7, {"country": ""})
        self.assertEqual(fetch_one.call_args_list[1].args[1], (None, 7))

    def test_nothing_to_change_writes_nothing(self):
        with patch(f"{STORE}.get_competitor", return_value=COMPETITOR), \
             patch(f"{STORE}.db.fetch_one") as fetch_one:
            self.assertEqual(competitors_store.update_competitor(7, {"status": "tracked"}), COMPETITOR)
        fetch_one.assert_not_called()

    def test_missing_competitor_is_none(self):
        with patch(f"{STORE}.get_competitor", return_value=None):
            self.assertIsNone(competitors_store.update_competitor(7, {"name": "X"}))


class UpdateAccountTests(unittest.TestCase):
    def _run(self, current, values, *, clash=None, link_sources=True):
        written = {**current}

        def fetch_one(sql, params):
            if "select id from competitor_accounts" in sql:
                return clash
            if "update competitor_accounts" in sql:
                written.update(platform=params[0], handle=params[1], url=params[2])
                return written
            raise AssertionError(sql)

        with patch(f"{STORE}.get_account", side_effect=[current, written]), \
             patch(f"{STORE}.db.fetch_one", side_effect=fetch_one), \
             patch(f"{STORE}.unlink_account_source") as unlink, \
             patch(f"{STORE}.link_account_as_source") as link:
            row = competitors_store.update_account(11, values, link_sources=link_sources, created_by=3)
        return row, unlink, link

    def test_new_url_unlinks_and_relinks_a_valid_account(self):
        current = {**ACCOUNT, "validation_status": "valid", "source_id": 40, "owns_project_link": True}
        row, unlink, link = self._run(current, {"url": "https://x.com/cedar_beans"})

        self.assertEqual(row["url"], "https://x.com/cedar_beans")
        self.assertIsNone(row["handle"])  # a URL replaces the handle
        self.assertEqual(row["validation_status"], "valid")  # status kept
        unlink.assert_called_once_with(current)
        link.assert_called_once()
        self.assertEqual(link.call_args.kwargs, {"created_by": 3})

    def test_pending_account_is_not_linked(self):
        row, unlink, link = self._run(ACCOUNT, {"handle": "@cedar_beans"})
        self.assertEqual(row["handle"], "cedar_beans")
        unlink.assert_called_once()
        link.assert_not_called()

    def test_valid_account_waits_unlinked_without_source_permission(self):
        current = {**ACCOUNT, "validation_status": "valid"}
        _row, _unlink, link = self._run(current, {"url": "https://x.com/cedar_beans"}, link_sources=False)
        link.assert_not_called()

    def test_same_target_leaves_the_source_alone(self):
        current = {**ACCOUNT, "validation_status": "valid", "source_id": 40}
        _row, unlink, link = self._run(current, {"url": "https://X.com/cedarbeans"})
        unlink.assert_not_called()
        link.assert_not_called()

    def test_duplicate_is_refused_before_anything_changes(self):
        with patch(f"{STORE}.get_account", return_value=ACCOUNT), \
             patch(f"{STORE}.db.fetch_one", return_value={"id": 12}), \
             patch(f"{STORE}.unlink_account_source") as unlink:
            with self.assertRaises(competitors_store.AccountEditError) as caught:
                competitors_store.update_account(11, {"url": "https://x.com/other"})
        self.assertEqual(str(caught.exception), "account_duplicate")
        unlink.assert_not_called()

    def test_bad_platform_and_url_are_refused(self):
        with patch(f"{STORE}.get_account", return_value=ACCOUNT):
            with self.assertRaises(competitors_store.AccountEditError) as caught:
                competitors_store.update_account(11, {"platform": "myspace"})
            self.assertEqual(str(caught.exception), "account_platform_invalid")
            with self.assertRaises(competitors_store.AccountEditError) as caught:
                competitors_store.update_account(11, {"platform": "website", "url": "not a site"})
            self.assertEqual(str(caught.exception), "account_url_invalid")


FAKE_USER = {"id": 3, "username": "admin", "role_id": 1, "status": "active"}


class EditRoutesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        main.app.dependency_overrides[auth.get_current_user] = lambda: FAKE_USER
        cls._patchers = [
            patch("services.auth.auth._enforce_csrf"),
            patch("services.auth.permissions_store.user_is_full_access", return_value=True),
            patch(f"{API}.ensure_project_visible"),
        ]
        for patcher in cls._patchers:
            patcher.start()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        main.app.dependency_overrides.clear()
        for patcher in cls._patchers:
            patcher.stop()

    def _permissions(self, keys):
        return patch("services.auth.permissions_store.user_permission_keys", return_value=set(keys))

    def test_put_competitor_edits_in_place_and_reranks(self):
        with self._permissions({"competitors.manage"}), \
             patch(f"{API}.competitors_store.get_competitor", return_value=COMPETITOR), \
             patch(f"{API}.competitors_store.update_competitor",
                   return_value={**COMPETITOR, "name": "New"}) as update, \
             patch(f"{API}.competitors_store.upsert_competitor") as upsert, \
             patch(f"{API}.competitors_store.rerank_competitors") as rerank:
            res = self.client.put("/api/competitor/competitors/7", json={"name": "New"})

        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["competitor"]["name"], "New")
        update.assert_called_once_with(7, {"name": "New"})
        upsert.assert_not_called()
        rerank.assert_called_once_with(5)

    def test_put_competitor_maps_edit_errors(self):
        for code, status in (("competitor_duplicate", 409), ("competitor_name_required", 400)):
            with self._permissions({"competitors.manage"}), \
                 patch(f"{API}.competitors_store.get_competitor", return_value=COMPETITOR), \
                 patch(f"{API}.competitors_store.update_competitor",
                       side_effect=competitors_store.CompetitorEditError(code)):
                res = self.client.put("/api/competitor/competitors/7", json={"name": "x"})
            self.assertEqual(res.status_code, status)
            self.assertEqual(res.json()["error"], code)

    def test_put_account_passes_the_user_and_maps_errors(self):
        with self._permissions({"competitors.manage"}), \
             patch(f"{API}.competitors_store.get_account", return_value=ACCOUNT), \
             patch(f"{API}.competitors_store.get_competitor", return_value=COMPETITOR), \
             patch(f"{API}.competitors_store.update_account", return_value=ACCOUNT) as update:
            res = self.client.put("/api/competitor/accounts/11", json={"handle": "cedar"})
        self.assertEqual(res.status_code, 200, res.text)
        update.assert_called_once_with(11, {"handle": "cedar"}, created_by=3)

        with self._permissions({"competitors.manage"}), \
             patch(f"{API}.competitors_store.get_account", return_value=ACCOUNT), \
             patch(f"{API}.competitors_store.get_competitor", return_value=COMPETITOR), \
             patch(f"{API}.competitors_store.update_account",
                   side_effect=competitors_store.AccountEditError("account_duplicate")):
            res = self.client.put("/api/competitor/accounts/11", json={"handle": "cedar"})
        self.assertEqual((res.status_code, res.json()["error"]), (409, "account_duplicate"))

    def test_editing_a_valid_account_needs_source_permissions(self):
        valid = {**ACCOUNT, "validation_status": "valid"}
        with self._permissions({"competitors.manage"}), \
             patch(f"{API}.competitors_store.get_account", return_value=valid), \
             patch(f"{API}.competitors_store.get_competitor", return_value=COMPETITOR), \
             patch(f"{API}.competitors_store.update_account") as update:
            res = self.client.put("/api/competitor/accounts/11", json={"handle": "cedar"})
        self.assertEqual(res.status_code, 403)
        update.assert_not_called()

        with self._permissions({"competitors.manage", "sources.create", "sources.update"}), \
             patch(f"{API}.competitors_store.get_account", return_value=valid), \
             patch(f"{API}.competitors_store.get_competitor", return_value=COMPETITOR), \
             patch(f"{API}.competitors_store.update_account", return_value=valid):
            res = self.client.put("/api/competitor/accounts/11", json={"handle": "cedar"})
        self.assertEqual(res.status_code, 200, res.text)

    def test_viewer_cannot_edit(self):
        with self._permissions({"competitors.view"}), \
             patch(f"{API}.competitors_store.update_account") as update:
            res = self.client.put("/api/competitor/accounts/11", json={"handle": "cedar"})
        self.assertEqual(res.status_code, 403)
        update.assert_not_called()


if __name__ == "__main__":
    unittest.main()
