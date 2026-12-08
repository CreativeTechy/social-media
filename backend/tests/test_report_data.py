"""services/reports/report_data.py: the single snapshot the Export Summary
PDF and its "variation from last run" section are both built from."""

import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from services.reports import report_data


def _row(id_, status="success", sentiment="positive", relevance=None, published=None, summary="s"):
    return {
        "id": id_, "analysis_status": status, "sentiment": sentiment,
        "relevance_score": relevance, "published": published, "created_at": published,
        "title": f"Article {id_}", "summary": summary, "source": "doc.pdf", "url": f"https://x/{id_}",
        "topics": [], "key_points": [], "insight_json": {},
    }


class StatusCountsTests(unittest.TestCase):
    def test_counts_every_status_bucket(self):
        rows = [_row(1, "success"), _row(2, "pending"), _row(3, "processing"), _row(4, "failed"), _row(5, "partial")]
        counts = report_data._status_counts(rows)
        self.assertEqual(counts, {"total": 5, "analyzed": 1, "pending": 1, "processing": 1, "failed": 1, "partial": 1})

    def test_empty_scope(self):
        self.assertEqual(report_data._status_counts([]), {"total": 0, "analyzed": 0, "pending": 0, "processing": 0, "failed": 0, "partial": 0})


class SentimentBreakdownTests(unittest.TestCase):
    def test_percentages_and_net_sentiment_over_successful_rows_only(self):
        """Caller contract: only ever pass analysis_status=='success' rows -
        this only asserts the arithmetic, the exclusion itself is asserted in
        BuildReportDataTests below."""
        rows = [_row(1, sentiment="positive"), _row(2, sentiment="positive"), _row(3, sentiment="negative"), _row(4, sentiment="neutral")]
        breakdown = report_data._sentiment_breakdown(rows)
        self.assertEqual(breakdown["positive"], {"count": 2, "pct": 50.0})
        self.assertEqual(breakdown["negative"], {"count": 1, "pct": 25.0})
        self.assertEqual(breakdown["neutral"], {"count": 1, "pct": 25.0})
        self.assertEqual(breakdown["mixed"], {"count": 0, "pct": 0.0})
        self.assertEqual(breakdown["analyzed_total"], 4)
        self.assertEqual(breakdown["net_sentiment"], 25)  # (2-1)/4 * 100

    def test_market_reports_are_left_out_of_the_shares_and_counted(self):
        """SENTIMENT_MARKET_REPORTS=exclude (the default): the shares are over
        the non-market articles (`sentiment_total`), `analyzed_total` keeps
        every analyzed article, and the left-out reports are counted."""
        market = {**_row(5, sentiment="neutral"), "insight_json": {"market_report": True}}
        rows = [_row(1, sentiment="positive"), _row(2, sentiment="negative"), market]
        breakdown = report_data._sentiment_breakdown(rows)
        self.assertEqual(breakdown["positive"], {"count": 1, "pct": 50.0})
        self.assertEqual(breakdown["neutral"], {"count": 0, "pct": 0.0})
        self.assertEqual(breakdown["sentiment_total"], 2)
        self.assertEqual(breakdown["analyzed_total"], 3)
        self.assertEqual(breakdown["market_reports"], 1)

    def test_market_reports_count_under_their_label_when_included(self):
        import config

        market = {**_row(5, sentiment="neutral"), "insight_json": {"market_report": True}}
        rows = [_row(1, sentiment="positive"), market]
        with patch.object(config, "SENTIMENT_MARKET_REPORTS", "include"):
            breakdown = report_data._sentiment_breakdown(rows)
        self.assertEqual(breakdown["neutral"], {"count": 1, "pct": 50.0})
        self.assertEqual((breakdown["sentiment_total"], breakdown["analyzed_total"], breakdown["market_reports"]), (2, 2, 0))

    def test_no_analyzed_rows_is_all_zero_not_a_division_error(self):
        breakdown = report_data._sentiment_breakdown([])
        self.assertEqual(breakdown["analyzed_total"], 0)
        self.assertEqual(breakdown["positive"], {"count": 0, "pct": 0.0})
        self.assertEqual(breakdown["net_sentiment"], 0)


class TopArticlesTests(unittest.TestCase):
    def test_ranks_by_relevance_score_descending(self):
        rows = [_row(1, relevance=0.2), _row(2, relevance=0.9), _row(3, relevance=0.5)]
        top, fallback = report_data._top_articles(rows, limit=10)
        self.assertEqual([a["article_id"] for a in top], [2, 3, 1])
        self.assertFalse(fallback)
        self.assertTrue(all(a["ranking_method"] == "relevance_score" for a in top))

    def test_deterministic_tie_break_by_published_then_id(self):
        older = datetime(2026, 1, 1, tzinfo=timezone.utc)
        newer = datetime(2026, 2, 1, tzinfo=timezone.utc)
        rows = [
            _row(1, relevance=0.5, published=older),
            _row(2, relevance=0.5, published=newer),
            _row(3, relevance=0.5, published=newer),
        ]
        top, _ = report_data._top_articles(rows, limit=10)
        # Same score -> newer published wins; same score+date -> higher id wins.
        self.assertEqual([a["article_id"] for a in top], [3, 2, 1])

    def test_falls_back_to_recency_when_every_score_is_missing(self):
        older = datetime(2026, 1, 1, tzinfo=timezone.utc)
        newer = datetime(2026, 2, 1, tzinfo=timezone.utc)
        rows = [_row(1, relevance=None, published=older), _row(2, relevance=None, published=newer)]
        top, fallback = report_data._top_articles(rows, limit=10)
        self.assertTrue(fallback)
        self.assertEqual([a["article_id"] for a in top], [2, 1])
        self.assertTrue(all(a["ranking_method"] == "fallback_recency" for a in top))

    def test_partial_scores_do_not_trigger_the_fallback(self):
        """Only a *complete* absence of relevance_score across every
        candidate means "this project's pipeline never populated it" -
        one article missing a score just ranks last among real scores."""
        rows = [_row(1, relevance=0.8), _row(2, relevance=None)]
        top, fallback = report_data._top_articles(rows, limit=10)
        self.assertFalse(fallback)
        self.assertEqual([a["article_id"] for a in top], [1, 2])

    def test_returns_fewer_than_the_limit_when_fewer_eligible_articles_exist(self):
        rows = [_row(1, relevance=0.5), _row(2, relevance=0.6)]
        top, _ = report_data._top_articles(rows, limit=10)
        self.assertEqual(len(top), 2)

    def test_empty_scope_returns_empty_without_fallback_flag(self):
        top, fallback = report_data._top_articles([], limit=10)
        self.assertEqual(top, [])
        self.assertFalse(fallback)

    def test_limit_is_respected(self):
        rows = [_row(i, relevance=float(i)) for i in range(15)]
        top, _ = report_data._top_articles(rows, limit=10)
        self.assertEqual(len(top), 10)
        self.assertEqual(top[0]["article_id"], 14)

    def test_published_at_is_the_article_date_isoformat(self):
        published = datetime(2026, 2, 1, tzinfo=timezone.utc)
        rows = [_row(1, relevance=0.5, published=published)]
        top, _ = report_data._top_articles(rows, limit=10)
        self.assertEqual(top[0]["published_at"], published.isoformat())

    def test_published_at_is_none_without_a_date(self):
        rows = [_row(1, relevance=0.5, published=None)]
        top, _ = report_data._top_articles(rows, limit=10)
        self.assertIsNone(top[0]["published_at"])


class SourceArticlesTests(unittest.TestCase):
    def test_lists_every_row_by_id_with_title_summary_and_real_published_date(self):
        published = datetime(2026, 2, 1, tzinfo=timezone.utc)
        undated = {**_row(2, status="failed"), "created_at": published}
        rows = [undated, _row(1, published=published, summary="body")]
        listed = report_data._source_articles(rows)
        self.assertEqual([item["id"] for item in listed], [1, 2])
        self.assertEqual(listed[0]["title"], "Article 1")
        self.assertEqual(listed[0]["short_summary"], "body")
        self.assertEqual(listed[0]["published_at"], published.isoformat())
        # created_at is an upload time, not a publication date.
        self.assertIsNone(listed[1]["published_at"])


class SourceLabelTests(unittest.TestCase):
    def test_prefers_the_real_url_host_over_the_upload_filename(self):
        self.assertEqual(
            report_data._source_label({"source": "articles.json", "url": "https://www.elsewhere.com/a"}),
            "elsewhere.com",
        )

    def test_prefers_the_records_publisher(self):
        row = {
            "source": "articles.json", "url": "https://www.reuters.com/a",
            "source_provenance": {"publisher": "Reuters", "original_url": "https://www.reuters.com/a"},
        }
        self.assertEqual(report_data._source_label(row), "Reuters")

    def test_skips_a_publisher_that_is_itself_a_filename(self):
        row = {
            "source": "articles.json", "url": "https://bbc.com/a",
            "source_provenance": {"publisher": "old-export.jsonl"},
        }
        self.assertEqual(report_data._source_label(row), "bbc.com")

    def test_uses_original_url_when_the_article_url_is_synthetic(self):
        row = {
            "source": "scan.pdf", "url": "document://project-document/3/article/4",
            "source_url": "document://project-document/3",
            "source_provenance": {"original_url": "https://www.aljazeera.net/news/1"},
        }
        self.assertEqual(report_data._source_label(row), "aljazeera.net")

    def test_uses_the_records_collection_source_url(self):
        # A JSON record whose only link was `source_url`: records.py stores it
        # as collection_source_url and the article's url stays synthetic.
        row = {
            "source": "latest-news.json", "url": "document://project-document/1/article/9",
            "source_url": "document://project-document/1",
            "source_provenance": {"collection_source_url": "https://www.reuters.com/world/a1"},
        }
        self.assertEqual(report_data._source_label(row), "reuters.com")

    def test_falls_back_to_the_document_filename(self):
        row = {"source": "report.pdf", "url": "document://project-document/3/article/4",
               "source_url": "document://project-document/3"}
        self.assertEqual(report_data._source_label(row), "report.pdf")

    def test_falls_back_to_url_host_without_a_document(self):
        self.assertEqual(report_data._source_label({"source": "", "url": "https://www.example.com/a", "source_url": ""}), "example.com")

    def test_ignores_the_synthetic_document_url_scheme(self):
        self.assertEqual(
            report_data._source_label({"source": "", "url": "document://project-document/9", "source_url": ""}),
            "Unknown source",
        )


class ExecutiveSummaryFreshnessTests(unittest.TestCase):
    def test_uncached_result_is_never_considered_stale(self):
        self.assertFalse(report_data._stale_executive_summary({"cached": False, "generated_at": None}, []))
        self.assertFalse(report_data._stale_executive_summary(None, []))

    def test_missing_generated_at_on_a_cached_row_is_treated_as_stale(self):
        self.assertTrue(report_data._stale_executive_summary({"cached": True, "generated_at": None}, [_row(1)]))

    def test_stale_when_an_article_was_analyzed_after_the_cache_was_written(self):
        cached = {"cached": True, "generated_at": "2026-03-01T00:00:00+00:00"}
        rows = [_row(1, published=datetime(2026, 3, 2, tzinfo=timezone.utc))]
        self.assertTrue(report_data._stale_executive_summary(cached, rows))

    def test_fresh_when_nothing_in_scope_postdates_the_cache(self):
        cached = {"cached": True, "generated_at": "2026-03-05T00:00:00+00:00"}
        rows = [_row(1, published=datetime(2026, 3, 1, tzinfo=timezone.utc))]
        self.assertFalse(report_data._stale_executive_summary(cached, rows))


class _NoDbLookups(unittest.TestCase):
    """build_report_data's trust-tier and idea-comparison lookups hit the
    database; the build tests below are about counts/summary wiring, so
    stub both out (they have their own tests further down)."""

    def setUp(self):
        for name, value in (
            ("_source_tiers", {}),
            ("_idea_comparisons", {"items": [], "error": None, "project_wide": True}),
            ("translate_texts", {}),
        ):
            patcher = patch.object(report_data, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        names = patch.object(
            report_data, "localize_project_names",
            side_effect=lambda projects, locale=None: [{**p, "display_name": p.get("name")} for p in projects],
        )
        names.start()
        self.addCleanup(names.stop)


class BuildReportDataTests(_NoDbLookups):
    """Wires the pieces together for the period-scope path; run-scope is
    exercised in test_yesterday_comparison.py's scope-anchoring tests."""

    def test_sentiment_excludes_pending_and_failed_placeholder_rows(self):
        project = {"id": 1, "name": "Acme"}
        rows = [
            _row(1, status="success", sentiment="positive"),
            _row(2, status="pending", sentiment="neutral"),  # DEFAULT_ENRICHMENT placeholder
            _row(3, status="failed", sentiment="neutral"),
        ]
        with patch.object(report_data, "_fetch_period_rows", return_value=rows), \
             patch.object(report_data, "generate_trend_summary", return_value={"summary": "ok", "cached": False}):
            data = report_data.build_report_data(project, period="all", run=None)

        self.assertEqual(data["counts"], {"total": 3, "analyzed": 1, "pending": 1, "processing": 0, "failed": 1, "partial": 0})
        self.assertEqual(data["sentiment"]["analyzed_total"], 1)
        self.assertEqual(data["sentiment"]["positive"]["count"], 1)

    def test_fewer_than_ten_analyzed_articles_yields_a_shorter_top_list(self):
        project = {"id": 1, "name": "Acme"}
        rows = [_row(i, status="success", relevance=float(i)) for i in range(3)]
        with patch.object(report_data, "_fetch_period_rows", return_value=rows), \
             patch.object(report_data, "generate_trend_summary", return_value={"summary": "ok", "cached": False}):
            data = report_data.build_report_data(project, period="all", run=None)
        self.assertEqual(len(data["top_articles"]), 3)

    def test_arabic_report_lists_source_articles_in_arabic(self):
        project = {"id": 1, "name": "Acme"}
        untitled = {**_row(2, status="pending"), "title": "", "summary": "Only a summary"}
        rows = [_row(1, status="pending"), untitled]
        translations = {"Article 1": "المقالة 1", "Only a summary": "ملخص فقط"}
        with patch.object(report_data, "_fetch_period_rows", return_value=rows),              patch.object(report_data, "generate_trend_summary", return_value={"summary": "ok", "cached": False}),              patch.object(report_data, "translate_texts", return_value=translations) as translate:
            data = report_data.build_report_data(project, period="all", run=None, locale="ar")
        listed = {item["id"]: item for item in data["source_articles"]}
        self.assertEqual(listed[1]["title"], "المقالة 1")
        self.assertEqual(listed[2]["short_summary"], "ملخص فقط")
        self.assertEqual(sorted(translate.call_args.args[0]), ["Article 1", "Only a summary"])

    def test_source_articles_are_not_translated_when_the_list_is_not_exported(self):
        project = {"id": 1, "name": "Acme"}
        rows = [_row(1, status="pending")]
        with patch.object(report_data, "_fetch_period_rows", return_value=rows),              patch.object(report_data, "generate_trend_summary", return_value={"summary": "ok", "cached": False}),              patch.object(report_data, "translate_texts", return_value={"Article 1": "المقالة 1"}) as translate:
            data = report_data.build_report_data(
                project, period="all", run=None, locale="ar", localize_source_articles=False,
            )
        translate.assert_not_called()
        self.assertEqual(data["source_articles"][0]["title"], "Article 1")

    def test_reports_each_stage_it_reaches(self):
        project = {"id": 1, "name": "Acme"}
        stages = []
        with patch.object(report_data, "_fetch_period_rows", return_value=[_row(1)]), \
             patch.object(report_data, "generate_trend_summary", return_value={"summary": "ok", "cached": False}):
            report_data.build_report_data(
                project, period="all", run=None, progress=lambda stage, done, total: stages.append(stage),
            )
        self.assertEqual(stages, ["collecting", "executive_summary", "idea_comparisons"])

    def test_regenerates_the_executive_summary_when_stale(self):
        project = {"id": 1, "name": "Acme"}
        rows = [_row(1, status="success", published=datetime(2026, 3, 5, tzinfo=timezone.utc))]
        stale_cache = {"summary": "old", "cached": True, "generated_at": "2026-01-01T00:00:00+00:00"}
        fresh_cache = {"summary": "new", "cached": False}
        with patch.object(report_data, "_fetch_period_rows", return_value=rows), \
             patch.object(report_data, "generate_trend_summary", side_effect=[stale_cache, fresh_cache]) as gen:
            data = report_data.build_report_data(project, period="all", run=None)
        self.assertEqual(data["executive_summary"]["text"], "new")
        self.assertEqual(gen.call_count, 2)
        self.assertTrue(gen.call_args_list[1].kwargs.get("force"))

    def _top_article_build(self, locale, translations):
        project = {"id": 1, "name": "Acme"}
        rows = [_row(1, relevance=0.9, summary="Body one"), _row(2, relevance=0.5, summary="Body two")]
        with patch.object(report_data, "_fetch_period_rows", return_value=rows),              patch.object(report_data, "generate_trend_summary", return_value={"summary": "s", "cached": True}),              patch.object(report_data, "translate_texts", return_value=translations) as tr:
            data = report_data.build_report_data(project, period="all", run=None, locale=locale)
        return data, tr

    def test_arabic_export_translates_top_article_title_and_summary(self):
        data, tr = self._top_article_build("ar", {"Article 1": "مقال 1", "Body one": "نص 1"})
        first, second = data["top_articles"]
        self.assertEqual((first["title"], first["short_summary"]), ("مقال 1", "نص 1"))
        # A string missing from the result keeps its original text.
        self.assertEqual((second["title"], second["short_summary"]), ("Article 2", "Body two"))
        self.assertEqual(tr.call_args.kwargs["locale"], "ar")

    def test_default_locale_export_does_not_translate_top_articles(self):
        data, tr = self._top_article_build(report_data.config.DEFAULT_LOCALE, {"Article 1": "x"})
        self.assertEqual(data["top_articles"][0]["title"], "Article 1")
        tr.assert_not_called()

    def _idea_comparison_build(self, locale, translations):
        project = {"id": 1, "name": "Acme"}
        section = {"items": [{
            "idea": "Fuel price", "type": "numeric", "diverges": True, "summary": "Sources disagree on the price.",
            "claims": [
                {"source": "a.com", "claim": "2 dollars", "title": "Prices rise", "article_id": 1},
                {"source": "b.com", "claim": None, "title": "(untitled)", "article_id": 2},
            ],
        }], "error": None, "project_wide": True}
        with patch.object(report_data, "_fetch_period_rows", return_value=[]), \
             patch.object(report_data, "generate_trend_summary", return_value={"summary": "s", "cached": True}), \
             patch.object(report_data, "_idea_comparisons", return_value=section), \
             patch.object(report_data, "translate_texts", return_value=translations) as tr:
            data = report_data.build_report_data(project, period="all", run=None, locale=locale)
        return data["idea_comparisons"]["items"][0], tr

    def test_arabic_export_translates_idea_comparisons(self):
        item, tr = self._idea_comparison_build("ar", {
            "Fuel price": "سعر الوقود", "Sources disagree on the price.": "المصادر تختلف على السعر.",
            "2 dollars": "دولاران", "Prices rise": "ارتفاع الأسعار",
        })
        self.assertEqual((item["idea"], item["summary"]), ("سعر الوقود", "المصادر تختلف على السعر."))
        first, second = item["claims"]
        self.assertEqual((first["claim"], first["title"]), ("دولاران", "ارتفاع الأسعار"))
        self.assertEqual((second["claim"], second["title"]), (None, "(untitled)"))
        sent = [t for t in tr.call_args.args[0] if t]
        self.assertNotIn("(untitled)", sent)
        self.assertEqual(tr.call_args.kwargs["locale"], "ar")

    def test_default_locale_export_does_not_translate_idea_comparisons(self):
        item, tr = self._idea_comparison_build(report_data.config.DEFAULT_LOCALE, {"Fuel price": "x"})
        self.assertEqual(item["idea"], "Fuel price")
        tr.assert_not_called()

    def test_requests_the_executive_summary_in_the_export_locale(self):
        project = {"id": 1, "name": "Acme"}
        with patch.object(report_data, "_fetch_period_rows", return_value=[]), \
             patch.object(report_data, "generate_trend_summary", return_value={"summary": "ملخص", "cached": True}) as gen:
            data = report_data.build_report_data(project, period="30d", run=None, locale="ar")

        self.assertEqual(data["executive_summary"]["text"], "ملخص")
        self.assertEqual(gen.call_args.kwargs["locale"], "ar")

    def test_arabic_export_regenerates_a_stale_canonical_summary_before_localizing(self):
        """A localized result's cached/generated_at describe the translation,
        not the canonical summary it came from - so staleness has to be
        judged on the canonical summary, or a fresh translation of an
        out-of-date paragraph would skip the refresh."""
        project = {"id": 1, "name": "Acme"}
        rows = [_row(1, status="success", published=datetime(2026, 3, 5, tzinfo=timezone.utc))]
        stale_canonical = {"summary": "old", "cached": True, "generated_at": "2026-01-01T00:00:00+00:00"}
        fresh_canonical = {"summary": "new", "cached": False}
        localized = {"summary": "جديد", "cached": False, "locale": "ar"}
        with patch.object(report_data, "_fetch_period_rows", return_value=rows), \
             patch.object(report_data, "generate_trend_summary",
                          side_effect=[stale_canonical, fresh_canonical, localized]) as gen:
            data = report_data.build_report_data(project, period="all", run=None, locale="ar")

        self.assertEqual(data["executive_summary"]["text"], "جديد")
        self.assertEqual(data["executive_summary"]["locale"], "ar")
        self.assertEqual(gen.call_count, 3)
        first, refresh, localize = gen.call_args_list
        self.assertNotEqual(first.kwargs.get("locale"), "ar")
        self.assertTrue(refresh.kwargs.get("force"))
        self.assertNotEqual(refresh.kwargs.get("locale"), "ar")
        self.assertEqual(localize.kwargs.get("locale"), "ar")
        self.assertFalse(localize.kwargs.get("force"))

    def test_arabic_export_ignores_a_localized_timestamp_newer_than_the_stale_canonical(self):
        project = {"id": 1, "name": "Acme"}
        rows = [_row(1, status="success", published=datetime(2026, 3, 5, tzinfo=timezone.utc))]
        stale_canonical = {"summary": "old", "cached": True, "generated_at": "2026-01-01T00:00:00+00:00"}
        fresh_canonical = {"summary": "new", "cached": False}
        localized = {"summary": "جديد", "cached": True, "generated_at": "2026-04-01T00:00:00+00:00", "locale": "ar"}
        with patch.object(report_data, "_fetch_period_rows", return_value=rows), \
             patch.object(report_data, "generate_trend_summary",
                          side_effect=[stale_canonical, fresh_canonical, localized]) as gen:
            data = report_data.build_report_data(project, period="all", run=None, locale="ar")

        self.assertEqual(data["executive_summary"]["text"], "جديد")
        self.assertTrue(gen.call_args_list[1].kwargs.get("force"))

    def test_arabic_export_falls_back_to_the_canonical_summary_when_localizing_fails(self):
        project = {"id": 1, "name": "Acme"}
        canonical = {"summary": "current", "cached": False}
        failed = {"summary": None, "cached": False, "error": "LLM down", "error_code": "llm_connection_error"}
        with patch.object(report_data, "_fetch_period_rows", return_value=[]), \
             patch.object(report_data, "generate_trend_summary", side_effect=[canonical, failed]):
            data = report_data.build_report_data(project, period="30d", run=None, locale="ar")

        self.assertEqual(data["executive_summary"]["text"], "current")
        self.assertTrue(data["executive_summary"]["locale_fallback"])
        self.assertIsNone(data["executive_summary"]["error"])

    def test_english_export_never_requests_a_localized_summary(self):
        project = {"id": 1, "name": "Acme"}
        with patch.object(report_data, "_fetch_period_rows", return_value=[]), \
             patch.object(report_data, "generate_trend_summary", return_value={"summary": "ok", "cached": False}) as gen:
            report_data.build_report_data(project, period="30d", run=None, locale="en")

        self.assertEqual(gen.call_count, 1)


class ExecutiveSummaryLlmFailureTests(_NoDbLookups):
    """generate_trend_summary() calls the configured LLM with no internal
    error handling of its own - build_report_data() must not let that
    failure escape and take down the whole PDF export the way an unguarded
    call used to (main.py's /trend-summary route already handles this exact
    failure for the on-screen summary; this mirrors it)."""

    def test_llm_failure_degrades_the_executive_summary_instead_of_raising(self):
        from llm_client import LLMError
        project = {"id": 1, "name": "Acme"}
        rows = [_row(1, status="success", published=datetime(2026, 3, 5, tzinfo=timezone.utc))]
        with patch.object(report_data, "_fetch_period_rows", return_value=rows), \
             patch.object(report_data, "generate_trend_summary",
                          side_effect=LLMError("down", code="llm_connection_error")):
            data = report_data.build_report_data(project, period="all", run=None)
        self.assertIsNone(data["executive_summary"]["text"])
        self.assertIsNotNone(data["executive_summary"]["error"])
        # The rest of the report must still be fully built despite the LLM outage.
        self.assertEqual(data["counts"]["total"], 1)
        self.assertEqual(data["sentiment"]["analyzed_total"], 1)

    def test_unexpected_exception_also_degrades_instead_of_raising(self):
        project = {"id": 1, "name": "Acme"}
        rows = [_row(1, status="success", published=datetime(2026, 3, 5, tzinfo=timezone.utc))]
        with patch.object(report_data, "_fetch_period_rows", return_value=rows), \
             patch.object(report_data, "generate_trend_summary", side_effect=RuntimeError("boom")):
            data = report_data.build_report_data(project, period="all", run=None)
        self.assertIsNone(data["executive_summary"]["text"])
        self.assertEqual(data["executive_summary"]["error"], "Something went wrong while generating the executive summary.")

    def test_forced_refresh_failure_keeps_the_stale_but_real_summary(self):
        """A stale-but-real paragraph is still more useful than none at all -
        don't discard it just because the forced refresh itself hit the same
        outage that made it stale-worth-refreshing in the first place."""
        from llm_client import LLMError
        project = {"id": 1, "name": "Acme"}
        rows = [_row(1, status="success", published=datetime(2026, 3, 5, tzinfo=timezone.utc))]
        stale_cache = {"summary": "old but real", "cached": True, "generated_at": "2026-01-01T00:00:00+00:00"}
        with patch.object(report_data, "_fetch_period_rows", return_value=rows), \
             patch.object(report_data, "generate_trend_summary",
                          side_effect=[stale_cache, LLMError("down", code="llm_connection_error")]):
            data = report_data.build_report_data(project, period="all", run=None)
        self.assertEqual(data["executive_summary"]["text"], "old but real")


class SourceTiersTests(unittest.TestCase):
    def test_resolves_one_tier_per_article_via_the_sources_tab_grouping_key(self):
        rows = [
            {"id": 1, "url": "https://www.bbc.co.uk/a", "source": None, "source_url": None},
            {"id": 2, "url": "https://www.bbc.co.uk/b", "source": None, "source_url": None},
            {"id": 3, "url": "document://project-document/7/article/9", "source": "file.pdf",
             "source_url": "document://project-document/7"},
        ]
        resolved = {
            "real:www.bbc.co.uk": {"tier": "trusted", "reason": "secret engagement note", "is_default": False},
            "document:document://project-document/7": {"tier": "unknown", "is_default": True},
        }
        with patch.object(report_data.source_trust, "resolve_many", return_value=resolved) as resolve:
            tiers = report_data._source_tiers(5, rows)
        # Grouped once per source, not once per article.
        self.assertEqual(len(resolve.call_args.args[0]), 2)
        self.assertEqual(resolve.call_args.kwargs["project_id"], 5)
        self.assertEqual(tiers[1], {"tier": "trusted", "is_default": False})
        self.assertEqual(tiers[2], {"tier": "trusted", "is_default": False})
        self.assertEqual(tiers[3], {"tier": "unknown", "is_default": True})
        # The override's free-text reason never reaches the report.
        self.assertNotIn("reason", tiers[1])

    def test_lookup_failure_falls_back_to_unknown(self):
        rows = [{"id": 1, "url": "https://x.com/a", "source": None, "source_url": None}]
        with patch.object(report_data.source_trust, "resolve_many", side_effect=RuntimeError("db down")):
            tiers = report_data._source_tiers(1, rows)
        self.assertEqual(tiers[1], {"tier": "unknown", "is_default": True})


class IdeaComparisonsTests(unittest.TestCase):
    COMPARISON = {
        "idea": "Petrol price", "type": "claim", "diverges": True, "summary": "They disagree.",
        "sources": [
            {"source_label": "eia.gov", "value": "$98", "article_id": 1, "title": "EIA"},
            {"source_label": "project-document", "value": "", "article_id": 2, "title": "Memo"},
        ],
    }
    IDENTITIES = {
        1: {"id": 1, "url": "https://eia.gov/a", "source": None, "source_url": None},
        2: {"id": 2, "url": "document://project-document/3/article/4", "source": "memo.pdf",
            "source_url": "document://project-document/3"},
    }

    def _build(self, run_id=None, attempted=True, list_side_effect=None):
        tiers = {1: {"tier": "trusted", "is_default": True}}
        with patch.object(report_data, "list_idea_comparisons",
                          side_effect=list_side_effect or (lambda *a, **k: [self.COMPARISON])) as listed,              patch.object(report_data, "has_run_generation_attempt", return_value=attempted),              patch.object(report_data, "generate_idea_comparisons") as generate,              patch.object(report_data, "_fetch_article_identities", return_value=self.IDENTITIES),              patch.object(report_data, "_source_tiers", return_value=tiers):
            section = report_data._idea_comparisons(1, run_id)
        return section, generate, listed

    def test_each_source_value_becomes_a_claim_with_its_trust_tier(self):
        section, generate, _ = self._build()
        generate.assert_not_called()  # project-wide scope never spends an LLM call on export
        self.assertTrue(section["project_wide"])
        self.assertIsNone(section["error"])
        item = section["items"][0]
        self.assertTrue(item["diverges"])
        first, second = item["claims"]
        self.assertEqual(first["source"], "eia.gov")
        self.assertEqual(first["claim"], "$98")
        self.assertEqual(first["source_tier"], {"tier": "trusted", "is_default": True})
        self.assertEqual(first["reference"], "/articles/1")
        # Document article labeled by its filename, like Top Articles - not "project-document".
        self.assertEqual(second["source"], "memo.pdf")
        self.assertIsNone(second["claim"])
        self.assertEqual(second["source_tier"], {"tier": "unknown", "is_default": True})

    def test_run_scope_generates_lazily_on_first_request_only(self):
        _, generate, _ = self._build(run_id="run-1", attempted=False)
        generate.assert_called_once_with(1, run_id="run-1")
        _, generate, _ = self._build(run_id="run-1", attempted=True)
        generate.assert_not_called()

    def test_llm_failure_keeps_cached_comparisons_and_discloses_the_error(self):
        from llm_client import LLMError
        with patch.object(report_data, "list_idea_comparisons", return_value=[self.COMPARISON]),              patch.object(report_data, "has_run_generation_attempt", return_value=False),              patch.object(report_data, "generate_idea_comparisons",
                          side_effect=LLMError("down", code="llm_connection_error")),              patch.object(report_data, "_fetch_article_identities", return_value=self.IDENTITIES),              patch.object(report_data, "_source_tiers", return_value={}):
            section = report_data._idea_comparisons(1, "run-1")
        self.assertIsNotNone(section["error"])
        self.assertEqual(len(section["items"]), 1)
        self.assertFalse(section["project_wide"])


if __name__ == "__main__":
    unittest.main()
