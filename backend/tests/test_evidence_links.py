import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from fastapi.testclient import TestClient

from services.auth import auth
from services.intelligence import evidence_links, intelligence
from services.intelligence.intelligence import get_project_intelligence
import main

FAKE_USER = {"id": 1, "username": "admin", "role_id": 1, "status": "active"}
NOW = datetime.now(timezone.utc)


def _days_ago(days):
    return (NOW - timedelta(days=days)).isoformat()


# A deliberately mixed project: every dashboard dimension has more than one
# bucket, including the "unknown"/missing ones the aggregation invents.
ROWS = [
    {"id": 1, "url": "document://project-document/1#a", "source": "report.pdf", "source_url": "document://project-document/1",
     "sentiment": "negative", "source_language": "en", "region": "Gulf", "gender": "female", "age_range": "25-34", "segment": "Retail",
     "article_tone": "angry", "writer_tone": "angry", "published": _days_ago(2),
     "insight_json": {"event": {"what": "A strike", "event_date": "", "type": "airstrike_shelling"}}},
    {"id": 2, "url": "https://x.com/a/status/1", "source": "x.com", "source_url": "document://project-document/2",
     "sentiment": "Negative", "source_language": "AR", "region": "Levant", "gender": None, "age_range": "", "segment": None,
     "article_tone": "critical", "writer_tone": "neutral", "published": _days_ago(3),
     "insight_json": {"event": {"what": "A march", "event_date": "", "type": "protest"}}},
    {"id": 3, "url": "https://news.example.com/b", "source": "news", "source_url": "document://project-document/2",
     "sentiment": "positive", "source_language": None, "region": "Gulf", "gender": "male", "age_range": "25-34", "segment": "Retail",
     "article_tone": "optimistic", "writer_tone": "neutral", "published": _days_ago(3),
     "insight_json": {"event": {"what": "Another strike", "event_date": "", "type": "airstrike_shelling"}}},
    {"id": 4, "url": "https://reddit.com/r/a/comments/1", "source": "reddit", "source_url": "document://project-document/3",
     "sentiment": "neutral", "source_language": "en", "region": None, "gender": "female", "age_range": "45-54", "segment": "Fleet",
     "article_tone": "neutral", "writer_tone": "neutral", "published": _days_ago(10),
     "insight_json": {"event": {"what": "Old event", "event_date": ""}}},
    {"id": 5, "url": "document://project-document/3#b", "source": "memo.docx", "source_url": "document://project-document/3",
     "sentiment": "mixed", "source_language": "en", "region": "Gulf", "gender": "female", "age_range": "25-34", "segment": "Retail",
     "article_tone": "concerned", "writer_tone": "concerned", "published": _days_ago(60),
     "insight_json": {"event": {"what": "A sit-in", "event_date": "", "type": "protest"}}},
]

TRUST = {"real:x.com": {"tier": "untrusted"}, "real:news.example.com": {"tier": "trusted"}}


def _trust_for(groups, project_id=None):
    return {group["key"]: TRUST[group["key"]] for group in groups if group["key"] in TRUST}


class ResolveEvidenceTests(unittest.TestCase):
    def _resolve(self, period="all", run_id=None, **filters):
        with patch.object(intelligence, "_fetch_project_rows", return_value=[dict(row) for row in ROWS]), \
             patch("services.articles.articles_query.resolve_source_trust", side_effect=_trust_for), \
             patch("services.articles.articles_query.config.DATABASE_URL", "postgres://test"):
            return evidence_links.resolve_evidence(7, period=period, run_id=run_id, filters=filters)

    def _intelligence(self, period="all"):
        with patch.object(intelligence, "_fetch_project_rows", return_value=[dict(row) for row in ROWS]), \
             patch.object(intelligence, "_fetch_pipeline_runs", return_value=[]), \
             patch.object(intelligence, "_fetch_document_count", return_value=0), \
             patch.object(intelligence, "_fetch_coverage", return_value={}), \
             patch("services.articles.articles_query.resolve_source_trust", side_effect=_trust_for), \
             patch("services.articles.articles_query.config.DATABASE_URL", "postgres://test"):
            return get_project_intelligence({"id": 7, "hashtags": [], "keywords": []}, period=period)

    def test_every_dashboard_bucket_opens_exactly_as_many_articles_as_it_counted(self):
        """The point of an evidence link: the number on the chart and the
        number of articles it opens can't disagree."""
        for period in ("7d", "30d", "all"):
            data = self._intelligence(period)
            insights = data["insights"]
            buckets = [("sentiment", key, data[key]) for key in ("positive", "negative", "neutral", "mixed")]
            buckets += [("platform", item["platform"], item["total"]) for item in data["platforms"]]
            buckets += [("language", item["language"], item["count"]) for item in insights["language_breakdown"]]
            for dimension in ("region", "gender", "age_range", "segment"):
                buckets += [(dimension, item["value"], item["total"]) for item in insights[f"{dimension}_breakdown"]]
            buckets += [("trust", tier, values["articles"]) for tier, values in data["source_trust"]["tiers"].items()]
            buckets += [("emotion", item["axis"], item["count"]) for item in data["emotional_signature"]]
            buckets += [("date", item["date"], item["total"]) for item in data["sentiment_over_time"]]
            buckets += [("event_type", item["type"], item["total"]) for item in data["event_types"]]
            self.assertGreater(len(buckets), 20)
            for dimension, value, count in buckets:
                with self.subTest(period=period, dimension=dimension, value=value):
                    self.assertEqual(len(self._resolve(period=period, **{dimension: value}).article_ids), count)
            # Each point of the events-by-type chart opens on date + type.
            for point in data["events_by_type_over_time"]:
                for event_type in (key for key in point if key not in ("date", "total")):
                    with self.subTest(period=period, date=point["date"], event_type=event_type):
                        resolved = self._resolve(period=period, date=point["date"], event_type=event_type)
                        self.assertEqual(len(resolved.article_ids), point[event_type])
            with self.subTest(period=period, dimension="scope"):
                self.assertEqual(len(self._resolve(period=period).article_ids), data["total"])

    def test_event_types_count_only_classified_events(self):
        data = self._intelligence("all")
        self.assertEqual(data["event_types"], [
            {"type": "airstrike_shelling", "total": 2}, {"type": "protest", "total": 2},
        ])
        self.assertEqual(sum(point["total"] for point in data["events_by_type_over_time"]), 4)
        self.assertEqual(self._resolve(event_type="protest").article_ids, [2, 5])

    def test_any_event_type_opens_every_classified_event(self):
        """The Events page's "all types": article 4 reports an event with no
        type, so it is left out, the same as on the events-by-type chart."""
        self.assertEqual(self._resolve(event_type="any").article_ids, [1, 2, 3, 5])
        self.assertEqual(self._resolve(event_type="ANY", sentiment="negative").article_ids, [1, 2])

    def test_region_variants_merge_into_one_country_bucket_that_opens_all_of_them(self):
        """Stored region spellings of one country - an invisible direction
        mark from an Arabic source, the Arabic name, an alias, a row stored
        before canonicalization - are one slice, and its evidence link opens
        every one of them."""
        variants = ["Lebanon", "Lebanon\u200f", "لبنان", "Great Britain", "Scotland"]
        rows = [{**ROWS[0], "id": index + 1, "region": region} for index, region in enumerate(variants)]
        with patch.object(intelligence, "_fetch_project_rows", return_value=rows), \
             patch.object(intelligence, "_fetch_pipeline_runs", return_value=[]), \
             patch.object(intelligence, "_fetch_document_count", return_value=0), \
             patch.object(intelligence, "_fetch_coverage", return_value={}), \
             patch("services.articles.articles_query.resolve_source_trust", side_effect=_trust_for), \
             patch("services.articles.articles_query.config.DATABASE_URL", "postgres://test"):
            data = get_project_intelligence({"id": 7, "hashtags": [], "keywords": []}, period="all")
            regions = {item["value"]: item["total"] for item in data["insights"]["region_breakdown"]}
            self.assertEqual(regions, {"Lebanon": 3, "United Kingdom": 2})
            for value, count in regions.items():
                match = evidence_links.resolve_evidence(7, period="all", filters={"region": value})
                self.assertEqual(len(match.article_ids), count)

    def test_sentiment_by_platform_cells_combine_both_filters(self):
        data = self._intelligence("all")
        for item in data["platforms"]:
            for sentiment in ("positive", "negative", "neutral", "mixed"):
                with self.subTest(platform=item["platform"], sentiment=sentiment):
                    match = self._resolve(platform=item["platform"], sentiment=sentiment)
                    self.assertEqual(len(match.article_ids), item[sentiment])

    def test_category_bucket_reads_article_category_then_category(self):
        rows = [dict(row) for row in ROWS]
        rows[0]["article_category"] = "opinion"
        rows[1]["category"] = "opinion"            # older row: only the legacy column
        rows[2]["article_category"] = "event_report"
        with patch.object(intelligence, "_fetch_project_rows", return_value=rows):
            self.assertEqual(sorted(evidence_links.resolve_evidence(7, period="all", filters={"category": "opinion"}).article_ids), [1, 2])
            # Nothing stored is shown as general_article, and opens as it.
            self.assertEqual(sorted(evidence_links.resolve_evidence(7, period="all", filters={"category": "general_article"}).article_ids), [4, 5])

    def test_period_scope_drops_articles_outside_the_window(self):
        self.assertEqual(sorted(self._resolve(period="7d").article_ids), [1, 2, 3])
        self.assertEqual(sorted(self._resolve(period="30d").article_ids), [1, 2, 3, 4])
        self.assertEqual(sorted(self._resolve(period="7d", sentiment="negative").article_ids), [1, 2])

    def test_no_period_means_no_date_window(self):
        self.assertEqual(sorted(self._resolve(period=None).article_ids), [1, 2, 3, 4, 5])

    def test_articles_whose_sentiment_was_not_assessed_are_left_out_like_the_dashboard(self):
        rows = [dict(row) for row in ROWS]
        rows[0]["sentiment_status"] = "fallback"   # placeholder, never counted
        rows[1]["sentiment_status"] = "ran"
        rows[2]["analysis_status"] = "pending"     # pre-status row, not analyzed yet
        with patch.object(intelligence, "_fetch_project_rows", return_value=rows), \
             patch.object(intelligence, "_fetch_pipeline_runs", return_value=[]), \
             patch.object(intelligence, "_fetch_document_count", return_value=0), \
             patch.object(intelligence, "_fetch_coverage", return_value={}), \
             patch("services.articles.articles_query.resolve_source_trust", return_value={}):
            data = get_project_intelligence({"id": 7, "hashtags": [], "keywords": []}, period="all")
            match = evidence_links.resolve_evidence(7, period="all", filters={})
            negative = evidence_links.resolve_evidence(7, period="all", filters={"sentiment": "negative"})
        self.assertEqual(sorted(match.article_ids), [2, 4, 5])
        self.assertEqual(len(match.article_ids), data["total"])
        self.assertEqual(len(negative.article_ids), data["negative"])

    def test_market_reports_are_counted_apart_from_sentiment(self):
        """A market/price report keeps its own label but counts under no
        sentiment: the breakdown, net sentiment, platform and region cells and
        the `sentiment` evidence bucket all leave it out, while it still counts
        as an article (scope total, platform/region totals, over-time volume),
        and has=market_report opens exactly the reports counted apart."""
        market = {**ROWS[0], "id": 6, "sentiment": "neutral", "url": "https://lbprate.com/a",
                  "insight_json": {"market_report": True}}
        rows = [dict(row) for row in ROWS] + [market]
        with patch.object(intelligence, "_fetch_project_rows", side_effect=lambda *a, **k: [dict(row) for row in rows]), \
             patch.object(intelligence, "_fetch_pipeline_runs", return_value=[]), \
             patch.object(intelligence, "_fetch_document_count", return_value=0), \
             patch.object(intelligence, "_fetch_coverage", return_value={}), \
             patch("services.articles.articles_query.resolve_source_trust", side_effect=_trust_for), \
             patch("services.articles.articles_query.config.DATABASE_URL", "postgres://test"):
            data = get_project_intelligence({"id": 7, "hashtags": [], "keywords": []}, period="all")

            def opened(**filters):
                return evidence_links.resolve_evidence(7, period="all", filters=filters).article_ids

            self.assertEqual(data["total"], 6)
            self.assertEqual(data["market_reports"], 1)
            self.assertEqual(data["sentiment_total"], 5)
            self.assertEqual(data["neutral"], 1)  # article 4 only
            self.assertEqual(data["net_sentiment"], round((1 - 2) / 5 * 100))
            for key in ("positive", "negative", "neutral", "mixed"):
                self.assertEqual(len(opened(sentiment=key)), data[key])
            self.assertNotIn(6, opened(sentiment="neutral"))
            self.assertEqual(opened(has="market_report"), [6])
            self.assertEqual(sorted(opened(has="-market_report")), [1, 2, 3, 4, 5])
            self.assertEqual(len(opened()), data["total"])
            gulf = next(item for item in data["insights"]["region_breakdown"] if item["value"] == "Gulf")
            self.assertEqual((gulf["total"], gulf["sentiment_total"], gulf["market_reports"]), (4, 3, 1))
            self.assertEqual(len(opened(region="Gulf")), gulf["total"])
            for item in data["platforms"]:
                self.assertEqual(len(opened(platform=item["platform"])), item["total"])
                for key in ("positive", "negative", "neutral", "mixed"):
                    self.assertEqual(len(opened(platform=item["platform"], sentiment=key)), item[key])
            self.assertEqual(sum(item["market_reports"] for item in data["platforms"]), 1)

    def test_market_reports_count_under_their_label_when_the_setting_includes_them(self):
        """SENTIMENT_MARKET_REPORTS=include (Settings page): a market report
        counts under its own label everywhere, nothing is reported as left
        out, and the slices still open exactly what they counted."""
        import config

        market = {**ROWS[0], "id": 6, "sentiment": "neutral", "url": "https://lbprate.com/a",
                  "insight_json": {"market_report": True}}
        rows = [dict(row) for row in ROWS] + [market]
        with patch.object(config, "SENTIMENT_MARKET_REPORTS", "include"), \
             patch.object(intelligence, "_fetch_project_rows", side_effect=lambda *a, **k: [dict(row) for row in rows]), \
             patch.object(intelligence, "_fetch_pipeline_runs", return_value=[]), \
             patch.object(intelligence, "_fetch_document_count", return_value=0), \
             patch.object(intelligence, "_fetch_coverage", return_value={}), \
             patch("services.articles.articles_query.resolve_source_trust", side_effect=_trust_for), \
             patch("services.articles.articles_query.config.DATABASE_URL", "postgres://test"):
            data = get_project_intelligence({"id": 7, "hashtags": [], "keywords": []}, period="all")

            def opened(**filters):
                return evidence_links.resolve_evidence(7, period="all", filters=filters).article_ids

            self.assertEqual(data["market_reports"], 0)
            self.assertEqual(data["sentiment_total"], 6)
            self.assertEqual(data["neutral"], 2)  # article 4 and the market report
            self.assertIn(6, opened(sentiment="neutral"))
            for key in ("positive", "negative", "neutral", "mixed"):
                self.assertEqual(len(opened(sentiment=key)), data[key])
            gulf = next(item for item in data["insights"]["region_breakdown"] if item["value"] == "Gulf")
            self.assertEqual((gulf["total"], gulf["sentiment_total"], gulf["market_reports"]), (4, 4, 0))
            self.assertTrue(all(item["market_reports"] == 0 for item in data["platforms"]))
            # The filter still finds them - it identifies the articles, whatever the setting.
            self.assertEqual(opened(has="market_report"), [6])

    def test_an_article_analyzed_without_a_sentiment_label_counts_everywhere_but_sentiment(self):
        """No LLM gave a sentiment label (analysis/orchestrator.py's
        _NOT_ASSESSED), but the analysis succeeded: the article keeps its
        event, region and platform in every count and evidence link - the
        map, the Events page and the event-type chart read those - and is
        only left out of the sentiment figures, as "not assessed". One still
        waiting for analysis stays out of everything."""
        unlabelled = {**ROWS[0], "id": 6, "url": "https://news.example.com/c", "sentiment": "neutral",
                      "sentiment_status": "skipped_model_unavailable", "analysis_status": "success"}
        waiting = {**ROWS[0], "id": 7, "url": "https://news.example.com/d", "sentiment": "neutral",
                   "sentiment_status": "skipped_model_unavailable", "analysis_status": "pending"}
        rows = [dict(row) for row in ROWS] + [unlabelled, waiting]
        with patch.object(intelligence, "_fetch_project_rows", side_effect=lambda *a, **k: [dict(row) for row in rows]), \
             patch.object(intelligence, "_fetch_pipeline_runs", return_value=[]), \
             patch.object(intelligence, "_fetch_document_count", return_value=0), \
             patch.object(intelligence, "_fetch_coverage", return_value={}), \
             patch("services.articles.articles_query.resolve_source_trust", side_effect=_trust_for), \
             patch("services.articles.articles_query.config.DATABASE_URL", "postgres://test"):
            data = get_project_intelligence({"id": 7, "hashtags": [], "keywords": []}, period="all")

            def opened(**filters):
                return sorted(evidence_links.resolve_evidence(7, period="all", filters=filters).article_ids)

            self.assertEqual((data["articles_total"], data["total"]), (7, 6))
            self.assertEqual((data["sentiment_assessed"], data["sentiment_not_assessed"]), (5, 2))
            self.assertEqual(data["sentiment_total"], 5)
            self.assertEqual(data["neutral"], 1)  # article 4 only, not the placeholder
            self.assertEqual(opened(), [1, 2, 3, 4, 5, 6])
            self.assertEqual(len(opened()), data["total"])
            # Its event counts and opens like any other.
            strikes = next(item for item in data["event_types"] if item["type"] == "airstrike_shelling")
            self.assertEqual(strikes["total"], 3)
            self.assertEqual(opened(event_type="airstrike_shelling"), [1, 3, 6])
            # ...but it is in no sentiment slice.
            for key in ("positive", "negative", "neutral", "mixed"):
                self.assertEqual(len(opened(sentiment=key)), data[key])
            self.assertNotIn(6, opened(sentiment="neutral"))
            gulf = next(item for item in data["insights"]["region_breakdown"] if item["value"] == "Gulf")
            self.assertEqual((gulf["total"], gulf["sentiment_total"], gulf["not_assessed"]), (4, 3, 1))
            self.assertEqual(len(opened(region="Gulf")), gulf["total"])
            for item in data["platforms"]:
                self.assertEqual(len(opened(platform=item["platform"])), item["total"])
                for key in ("positive", "negative", "neutral", "mixed"):
                    self.assertEqual(len(opened(platform=item["platform"], sentiment=key)), item[key])

    def test_the_articles_pages_own_sentiment_filter_reads_the_stored_label(self):
        """Unscoped (the Articles page's own filters, never a dashboard link):
        `sentiment` next to another filter reads the article's stored label,
        like the plain sentiment column filter does on its own - so adding a
        date range never drops a market report "Neutral" alone lists, and
        "Market report" combines with a sentiment. A dashboard slice (period
        or run) still leaves market reports out."""
        market = {**ROWS[0], "id": 6, "sentiment": "neutral", "url": "https://lbprate.com/a",
                  "insight_json": {"market_report": True}}
        unlabelled = {**ROWS[0], "id": 7, "url": "https://news.example.com/c", "sentiment": "neutral",
                      "sentiment_status": "skipped_model_unavailable", "analysis_status": "success"}
        rows = [dict(row) for row in ROWS] + [market, unlabelled]
        with patch.object(intelligence, "_fetch_project_rows", side_effect=lambda *a, **k: [dict(row) for row in rows]):
            def opened(period=None, **filters):
                return sorted(evidence_links.resolve_evidence(7, period=period, filters=filters).article_ids)

            everything = "0001-01-01..9999-12-31"
            # Like the column filter: the stored label, and only a real reading
            # (the unlabelled article's "neutral" is a placeholder).
            self.assertEqual(opened(sentiment="neutral", date=everything), [4, 6])
            self.assertEqual(opened(sentiment="neutral", has="market_report"), [6])
            self.assertEqual(opened(sentiment="negative", has="-market_report"), [1, 2])
            # A dashboard slice leaves the market report out.
            self.assertEqual(opened(period="all", sentiment="neutral"), [4])

    def test_point_of_view_figures_open_exactly_what_they_counted(self):
        """The dashboard's "From Lebanon's view" toggle: readings judged from
        the project's current point of view count; one judged from another
        (or none) is "not assessed from this view". Every point-of-view slice
        opens exactly its articles through sentiment_view=pov, and the
        general figures are unchanged."""
        def reading(label, key="lebanon"):
            return {"label": label, "reason": "r", "pov_name": key.title(), "pov_key": key}

        rows = [dict(row) for row in ROWS]
        rows[0]["insight_json"] = {**rows[0]["insight_json"], "pov_sentiment": reading("negative")}
        rows[1]["insight_json"] = {**rows[1]["insight_json"], "pov_sentiment": reading("positive")}
        rows[2]["insight_json"] = {**rows[2]["insight_json"], "pov_sentiment": reading("negative", key="saudi arabia")}
        rows[4]["insight_json"] = {**rows[4]["insight_json"], "pov_sentiment": reading("Mixed")}
        market = {**ROWS[0], "id": 6, "sentiment": "neutral", "url": "https://lbprate.com/a",
                  "insight_json": {"market_report": True, "pov_sentiment": reading("negative")}}
        rows.append(market)  # row 4 (id 4) has no reading at all
        pov = {"configured": True, "key": "lebanon", "name_en": "Lebanon", "name_ar": "لبنان"}
        project = {"id": 7, "hashtags": [], "keywords": [], "sentiment_pov": pov}
        with patch.object(intelligence, "_fetch_project_rows", side_effect=lambda *a, **k: [dict(row) for row in rows]), \
             patch.object(intelligence, "_fetch_pipeline_runs", return_value=[]), \
             patch.object(intelligence, "_fetch_document_count", return_value=0), \
             patch.object(intelligence, "_fetch_coverage", return_value={}), \
             patch.object(evidence_links, "_project_pov_key", return_value="lebanon"), \
             patch("services.articles.articles_query.resolve_source_trust", side_effect=_trust_for), \
             patch("services.articles.articles_query.config.DATABASE_URL", "postgres://test"):
            data = get_project_intelligence(project, period="all")
            general = get_project_intelligence({**project, "sentiment_pov": None}, period="all")

            def opened(**filters):
                return sorted(evidence_links.resolve_evidence(7, period="all", filters=filters).article_ids)

            view = data["point_of_view"]
            self.assertEqual((view["name_en"], view["key"]), ("Lebanon", "lebanon"))
            # Market reports count from a point of view: oil up has a direction for it.
            self.assertEqual((view["positive"], view["negative"], view["neutral"], view["mixed"]), (1, 2, 0, 1))
            self.assertEqual((view["sentiment_total"], view["not_assessed"]), (4, 2))
            self.assertEqual(view["net_sentiment"], round((1 - 2) / 4 * 100))
            for key in ("positive", "negative", "neutral", "mixed"):
                self.assertEqual(len(opened(sentiment=key, sentiment_view="pov")), view[key])
            self.assertEqual(opened(sentiment="negative", sentiment_view="pov"), [1, 6])
            for item in view["platforms"]:
                for key in ("positive", "negative", "neutral", "mixed"):
                    self.assertEqual(len(opened(platform=item["platform"], sentiment=key, sentiment_view="pov")), item[key])
            for point in view["sentiment_over_time"]:
                for key in ("positive", "negative", "neutral", "mixed"):
                    self.assertEqual(len(opened(date=point["date"], sentiment=key, sentiment_view="pov")), point[key])
            gulf = next(item for item in view["insights"]["region_breakdown"] if item["value"] == "Gulf")
            self.assertEqual((gulf["total"], gulf["sentiment_total"], gulf["not_assessed"]), (4, 3, 1))
            self.assertEqual(len(opened(region="Gulf", sentiment="negative", sentiment_view="pov")), gulf["negative"])
            # The general reading is untouched, and a project without a point of view has none.
            for key in ("positive", "negative", "neutral", "mixed", "sentiment_total", "net_sentiment"):
                self.assertEqual(data[key], general[key])
            self.assertIsNone(general["point_of_view"])
            self.assertEqual(opened(sentiment="negative"), opened(sentiment="negative", sentiment_view="general"))

        with patch.object(intelligence, "_fetch_project_rows", side_effect=lambda *a, **k: [dict(row) for row in rows]), \
             patch.object(evidence_links, "_project_pov_key", return_value=""):
            self.assertEqual(opened(sentiment="negative", sentiment_view="pov"), [])

    def test_unknown_buckets_match_missing_values(self):
        self.assertEqual(self._resolve(gender="unknown").article_ids, [2])
        self.assertEqual(self._resolve(language="unknown").article_ids, [3])
        self.assertEqual(sorted(self._resolve(trust="unknown").article_ids), [1, 4, 5])

    def test_run_scope_reads_the_runs_snapshot_rows_and_keeps_them_for_the_overlay(self):
        snapshot_rows = [dict(ROWS[0], sentiment="positive", summary="as run 3 saw it")]
        with patch.object(intelligence, "_fetch_project_rows", return_value=snapshot_rows) as fetch:
            match = evidence_links.resolve_evidence(7, period="7d", run_id="run-3", filters={"sentiment": "positive"})
        fetch.assert_called_once_with(7, run_id="run-3")
        self.assertEqual(match.article_ids, [1])

        listed = [{"id": 1, "sentiment": "negative", "summary": "latest", "title": "Live title"}]
        evidence_links.overlay_snapshots(listed, match, "run-3")
        self.assertEqual(listed[0]["sentiment"], "positive")
        self.assertEqual(listed[0]["summary"], "as run 3 saw it")
        self.assertEqual(listed[0]["title"], "Live title")
        self.assertEqual(listed[0]["analysis_run_id"], "run-3")

    def test_no_overlay_outside_run_scope(self):
        match = self._resolve(sentiment="negative")
        listed = [{"id": 1, "sentiment": "negative"}]
        evidence_links.overlay_snapshots(listed, match, None)
        self.assertNotIn("analysis_run_id", listed[0])


class ArticleIdRestrictionTests(unittest.TestCase):
    def test_an_empty_id_set_matches_nothing_rather_than_everything(self):
        from services.articles.articles_query import _where_parts

        where_sql, params = _where_parts(article_ids=[])
        self.assertIn("id = -1", where_sql)
        where_sql, params = _where_parts(article_ids=[3, 5], sentiment="negative")
        self.assertIn("id = any(%s)", where_sql)
        self.assertEqual(params[0], [3, 5])
        self.assertIsNone(_where_parts()[0] or None)


class ArticlesEvidenceRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        main.app.dependency_overrides[auth.get_current_user] = lambda: FAKE_USER
        cls._patchers = [
            patch("services.auth.auth._enforce_csrf"),
            patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view"}),
            patch("services.auth.permissions_store.user_is_full_access", return_value=True),
            patch("main._ensure_project_visible"),
        ]
        for patcher in cls._patchers:
            patcher.start()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        main.app.dependency_overrides.clear()
        for patcher in cls._patchers:
            patcher.stop()

    def _list_result(self, rows=None):
        return {"articles": rows or [], "total": len(rows or []), "limit": 24, "offset": 0, "sort": "published.desc"}

    def test_a_plain_sentiment_filter_stays_a_column_filter(self):
        with patch("main.list_articles", return_value=self._list_result()) as listing, \
             patch.object(evidence_links, "resolve_evidence") as resolve:
            res = self.client.get("/api/articles", params={"sentiment": "negative"})
        self.assertEqual(res.status_code, 200)
        resolve.assert_not_called()
        self.assertEqual(listing.call_args.kwargs["sentiment"], "negative")
        self.assertIsNone(listing.call_args.kwargs["article_ids"])

    def test_a_plain_category_filter_stays_a_column_filter(self):
        with patch("main.list_articles", return_value=self._list_result()) as listing,              patch.object(evidence_links, "resolve_evidence") as resolve:
            res = self.client.get("/api/articles", params={"category": "opinion"})
        self.assertEqual(res.status_code, 200)
        resolve.assert_not_called()
        self.assertEqual(listing.call_args.kwargs["category"], "opinion")

    def test_a_scoped_category_is_resolved_with_the_evidence(self):
        match = evidence_links.EvidenceMatch(article_ids=[4])
        with patch("main.list_articles", return_value=self._list_result()) as listing,              patch.object(evidence_links, "resolve_evidence", return_value=match) as resolve:
            res = self.client.get("/api/articles", params={"project_id": 7, "period": "all", "category": "opinion"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(resolve.call_args.kwargs["filters"], {"category": "opinion"})
        self.assertIsNone(listing.call_args.kwargs["category"])

    def test_a_scoped_selection_lists_the_resolved_ids(self):
        match = evidence_links.EvidenceMatch(article_ids=[4, 9])
        with patch("main.list_articles", return_value=self._list_result()) as listing, \
             patch.object(evidence_links, "resolve_evidence", return_value=match) as resolve:
            res = self.client.get("/api/articles", params={"project_id": 7, "period": "7d", "sentiment": "negative", "region": "Gulf"})
        self.assertEqual(res.status_code, 200)
        resolve.assert_called_once_with(
            7, period="7d", run_id=None, filters={"sentiment": "negative", "region": "Gulf"}, include_unassessed=True,
            with_event_days=False,
        )
        self.assertIsNone(listing.call_args.kwargs["sentiment"])
        self.assertEqual(listing.call_args.kwargs["article_ids"], [4, 9])
        self.assertEqual(listing.call_args.kwargs["project_id"], 7)

    def test_run_scope_overlays_the_snapshot_onto_listed_rows(self):
        match = evidence_links.EvidenceMatch(article_ids=[4], snapshots={4: {"sentiment": "negative"}})
        rows = [{"id": 4, "sentiment": "positive"}]
        with patch("main.get_pipeline_run", return_value={"id": "run-3", "project_id": 7}), \
             patch("main.list_articles", return_value=self._list_result(rows)), \
             patch.object(evidence_links, "resolve_evidence", return_value=match):
            res = self.client.get("/api/articles", params={"project_id": 7, "run_id": "run-3", "sentiment": "negative"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["articles"][0]["sentiment"], "negative")
        self.assertEqual(res.json()["articles"][0]["analysis_run_id"], "run-3")

    def test_a_run_from_another_project_is_refused(self):
        with patch("main.get_pipeline_run", return_value={"id": "run-3", "project_id": 8}):
            res = self.client.get("/api/articles", params={"project_id": 7, "run_id": "run-3"})
        self.assertEqual(res.status_code, 400)

    def test_an_unknown_run_is_not_found(self):
        with patch("main.get_pipeline_run", return_value=None):
            res = self.client.get("/api/articles", params={"project_id": 7, "run_id": "missing"})
        self.assertEqual(res.status_code, 404)

    def test_an_unknown_period_is_refused_rather_than_silently_widened(self):
        res = self.client.get("/api/articles", params={"project_id": 7, "period": "90d"})
        self.assertEqual(res.status_code, 400)

    def test_a_chart_filter_without_a_project_is_refused(self):
        res = self.client.get("/api/articles", params={"platform": "X"})
        self.assertEqual(res.status_code, 400)

    def test_the_export_applies_the_same_scope(self):
        match = evidence_links.EvidenceMatch(article_ids=[4])
        with patch("main.export_articles", return_value=iter([])) as export, \
             patch.object(evidence_links, "resolve_evidence", return_value=match):
            res = self.client.get("/api/articles/export", params={"project_id": 7, "period": "30d", "platform": "X"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(export.call_args.kwargs["article_ids"], [4])


class DayRangeTests(unittest.TestCase):
    def test_one_day_or_an_inclusive_range(self):
        from services.intelligence.evidence_links import parse_day_range

        self.assertEqual(parse_day_range("2026-11-04"), ("2026-11-04", "2026-11-04"))
        self.assertEqual(parse_day_range("2026-11-04T10:00:00Z"), ("2026-11-04", "2026-11-04"))
        self.assertEqual(parse_day_range("2026-11-01..2026-11-07"), ("2026-11-01", "2026-11-07"))
        self.assertEqual(parse_day_range("2026-11-07..2026-11-01"), ("2026-11-01", "2026-11-07"))
        self.assertIsNone(parse_day_range("last week"))
        self.assertIsNone(parse_day_range("2026-11-01.."))


class EventDateBucketTests(unittest.TestCase):
    ROWS = [
        # Published 11-05 about something that happened 10-28.
        {"id": 1, "sentiment": "negative", "published": "2026-11-05T09:00:00Z",
         "insight_json": {"event": {"what": "A strike", "event_date": "2026-10-28", "type": "airstrike_shelling"}}},
        # No event date: the publish day.
        {"id": 2, "sentiment": "neutral", "published": "2026-11-03",
         "insight_json": {"event": {"what": "A march", "event_date": "", "type": "protest"}}},
        # Month-only, publish day inside that month: the publish day.
        {"id": 3, "sentiment": "neutral", "published": "2026-11-06",
         "insight_json": '{"event": {"what": "A sit-in", "event_date": "2026-11", "type": "protest"}}'},
        # Month-only, publish day outside it: still only the publish day.
        {"id": 4, "sentiment": "neutral", "published": "2026-12-02",
         "insight_json": {"event": {"what": "Late report", "event_date": "2026-11", "type": "protest"}}},
    ]

    def _ids(self, **filters):
        with patch.object(intelligence, "_fetch_project_rows", return_value=[dict(row) for row in self.ROWS]):
            return sorted(evidence_links.resolve_evidence(7, filters=filters).article_ids)

    def test_event_day_is_the_event_date_else_the_publish_day(self):
        days = [evidence_links.article_event_day(row) for row in self.ROWS]
        self.assertEqual(days, ["2026-10-28", "2026-11-03", "2026-11-06", "2026-12-02"])

    def test_event_date_bucket_filters_on_the_event_day_not_the_publish_day(self):
        self.assertEqual(self._ids(event_date="2026-10-26..2026-11-01"), [1])
        self.assertEqual(self._ids(date="2026-10-26..2026-11-01"), [])
        self.assertEqual(self._ids(event_date="2026-11-01..2026-11-07"), [2, 3])
        self.assertEqual(self._ids(date="2026-11-01..2026-11-07"), [1, 2, 3])
        self.assertEqual(self._ids(event_date="not a range"), [])


if __name__ == "__main__":
    unittest.main()
