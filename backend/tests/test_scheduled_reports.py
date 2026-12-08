"""Scheduled PDF reports (services/reports/scheduled_reports.py): when each
seeded schedule is due and which days it covers, the claim-once scheduler
pass, schedule edits, the backend's event type names matching the
dashboard's, and the admin routes' permission gating."""

import json
import os
import unittest
from datetime import date, datetime, time, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from fastapi.testclient import TestClient

from services.auth import auth
from services.events.builtin_labels import BUILTIN_EVENT_TYPE_LABELS
from services.reports import scheduled_reports as sr
from services.reports import newspaper
import main

TZ = ZoneInfo("Asia/Beirut")

INCIDENTS_DAILY = {"id": 1, "key": "incidents_daily", "kind": "incidents", "cadence": "daily", "weekday": None,
                   "run_time": time(8, 0), "period": "previous_day", "event_type": None}
INCIDENTS_WEEKLY = {"id": 2, "key": "incidents_weekly", "kind": "incidents", "cadence": "weekly", "weekday": 1,
                    "run_time": time(8, 0), "period": "previous_week", "event_type": None}
EVENTS_DAILY = {"id": 3, "key": "events_airstrike_daily", "kind": "events", "cadence": "daily", "weekday": None,
                "run_time": time(23, 30), "period": "same_day", "event_type": "airstrike_shelling"}
EVENTS_WEEKLY = {"id": 4, "key": "events_airstrike_weekly", "kind": "events", "cadence": "weekly", "weekday": 1,
                 "run_time": time(14, 0), "period": "previous_week", "event_type": "airstrike_shelling"}


def at(*parts):
    return datetime(*parts, tzinfo=TZ)


class TimingTests(unittest.TestCase):
    # 2026-11-16 is a Monday.

    def test_daily_incidents_cover_the_day_before(self):
        occurrence = sr.latest_occurrence(INCIDENTS_DAILY, at(2026, 11, 12, 9, 0))
        self.assertEqual(occurrence, at(2026, 11, 12, 8, 0))
        self.assertEqual(sr.period_for(INCIDENTS_DAILY, occurrence), (date(2026, 11, 11), date(2026, 11, 11)))

    def test_before_the_run_time_the_latest_is_yesterdays(self):
        self.assertEqual(sr.latest_occurrence(INCIDENTS_DAILY, at(2026, 11, 12, 7, 59)), at(2026, 11, 11, 8, 0))
        self.assertEqual(sr.next_occurrence(INCIDENTS_DAILY, at(2026, 11, 12, 7, 59)), at(2026, 11, 12, 8, 0))
        self.assertEqual(sr.next_occurrence(INCIDENTS_DAILY, at(2026, 11, 12, 8, 0)), at(2026, 11, 13, 8, 0))

    def test_weekly_runs_on_monday_for_the_previous_monday_to_sunday(self):
        occurrence = sr.latest_occurrence(INCIDENTS_WEEKLY, at(2026, 11, 19, 12, 0))  # Thursday
        self.assertEqual(occurrence, at(2026, 11, 16, 8, 0))
        self.assertEqual(sr.period_for(INCIDENTS_WEEKLY, occurrence), (date(2026, 11, 9), date(2026, 11, 15)))
        self.assertEqual(sr.next_occurrence(INCIDENTS_WEEKLY, at(2026, 11, 19, 12, 0)), at(2026, 11, 23, 8, 0))
        # Monday morning before 08:00: still last week's Monday.
        self.assertEqual(sr.latest_occurrence(INCIDENTS_WEEKLY, at(2026, 11, 16, 7, 0)), at(2026, 11, 9, 8, 0))

    def test_daily_events_cover_the_same_day(self):
        occurrence = sr.latest_occurrence(EVENTS_DAILY, at(2026, 11, 12, 23, 45))
        self.assertEqual(occurrence, at(2026, 11, 12, 23, 30))
        self.assertEqual(sr.period_for(EVENTS_DAILY, occurrence), (date(2026, 11, 12), date(2026, 11, 12)))

    def test_weekly_events_at_two_pm(self):
        occurrence = sr.latest_occurrence(EVENTS_WEEKLY, at(2026, 11, 16, 14, 0))
        self.assertEqual(occurrence, at(2026, 11, 16, 14, 0))
        self.assertEqual(sr.period_for(EVENTS_WEEKLY, occurrence), (date(2026, 11, 9), date(2026, 11, 15)))

    def test_filters_match_each_page(self):
        self.assertEqual(sr._filters(INCIDENTS_DAILY, date(2026, 11, 11), date(2026, 11, 11))["date_to"],
                         date(2026, 11, 11))
        events = sr._filters(EVENTS_WEEKLY, date(2026, 11, 9), date(2026, 11, 15))
        self.assertEqual(events["event_type"], "airstrike_shelling")
        self.assertEqual(events["date"], "2026-11-09..2026-11-15")


class RunDueTests(unittest.TestCase):
    def _schedule(self, **overrides):
        return {**INCIDENTS_DAILY, "locale": "en", "project_ids": [5, 6], "enabled": True,
                "active_since": datetime(2026, 11, 1, tzinfo=timezone.utc), **overrides}

    def _run(self, schedule, *, claimed=(), claim_ids=(101, 102)):
        claims = iter(claim_ids)
        with patch.object(sr, "_expire_stale_runs"), \
             patch.object(sr, "_schedules", return_value=[schedule]), \
             patch.object(sr, "_claimed_projects", return_value=set(claimed)), \
             patch.object(sr, "eligible_projects", return_value=[{"id": 5}, {"id": 6}]), \
             patch.object(sr, "_claim", side_effect=lambda *a: next(claims)) as claim, \
             patch.object(sr, "generate_run") as generate:
            started = sr.run_due(at(2026, 11, 12, 9, 0))
        return started, claim, generate

    def test_generates_each_unclaimed_project_once(self):
        started, claim, generate = self._run(self._schedule(), claimed={5}, claim_ids=(101,))
        self.assertEqual(started, 1)
        self.assertEqual(claim.call_args[0][1], 6)
        generate.assert_called_once()
        self.assertEqual(generate.call_args[0][2:], (6, date(2026, 11, 11), date(2026, 11, 11)))

    def test_lost_claim_is_not_generated(self):
        started, _, generate = self._run(self._schedule(), claim_ids=(None, None))
        self.assertEqual(started, 0)
        generate.assert_not_called()

    def test_disabled_or_without_projects_does_nothing(self):
        for schedule in (self._schedule(enabled=False), self._schedule(project_ids=[])):
            with self.subTest(schedule=schedule):
                started, claim, _ = self._run(schedule)
                self.assertEqual(started, 0)
                claim.assert_not_called()

    def test_occurrence_before_enabling_is_skipped(self):
        schedule = self._schedule(active_since=at(2026, 11, 12, 8, 30))
        started, claim, _ = self._run(schedule)
        self.assertEqual(started, 0)
        claim.assert_not_called()

    def test_deleted_project_is_skipped(self):
        schedule = self._schedule(project_ids=[5, 99])
        started, claim, _ = self._run(schedule, claim_ids=(101,))
        self.assertEqual(started, 1)
        self.assertEqual([c[0][1] for c in claim.call_args_list], [5])


class UpdateTests(unittest.TestCase):
    CURRENT = {**INCIDENTS_DAILY, "locale": "en", "project_ids": [], "enabled": False,
               "active_since": datetime(2026, 11, 1, tzinfo=timezone.utc)}

    def _update(self, payload):
        with patch.object(sr, "_schedule", return_value=self.CURRENT), \
             patch.object(sr, "eligible_projects", return_value=[{"id": 5}, {"id": 6}]), \
             patch.object(sr, "list_schedules", return_value={"schedules": [{"id": 1}]}), \
             patch.object(sr.db, "execute") as execute:
            result = sr.update_schedule(1, payload, {"id": 9})
        return result, execute

    def test_enabling_restarts_from_now(self):
        _, execute = self._update({"enabled": True, "locale": "ar", "project_ids": [6, 5, 6]})
        sql, params = execute.call_args[0]
        self.assertIn("active_since = now()", sql)
        self.assertEqual(params, (True, "ar", [6, 5], 9, 1))

    def test_rejects_bad_values(self):
        for payload in ({"enabled": "yes"}, {"locale": "fr"}, {"project_ids": [7]}, {"project_ids": "5"}, {}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self._update(payload)


class ListTests(unittest.TestCase):
    def test_shapes_schedules_with_recent_runs_and_weekly_tally(self):
        schedule = {**INCIDENTS_DAILY, "locale": "en", "project_ids": [5, 99], "enabled": True,
                    "active_since": datetime(2026, 11, 1, tzinfo=timezone.utc), "updated_at": None}

        def run_row(run_id, status):
            return {"id": run_id, "schedule_id": 1, "project_id": 5, "project_name": "P",
                    "period_start": date(2026, 11, 11), "period_end": date(2026, 11, 11),
                    "scheduled_for": at(2026, 11, 12, 8, 0), "trigger": "schedule", "status": status,
                    "item_count": 2, "filename": "p.pdf", "file_size": 10, "error": None,
                    "started_at": at(2026, 11, 12, 8, 0), "finished_at": None, "position": 1}

        def fetch_all(sql, params=None):
            if "row_number()" in sql:
                return [run_row(8, "failed"), run_row(7, "done")]
            if "status = 'running'" in sql:
                return []
            if "interval '7 days'" in sql:
                return [{"status": "done", "total": 4}, {"status": "failed", "total": 1}]
            return [schedule]

        with patch.object(sr, "_expire_stale_runs"), \
             patch.object(sr, "eligible_projects", return_value=[{"id": 5, "name": "P"}]), \
             patch.object(sr.db, "fetch_all", side_effect=fetch_all):
            result = sr.list_schedules(at(2026, 11, 12, 9, 0))

        self.assertEqual(result["last_7_days"], {"done": 4, "failed": 1})
        shaped = result["schedules"][0]
        self.assertEqual(shaped["project_ids"], [5])  # a deleted project drops out
        self.assertEqual([run["id"] for run in shaped["recent_runs"]], [8, 7])
        self.assertEqual(shaped["last_run"]["status"], "failed")
        self.assertEqual(shaped["next_run"]["at"], at(2026, 11, 13, 8, 0).isoformat())
        self.assertEqual(shaped["next_run"]["period_start"], "2026-11-12")


class VisibilityTests(unittest.TestCase):
    """A settings.view/update user who isn't full access only sees, picks,
    runs and downloads the projects they are linked to (`visible_ids`)."""

    PROJECTS = [{"id": 5, "name": "Mine"}, {"id": 6, "name": "Theirs"}]

    def test_file_of_a_hidden_project_is_not_served(self):
        with patch.object(sr.db, "fetch_one",
                          return_value={"project_id": 6, "file_path": "scheduled_reports/x.pdf", "filename": "x.pdf"}):
            self.assertIsNone(sr.run_file(3, visible_ids=[5]))
            # A run whose project was deleted is hidden from restricted users too.
        with patch.object(sr.db, "fetch_one",
                          return_value={"project_id": None, "file_path": "scheduled_reports/x.pdf", "filename": "x.pdf"}):
            self.assertIsNone(sr.run_file(3, visible_ids=[5]))

    def test_listing_shows_only_visible_projects_and_runs(self):
        schedule = {**INCIDENTS_DAILY, "locale": "en", "project_ids": [5, 6], "enabled": True,
                    "active_since": datetime(2026, 11, 1, tzinfo=timezone.utc), "updated_at": None}
        calls = []

        def fetch_all(sql, params=None):
            calls.append((sql, params))
            return [schedule] if "from report_schedules" in sql else []

        with patch.object(sr, "_expire_stale_runs"), \
             patch.object(sr, "list_projects", return_value=self.PROJECTS), \
             patch.object(sr.db, "fetch_all", side_effect=fetch_all):
            result = sr.list_schedules(at(2026, 11, 12, 9, 0), visible_ids=[5])

        self.assertEqual(result["projects"], [{"id": 5, "name": "Mine"}])
        self.assertEqual(result["schedules"][0]["project_ids"], [5])
        run_queries = [(sql, params) for sql, params in calls if "report_schedule_runs" in sql]
        self.assertEqual(len(run_queries), 3)
        for sql, params in run_queries:
            self.assertIn("r.project_id = any(%s)", sql)
            self.assertIn([5], list(params))

    def test_runs_page_is_scoped(self):
        with patch.object(sr, "_schedule"), \
             patch.object(sr.db, "fetch_all", return_value=[]) as fetch_all, \
             patch.object(sr.db, "fetch_one", return_value={"total": 0}) as fetch_one:
            sr.list_runs(1, visible_ids=[5])
        self.assertIn("r.project_id = any(%s)", fetch_all.call_args[0][0])
        self.assertIn("r.project_id = any(%s)", fetch_one.call_args[0][0])

    def test_cannot_add_a_hidden_project_and_keeps_existing_hidden_ones(self):
        current = {**INCIDENTS_DAILY, "locale": "en", "project_ids": [6], "enabled": True,
                   "active_since": datetime(2026, 11, 1, tzinfo=timezone.utc)}
        with patch.object(sr, "_schedule", return_value=current), \
             patch.object(sr, "list_projects", return_value=self.PROJECTS), \
             patch.object(sr, "list_schedules", return_value={"schedules": [{"id": 1}]}), \
             patch.object(sr.db, "execute") as execute:
            with self.assertRaises(ValueError):
                sr.update_schedule(1, {"project_ids": [5, 6]}, {"id": 9}, visible_ids=[5])
            execute.assert_not_called()
            sr.update_schedule(1, {"project_ids": [5]}, {"id": 9}, visible_ids=[5])
        self.assertEqual(execute.call_args[0][1], ([5, 6], 9, 1))

    def test_run_now_generates_only_visible_projects(self):
        schedule = {**INCIDENTS_DAILY, "locale": "en", "project_ids": [5, 6], "enabled": True,
                    "active_since": datetime(2026, 11, 1, tzinfo=timezone.utc)}
        inserted = []

        def execute(sql, params=None):
            inserted.append(params[1])
            return {"id": 100 + len(inserted)}

        with patch.object(sr, "_schedule", return_value=schedule), \
             patch.object(sr, "_expire_stale_runs"), \
             patch.object(sr, "list_projects", return_value=self.PROJECTS), \
             patch.object(sr.db, "fetch_one", return_value={"running": 0}), \
             patch.object(sr.db, "execute", side_effect=execute), \
             patch.object(sr, "generate_run"), \
             patch.object(sr.threading, "Thread"):
            sr.run_now(1, {"id": 9}, at(2026, 11, 12, 9, 0), visible_ids=[5])
        self.assertEqual(inserted, [5])

        with patch.object(sr, "_schedule", return_value={**schedule, "project_ids": [6]}), \
             patch.object(sr, "_expire_stale_runs"), \
             patch.object(sr, "list_projects", return_value=self.PROJECTS), \
             self.assertRaises(ValueError):
            sr.run_now(1, {"id": 9}, at(2026, 11, 12, 9, 0), visible_ids=[5])


class GenerateTests(unittest.TestCase):
    def test_saves_the_pdf_and_records_the_count(self):
        schedule = {**EVENTS_DAILY, "locale": "ar"}

        def fake_build(project, filters, locale, labels, map_images, stats=None):
            self.assertEqual(filters["event_type"], "airstrike_shelling")
            self.assertEqual(labels["airstrike_shelling"], "غارة جوية / قصف")
            stats["count"] = 3
            return b"%PDF-1", "p-events.pdf"

        with patch.object(sr, "REPORTS_DIR", Path(self._tmp()) / "scheduled_reports"), \
             patch.object(sr, "STORAGE_DIR", Path(self._tmp())), \
             patch.object(sr, "get_project", return_value={"id": 5, "name": "P"}), \
             patch.object(sr.page_exports, "build_events_pdf", side_effect=fake_build), \
             patch.object(sr, "_finish") as finish:
            sr.generate_run(42, schedule, 5, date(2026, 11, 12), date(2026, 11, 12))
        fields = finish.call_args[1]
        self.assertEqual(fields["status"], "done")
        self.assertEqual(fields["item_count"], 3)
        self.assertTrue((Path(self._tmp()) / fields["file_path"]).is_file())

    def test_newspaper_renders_the_periods_day_edition(self):
        schedule = {"id": 5, "key": "newspaper_daily", "kind": "newspaper", "cadence": "daily", "weekday": None,
                    "run_time": time(7, 0), "period": "previous_day", "event_type": None, "locale": "ar"}
        occurrence = sr.latest_occurrence(schedule, at(2026, 11, 12, 9, 0))
        self.assertEqual(sr.period_for(schedule, occurrence), (date(2026, 11, 11), date(2026, 11, 11)))

        def fake_build(project, locale, *, period=None, edition_id=None, stats=None, progress=None):
            self.assertEqual((locale, period, edition_id), ("ar", newspaper.Period("day", date(2026, 11, 11)), None))
            stats["count"] = 12
            return b"%PDF-1", "p-newspaper.pdf"

        with patch.object(sr, "REPORTS_DIR", Path(self._tmp()) / "scheduled_reports"), \
             patch.object(sr, "STORAGE_DIR", Path(self._tmp())), \
             patch.object(sr, "get_project", return_value={"id": 5, "name": "P"}), \
             patch.object(sr.page_exports, "build_newspaper_pdf", side_effect=fake_build), \
             patch.object(sr, "_finish") as finish:
            sr.generate_run(43, schedule, 5, date(2026, 11, 11), date(2026, 11, 11))
        fields = finish.call_args[1]
        self.assertEqual(fields["status"], "done")
        self.assertEqual(fields["item_count"], 12)

    def test_weekly_newspaper_renders_the_previous_weeks_edition(self):
        schedule = {"id": 6, "key": "newspaper_weekly", "kind": "newspaper", "cadence": "weekly", "weekday": 1,
                    "run_time": time(7, 30), "period": "previous_week", "event_type": None, "locale": "en"}
        occurrence = sr.latest_occurrence(schedule, at(2026, 11, 17, 9, 0))
        start, end = sr.period_for(schedule, occurrence)
        self.assertEqual((start, end), (date(2026, 11, 9), date(2026, 11, 15)))
        seen = {}

        def fake_build(project, locale, *, period=None, edition_id=None, stats=None, progress=None):
            seen["period"] = period
            stats["count"] = 30
            return b"%PDF-1", "p-weekly-newspaper.pdf"

        with patch.object(sr, "REPORTS_DIR", Path(self._tmp()) / "scheduled_reports"), \
             patch.object(sr, "STORAGE_DIR", Path(self._tmp())), \
             patch.object(sr, "get_project", return_value={"id": 5, "name": "P"}), \
             patch.object(sr.page_exports, "build_newspaper_pdf", side_effect=fake_build), \
             patch.object(sr, "_finish") as finish:
            sr.generate_run(44, schedule, 5, start, end)
        self.assertEqual(seen["period"], newspaper.Period("week", date(2026, 11, 9)))
        self.assertEqual(seen["period"].end, date(2026, 11, 15))
        self.assertEqual(finish.call_args[1]["status"], "done")

    def test_sunday_report_renders_the_previous_weeks_report_on_monday_evening(self):
        schedule = {"id": 7, "key": "sunday_report_weekly", "kind": "sunday_report", "cadence": "weekly",
                    "weekday": 1, "run_time": time(18, 0), "period": "previous_week", "event_type": None,
                    "locale": "ar"}
        # Before 18:00 on Monday the latest occurrence is still last Monday's.
        self.assertEqual(sr.latest_occurrence(schedule, at(2026, 11, 16, 17, 0)).date(), date(2026, 11, 9))
        occurrence = sr.latest_occurrence(schedule, at(2026, 11, 16, 18, 30))
        self.assertEqual((occurrence.date(), occurrence.hour), (date(2026, 11, 16), 18))
        start, end = sr.period_for(schedule, occurrence)
        self.assertEqual((start, end), (date(2026, 11, 9), date(2026, 11, 15)))
        seen = {}

        def fake_build(project, locale, *, week=None, report_id=None, stats=None, progress=None):
            seen.update(locale=locale, week=week, report_id=report_id)
            stats["count"] = 40
            return b"%PDF-1", "p-sunday-report.pdf"

        with patch.object(sr, "REPORTS_DIR", Path(self._tmp()) / "scheduled_reports"), \
             patch.object(sr, "STORAGE_DIR", Path(self._tmp())), \
             patch.object(sr, "get_project", return_value={"id": 5, "name": "P"}), \
             patch.object(sr.page_exports, "build_sunday_report_pdf", side_effect=fake_build), \
             patch.object(sr, "_finish") as finish:
            sr.generate_run(45, schedule, 5, start, end)
        self.assertEqual(seen, {"locale": "ar", "week": newspaper.Period("week", date(2026, 11, 9)),
                                "report_id": None})
        self.assertEqual((finish.call_args[1]["status"], finish.call_args[1]["item_count"]), ("done", 40))

    def test_a_failure_is_recorded_not_raised(self):
        with patch.object(sr, "get_project", return_value={"id": 5}), \
             patch.object(sr.page_exports, "build_incidents_pdf", side_effect=RuntimeError("boom")), \
             patch.object(sr, "_finish") as finish:
            sr.generate_run(42, {**INCIDENTS_DAILY, "locale": "en"}, 5, date(2026, 11, 11), date(2026, 11, 11))
        self.assertEqual(finish.call_args[1]["status"], "failed")

    def _tmp(self):
        if not hasattr(self, "_dir"):
            import tempfile
            self._dir = tempfile.mkdtemp()
        return self._dir


class LabelTests(unittest.TestCase):
    def test_builtin_names_match_the_dashboard_catalogs(self):
        locales = Path(__file__).resolve().parents[2] / "dashboard" / "src" / "i18n" / "locales"
        if not locales.is_dir():
            self.skipTest("dashboard sources not present")
        for locale, names in BUILTIN_EVENT_TYPE_LABELS.items():
            catalog = json.loads((locales / locale / "common.json").read_text(encoding="utf-8"))["eventTypes"]
            self.assertEqual(names, catalog, locale)


FAKE_USER = {"id": 1, "username": "admin", "role_id": 1, "status": "active"}


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        main.app.dependency_overrides[auth.get_current_user] = lambda: FAKE_USER
        cls._csrf = patch("services.auth.auth._enforce_csrf")
        cls._csrf.start()
        # Full access unless a test says otherwise (project visibility).
        cls._full_access = patch("services.auth.authz.permissions_store.user_is_full_access", return_value=True)
        cls._full_access.start()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        main.app.dependency_overrides.clear()
        cls._csrf.stop()
        cls._full_access.stop()

    def _perms(self, *keys):
        return patch("services.auth.permissions_store.user_permission_keys", return_value=set(keys))

    def test_listing_needs_settings_view(self):
        with self._perms():
            self.assertEqual(self.client.get("/api/admin/report-schedules").status_code, 403)
        with self._perms("settings.view"), \
             patch.object(sr, "list_schedules", return_value={"schedules": []}):
            self.assertEqual(self.client.get("/api/admin/report-schedules").status_code, 200)

    def test_changes_need_settings_update(self):
        with self._perms("settings.view"):
            self.assertEqual(self.client.patch("/api/admin/report-schedules/1", json={"enabled": False}).status_code,
                             403)
            self.assertEqual(self.client.post("/api/admin/report-schedules/1/run").status_code, 403)

    def test_errors_map_to_status_codes(self):
        cases = [(sr.ScheduleNotFound(1), 404), (sr.ScheduleBusy(1), 409), (ValueError("no"), 400)]
        for error, status in cases:
            with self.subTest(status=status), self._perms("settings.update"), \
                 patch.object(sr, "run_now", side_effect=error):
                self.assertEqual(self.client.post("/api/admin/report-schedules/1/run").status_code, status)

    def test_missing_file_is_404(self):
        with self._perms("settings.view"), patch.object(sr, "run_file", return_value=None):
            self.assertEqual(self.client.get("/api/admin/report-schedule-runs/3/file").status_code, 404)

    def test_restricted_user_cannot_download_another_projects_report(self):
        run = {"project_id": 6, "file_path": "scheduled_reports/x.pdf", "filename": "x.pdf"}
        with self._perms("settings.view"), \
             patch("services.auth.authz.permissions_store.user_is_full_access", return_value=False), \
             patch("services.auth.authz.list_project_ids_for_user", return_value=[5]), \
             patch.object(sr.db, "fetch_one", return_value=run):
            self.assertEqual(self.client.get("/api/admin/report-schedule-runs/3/file").status_code, 404)

    def test_routes_pass_the_callers_visible_projects(self):
        with self._perms("settings.view", "settings.update"), \
             patch("services.auth.authz.permissions_store.user_is_full_access", return_value=False), \
             patch("services.auth.authz.list_project_ids_for_user", return_value=[5]), \
             patch.object(sr, "list_schedules", return_value={"schedules": []}) as listing, \
             patch.object(sr, "list_runs", return_value={"runs": [], "total": 0}) as runs, \
             patch.object(sr, "update_schedule", return_value={"id": 1}) as update, \
             patch.object(sr, "run_now", return_value={"run_ids": []}) as run_now:
            self.client.get("/api/admin/report-schedules")
            self.client.get("/api/admin/report-schedules/1/runs")
            self.client.patch("/api/admin/report-schedules/1", json={"project_ids": [5]})
            self.client.post("/api/admin/report-schedules/1/run")
        for mock in (listing, runs, update, run_now):
            self.assertEqual(mock.call_args.kwargs["visible_ids"], [5], mock)
