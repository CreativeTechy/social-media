"""services/reports/newspaper.py and newspaper_sections.py - routing the
day's articles to sections, validating each section's reply, the generation
lifecycle (sections contained on their own, a provider failure failing the
edition), translation paths and the PDF. Every model call and database read
is mocked; the editions table is a small in-memory store."""

import json
import os
import re
import unittest
from contextlib import ExitStack
from datetime import date, datetime, timezone
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import config
from llm_client import LLMConnectionError
from services.actors import registry as actor_registry
from services.actors.resolver import ActorResolver
from services.reports import newspaper as N
from services.reports import newspaper_sections as S
from services.reports import pdf_renderer

PROJECT = {"id": 1, "name": "Region Watch", "keywords": []}
DAY = date(2026, 11, 16)
NOW = datetime(2026, 11, 17, 9, 0, tzinfo=timezone.utc)

# Actor resolution against the seed registry alone, never a database's merges.
_SEED_ACTORS = patch("services.actors.resolver.shared_resolver",
                     side_effect=lambda: ActorResolver(actor_registry.load_registry()[1]))
_SEED_ACTORS_SIGNALS = patch.object(N.prediction_signals, "shared_resolver",
                                    side_effect=lambda: ActorResolver(actor_registry.load_registry()[1]))
_NO_CONTEXT = patch.object(N.prediction_signals, "fetch_article_context",
                           return_value={"certainty": {}, "places": {}, "themes": {}})


def setUpModule():
    _SEED_ACTORS.start()
    _SEED_ACTORS_SIGNALS.start()
    _NO_CONTEXT.start()


def tearDownModule():
    _NO_CONTEXT.stop()
    _SEED_ACTORS_SIGNALS.stop()
    _SEED_ACTORS.stop()


def row(article_id, title, summary, *, region=None, actors=None, published="2026-11-16T10:00:00+00:00"):
    return {
        "id": article_id, "title": title, "summary": summary, "region": region,
        "insight_json": {"actors": [{"name": a} for a in actors or []]},
        "published": published, "published_at": None, "created_at": "2026-11-16T12:00:00+00:00",
        "sentiment": "negative", "analysis_status": "success", "source": f"doc-{article_id}.pdf",
        "source_url": f"document://project-document/{article_id}",
    }


def ids(rows):
    return sorted(r["id"] for r in rows)


# --- routing ---------------------------------------------------------------------------


class RoutingTests(unittest.TestCase):
    def route(self, rows, nation=None, sites=None):
        return S.route(rows, nation, sites or {})

    def test_lebanon_by_region_keyword_and_event_site(self):
        rows = [
            row(1, "Cabinet meets", "The cabinet met to discuss the budget.", region="Lebanon"),
            row(2, "انفجار في بيروت", "وقع انفجار في وسط المدينة."),
            row(3, "Strike on a village", "A drone strike hit a village."),
            row(4, "Weather", "Rain is expected this week."),
        ]
        routed = self.route(rows, sites={3: {"LB"}})
        self.assertEqual(ids(routed[S.LEBANON_KEY]), [1, 2, 3])
        self.assertNotIn(4, routed["reasons"])

    def test_houthi_ship_attack_is_yemen_and_bab_el_mandeb_news(self):
        rows = [row(1, "Houthis attack a cargo ship in the Red Sea", "The vessel was hit near the strait.")]
        regional = self.route(rows)[S.REGIONAL]
        self.assertEqual(ids(regional["yemen"]), [1])
        self.assertEqual(ids(regional["bab_el_mandeb"]), [1])
        self.assertEqual(regional["hormuz"], [])

    def test_straits_match_in_arabic(self):
        rows = [row(1, "توتر في مضيق هرمز", "ناقلة نفط احتجزت قرب المضيق."),
                row(2, "سفن في باب المندب", "تحويل مسار السفن.")]
        regional = self.route(rows)[S.REGIONAL]
        self.assertEqual(ids(regional["hormuz"]), [1])
        self.assertEqual(ids(regional["bab_el_mandeb"]), [2])

    def test_saudi_by_actor_country(self):
        rows = [row(1, "Talks announced", "Officials met in a neutral capital.", actors=["Saudi government"])]
        self.assertEqual(ids(self.route(rows)[S.REGIONAL]["saudi"]), [1])

    def test_an_israeli_strike_in_lebanon_is_not_also_other_regional_news(self):
        rows = [row(1, "Strike in the south", "The army struck a building.", region="Lebanon",
                    actors=["Israeli army"])]
        routed = self.route(rows)
        self.assertEqual(ids(routed[S.LEBANON_KEY]), [1])
        self.assertEqual(routed[S.REGIONAL]["other"], [])
        self.assertEqual(routed[S.IMPACT], [])

    def test_other_regional_by_region(self):
        rows = [row(1, "Protests", "Large protests were reported.", region="Iran")]
        self.assertEqual(ids(self.route(rows)[S.REGIONAL]["other"]), [1])

    def test_ascii_keywords_are_whole_words(self):
        rows = [row(1, "Adenauer foundation report", "A think tank published a report.")]
        self.assertEqual(self.route(rows)[S.REGIONAL]["yemen"], [])

    def test_lebanon_articles_touching_the_region_feed_the_impact_section(self):
        rows = [row(1, "Lebanon fuel prices rise", "Shipping through Hormuz was disrupted, Lebanese importers said.")]
        routed = self.route(rows)
        self.assertEqual(ids(routed[S.IMPACT]), [1])

    def test_nation_needs_configuring_and_matches_aliases(self):
        rows = [row(1, "Junta announces elections", "The Khartoum government set a date."),
                row(2, "Market update", "Prices were stable.")]
        self.assertEqual(self.route(rows)[S.NATION], [])
        nation = {"name_en": "Sudan", "name_ar": "السودان", "country": "SD", "aliases": ["Khartoum"]}
        self.assertEqual(ids(self.route(rows, nation)[S.NATION]), [1])
        self.assertEqual(ids(self.route(rows, nation, sites={2: {"SD"}})[S.NATION]), [1, 2])

    def test_nation_brief_names_the_nation(self):
        self.assertIn("Sudan", S.brief(S.NATION, "Sudan"))


# --- validation ------------------------------------------------------------------------


class ValidationTests(unittest.TestCase):
    def test_points_need_a_supplied_citation(self):
        payload = {
            "headline": "Headline",
            "summary": "Two strikes were reported [E1]. More later.",
            "points": [
                {"aspect": "military", "text": "Strike on the port.", "evidence_ids": [1, 99]},
                {"aspect": "weird", "text": "Unsupported.", "evidence_ids": [99]},
                {"aspect": "weird", "text": "Odd aspect.", "evidence_ids": ["E2"]},
            ],
            "security_situation": "Tense.",
        }
        section, validation = N.validate_section(payload, {1, 2}, with_security=False)
        self.assertEqual(section["summary"], "Two strikes were reported. More later.")
        self.assertEqual([p["evidence_ids"] for p in section["points"]], [[1], [2]])
        self.assertEqual(section["points"][1]["aspect"], "other")
        self.assertIsNone(section["security_situation"])
        self.assertEqual(validation["dropped_points"], 1)

    def test_a_reply_with_nothing_usable_is_rejected(self):
        with self.assertRaises(N.NewspaperOutputError):
            N.validate_section({"points": [{"text": "x", "evidence_ids": [5]}]}, {1}, with_security=True)

    def test_scenarios_reject_probabilities_and_duplicates(self):
        payload = {"outlook": "Uncertain.", "scenarios": [
            {"kind": "escalation", "title": "Wider war", "narrative": "A 60% chance of strikes.", "evidence_ids": [1]},
            {"kind": "de-escalation", "title": "Truce", "narrative": "Talks hold.", "likelihood": "strong",
             "evidence_ids": [1], "triggers": ["Mediation"], "indicators": ["Fewer strikes"]},
            {"kind": "baseline", "title": "More of the same", "narrative": "Strikes continue.",
             "likelihood": "strong", "evidence_ids": [42]},
            {"kind": "baseline", "title": "Again", "narrative": "Duplicate kind.", "evidence_ids": [1]},
        ]}
        section, validation = N.validate_scenarios(payload, {1})
        self.assertEqual([s["kind"] for s in section["scenarios"]], ["baseline", "de_escalation"])
        # Nothing valid cited: support can't be more than limited.
        self.assertEqual(section["scenarios"][0]["likelihood"], "limited")
        self.assertEqual(section["scenarios"][1]["likelihood"], "strong")
        self.assertEqual(validation["dropped_scenarios"], 2)


class DateTests(unittest.TestCase):
    def test_default_is_yesterday_and_future_days_are_refused(self):
        with patch.object(N.P, "_today", return_value=date(2026, 11, 17)):
            self.assertEqual(N.parse_edition_date(None), date(2026, 11, 16))
            self.assertEqual(N.parse_edition_date("2026-11-17"), date(2026, 11, 17))
            with self.assertRaises(N.NewspaperError):
                N.parse_edition_date("2026-11-18")
            with self.assertRaises(N.NewspaperError):
                N.parse_edition_date("16/11/2026")

    def test_weeks_run_monday_to_sunday_and_default_to_the_last_complete_one(self):
        # 2026-11-17 is a Tuesday.
        with patch.object(N.P, "_today", return_value=date(2026, 11, 17)):
            week = N.parse_period("week", None)
            self.assertEqual((week.start, week.end), (date(2026, 11, 9), date(2026, 11, 15)))
            # Any day picks its week; the running week is allowed.
            self.assertEqual(N.parse_period("week", "2026-11-12").start, date(2026, 11, 9))
            self.assertEqual(N.parse_period("week", "2026-11-17").start, date(2026, 11, 16))
            self.assertEqual(N.parse_period(None, None), N.Period("day", date(2026, 11, 16)))
            with self.assertRaises(N.NewspaperError):
                N.parse_period("month", None)
            with self.assertRaises(N.NewspaperError):
                N.parse_period("week", "2026-11-23")
        self.assertTrue(week.contains(date(2026, 11, 15)))
        self.assertFalse(week.contains(date(2026, 11, 16)))


class NationSettingsTests(unittest.TestCase):
    def test_validation(self):
        with patch.object(N.db, "execute") as execute, \
             patch.object(N, "get_nation", return_value={"configured": True}):
            N.save_nation(1, {"name_en": " Sudan ", "country": "sd", "aliases": "Khartoum, khartoum, RSF"}, {"id": 3})
            params = execute.call_args[0][1]
            self.assertEqual(params[1:5], ("Sudan", "", "SD", ["Khartoum", "RSF"]))
            with self.assertRaises(N.NewspaperError):
                N.save_nation(1, {"name_en": "X", "country": "ZZ"}, None)
            with self.assertRaises(N.NewspaperError):
                N.save_nation(1, {"country": "SD"}, None)


# --- generation ------------------------------------------------------------------------


class FakeStore:
    def __init__(self):
        self.rows, self.translations, self.next_id = {}, {}, 1
        self.updates = []

    def insert(self, project_id, period, locale, user_id, trigger):
        period = N._period(period)
        if any(r["status"] == "running" and (r["period"], r["edition_date"]) == (period.kind, period.start)
               for r in self.rows.values()):
            return None
        r = {"id": self.next_id, "project_id": project_id, "edition_date": period.start, "period": period.kind,
             "status": "running",
             "stage": "queued", "trigger": trigger, "created_at": NOW, "started_at": NOW, "heartbeat_at": NOW,
             "finished_at": None}
        self.rows[r["id"]] = r
        self.next_id += 1
        return dict(r)

    def update(self, edition_id, **fields):
        # Like the real _update: only a row still running is written.
        if self.rows[edition_id]["status"] != "running":
            return False
        for key in N._JSON_COLUMNS:
            if fields.get(key) is not None:
                fields[key] = json.loads(json.dumps(fields[key], default=str))
        self.rows[edition_id].update(fields)
        self.updates.append((edition_id, dict(fields)))
        return True

    def find(self, project_id, period, status):
        period = N._period(period)
        matches = [r for r in self.rows.values()
                   if r["status"] == status and (r["period"], r["edition_date"]) == (period.kind, period.start)]
        return dict(matches[-1]) if matches else None

    def patches(self):
        return [
            patch.object(N, "_expire_abandoned"),
            patch.object(N, "_insert_running", side_effect=self.insert),
            patch.object(N, "_update", side_effect=self.update),
            patch.object(N, "_fetch_running", side_effect=lambda p, d: self.find(p, d, "running")),
            patch.object(N, "_fetch_latest", side_effect=self.find),
            patch.object(N, "_fetch_edition", side_effect=lambda p, i: dict(self.rows[i]) if i in self.rows else None),
            patch.object(N, "_load_translation", side_effect=lambda e, l: self.translations.get((e, l))),
            patch.object(N, "_save_translation", side_effect=lambda e, l, c: self.translations.__setitem__((e, l), c)),
            patch.object(N, "_spawn", side_effect=lambda target, name: target()),
        ]


DAY_ROWS = [
    row(1, "Strikes hit south Lebanon", "Two strikes hit villages near the border, the army said.", region="Lebanon"),
    row(2, "Lebanese cabinet meets on security", "The cabinet discussed the border situation.", region="Lebanon"),
    row(3, "Houthis target a ship in the Red Sea", "A cargo vessel was attacked near Bab el-Mandeb."),
    row(4, "Tanker seized near Hormuz", "A tanker was seized near the Strait of Hormuz."),
    row(5, "Navy escorts ships through Hormuz", "Warships escorted tankers through the strait."),
]


def fake_model(messages, **kwargs):
    system = messages[0]["content"]
    user = messages[1]["content"]
    if system.startswith(N.TRANSLATION_SYSTEM_PROMPT[:40]):
        # The batch, then (when re-asked about names) a note after a blank line.
        batch = json.loads(user.split("\n\n")[0])
        return json.dumps({key: f"AR {value}" for key, value in batch.items()}, ensure_ascii=False)
    if system == N.SCENARIOS_SYSTEM_PROMPT:
        return json.dumps({"outlook": "Tension persists.", "scenarios": [
            {"kind": kind, "title": kind.title(), "narrative": "Narrative.", "likelihood": "moderate",
             "triggers": ["t"], "indicators": ["i"], "lebanon_implications": "Effects.", "evidence_ids": [1]}
            for kind in N.SCENARIO_KINDS]})
    cited = [int(n) for n in re.findall(r"E(\d+)", user)] or [1]
    return json.dumps({"headline": "Headline", "summary": "Summary.",
                       "points": [{"aspect": "security", "text": "Point.", "evidence_ids": cited[:2]}],
                       "security_situation": "Tense."})


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.stack = ExitStack()
        for p in self.store.patches():
            self.stack.enter_context(p)
        self.stack.enter_context(patch.object(N, "period_rows", return_value=DAY_ROWS))
        self.stack.enter_context(patch.object(N.S, "fetch_event_site_countries", return_value={}))
        self.stack.enter_context(patch.object(N, "fetch_incidents", return_value={}))
        self.stack.enter_context(patch.object(N, "get_nation", return_value={"configured": False}))
        self.stack.enter_context(patch.object(config, "NEWSPAPER_MIN_EVIDENCE", 2))
        self.stack.enter_context(patch.dict(N._translation_jobs, clear=True))

    def tearDown(self):
        self.stack.close()

    def written_in_english(self):
        """An English edition, with the background translation it would
        start after saving left unstarted."""
        jobs = []
        with patch.object(N, "chat_completion", side_effect=fake_model),              patch.object(N, "_spawn", side_effect=lambda target, name: jobs.append(target)):
            started = N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)
            jobs.pop(0)()  # the generation itself
        N._translation_jobs.clear()
        return started["generation"]["id"]

    def test_writes_every_section_and_saves_the_edition(self):
        with patch.object(N, "chat_completion", side_effect=fake_model) as chat:
            started = N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)
        saved = self.store.rows[started["generation"]["id"]]
        self.assertEqual(saved["status"], "success", saved.get("error"))
        sections = saved["output"]["sections"]
        self.assertEqual(sections["nation"]["status"], "not_configured")
        self.assertEqual(sections["lebanon"]["status"], "written")
        self.assertEqual(sections["lebanon"]["security_situation"], "Tense.")
        subs = {s["key"]: s for s in sections["regional"]["subsections"]}
        self.assertEqual(subs["hormuz"]["status"], "written")
        # One report only: listed, not written - and no model call for it.
        self.assertEqual(subs["yemen"]["status"], "limited")
        self.assertEqual(subs["yemen"]["article_ids"], [3])
        self.assertEqual(subs["saudi"]["status"], "no_coverage")
        self.assertEqual(sections["lebanon_impact"]["status"], "written")
        self.assertEqual([s["kind"] for s in sections["scenarios"]["scenarios"]], list(N.SCENARIO_KINDS))
        self.assertEqual(sections["scenarios"]["window_start"], "2026-11-17")
        # lebanon + hormuz + bab_el_mandeb? (1 report: limited) + impact + scenarios,
        # then the Arabic translation started once the edition is saved.
        writing = [c for c in chat.call_args_list
                   if not c.kwargs["messages"][0]["content"].startswith(N.TRANSLATION_SYSTEM_PROMPT[:40])]
        self.assertEqual(len(writing), 4)
        self.assertIn((saved["id"], "ar"), self.store.translations)
        self.assertEqual(saved["output"]["articles"]["3"]["title"], DAY_ROWS[2]["title"])
        self.assertEqual(saved["output"]["articles"]["3"]["summary"], DAY_ROWS[2]["summary"])

    def test_a_section_failure_is_contained(self):
        def flaky(messages, **kwargs):
            if "SECTION: Lebanon" in messages[1]["content"]:
                return "not json"
            return fake_model(messages, **kwargs)

        with patch.object(N, "chat_completion", side_effect=flaky):
            started = N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)
        saved = self.store.rows[started["generation"]["id"]]
        self.assertEqual(saved["status"], "success")
        self.assertEqual(saved["output"]["sections"]["lebanon"]["status"], "failed")
        self.assertEqual(saved["output"]["sections"]["scenarios"]["status"], "written")

    def test_an_unreachable_model_fails_the_edition(self):
        with patch.object(N, "chat_completion", side_effect=LLMConnectionError("down")):
            started = N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)
        saved = self.store.rows[started["generation"]["id"]]
        self.assertEqual(saved["status"], "failed")
        self.assertEqual(saved["error_code"], "llm_connection_error")

    def test_arabic_generation_saves_a_translation_and_the_view_shows_it(self):
        with patch.object(N, "chat_completion", side_effect=fake_model), \
             patch.object(N, "freshness", return_value={"stale": False, "reasons": []}):
            started = N.start_generation(PROJECT, period=DAY, locale="ar", user_id=1)
            edition_id = started["generation"]["id"]
            view = N.get_newspaper_view(PROJECT, period=DAY, locale="ar")
        self.assertEqual(view["edition"]["id"], edition_id)
        self.assertEqual(view["edition"]["translation"]["status"], "translated")
        self.assertEqual(view["edition"]["sections"]["lebanon"]["headline"], "AR Headline")
        self.assertEqual(view["edition"]["sections"]["scenarios"]["scenarios"][0]["triggers"], ["AR t"])
        # Ids and enums never pass through translation.
        self.assertEqual(view["edition"]["sections"]["scenarios"]["scenarios"][0]["kind"], "baseline")

    def test_translation_runs_in_the_background_and_is_polled(self):
        edition_id = self.written_in_english()
        self.store.translations.clear()
        spawned = []
        with patch.object(N, "_spawn", side_effect=lambda target, name: spawned.append(target)):
            first = N.translate_edition(PROJECT["id"], edition_id, "ar")
            joined = N.translate_edition(PROJECT["id"], edition_id, "ar")
            polled = N.translate_edition(PROJECT["id"], edition_id, "ar", start=False)
        # Never waits on the model in the request: running, one job only.
        self.assertEqual(first["translation"]["status"], "running")
        self.assertIsNone(first["output"])
        self.assertEqual(joined["translation"]["status"], "running")
        self.assertEqual(polled["translation"]["status"], "running")
        self.assertEqual(len(spawned), 1)
        with patch.object(N, "freshness", return_value={"stale": False, "reasons": []}):
            self.assertEqual(N.get_newspaper_view(PROJECT, period=DAY, locale="ar")["edition"]["translation"]["status"],
                             "running")
            with patch.object(N, "chat_completion", side_effect=fake_model):
                spawned[0]()
            done = N.translate_edition(PROJECT["id"], edition_id, "ar", start=False)
            self.assertEqual(done["translation"]["status"], "translated")
            self.assertEqual(done["output"]["sections"]["lebanon"]["headline"], "AR Headline")
            self.assertEqual(N.get_newspaper_view(PROJECT, period=DAY, locale="ar")["edition"]["sections"]
                             ["lebanon"]["headline"], "AR Headline")

    def test_a_failed_translation_is_reported_and_retried(self):
        edition_id = self.written_in_english()
        self.store.translations.clear()
        with patch.object(N, "chat_completion", side_effect=lambda messages, **kw: "not json"):
            N.translate_edition(PROJECT["id"], edition_id, "ar")
        self.assertEqual(N.translate_edition(PROJECT["id"], edition_id, "ar", start=False)["translation"]["status"],
                         "failed")
        with patch.object(N, "chat_completion", side_effect=fake_model):
            retried = N.translate_edition(PROJECT["id"], edition_id, "ar")
        self.assertEqual(retried["translation"]["status"], "running")  # the job ran synchronously here
        self.assertEqual(N.translate_edition(PROJECT["id"], edition_id, "ar", start=False)["translation"]["status"],
                         "translated")

    def test_weekly_edition_is_its_own_edition_with_a_week_long_window(self):
        week = N.Period("week", date(2026, 11, 9))
        prompts = []

        def recording(messages, **kwargs):
            prompts.append(messages[1]["content"])
            return fake_model(messages, **kwargs)

        with patch.object(N, "chat_completion", side_effect=recording), \
             patch.object(N, "freshness", return_value={"stale": False, "reasons": []}):
            N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)
            started = N.start_generation(PROJECT, period=week, locale="en", user_id=1)
            weekly = N.get_newspaper_view(PROJECT, period=week, locale="en")
            daily = N.get_newspaper_view(PROJECT, period=DAY, locale="en")
        saved = self.store.rows[started["generation"]["id"]]
        self.assertEqual(saved["status"], "success", saved.get("error"))
        self.assertEqual(weekly["edition"]["id"], saved["id"])
        self.assertEqual((weekly["edition"]["period"], weekly["edition"]["edition_end"]), ("week", "2026-11-15"))
        self.assertNotEqual(daily["edition"]["id"], saved["id"])
        self.assertEqual(daily["edition"]["period"], "day")
        # The forecast starts after the week, and the model is told it is a week.
        self.assertEqual(saved["output"]["sections"]["scenarios"]["window_start"], "2026-11-16")
        self.assertTrue(any("the week of 2026-11-09 to 2026-11-15" in prompt for prompt in prompts))

    def test_a_duplicate_request_reuses_the_running_generation(self):
        with patch.object(N, "_spawn"):
            first = N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)
            second = N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)
        self.assertTrue(second["deduplicated"])
        self.assertEqual(first["generation"]["id"], second["generation"]["id"])

    def test_ensure_edition_reuses_a_fresh_one(self):
        with patch.object(N, "chat_completion", side_effect=fake_model):
            N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)
        with patch.object(N, "freshness", return_value={"stale": False, "reasons": []}), \
             patch.object(N, "chat_completion") as chat:
            row_ = N.ensure_edition(PROJECT, DAY, "en")
        chat.assert_not_called()
        self.assertEqual(row_["status"], "success")

    def test_an_arabic_generation_keeps_its_row_alive_while_translating(self):
        with patch.object(N, "chat_completion", side_effect=fake_model), \
             patch.object(N, "TRANSLATION_BATCH", 3):
            started = N.start_generation(PROJECT, period=DAY, locale="ar", user_id=1)
        edition_id = started["generation"]["id"]
        self.assertEqual(self.store.rows[edition_id]["status"], "success")
        texts = len(N._text_paths(self.store.rows[edition_id]["output"], "ar"))
        batches = -(-texts // 3)
        self.assertGreater(batches, 1)
        # One write entering the stage, then a heartbeat before every batch's call.
        translating = [f for i, f in self.store.updates if i == edition_id and f.get("stage") == "translating"]
        self.assertGreaterEqual(len(translating), 1 + batches)

    def test_a_generation_expired_as_abandoned_is_not_resurrected(self):
        def expiring(messages, **kwargs):
            # The row is taken for abandoned while the scenarios are written.
            if messages[0]["content"] == N.SCENARIOS_SYSTEM_PROMPT:
                for r in self.store.rows.values():
                    if r["status"] == "running":
                        r.update(status="failed", error_code="abandoned")
            return fake_model(messages, **kwargs)

        with patch.object(N, "chat_completion", side_effect=expiring):
            started = N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)
        saved = self.store.rows[started["generation"]["id"]]
        self.assertEqual((saved["status"], saved["error_code"]), ("failed", "abandoned"))
        self.assertIsNone(saved.get("output"))
        # Nothing translated for an edition that was never saved.
        self.assertEqual(self.store.translations, {})

    def test_ensure_edition_never_returns_the_stale_edition_it_failed_to_replace(self):
        with patch.object(N, "chat_completion", side_effect=fake_model):
            N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)
        with patch.object(N, "freshness", return_value={"stale": True, "reasons": ["evidence_changed"]}), \
             patch.object(N, "chat_completion", side_effect=LLMConnectionError("down")):
            self.assertIsNone(N.ensure_edition(PROJECT, DAY, "en"))
        failed = self.store.rows[max(self.store.rows)]
        self.assertEqual((failed["status"], failed["trigger"]), ("failed", "schedule"))

    def test_ensure_edition_returns_the_edition_it_wrote_over_a_stale_one(self):
        with patch.object(N, "chat_completion", side_effect=fake_model):
            stale_id = N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)["generation"]["id"]
        # Stale until the scheduled run writes a new one.
        fresh = {"stale": False, "reasons": []}
        stale = {"stale": True, "reasons": ["evidence_changed"]}
        with patch.object(N, "freshness", side_effect=lambda r, p, d: stale if r["id"] == stale_id else fresh), \
             patch.object(N, "chat_completion", side_effect=fake_model):
            written = N.ensure_edition(PROJECT, DAY, "en")
        self.assertNotEqual(written["id"], stale_id)
        self.assertEqual((written["status"], written["trigger"]), ("success", "schedule"))

    def test_ensure_edition_gives_up_on_another_generation_that_never_finishes(self):
        with patch.object(N, "_spawn"):
            N.start_generation(PROJECT, period=DAY, locale="en", user_id=1)  # stays running
        with patch.object(config, "NEWSPAPER_STALE_MINUTES", 0), patch.object(N.time, "sleep"), \
             patch.object(N, "chat_completion") as chat:
            self.assertIsNone(N.ensure_edition(PROJECT, DAY, "en", wait_seconds=0))
        chat.assert_not_called()


INCIDENT = {
    "key": "inc-1", "title": "Airstrike on Haddah", "place": "Haddah, Sanaa",
    "event_date_start": "2026-11-16", "event_date_end": None, "article_count": 12, "independent_sources": 7,
    "certainty": "disputed",
    "figures": [{"label": "killed", "status": "disagree", "values": ["5 killed", "7 killed"]}],
}


def many_rows(count, start=100):
    return [row(start + i, f"Clash {i}", f"Village{i} reported clash{i} near hill{i} after convoy{i} moved "
                                         f"toward ridge{i} on road{i}.",
                published=f"2026-11-{1 + i % 15:02d}T10:00:00+00:00") for i in range(count)]


class EvidenceAtScaleTests(unittest.TestCase):
    def test_an_incidents_articles_are_one_report_with_its_outlets_and_figures(self):
        rows = [row(1, "Strike on Haddah", "An airstrike hit Haddah, killing five."),
                row(2, "Haddah strike toll rises", "Seven were killed in the Haddah strike, medics said."),
                row(3, "Raid in Sanaa", "Jets struck a district of Sanaa overnight."),
                row(4, "Port closed", "The port authority closed the port for the day."),
                row(5, "Port closed", "The port authority closed the port for the day.")]
        incidents = {1: INCIDENT, 2: INCIDENT, 3: INCIDENT}
        evidence = N._section_evidence(rows, {}, incidents)
        self.assertEqual(evidence["groups"], 2)
        self.assertEqual(evidence["incidents"], 1)
        incident_item = next(i for i in evidence["items"] if i.get("incident"))
        self.assertEqual(incident_item["member_ids"], [1, 2, 3])
        rendered = N.P._render_item(incident_item)
        self.assertIn("incident reported by 3 article(s) here, 12 in all from 7 independent outlet(s)", rendered)
        self.assertIn("corroboration disputed", rendered)
        self.assertIn("Incident: Airstrike on Haddah, at Haddah, Sanaa, event date 2026-11-16", rendered)
        self.assertIn("killed: 5 killed; 7 killed (outlets disagree)", rendered)
        # The duplicate pair outside the incident still collapses.
        other = next(i for i in evidence["items"] if not i.get("incident"))
        self.assertEqual(other["member_ids"], [4, 5])
        self.assertNotIn("incident", N.P._render_item(other))

    def test_a_regrouping_changes_the_input_fingerprint(self):
        rows = [row(1, "A", "One."), row(2, "B", "Two.")]
        plain = N._input_fingerprint(DAY, None, rows, {})
        self.assertEqual(plain, N.P.input_fingerprint(N._scope(DAY, None), rows))
        self.assertNotEqual(plain, N._input_fingerprint(DAY, None, rows, {1: INCIDENT, 2: INCIDENT}))

    def test_a_section_too_big_for_one_call_is_read_in_digested_batches(self):
        rows = many_rows(40)
        with patch.object(config, "NEWSPAPER_SECTION_TOKEN_BUDGET", 600), \
             patch.object(config, "NEWSPAPER_MAX_BATCHES", 3):
            evidence = N._section_evidence(rows, {}, {})
            self.assertEqual(len(evidence["chunks"]), 3)
            self.assertEqual(evidence["selection"]["strategy"], "batches")
            omitted = evidence["selection"]["omitted_groups"]
            self.assertGreater(omitted, 0)
            self.assertEqual(len(evidence["items"]) + omitted, 40)
            oldest_read = min(i["id"] for i in evidence["chunks"][0])

            digest_prompts, section_prompts = [], []

            def digest_model(messages, **kwargs):
                digest_prompts.append(messages[1]["content"])
                cited = [int(n) for n in re.findall(r"\[E(\d+)\]", messages[1]["content"])]
                return json.dumps({"summary": "Clashes continued.", "timeline": [
                    {"date": "2026-11-02", "development": "A clash.", "evidence_ids": [min(cited)]}],
                    "open_threads": [], "contradictions": []})

            def section_model(messages, **kwargs):
                section_prompts.append(messages[1]["content"])
                return json.dumps({"headline": "H", "summary": "S.", "points": [
                    {"aspect": "military", "text": "An early clash.", "evidence_ids": [oldest_read]}],
                    "security_situation": None})

            with patch.object(N.T, "chat_completion", side_effect=digest_model), \
                 patch.object(N.T, "_cache_ready", return_value=False), \
                 patch.object(N, "chat_completion", side_effect=section_model):
                section, validation = N._write_section(PROJECT, DAY, "Lebanon", "brief", evidence,
                                                       with_security=False)
        self.assertEqual(len(digest_prompts), 3)
        self.assertIn("Theme (newspaper section): Lebanon", digest_prompts[0])
        prompt = section_prompts[0]
        self.assertIn("DIGESTS OF BATCHES", prompt)
        self.assertIn("read in 3 batch(es)", prompt)
        self.assertIn(f"{omitted} further, older report(s)", prompt)
        # The oldest report read is only in a digest, never in full - yet citable.
        self.assertNotIn(f"[E{oldest_read}] ", prompt.split("MOST RECENT REPORTS IN FULL")[-1])
        self.assertEqual(section["status"], "written")
        self.assertEqual(section["points"][0]["evidence_ids"], [oldest_read])
        self.assertEqual(section["batches"], 3)
        self.assertEqual(section["omitted_reports"], omitted)
        self.assertEqual(validation["batches"], 3)
        self.assertEqual(validation["digests_failed"], 0)

    def test_a_section_that_fits_is_one_call_without_digests(self):
        rows = many_rows(4)
        evidence = N._section_evidence(rows, {}, {})
        self.assertIsNone(evidence["chunks"])
        with patch.object(N.T, "chat_completion") as digest, \
             patch.object(N, "chat_completion", side_effect=fake_model):
            section, validation = N._write_section(PROJECT, DAY, "Lebanon", "brief", evidence, with_security=True)
        digest.assert_not_called()
        self.assertEqual(section["status"], "written")
        self.assertEqual(section["batches"], 0)
        self.assertNotIn("batches", validation)

    def test_a_failed_digest_is_skipped_and_disclosed(self):
        rows = many_rows(30)
        with patch.object(config, "NEWSPAPER_SECTION_TOKEN_BUDGET", 600), \
             patch.object(config, "NEWSPAPER_MAX_BATCHES", 8):
            evidence = N._section_evidence(rows, {}, {})
            calls = []

            def digest_model(messages, **kwargs):
                calls.append(1)
                if len(calls) <= 2:  # the first batch fails both attempts
                    return "not json"
                cited = [int(n) for n in re.findall(r"\[E(\d+)\]", messages[1]["content"])]
                return json.dumps({"summary": "S.", "timeline": [
                    {"date": "", "development": "D.", "evidence_ids": [cited[0]]}]})

            prompts = []
            with patch.object(N.T, "chat_completion", side_effect=digest_model), \
                 patch.object(N.T, "_cache_ready", return_value=False), \
                 patch.object(N, "chat_completion",
                              side_effect=lambda messages, **kw: prompts.append(messages[1]["content"])
                              or fake_model(messages, **kw)):
                section, validation = N._write_section(PROJECT, DAY, "Lebanon", "brief", evidence,
                                                       with_security=False)
        self.assertEqual(section["status"], "written")
        self.assertEqual(validation["digests_failed"], 1)
        self.assertIn("1 batch(es) could not be condensed", prompts[0])


class ArticleAndNameTranslationTests(unittest.TestCase):
    OUTPUT = {
        "sections": {"lebanon": {"status": "written", "headline": "Fighting in Lahj", "summary": "S.", "points": []}},
        "articles": {"1": {"id": 1, "title": "Clashes in Saada", "summary": "Fighting spread."},
                     "2": {"id": 2, "title": "اشتباكات في لحج", "summary": "امتدت الاشتباكات."}},
    }

    def test_article_titles_and_summaries_are_translated_unless_already_in_the_script(self):
        paths = N._text_paths(self.OUTPUT, "ar")
        self.assertIn("articles.1.title", paths)
        self.assertIn("articles.1.summary", paths)
        self.assertNotIn("articles.2.title", paths)
        translated = N._apply_paths(self.OUTPUT, {"articles.1.title": "اشتباكات في صعدة"})
        self.assertEqual(translated["articles"]["1"]["title"], "اشتباكات في صعدة")
        self.assertEqual(translated["articles"]["1"]["id"], 1)

    def test_latin_names_left_in_arabic_are_asked_again_once(self):
        replies = []

        def model(messages, **kwargs):
            batch = json.loads(messages[1]["content"].split("\n\n")[0])
            replies.append(messages[1]["content"])
            if len(replies) == 1:  # leaves the names in Latin
                return json.dumps({key: f"تفاقم الصراع في Lahj وSaada {i}" for i, key in enumerate(batch)},
                                  ensure_ascii=False)
            return json.dumps({key: f"تفاقم الصراع في لحج وصعدة {i}" for i, key in enumerate(batch)},
                              ensure_ascii=False)

        with patch.object(N, "chat_completion", side_effect=model), \
             patch.object(N, "_with_summaries", side_effect=lambda articles: articles):
            out = N.translate_output(self.OUTPUT, "ar")
        self.assertEqual(len(replies), 2)
        self.assertIn("Lahj", replies[1].split("\n\n", 1)[1])  # the second ask names them
        self.assertNotIn("Lahj", out["sections"]["lebanon"]["headline"])
        self.assertEqual(out["translation_version"], N.TRANSLATION_VERSION)
        # Abbreviations are fine; English never counts.
        self.assertEqual(N.untranslated_words("صواريخ F-16 وUN في Aden", "ar"), ["Aden"])
        self.assertEqual(N.untranslated_words("Fighting in Aden", "en"), [])

    def test_an_older_cached_translation_is_redone_and_shown_meanwhile(self):
        row = {"id": 5, "output": self.OUTPUT}
        old = {**self.OUTPUT, "sections": {"lebanon": {**self.OUTPUT["sections"]["lebanon"], "headline": "قتال"}}}
        cache = {(5, "ar"): old}
        with patch.object(N, "_load_translation", side_effect=lambda e, l: cache.get((e, l))), \
             patch.object(N, "_save_translation", side_effect=lambda e, l, c: cache.__setitem__((e, l), c)), \
             patch.object(N, "_with_summaries", side_effect=lambda articles: articles), \
             patch.dict(N._translation_jobs, clear=True):
            shown, status = N.localized_output(row, "ar", translate_missing=False)
            self.assertEqual(status["status"], "missing")
            self.assertEqual(shown["sections"]["lebanon"]["headline"], "قتال")
            with patch.object(N, "chat_completion", side_effect=lambda messages, **kw: json.dumps(
                    {key: "نص عربي" for key in json.loads(messages[1]["content"].split("\n\n")[0])},
                    ensure_ascii=False)):
                shown, status = N.localized_output(row, "ar", translate_missing=True)
        self.assertEqual(status["status"], "translated")
        self.assertEqual(shown["articles"]["1"]["title"], "نص عربي")
        self.assertEqual(cache[(5, "ar")]["translation_version"], N.TRANSLATION_VERSION)


class TranslationPathTests(unittest.TestCase):
    def test_round_trip_keeps_structure(self):
        output = {"sections": {
            "nation": {"status": "not_configured"},
            "lebanon": {"status": "written", "headline": "H", "summary": "S", "security_situation": "Sec",
                        "points": [{"aspect": "security", "text": "P", "evidence_ids": [1]}]},
            "regional": {"status": "written", "subsections": [
                {"key": "yemen", "status": "limited", "article_ids": [3]},
                {"key": "hormuz", "status": "written", "headline": "HH", "summary": "SS", "points": []},
            ]},
            "lebanon_impact": {"status": "failed"},
            "scenarios": {"status": "written", "outlook": "O", "scenarios": [
                {"kind": "baseline", "title": "T", "narrative": "N", "triggers": ["a"], "indicators": [],
                 "lebanon_implications": "L", "evidence_ids": [1]}]},
        }}
        paths = N._text_paths(output)
        self.assertIn("regional.1.headline", paths)
        self.assertNotIn("regional.0.headline", paths)
        translated = N._apply_paths(output, {key: value.lower() + "!" for key, value in paths.items()})
        self.assertEqual(translated["sections"]["lebanon"]["points"][0]["text"], "p!")
        self.assertEqual(translated["sections"]["regional"]["subsections"][1]["summary"], "ss!")
        self.assertEqual(translated["sections"]["scenarios"]["scenarios"][0]["triggers"], ["a!"])
        self.assertEqual(output["sections"]["lebanon"]["headline"], "H")


class TranslateTextsTests(unittest.TestCase):
    """The batch loop: an invented key never sinks a batch, and a retry asks
    only for what is still missing."""

    @staticmethod
    def model(replies, asked):
        def reply(messages, **kwargs):
            asked.append(json.loads(messages[1]["content"]))
            return json.dumps(replies.pop(0), ensure_ascii=False)
        return reply

    def test_an_invented_key_is_ignored(self):
        asked = []
        replies = [{"a": "أ", "b": "ب", "articles.9.summary": "زائد"}]
        with patch.object(N, "chat_completion", side_effect=self.model(replies, asked)):
            out = N.translate_texts({"a": "A", "b": "B"}, "ar")
        self.assertEqual(out, {"a": "أ", "b": "ب"})
        self.assertEqual(len(asked), 1)

    def test_a_retry_asks_only_for_the_missing_keys(self):
        asked = []
        replies = [{"a": "أ"}, {"b": "ب"}]
        with patch.object(N, "chat_completion", side_effect=self.model(replies, asked)):
            out = N.translate_texts({"a": "A", "b": "B"}, "ar")
        self.assertEqual(out, {"a": "أ", "b": "ب"})
        self.assertEqual(asked[1], {"b": "B"})

    def test_a_key_never_returned_raises_unless_partial_is_allowed(self):
        with patch.object(N, "chat_completion", side_effect=lambda messages, **kw: json.dumps({"a": "أ"})):
            with self.assertRaises(N.NewspaperOutputError):
                N.translate_texts({"a": "A", "b": "B"}, "ar")
            self.assertEqual(N.translate_texts({"a": "A", "b": "B"}, "ar", allow_partial=True), {"a": "أ"})

    def test_a_provider_failure_raises_even_when_partial_is_allowed(self):
        # A timed-out batch must stay retryable, not be kept in the source
        # language and saved as translated.
        from llm_client import LLMTimeoutError
        with patch.object(N, "chat_completion", side_effect=LLMTimeoutError("slow")):
            with self.assertRaises(N.NewspaperOutputError):
                N.translate_texts({"a": "A", "b": "B"}, "ar", allow_partial=True)
        replies = [{"a": "أ"}, LLMTimeoutError("slow"), LLMTimeoutError("slow")]

        def reply(messages, **kwargs):
            value = replies.pop(0)
            if isinstance(value, Exception):
                raise value
            return json.dumps(value, ensure_ascii=False)

        with patch.object(N, "chat_completion", side_effect=reply):
            with self.assertRaises(N.NewspaperOutputError):
                N.translate_texts({"a": "A", "b": "B"}, "ar", allow_partial=True)


class PdfTests(unittest.TestCase):
    EDITION = {
        "edition_date": "2026-11-16", "generated_at": "2026-11-17T07:00:00+00:00",
        "nation": {"name_en": "Sudan", "name_ar": "السودان"}, "coverage": {"day_articles": 5},
        "sections": {
            "nation": {"status": "written", "headline": "Clashes", "summary": "Fighting continued.",
                       "points": [{"aspect": "military", "text": "Clashes near the capital.", "evidence_ids": [1]}]},
            "lebanon": {"status": "written", "headline": "عنوان", "summary": "ملخص.", "security_situation": "متوتر.",
                        "points": [{"aspect": "security", "text": "غارتان.", "evidence_ids": [1, 2]}]},
            "regional": {"status": "written", "subsections": [
                {"key": "yemen", "label": "Yemen", "status": "limited", "article_ids": [3]},
                {"key": "hormuz", "label": "Strait of Hormuz", "status": "no_coverage"},
            ]},
            "lebanon_impact": {"status": "failed"},
            "scenarios": {"status": "written", "outlook": "Tense.", "window_start": "2026-11-17",
                          "window_end": "2026-11-23", "scenarios": [
                              {"kind": "escalation", "title": "Wider strikes", "narrative": "More strikes.",
                               "likelihood": "moderate", "triggers": ["A <b>raid</b>"], "indicators": [],
                               "lebanon_implications": "Displacement.", "evidence_ids": [2]}]},
        },
        "articles": {"1": {"id": 1, "title": "Strikes", "published": "2026-11-16", "source": "a.pdf"},
                     "2": {"id": 2, "title": "غارات", "published": "2026-11-16", "source": "b.pdf"},
                     "3": {"id": 3, "title": "Houthis", "published": None, "source": "c.pdf"},
                     # Given to a section but cited nowhere: still listed.
                     "4": {"id": 4, "title": "Port reopens", "summary": "The port reopened.",
                           "published": "2026-11-16", "source": "d.pdf"}},
    }

    def test_renders_in_both_languages(self):
        for locale in ("en", "ar"):
            pdf = pdf_renderer.render_newspaper_pdf({"id": 1, "name": "Watch"}, self.EDITION, locale=locale)
            self.assertTrue(pdf.startswith(b"%PDF"))

    def test_weekly_edition_is_titled_as_a_week(self):
        weekly = {**self.EDITION, "period": "week", "edition_date": "2026-11-09", "edition_end": "2026-11-15"}
        html_doc = pdf_renderer._build_newspaper_html({"id": 1, "name": "Watch"}, weekly, locale="en",
                                                      generated_at="2026-11-17T07:00:00+00:00")
        self.assertIn("Weekly Newspaper", html_doc)
        self.assertIn("Week of", html_doc)
        self.assertIn("analyzed for this week", html_doc)
        self.assertTrue(pdf_renderer.render_newspaper_pdf({"id": 1, "name": "Watch"}, weekly, locale="ar")
                        .startswith(b"%PDF"))

    def test_html_lists_every_used_article_and_escapes_text(self):
        html_doc = pdf_renderer._build_newspaper_html({"id": 1, "name": "Watch"}, self.EDITION, locale="en",
                                                      generated_at="2026-11-17T07:00:00+00:00")
        self.assertIn("The Military and Political Situation in Sudan", html_doc)
        self.assertIn("Articles used in this edition (4)", html_doc)
        self.assertIn("The port reopened.", html_doc)
        self.assertIn("A &lt;b&gt;raid&lt;/b&gt;", html_doc)
        self.assertIn("Too few reports", html_doc)

    def test_points_and_the_article_table_show_certainty(self):
        edition = {**self.EDITION, "articles": {
            **self.EDITION["articles"],
            "1": {**self.EDITION["articles"]["1"], "certainty": "confirmed"},
            "2": {**self.EDITION["articles"]["2"], "certainty": "disputed"},
        }}
        html_doc = pdf_renderer._build_newspaper_html({"id": 1, "name": "Watch"}, edition, locale="en",
                                                      generated_at="2026-11-17T07:00:00+00:00")
        # Nation's point cites #1 only; Lebanon's cites #1 and the disputed #2.
        self.assertIn("Military · <span class=\"np-certainty np-certainty-confirmed\">Certainty: Confirmed</span>",
                      html_doc)
        self.assertIn("np-certainty-disputed\">Certainty: Disputed</span>", html_doc)
        self.assertIn("<th style=\"width: 58px;\">Certainty</th>", html_doc)
        arabic = pdf_renderer._build_newspaper_html({"id": 1, "name": "Watch"}, edition, locale="ar",
                                                    generated_at="2026-11-17T07:00:00+00:00")
        self.assertIn("درجة اليقين: مؤكد", arabic)


class CertaintyTests(unittest.TestCase):
    ARTICLES = {"1": {"certainty": "confirmed"}, "2": {"certainty": "unverified"}, "3": {"certainty": "disputed"},
                "4": {"certainty": "not_checkable"}, "5": {}}

    def test_point_certainty_rule(self):
        self.assertEqual(N.point_certainty([2, 1], self.ARTICLES), "confirmed")
        self.assertEqual(N.point_certainty([2, 4], self.ARTICLES), "unverified")
        self.assertEqual(N.point_certainty([1, 3], self.ARTICLES), "disputed")
        self.assertEqual(N.point_certainty([4], self.ARTICLES), "not_checkable")
        self.assertIsNone(N.point_certainty([5, 99], self.ARTICLES))
        self.assertIsNone(N.point_certainty(None, self.ARTICLES))

    def test_the_view_reads_each_articles_current_certainty(self):
        articles = {"1": {"id": 1, "title": "A", "summary": "S."}, "2": {"id": 2, "title": "B", "summary": "S."}}
        with patch("services.articles.certainty.certainty_by_article",
                   return_value={1: {"level": "likely", "independent_sources": 2, "hedged": False}}) as lookup:
            shown = N._with_certainty(7, articles)
        lookup.assert_called_once_with(7, [1, 2])
        self.assertEqual(shown["1"]["certainty"], "likely")
        self.assertIsNone(shown["2"]["certainty"])
        self.assertEqual(shown["1"]["title"], "A")


if __name__ == "__main__":
    unittest.main()
