import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from llm_client import LLMQuotaError
from services.competitors import analysis_runs_store, competitor_analysis


class GenerateFindingTests(unittest.TestCase):
    """generate_finding()/generate_findings() do deferred
    `from services.competitors.business_profile_store import ...` /
    `from services.competitors.competitors_store import ...` imports inside
    the function body, not at module level - a bad import path there only
    breaks at call time, so these must actually invoke the functions (not
    just import the module) to catch it. Regression tests for a reorg that
    broke exactly this: the module-level import graph checked out fine while
    these deferred imports still pointed at pre-move module paths."""

    def test_generate_finding_returns_none_without_evidence(self):
        with patch("services.competitors.competitor_analysis.db.fetch_all", return_value=[]):
            result = competitor_analysis.generate_finding(
                {"name": "Us"}, {"id": 1, "project_id": 1, "name": "Them"}
            )
        self.assertIsNone(result)

    def test_generate_findings_reports_no_tracked_competitors(self):
        with patch(
            "services.competitors.business_profile_store.get_profile", return_value=None
        ), patch(
            "services.competitors.competitors_store.list_competitors", return_value=[]
        ):
            result = competitor_analysis.generate_findings(1)
        self.assertEqual(result["generated"], 0)
        self.assertIsNotNone(result["error"])

    def test_generate_findings_surfaces_llm_error_instead_of_false_success(self):
        """A provider failure (e.g. DeepSeek 402 insufficient balance) must not
        be reported the same way as "no evidence this period" - the caller
        needs to know the AI call itself failed, not that there was nothing
        to say."""
        competitor = {"id": 1, "project_id": 1, "name": "Them"}
        validation = {
            "scanned": 5, "linked": 0,
            "per_competitor": {1: {"valid": 1, "rejected": 0, "stories": 1}},
            "rejection_reasons": {}, "period_days": 30,
        }
        with patch(
            "services.competitors.business_profile_store.get_profile", return_value={"name": "Us"}
        ), patch(
            "services.competitors.competitors_store.list_competitors", return_value=[competitor]
        ), patch.object(
            competitor_analysis, "validate_competitor_articles", return_value=validation
        ), patch.object(
            competitor_analysis, "generate_finding",
            side_effect=LLMQuotaError("402 error for url: https://api.deepseek.com/v1/chat/completions - Insufficient Balance"),
        ):
            result = competitor_analysis.generate_findings(1)

        self.assertEqual(result["generated"], 0)
        self.assertIsNotNone(result["error"])
        self.assertEqual(result["error_code"], "llm_quota_exceeded")


class EvidenceGateTests(unittest.TestCase):
    """The gates decide what the model is allowed to call evidence, so each one
    is tested against the shape of input that motivated it."""

    def test_generic_company_name_yields_no_aliases(self):
        """A competitor named "Stories" matched every article containing the
        word - drag racing, a Philly roundup, a fact check - and scored them at
        full title prominence. A name that is only a common word cannot be
        matched on text alone, so it produces no aliases and therefore no
        evidence."""
        self.assertEqual(competitor_analysis._aliases({"name": "Stories", "domain": "stories.com"}), [])
        self.assertEqual(
            competitor_analysis._aliases({"name": "Café Younes", "domain": "cafeyounes.com"}),
            ["Café Younes", "cafeyounes"],
        )

    def test_boilerplate_pages_are_recognized(self):
        for url, title in [
            ("https://cafeyounes.com/contact", "CONTACT US"),
            ("https://cafeyounes.com/pages/work-with-us", "Work with Us"),
            ("https://cafeyounes.com/x", "Locations & Menus"),
            ("https://cafeyounes.com/franchise", "FRANCHISE New"),
        ]:
            with self.subTest(url=url):
                self.assertTrue(competitor_analysis._is_boilerplate_page(url, title))

    def test_real_content_is_not_boilerplate(self):
        for url, title in [
            ("https://cafeyounes.com/products/copper-rakweh", "Copper Rakweh | Café Younes"),
            ("https://news.example.com/coffee-academy", "Coffee Academy"),
            ("https://waradana.com/best-coffee-houses", "Discover the Best Coffee Houses in Beirut"),
        ]:
            with self.subTest(url=url):
                self.assertFalse(competitor_analysis._is_boilerplate_page(url, title))

    def test_mention_prominence_is_scored_by_where_the_name_appears(self):
        aliases = ["Acme"]
        title_hit = competitor_analysis._mention_profile("Acme raises prices", "", "body", aliases)
        summary_hit = competitor_analysis._mention_profile("Coffee news", "Acme moved", "body", aliases)
        self.assertEqual(title_hit, ("Acme", 1.0))
        self.assertEqual(summary_hit, ("Acme", 0.7))

        # A lone mention buried late in a long roundup: present, but the piece
        # is not about them - this is the case the floor exists to drop.
        buried = "filler " * 400 + "Acme" + " filler" * 400
        _alias, score = competitor_analysis._mention_profile("Market roundup", "", buried, aliases)
        self.assertLess(score, competitor_analysis.MIN_MENTION_SCORE)

        # Repeated through the body, or introduced up front: kept.
        repeated = "filler " * 400 + ("Acme " * 3) + "filler " * 400
        _alias, score = competitor_analysis._mention_profile("Market roundup", "", repeated, aliases)
        self.assertGreaterEqual(score, competitor_analysis.MIN_MENTION_SCORE)

        leading = "Acme " + "filler " * 400
        _alias, score = competitor_analysis._mention_profile("Market roundup", "", leading, aliases)
        self.assertGreaterEqual(score, competitor_analysis.MIN_MENTION_SCORE)

    def test_whole_word_matching_still_holds(self):
        """Substring matching would let "Ford" match "Bradford"."""
        self.assertEqual(
            competitor_analysis._mention_profile("Bradford council news", "", "Bradford", ["Ford"]),
            (None, 0.0),
        )


class ValidateCompetitorArticlesTests(unittest.TestCase):
    def test_prunes_rows_for_articles_outside_the_window(self):
        """A row written by an earlier run against a wider window must not
        survive into a narrower one. Only in-window articles are scanned, and
        `_counts_for`/`_evidence_for` have no date bound, so a leftover 'valid'
        row would keep inflating the card's article_count and could still be
        served as evidence for a period it falls outside."""
        now = datetime.now(timezone.utc)
        in_window = {
            "id": 7,
            "url": "https://news.example.com/acme-pricing",
            "source": "news.example.com",
            "source_url": "https://news.example.com/feed.xml",
            "title": "Acme raises prices",
            "summary": "",
            "text": "Acme " + ("pricing detail " * 100),
            "story_id": 1,
            "published_at": now,
            "created_at": now,
        }
        stale = {**in_window, "id": 9, "story_id": 2,
                 "published_at": now - timedelta(days=200),
                 "created_at": now - timedelta(days=200)}

        cursor = MagicMock()
        transaction = MagicMock()
        transaction.__enter__.return_value = cursor
        transaction.__exit__.return_value = False

        with patch.object(competitor_analysis.db, "fetch_all", return_value=[in_window, stale]), \
             patch.object(competitor_analysis.db, "transaction", return_value=transaction):
            result = competitor_analysis.validate_competitor_articles(
                1, [{"id": 3, "name": "Acme"}], period_days=30
            )

        delete_sql, delete_params = cursor.execute.call_args[0]
        self.assertIn("delete from competitor_articles", delete_sql)
        # Only the in-window article is spared; the 200-day-old one is dropped
        # from the table rather than left behind as a 'valid' row.
        self.assertEqual(delete_params, ([3], [7]))
        self.assertEqual(result["per_competitor"][3]["valid"], 1)

    def test_prune_clears_everything_when_no_articles_are_in_window(self):
        """Zero in-window evidence has to mean zero, not "whatever the last
        run left behind"."""
        cursor = MagicMock()
        transaction = MagicMock()
        transaction.__enter__.return_value = cursor
        transaction.__exit__.return_value = False

        with patch.object(competitor_analysis.db, "fetch_all", return_value=[]), \
             patch.object(competitor_analysis.db, "transaction", return_value=transaction):
            result = competitor_analysis.validate_competitor_articles(
                1, [{"id": 3, "name": "Acme"}], period_days=30
            )

        _sql, delete_params = cursor.execute.call_args[0]
        self.assertEqual(delete_params, ([3], []))
        self.assertEqual(result["per_competitor"][3]["valid"], 0)

    def test_kept_counts_a_multi_competitor_article_once(self):
        """One article valid for two tracked competitors is still one
        analyzed article - `kept`/`kept_article_ids` must be deduplicated by
        article, not summed per-competitor, since `kept` is reported upstream
        as `articles_analyzed` against a per-article `articles_selected` and
        must never exceed it."""
        now = datetime.now(timezone.utc)
        article = {
            "id": 7,
            "url": "https://news.example.com/acme-globex",
            "source": "news.example.com",
            "source_url": "https://news.example.com/feed.xml",
            "title": "Acme and Globex announce merger talks",
            "summary": "",
            "text": "Details " * 100,
            "story_id": 1,
            "published_at": now,
            "created_at": now,
        }

        cursor = MagicMock()
        transaction = MagicMock()
        transaction.__enter__.return_value = cursor
        transaction.__exit__.return_value = False

        with patch.object(competitor_analysis.db, "fetch_all", return_value=[article]), \
             patch.object(competitor_analysis.db, "transaction", return_value=transaction):
            result = competitor_analysis.validate_competitor_articles(
                1, [{"id": 3, "name": "Acme"}, {"id": 4, "name": "Globex"}], period_days=30
            )

        self.assertEqual(result["per_competitor"][3]["valid"], 1)
        self.assertEqual(result["per_competitor"][4]["valid"], 1)
        self.assertEqual(result["kept"], 1)
        self.assertEqual(result["kept_article_ids"], [7])


class EffectiveDateTests(unittest.TestCase):
    """Which timestamp decides whether an article is inside the period."""

    def _row(self, source_url, **dates):
        return {"source_url": source_url, "source": source_url, **dates}

    def test_web_pages_are_dated_by_when_their_body_last_changed(self):
        """Re-scraping upserts on url and leaves created_at at first-seen, so
        dating a competitor's own page that way meant a price change or a new
        location could never re-enter the evidence window."""
        first_seen = datetime(2026, 1, 1, tzinfo=timezone.utc)
        changed = datetime(2026, 8, 14, tzinfo=timezone.utc)
        row = self._row("https://cafeyounes.com", created_at=first_seen,
                        content_changed_at=changed)
        self.assertEqual(competitor_analysis._effective_date(row), changed)

    def test_web_pages_never_seen_changing_fall_back_to_first_seen(self):
        """Rows written before migration 0017 have no change timestamp."""
        first_seen = datetime(2026, 1, 1, tzinfo=timezone.utc)
        row = self._row("https://cafeyounes.com", created_at=first_seen, content_changed_at=None)
        self.assertEqual(competitor_analysis._effective_date(row), first_seen)

    def test_feed_items_still_use_their_real_publish_date(self):
        """A feed item was published once; a later re-crawl is not news, so the
        change timestamp must not override it."""
        published = datetime(2026, 8, 1, tzinfo=timezone.utc)
        row = self._row("https://news.example.com/feed.xml", published_at=published,
                        created_at=datetime(2026, 8, 10, tzinfo=timezone.utc),
                        content_changed_at=datetime(2026, 8, 14, tzinfo=timezone.utc))
        self.assertEqual(competitor_analysis._effective_date(row), published)


class EvidenceSelectionTests(unittest.TestCase):
    """Which rows reach the model. Selection used to be date-only, so the
    match_score validation computes went unused and a competitor's own product
    pages could take every slot."""

    COMPETITOR = {"id": 1, "name": "Cafe Younes", "domain": "cafeyounes.com",
                  "website": "https://cafeyounes.com"}

    def _row(self, row_id, host, score, age_days, title="t"):
        return {
            "id": row_id, "url": f"https://{host}/a{row_id}", "source": host,
            "source_url": f"https://{host}", "title": title, "summary": "s", "text": "b",
            "match_score": score, "story_id": row_id,
            "published_at": datetime.now(timezone.utc) - timedelta(days=age_days),
            "created_at": datetime.now(timezone.utc) - timedelta(days=age_days),
        }

    # Fixtures are sized from the constants, not hardcoded: the card width and
    # its shares are tuning knobs, and a test that pins them to yesterday's
    # numbers starts failing for the wrong reason the moment they move.
    LIMIT = property(lambda self: competitor_analysis.MAX_EVIDENCE_PER_CARD)

    def _own(self, count, host="cafeyounes.com"):
        return [self._row(i, host, 1.0, 0, f"Branded Mug {i}") for i in range(1, count + 1)]

    def _press(self, count, score=0.45, age=5):
        """One row per outlet, so the per-domain cap never limits these."""
        return [self._row(100 + i, f"outlet{i}.com", score, age) for i in range(count)]

    def _catalog(self, count):
        """Own-site rows that live under a /products/ path."""
        return [
            {**self._row(i, "cafeyounes.com", 1.0, 0, f"Branded Mug {i}"),
             "url": f"https://cafeyounes.com/products/mug-{i}"}
            for i in range(1, count + 1)
        ]

    def test_prominence_beats_marginally_fresher_passing_mentions(self):
        """Pure date ordering let a wall of recent 0.2s bury a headline match
        from a couple of days earlier."""
        headline = self._row(1, "news.example.com", 1.0, 3, "Cafe Younes opens roastery")
        passing = [self._row(10 + i, f"blog{i}.example.com", 0.2, 1)
                   for i in range(self.LIMIT + 4)]
        picked = competitor_analysis._select_evidence([*passing, headline], self.COMPETITOR)
        self.assertIn(1, [row["id"] for row in picked])

    def test_own_site_is_held_to_its_reservation_when_press_can_fill(self):
        """Near-identical product pages on the competitor's own shop must not
        crowd out coverage that exists."""
        own = self._own(self.LIMIT)
        press = self._press(self.LIMIT - competitor_analysis.OWN_SITE_SLOTS)
        picked = competitor_analysis._select_evidence([*own, *press], self.COMPETITOR)

        self.assertEqual(len([r for r in picked if r["_own_site"]]),
                         competitor_analysis.OWN_SITE_SLOTS)
        self.assertEqual(len([r for r in picked if not r["_own_site"]]),
                         self.LIMIT - competitor_analysis.OWN_SITE_SLOTS)

    def test_press_coverage_is_never_crowded_out(self):
        """When there is less coverage than the reservation, every piece of it
        still survives - the own-site rows only take what is left over."""
        own = self._own(self.LIMIT)
        press = self._press(2)
        picked = competitor_analysis._select_evidence([*own, *press], self.COMPETITOR)

        self.assertEqual(len([r for r in picked if not r["_own_site"]]), 2)
        self.assertEqual(len(picked), self.LIMIT)

    def test_one_outlet_cannot_dominate_third_party_slots(self):
        flood = [self._row(i, "loud.example.com", 1.0, 0) for i in range(1, self.LIMIT + 1)]
        others = [self._row(50 + i, f"quiet{i}.com", 0.45, 2) for i in range(3)]
        picked = competitor_analysis._select_evidence([*flood, *others], self.COMPETITOR)

        hosts = [row["_host"] for row in picked]
        self.assertLessEqual(hosts.count("loud.example.com"),
                             competitor_analysis.MAX_EVIDENCE_PER_DOMAIN)
        self.assertTrue(any(host.startswith("quiet") for host in hosts))

    def test_unused_reservation_is_given_back(self):
        """A competitor with no press coverage should still get a full card
        from its own site rather than three rows and empty space."""
        picked = competitor_analysis._select_evidence(self._own(self.LIMIT + 4), self.COMPETITOR)
        self.assertEqual(len(picked), self.LIMIT)

    def test_subdomains_of_the_competitor_count_as_its_own_site(self):
        picked = competitor_analysis._select_evidence(
            [self._row(1, "shop.cafeyounes.com", 1.0, 0)], self.COMPETITOR)
        self.assertTrue(picked[0]["_own_site"])

    def test_product_pages_rank_below_real_announcements(self):
        """A shop's catalog is inexhaustible and every entry names the company
        in its own title, so on prominence alone it takes every own-site slot.
        Café Younes filled 7 of 8 slots with mugs and posters."""
        catalog = self._catalog(self.LIMIT)
        announcement = {**self._row(99, "cafeyounes.com", 1.0, 2, "Third Beirut roastery opens"),
                        "url": "https://cafeyounes.com/blog/third-roastery"}
        picked = competitor_analysis._select_evidence([*catalog, announcement], self.COMPETITOR)

        self.assertIn(99, [row["id"] for row in picked])
        self.assertGreater(
            competitor_analysis._evidence_rank(announcement, datetime.now(timezone.utc)),
            competitor_analysis._evidence_rank(catalog[0], datetime.now(timezone.utc)),
        )

    def test_product_pages_are_kept_when_they_are_all_there_is(self):
        """Ranked down, never filtered - what a competitor sells is still real
        competitive information."""
        picked = competitor_analysis._select_evidence(self._catalog(self.LIMIT + 2), self.COMPETITOR)
        self.assertEqual(len(picked), self.LIMIT)

    def test_explicit_aliases_bypass_the_generic_word_guard(self):
        """"Stories" is dropped as an automatic matcher, but a human listing it
        as an alias is a statement that this string identifies this company."""
        self.assertEqual(competitor_analysis._aliases({"name": "Stories", "domain": "stories.com"}), [])
        self.assertEqual(
            competitor_analysis._aliases(
                {"name": "Stories", "domain": "stories.com", "aliases": ["& Other Stories"]}),
            ["& Other Stories"],
        )

    def test_aliases_extend_rather_than_replace_derived_names(self):
        resolved = competitor_analysis._aliases({
            "name": "Café Younes", "domain": "cafeyounes.com",
            "aliases": ["قهوة يونس", "Younes Bros", "cafeyounes"],
        })
        self.assertIn("Café Younes", resolved)
        self.assertIn("قهوة يونس", resolved)
        self.assertIn("Younes Bros", resolved)
        # Already derived from the domain - not duplicated.
        self.assertEqual(resolved.count("cafeyounes"), 1)

    def test_selection_is_presented_newest_first(self):
        rows = [self._row(1, "a.com", 1.0, 9), self._row(2, "b.com", 1.0, 1),
                self._row(3, "c.com", 1.0, 5)]
        picked = competitor_analysis._select_evidence(rows, self.COMPETITOR)
        self.assertEqual([row["id"] for row in picked], [2, 3, 1])


class AnalysisJobTests(unittest.TestCase):
    """Analysis runs as a background job against a persisted run row now, so
    its terminal state is the only thing the user ever sees - every path has
    to reach one that carries the reason. Run tracking itself
    (analysis_runs_store) is mocked throughout - what's under test is
    run_analysis_job's orchestration, not Postgres."""

    def _run(self, project_id, scope="pending", document_ids=None, resolved=(1, 2),
             documents=(), article_doc_map=None, **generate_kwargs):
        self.logs = []
        log = lambda message, code=None, params=None: self.logs.append((message, code, params))  # noqa: E731
        with patch.object(analysis_runs_store, "mark_running") as mark_running, \
             patch.object(analysis_runs_store, "is_cancelled", return_value=False), \
             patch.object(analysis_runs_store, "resolve_scope", return_value=list(resolved)) as resolve, \
             patch.object(analysis_runs_store, "logger", return_value=log), \
             patch.object(analysis_runs_store, "mark_success") as mark_success, \
             patch.object(analysis_runs_store, "mark_failed") as mark_failed, \
             patch.object(analysis_runs_store, "record_covered_documents") as record_covered, \
             patch.object(analysis_runs_store, "documents_with_scope", return_value=list(documents)), \
             patch.object(competitor_analysis, "extract_frequent_ideas_for_documents") as extract_ideas, \
             patch.object(competitor_analysis, "_regenerate_idea_comparisons") as regenerate_ideas, \
             patch.object(competitor_analysis, "update_pipeline_run") as update_pipeline_run, \
             patch.object(competitor_analysis, "upsert_pipeline_run_document_stats") as upsert_stats, \
             patch.object(competitor_analysis, "_document_article_ids",
                           return_value=article_doc_map or {}) as doc_article_ids, \
             patch.object(competitor_analysis, "generate_findings", **generate_kwargs) as generate:
            competitor_analysis.run_analysis_job(99, project_id, scope, document_ids)
        return {
            "mark_running": mark_running, "resolve_scope": resolve, "mark_success": mark_success,
            "mark_failed": mark_failed, "record_covered_documents": record_covered, "generate": generate,
            "extract_ideas": extract_ideas, "regenerate_ideas": regenerate_ideas,
            "update_pipeline_run": update_pipeline_run, "upsert_stats": upsert_stats,
            "document_article_ids": doc_article_ids,
        }

    def test_successful_job_resolves_scope_and_records_covered_documents(self):
        calls = self._run(11, return_value={
            "generated": 2, "skipped": [], "validation": {"scanned": 5}, "error": None,
        })
        calls["mark_running"].assert_called_once_with(99)
        # generate_findings must be handed the resolved document ids, the run
        # id to stamp on every card, and a real logger - that callback is the
        # only reason the user sees anything before the run ends.
        self.assertEqual(calls["generate"].call_args.kwargs["document_ids"], [1, 2])
        self.assertEqual(calls["generate"].call_args.kwargs["analysis_run_id"], 99)
        self.assertTrue(callable(calls["generate"].call_args.kwargs["log"]))
        calls["record_covered_documents"].assert_called_once_with(99, [1, 2])
        calls["mark_success"].assert_called_once_with(99, 2, [], {"scanned": 5})
        calls["mark_failed"].assert_not_called()
        # Idea-comparison support: extraction runs over the resolved scope
        # before findings generation, and comparisons only regenerate once
        # the run actually succeeds.
        calls["extract_ideas"].assert_called_once_with(11, [1, 2], log=calls["generate"].call_args.kwargs["log"])
        calls["regenerate_ideas"].assert_called_once_with(11)
        # The dashboard renders progress lines from code + params in the UI's
        # language; the English message rides along as the fallback.
        self.assertIn(("Scope: 2 documents.", "scope_documents", {"count": 2}), self.logs)

    def test_per_document_stats_are_reconciled_after_validation_not_frozen_pre_analysis(self):
        """The initial per-document upsert (written before generate_findings
        runs) is a placeholder claiming every approved article will be
        analyzed. Once validation actually runs, document 1's two approved
        articles should be reported as 1 analyzed (only one was kept as
        evidence), not 2 - otherwise the per-document breakdown permanently
        disagrees with the real outcome."""
        documents = [
            {"id": 1, "original_filename": "doc-1.pdf", "approved_article_count": 2},
            {"id": 2, "original_filename": "doc-2.pdf", "approved_article_count": 1},
        ]
        calls = self._run(
            11, documents=documents,
            article_doc_map={1: {101, 102}, 2: {201}},
            return_value={
                "generated": 2, "skipped": [], "error": None,
                "validation": {"scanned": 3, "kept": 2, "kept_article_ids": [101, 201]},
            },
        )
        calls["mark_failed"].assert_not_called()
        final_stats = calls["upsert_stats"].call_args.args[1]
        self.assertEqual(final_stats["doc-1.pdf"]["selected"], 2)
        self.assertEqual(final_stats["doc-1.pdf"]["analyzed"], 1)
        self.assertEqual(final_stats["doc-2.pdf"]["selected"], 1)
        self.assertEqual(final_stats["doc-2.pdf"]["analyzed"], 1)

    def test_provider_failure_is_a_failed_run_not_zero_reports(self):
        """Same distinction generate_findings itself draws: a quota/outage error
        must not surface as "nothing needed reporting"."""
        calls = self._run(12, return_value={
            "generated": 0, "skipped": [], "validation": {},
            "error": "Insufficient balance", "error_code": "llm_quota_exceeded",
        })
        # Stored as a message the dashboard words; with no coded twin from
        # generate_findings, its English text rides along as the detail.
        calls["mark_failed"].assert_called_once_with(
            99, '{"code": "error_detail", "params": {"detail": "Insufficient balance"}}', 0, [], {})
        calls["mark_success"].assert_not_called()
        # A failed run's evidence is not durable coverage - nothing should be
        # recorded as analyzed.
        calls["record_covered_documents"].assert_not_called()
        calls["regenerate_ideas"].assert_not_called()

    def test_unexpected_exception_becomes_a_failed_run_with_a_reason(self):
        """The job runs after the response is sent, so an exception raised here
        would otherwise reach nothing but the server log."""
        calls = self._run(13, side_effect=RuntimeError("analysis exploded"))
        error = calls["mark_failed"].call_args[0][1]
        self.assertIn("analysis exploded", error)

    def test_empty_scope_fails_without_calling_generate_findings(self):
        """"Documents not yet analyzed" resolving to nothing (everything was
        already covered by a prior run) is a real, actionable outcome - not a
        reason to run generate_findings over zero evidence."""
        calls = self._run(14, resolved=())
        calls["generate"].assert_not_called()
        calls["mark_failed"].assert_called_once()
        calls["mark_success"].assert_not_called()
        self.assertEqual([code for _message, code, _params in self.logs], ["scope_empty_pending"])


class AnalysisLogEntryTests(unittest.TestCase):
    def test_append_log_stores_code_and_params_alongside_the_message(self):
        with patch.object(analysis_runs_store.db, "execute") as execute:
            analysis_runs_store.logger(5)("Kept 3 article(s) as evidence.", "kept_evidence", {"count": 3})
        entry = execute.call_args[0][1][0].obj[0]
        self.assertEqual(entry["message"], "Kept 3 article(s) as evidence.")
        self.assertEqual(entry["code"], "kept_evidence")
        self.assertEqual(entry["params"], {"count": 3})

    def test_append_log_without_a_code_stays_message_only(self):
        with patch.object(analysis_runs_store.db, "execute") as execute:
            analysis_runs_store.logger(5)("Plain line.")
        entry = execute.call_args[0][1][0].obj[0]
        self.assertEqual(set(entry), {"ts", "message"})

    def test_generate_findings_logs_codes_for_each_step(self):
        """Every line the UI shows during a run has a code, so none of them is
        stuck in English when the dashboard is in Arabic."""
        competitor = {"id": 1, "project_id": 1, "name": "Them"}
        validation = {
            "scanned": 5, "linked": 1,
            "per_competitor": {1: {"valid": 1, "rejected": 0, "stories": 4}},
            "rejection_reasons": {}, "period_days": 30,
        }
        logs = []
        with patch(
            "services.competitors.business_profile_store.get_profile", return_value={"name": "Us"}
        ), patch(
            "services.competitors.competitors_store.list_competitors", return_value=[competitor]
        ), patch.object(
            competitor_analysis, "validate_competitor_articles", return_value=validation
        ), patch.object(
            competitor_analysis, "generate_finding",
            return_value={"impact_level": "high", "headline": "Opens a roastery"},
        ), patch.object(competitor_analysis.db, "execute"):
            competitor_analysis.generate_findings(
                1, log=lambda message, code=None, params=None: logs.append((code, params)),
            )

        self.assertEqual(logs, [
            ("analyzing_competitors", {"count": 1}),
            ("writing_report", {"name": "Them", "count": 4}),
            ("finding_generated", {"name": "Them", "impact": "high", "headline": "Opens a roastery"}),
            ("done", {"generated": 1, "skipped": 0}),
        ])


if __name__ == "__main__":
    unittest.main()
