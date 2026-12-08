from contextlib import contextmanager
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from analysis.location_extraction import LocationExtractionResult
from services.geo import article_locations
from services.geo.geocoder import Geocoder
from test_geo_gazetteer import SAUDI_PLACES, build_yemen


class FakeCursor:
    """Records every statement; hands out mention ids in order and answers
    the article-row lock with `article_exists`. `results` maps a query
    fragment to the rows fetchall() returns for it."""

    def __init__(self, article_exists=True, results=None):
        self.statements = []
        self.article_exists = article_exists
        self.results = results or {}
        self._next_id = 100
        self._last = None

    def execute(self, query, params=None):
        query = " ".join(query.split())
        self.statements.append((query, params))
        self._last = query

    def fetchone(self):
        if "for update" in self._last:
            return {"id": 1} if self.article_exists else None
        if "returning id" in self._last:
            self._next_id += 1
            return {"id": self._next_id}
        return None

    def fetchall(self):
        for fragment, rows in self.results.items():
            if fragment in self._last:
                return rows
        return []

    def matching(self, fragment):
        return [params for query, params in self.statements if fragment in query]


def patched_transaction(cursor):
    @contextmanager
    def transaction():
        yield cursor
    return patch("services.geo.article_locations.db.transaction", transaction)


def yemen_geocoder():
    return Geocoder([*build_yemen(), *SAUDI_PLACES], dataset_ids={"YE": 7, "SA": 8})


class StoreMentionsTests(unittest.TestCase):
    def test_replaces_mentions_resolves_them_and_marks_the_article(self):
        cursor = FakeCursor()
        mentions = [
            {"name": "Hadda", "parent": "Sanaa", "country": None, "role": "event_site", "snippet": "strike on Hadda"},
            {"name": "Atlantis", "parent": None, "country": None, "role": "mentioned", "snippet": None},
        ]
        with patched_transaction(cursor):
            result = article_locations.store_mentions(5, mentions, geocoder=yemen_geocoder(),
                                                      region_hint="Yemen", model="llm:ollama:x")

        self.assertEqual(result, {"ok": True, "mentions": 2, "resolved": 1, "region": "Yemen"})
        self.assertEqual(cursor.matching("delete from article_location_mentions"), [(5,)])
        inserted = cursor.matching("insert into article_location_mentions")
        # No country from the model: the article's region fills in.
        self.assertEqual(inserted[0], (5, "Hadda", "Sanaa", "Yemen", "event_site", "strike on Hadda", "llm:ollama:x"))
        resolutions = cursor.matching("insert into article_location_resolutions")
        self.assertEqual(resolutions[0][:4], (101, "osm:n200", 7, "exact_in_parent"))
        # Unresolved is still stored - it's what the unplaced list shows.
        self.assertEqual(resolutions[1][:4], (102, None, None, "no_match"))
        self.assertEqual(cursor.matching("set locations_extracted_at = now()"), [("llm:ollama:x", 5)])

    def test_resolved_event_sites_set_the_article_region(self):
        cursor = FakeCursor()
        mentions = [{"name": "Hadda", "parent": "Sanaa", "country": None, "role": "event_site", "snippet": None}]
        with patched_transaction(cursor):
            article_locations.store_mentions(5, mentions, geocoder=yemen_geocoder(), region_hint="Saudi Arabia")
        (params,) = cursor.matching("set region = %s")
        self.assertEqual((params[0], params[-1]), ("Yemen", 5))
        self.assertGreaterEqual(params[1], 0.75)

    def test_places_that_are_not_event_sites_leave_the_region_alone(self):
        cursor = FakeCursor()
        mentions = [
            {"name": "Hadda", "parent": "Sanaa", "country": None, "role": "source_origin", "snippet": None},
            {"name": "Atlantis", "parent": None, "country": None, "role": "event_site", "snippet": None},
        ]
        with patched_transaction(cursor):
            result = article_locations.store_mentions(5, mentions, geocoder=yemen_geocoder(), region_hint="Yemen")
        self.assertEqual(cursor.matching("set region = %s"), [])
        self.assertNotIn("region", result)

    def test_model_country_wins_over_the_region_hint(self):
        cursor = FakeCursor()
        mentions = [{"name": "Rawdah", "parent": None, "country": "Saudi Arabia", "role": "event_site", "snippet": None}]
        with patched_transaction(cursor):
            article_locations.store_mentions(5, mentions, geocoder=yemen_geocoder(), region_hint="Yemen")
        self.assertEqual(cursor.matching("insert into article_location_resolutions")[0][1], "osm:n900")

    def test_no_mentions_still_marks_the_article_as_located(self):
        cursor = FakeCursor()
        with patched_transaction(cursor):
            result = article_locations.store_mentions(5, [], geocoder=yemen_geocoder())
        self.assertEqual(result["mentions"], 0)
        self.assertEqual(len(cursor.matching("set locations_extracted_at = now()")), 1)

    def test_a_deleted_article_writes_nothing(self):
        cursor = FakeCursor(article_exists=False)
        with patched_transaction(cursor):
            result = article_locations.store_mentions(5, [{"name": "Sanaa", "role": "event_site"}],
                                                      geocoder=yemen_geocoder())
        self.assertEqual(result, {"ok": False, "error": "article_not_found"})
        self.assertEqual(cursor.matching("insert into"), [])


class LocateArticleTests(unittest.TestCase):
    ARTICLE = {"id": 5, "title": "Raid", "text": "A raid on the capital, Sanaa.", "region": "Yemen"}

    def test_extracts_then_stores_with_the_article_region(self):
        extraction = LocationExtractionResult([{"name": "Sanaa", "role": "event_site"}])
        with patch.object(article_locations.location_extraction, "extract_locations", return_value=extraction), \
             patch.object(article_locations, "store_mentions", return_value={"ok": True, "mentions": 1, "resolved": 1}) as mock_store:
            result = article_locations.locate_article(5, article=self.ARTICLE, geocoder=yemen_geocoder())
        self.assertEqual(result, {"article_id": 5, "ok": True, "mentions": 1, "resolved": 1})
        self.assertEqual(mock_store.call_args.kwargs["region_hint"], "Yemen")

    def test_failed_extraction_stores_nothing_so_a_later_pass_retries(self):
        with patch.object(article_locations.location_extraction, "extract_locations",
                          return_value=LocationExtractionResult(failed=True, reason="invalid_response")), \
             patch.object(article_locations, "store_mentions") as mock_store:
            result = article_locations.locate_article(5, article=self.ARTICLE, geocoder=yemen_geocoder())
        self.assertEqual(result, {"article_id": 5, "ok": False, "error": "invalid_response"})
        mock_store.assert_not_called()

    def test_unknown_region_is_no_hint(self):
        self.assertIsNone(article_locations._region_hint({"region": "unknown"}))
        self.assertIsNone(article_locations._region_hint({}))

    def test_missing_article(self):
        with patch.object(article_locations, "_load_article", return_value=None):
            self.assertEqual(article_locations.locate_article(5)["error"], "article_not_found")


class LocateAfterAnalysisTests(unittest.TestCase):
    ARTICLE = {"id": 5, "title": "t", "text": "x"}

    def _run(self, result, *, enabled=True, ready=True, locate=None):
        with patch.object(article_locations.config, "LOCATION_EXTRACTION_ENABLED", enabled), \
             patch.object(article_locations, "is_ready", return_value=ready), \
             patch.object(article_locations, "locate_article", side_effect=locate,
                          return_value={"ok": True}) as mock_locate:
            outcome = article_locations.locate_after_analysis(5, self.ARTICLE, result)
        return outcome, mock_locate

    def test_runs_after_a_successful_analysis_with_its_region(self):
        outcome, mock_locate = self._run({"analysis_status": "success", "region": "Yemen"})
        self.assertEqual(outcome, {"ok": True})
        self.assertEqual(mock_locate.call_args.kwargs["article"]["region"], "Yemen")

    def test_skipped_when_disabled_without_a_gazetteer_or_after_a_failed_analysis(self):
        for kwargs, result in (({"enabled": False}, {"analysis_status": "success"}),
                               ({"ready": False}, {"analysis_status": "success"}),
                               ({}, {"analysis_status": "failed"})):
            outcome, mock_locate = self._run(result, **kwargs)
            self.assertIsNone(outcome)
            mock_locate.assert_not_called()

    def test_never_raises(self):
        outcome, _ = self._run({"analysis_status": "success"}, locate=RuntimeError("model down"))
        self.assertEqual(outcome, {"article_id": 5, "ok": False, "error": "model down"})


class ReresolveTests(unittest.TestCase):
    def _reresolve(self, articles, mentions, article_ids=None):
        cursor = FakeCursor(results={
            "from articles where id = any": articles,
            "from article_location_mentions where article_id = any": mentions,
        })
        ids = [{"article_id": article_id} for article_id in (article_ids or [row["id"] for row in articles])]
        with patch("services.geo.article_locations.db.fetch_all", return_value=ids) as mock_fetch,              patched_transaction(cursor),              patch.object(article_locations.location_extraction, "extract_locations") as mock_extract:
            result = article_locations.reresolve(project_id=3, geocoder=yemen_geocoder())
        mock_extract.assert_not_called()
        return result, cursor, mock_fetch

    def test_rewrites_every_mention_without_calling_the_model(self):
        result, cursor, mock_fetch = self._reresolve(
            [{"id": 5, "region": "Saudi Arabia"}, {"id": 6, "region": "Lebanon"}],
            [
                {"id": 1, "article_id": 5, "mention_text": "Hadda", "parent_hint": "Sanaa",
                 "country_hint": "Yemen", "role": "event_site"},
                {"id": 2, "article_id": 6, "mention_text": "Atlantis", "parent_hint": None,
                 "country_hint": None, "role": "event_site"},
            ],
        )
        self.assertEqual(result, {"mentions": 2, "resolved": 1, "unresolved": 1, "regions_updated": 1})
        # Only the article whose event site resolved gets a new region.
        self.assertEqual([(params[0], params[-1]) for params in cursor.matching("set region = %s")], [("Yemen", 5)])
        self.assertEqual(mock_fetch.call_args.args[1], (3,))
        self.assertEqual([params[1] for params in cursor.matching("insert into article_location_resolutions")],
                         ["osm:n200", None])

    def test_locks_the_articles_before_reading_their_mentions(self):
        # A run re-locating an article takes the same row lock, so the
        # mentions read after it are the ones the region is derived from.
        _, cursor, _ = self._reresolve(
            [{"id": 5, "region": "Saudi Arabia"}],
            [{"id": 1, "article_id": 5, "mention_text": "Hadda", "parent_hint": "Sanaa",
              "country_hint": "Yemen", "role": "event_site"}],
        )
        queries = [query for query, _ in cursor.statements]
        lock = next(i for i, query in enumerate(queries) if "for update" in query)
        read = next(i for i, query in enumerate(queries) if "from article_location_mentions" in query)
        self.assertLess(lock, read)
        self.assertEqual(cursor.statements[lock][1], ([5],))

    def test_skips_an_article_deleted_before_its_lock(self):
        result, cursor, _ = self._reresolve(
            [],
            [{"id": 1, "article_id": 5, "mention_text": "Hadda", "parent_hint": "Sanaa",
              "country_hint": "Yemen", "role": "event_site"}],
            article_ids=[5],
        )
        self.assertEqual(result["regions_updated"], 0)
        self.assertEqual(cursor.matching("set region = %s"), [])


class ArticlesNeedingLocationsTests(unittest.TestCase):
    def test_selects_analyzed_unlocated_articles_of_the_project(self):
        with patch("services.geo.article_locations.db.fetch_all", return_value=[{"id": 4}, {"id": 9}]) as mock_fetch:
            self.assertEqual(article_locations.articles_needing_locations(3), [4, 9])
        query = " ".join(mock_fetch.call_args.args[0].split())
        self.assertIn("locations_extracted_at is null", query)
        self.assertIn("= 'success'", query)


if __name__ == "__main__":
    unittest.main()
