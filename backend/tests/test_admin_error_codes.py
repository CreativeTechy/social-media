"""User/role/project management answers failures with api_error() codes
(the dashboard words them per locale through errors.json), never with the
database's own exception text - which used to reach /admin/users verbatim
("duplicate key value violates unique constraint ...")."""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import psycopg
from fastapi.testclient import TestClient

from services.auth import auth
from services.common import stored_messages
from services.common.api_errors import CodedError, is_database_error, unique_violation
from services.common.stored_messages import exception_code, exception_message, message
import main

FAKE_USER = {"id": 1, "username": "admin", "role_id": 1, "status": "active"}
RAW_DB_TEXT = 'duplicate key value violates unique constraint "users_username_key"'


class FakeUniqueViolation(Exception):
    """What psycopg raises for SQLSTATE 23505, with the constraint name a
    real server response carries (a hand-built psycopg error has none)."""

    sqlstate = "23505"

    def __init__(self, constraint):
        super().__init__(RAW_DB_TEXT)
        self.diag = SimpleNamespace(constraint_name=constraint)


class AdminRoutesTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        main.app.dependency_overrides[auth.get_current_user] = lambda: FAKE_USER
        cls._patchers = [
            patch("services.auth.auth._enforce_csrf"),
            patch("services.auth.permissions_store.user_permission_keys", return_value={
                "users.create", "users.update", "users.delete", "roles.create", "roles.update",
                "roles.delete", "projects.create", "projects.update", "projects.delete",
            }),
            patch("services.auth.permissions_store.user_is_full_access", return_value=True),
        ]
        for patcher in cls._patchers:
            patcher.start()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        main.app.dependency_overrides.clear()
        for patcher in cls._patchers:
            patcher.stop()

    def assert_code(self, resp, status, code, params=None):
        self.assertEqual(resp.status_code, status, resp.text)
        error = resp.json()["error"]
        self.assertEqual(error["code"], code)
        if params is not None:
            self.assertEqual({k: error["params"].get(k) for k in params}, params)
        self.assertNotIn("violates", resp.text)
        self.assertNotIn("constraint", resp.text)


class CreateUserTests(AdminRoutesTestCase):
    BODY = {"username": "sara", "email": "sara@example.com", "password": "longenough", "role": "viewer"}

    def _post(self, error):
        with patch.object(main.permissions_store, "get_role_by_name", return_value={"id": 2}), \
             patch.object(main.users_store, "create_user", side_effect=error):
            return self.client.post("/api/users", json=self.BODY)

    def test_duplicate_username_names_the_username(self):
        self.assert_code(self._post(FakeUniqueViolation("users_username_key")), 409,
                         "username_taken", {"username": "sara"})

    def test_duplicate_email_names_the_email(self):
        self.assert_code(self._post(FakeUniqueViolation("users_email_key")), 409,
                         "email_taken", {"email": "sara@example.com"})

    def test_unique_violation_on_an_unexpected_constraint_is_still_a_conflict(self):
        self.assert_code(self._post(FakeUniqueViolation("users_other_key")), 409, "user_already_exists")

    def test_any_other_database_failure_is_logged_not_sent(self):
        with self.assertLogs("main", level="ERROR"):
            resp = self._post(psycopg.OperationalError("connection to server at \"db\" failed"))
        self.assert_code(resp, 500, "user_create_failed")
        self.assertNotIn("connection to server", resp.text)

    def test_validation_failures_are_codes(self):
        resp = self.client.post("/api/users", json={**self.BODY, "password": "short"})
        self.assert_code(resp, 400, "password_too_short", {"min": 8})
        resp = self.client.post("/api/users", json={**self.BODY, "username": ""})
        self.assert_code(resp, 400, "user_credentials_required")
        with patch.object(main.permissions_store, "get_role_by_name", return_value=None):
            resp = self.client.post("/api/users", json={**self.BODY, "role": "ghost"})
        self.assert_code(resp, 400, "unknown_role", {"role": "ghost"})


class EditAndDeleteUserTests(AdminRoutesTestCase):
    def test_store_rule_violation_keeps_its_code(self):
        with patch.object(main.users_store, "update_user",
                          side_effect=CodedError("invalid_user_status", "Invalid status: x", {"status": "x"})):
            resp = self.client.patch("/api/users/5", json={"status": "x"})
        self.assert_code(resp, 400, "invalid_user_status", {"status": "x"})

    def test_self_edit_and_missing_user(self):
        self.assert_code(self.client.patch("/api/users/1", json={"status": "disabled"}), 400, "cannot_change_own_role")
        self.assert_code(self.client.delete("/api/users/1"), 400, "cannot_delete_self")
        with patch.object(main.users_store, "update_user", return_value=None):
            self.assert_code(self.client.patch("/api/users/5", json={"status": "active"}), 404, "user_not_found")
        with patch.object(main.sessions_store, "delete_sessions_for_user"), \
             patch.object(main.users_store, "delete_user", return_value=False):
            self.assert_code(self.client.delete("/api/users/5"), 404, "user_not_found")


class RoleTests(AdminRoutesTestCase):
    def test_duplicate_role_name_on_create_and_rename(self):
        with patch.object(main.permissions_store, "create_role", side_effect=FakeUniqueViolation("roles_name_key")):
            resp = self.client.post("/api/roles", json={"name": "Analyst"})
        self.assert_code(resp, 409, "role_name_taken", {"name": "Analyst"})

        with patch.object(main.permissions_store, "get_role_by_id", return_value={"id": 3, "name": "Old"}), \
             patch.object(main.permissions_store, "update_role", side_effect=FakeUniqueViolation("roles_name_key")):
            resp = self.client.patch("/api/roles/3", json={"name": " Analyst "})
        self.assert_code(resp, 409, "role_name_taken", {"name": "Analyst"})

    def test_delete_rules_are_codes(self):
        for code in ("role_is_system", "role_in_use"):
            with patch.object(main.permissions_store, "delete_role", side_effect=CodedError(code, "English")):
                self.assert_code(self.client.delete("/api/roles/3"), 400, code)


class ProjectWriteErrorTests(AdminRoutesTestCase):
    def test_failed_create_sends_a_code_and_no_database_text(self):
        with patch.object(main, "create_project", side_effect=RuntimeError(f"Database request failed: {RAW_DB_TEXT}")), \
             patch.object(main, "diagnose_project_setup", return_value=""), \
             self.assertLogs("main", level="ERROR"):
            resp = self.client.post("/api/projects", json={"name": "P"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"error": {"code": "project_create_failed", "params": {}}})

    def test_unreachable_database_is_named(self):
        with patch.object(main, "delete_project", return_value=False), \
             patch.object(main, "diagnose_project_setup", return_value="database_unavailable"), \
             patch.object(main, "_ensure_project_visible"):
            resp = self.client.delete("/api/projects/4")
        self.assertEqual(resp.json(), {"error": {"code": "database_unavailable", "params": {}}})


class UniqueViolationTests(unittest.TestCase):
    def test_reads_a_real_psycopg_error_and_its_cause_chain(self):
        real = psycopg.errors.UniqueViolation(RAW_DB_TEXT)
        self.assertEqual(unique_violation(real), "")
        try:
            try:
                raise FakeUniqueViolation("users_email_key")
            except Exception as inner:
                raise RuntimeError("Database request failed") from inner
        except RuntimeError as wrapped:
            self.assertEqual(unique_violation(wrapped), "users_email_key")
        self.assertIsNone(unique_violation(psycopg.errors.ForeignKeyViolation("fk")))
        self.assertIsNone(unique_violation(ValueError("x")))


class StoredMessageTests(unittest.TestCase):
    """Errors saved for a page to show later (document extraction/articles
    errors, analysis/competitor/evidence run errors) are codes the dashboard
    words in the reader's language - never a database's own text."""

    def test_database_errors_become_a_code(self):
        self.assertEqual(exception_message(psycopg.errors.UniqueViolation(RAW_DB_TEXT)), {"code": "database_error"})
        try:
            try:
                raise psycopg.OperationalError("server closed the connection unexpectedly")
            except Exception as inner:
                raise RuntimeError(f"Database request failed: {inner}") from inner
        except RuntimeError as wrapped:
            self.assertTrue(is_database_error(wrapped))
            self.assertEqual(exception_message(wrapped), {"code": "database_error"})
            self.assertEqual(exception_code(wrapped), "database_error")

    def test_provider_errors_keep_only_their_code(self):
        from llm_client import LLMConnectionError
        exc = LLMConnectionError("httpx.ConnectError: [Errno 111] Connection refused")
        self.assertEqual(exception_message(exc), {"code": "llm_connection_error"})
        self.assertEqual(exception_code(exc), "llm_connection_error")

    def test_other_errors_keep_their_text_as_detail(self):
        exc = ValueError("This PDF is password protected.")
        self.assertEqual(exception_message(exc),
                         {"code": "error_detail", "params": {"detail": "This PDF is password protected."}})
        self.assertEqual(exception_code(exc, prefix="save_failed"), "save_failed: This PDF is password protected.")
        self.assertFalse(is_database_error(exc))

    def test_encode_and_decode(self):
        one = message("doc_part_failed", {"part": 2}, cause=message("doc_page_no_text"))
        self.assertEqual(stored_messages.decode(stored_messages.encode(one)), one)
        both = stored_messages.encode(one, None, message("doc_no_text"))
        self.assertEqual(stored_messages.decode(both), [one, {"code": "doc_no_text"}])
        self.assertIsNone(stored_messages.encode(None))
        self.assertIsNone(stored_messages.decode("Could not read this file: old English row"))
        self.assertIsNone(stored_messages.decode('{"not": "a message"}'))


if __name__ == "__main__":
    unittest.main()
