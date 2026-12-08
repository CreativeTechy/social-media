"""The Articles page's own filters beyond chart buckets: actor, theme,
has-flags, a place with everything under it, and searching one field with
Arabic spelling folded."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from services.articles import articles_search
from services.geo import map_data
from services.intelligence import evidence_links, intelligence


def _row(article_id, **insight):
    return {"id": article_id, "sentiment": "negative", "sentiment_status": "ran", "published": "2026-11-01",
            "insight_json": insight}


ROWS = [
    _row(1, event={"what": "A strike", "type": "airstrike_shelling"},
         actors=[{"name": "Hezbollah"}], figures=[{"label": "killed", "value": "12", "kind": "killed", "min": 12, "max": 12}]),
    _row(2, event={"what": "A march", "type": "protest"}, actors=[{"name": "حزب الله"}]),
    _row(3, actors=[{"name": "Some Committee"}], figures=[{"label": "budget", "value": "$5 million"}]),
    _row(4, figures=[{"label": "people injured", "value": "at least 30"}]),
]


class _Resolver:
    KEYS = {"hezbollah": "hezbollah", "حزب الله": "hezbollah"}

    def resolve(self, name):
        if not name:
            return None
        key = self.KEYS.get(name.casefold(), f"raw:{name.casefold()}")
        return SimpleNamespace(actor_key=key, label=name, name_en=None, name_ar=None)


class MatchingRowsTests(unittest.TestCase):
    def _ids(self, **filters):
        with patch.object(intelligence, "_fetch_project_rows", return_value=[dict(row) for row in ROWS]), \
             patch.object(intelligence, "is_sentiment_assessed", return_value=True), \
             patch("services.actors.resolver.shared_resolver", return_value=_Resolver()), \
             patch.object(evidence_links, "_theme_article_ids", return_value={2, 3}), \
             patch.object(evidence_links, "_incident_article_ids", return_value={1}), \
             patch("services.geo.map_data.article_ids_located", return_value={1, 2}):
            return sorted(row["id"] for row in evidence_links.matching_rows(7, filters=filters))

    def test_actor_matches_every_spelling_of_one_resolved_actor(self):
        self.assertEqual(self._ids(actor="hezbollah"), [1, 2])

    def test_has_event_and_its_negation(self):
        self.assertEqual(self._ids(has="event"), [1, 2])
        self.assertEqual(self._ids(has="-event"), [3, 4])

    def test_casualties_reads_structured_kind_and_labels_but_not_other_numbers(self):
        self.assertEqual(self._ids(has="casualties"), [1, 4])

    def test_incident_and_located_flags_combine(self):
        self.assertEqual(self._ids(has="incident"), [1])
        self.assertEqual(self._ids(has="located,-incident"), [2])
        self.assertEqual(self._ids(has="-located"), [3, 4])

    def test_unknown_has_flag_matches_nothing(self):
        self.assertEqual(self._ids(has="event,bogus"), [])
        self.assertIsNone(evidence_links.parse_has("event,bogus"))

    def test_theme_accepts_idea_key_or_bare_id(self):
        self.assertEqual(self._ids(theme="idea:9"), [2, 3])
        self.assertEqual(self._ids(theme="9"), [2, 3])
        self.assertEqual(self._ids(theme="idea:x"), [])


class UnassessedArticlesTests(unittest.TestCase):
    """The Articles page's published-date/trust/alignment filters must not
    hide an article still waiting for analysis; chart links (always scoped)
    and filters on anything analysis decides keep the assessed population."""

    ROWS = [
        {"id": 1, "sentiment": "negative", "sentiment_status": "ran", "published": "2026-11-05", "insight_json": {}},
        # Uploaded, not analyzed yet: the neutral placeholder.
        {"id": 2, "sentiment": "neutral", "sentiment_status": "pending", "published": "2026-11-06", "insight_json": {}},
    ]

    def _ids(self, period=None, run_id=None, include_unassessed=True, **filters):
        with patch.object(intelligence, "_fetch_project_rows", return_value=[dict(row) for row in self.ROWS]), \
             patch.object(evidence_links, "_trust_tiers", return_value={1: "trusted", 2: "trusted"}), \
             patch.object(evidence_links, "filter_rows_for_period", side_effect=lambda rows, period: rows):
            return sorted(row["id"] for row in evidence_links.matching_rows(
                7, period=period, run_id=run_id, filters=filters, include_unassessed=include_unassessed,
            ))

    def test_published_date_and_trust_cover_articles_awaiting_analysis(self):
        self.assertEqual(self._ids(date="2026-11-01..2026-11-07"), [1, 2])
        self.assertEqual(self._ids(trust="trusted"), [1, 2])
        self.assertEqual(self._ids(date="2026-11-06..9999-12-31", trust="trusted"), [2])

    def test_analysis_dependent_filters_keep_the_assessed_population(self):
        # The placeholder "neutral" must never pass for a real sentiment.
        self.assertEqual(self._ids(date="2026-11-01..2026-11-07", sentiment="neutral"), [])
        self.assertEqual(self._ids(date="2026-11-01..2026-11-07", language="unknown"), [1])

    def test_scoped_chart_links_and_default_callers_are_unchanged(self):
        self.assertEqual(self._ids(period="all", date="2026-11-01..2026-11-07"), [1])
        self.assertEqual(self._ids(include_unassessed=False, date="2026-11-01..2026-11-07"), [1])


class PlaceWithinTests(unittest.TestCase):
    def test_a_place_includes_everything_under_it(self):
        places = [
            SimpleNamespace(place_key="hadda", parent_key="sanaa"),
            SimpleNamespace(place_key="sanaa", parent_key="sanaa-gov"),
            SimpleNamespace(place_key="sanaa-gov", parent_key=None),
            SimpleNamespace(place_key="aden", parent_key=None),
        ]
        mentions = [
            {"article_id": 1, "place_key": "hadda"},
            {"article_id": 2, "place_key": "sanaa"},
            {"article_id": 3, "place_key": "aden"},
        ]
        with patch.object(map_data, "_resolved_places", return_value=mentions), \
             patch.object(map_data.gazetteer, "active_places_with_ancestors", return_value=places):
            self.assertEqual(map_data.article_ids_within_place([1, 2, 3], "sanaa", ("event_site",)), {1, 2})
            self.assertEqual(map_data.article_ids_within_place([1, 2, 3], "sanaa-gov", ("event_site",)), {1, 2})
            self.assertEqual(map_data.article_ids_within_place([1, 2, 3], "hadda", ("event_site",)), {1})


class SearchFieldTests(unittest.TestCase):
    ROW = {"title": "Clashes in Gaza", "text": "قال مسؤولون إن الشهداء سقطوا في غزة", "summary": "Fighting resumed"}

    def test_arabic_search_ignores_diacritics_and_letter_variants(self):
        _, matched = articles_search._score_search_row(self.ROW, "الشُّهَدَاء", field="body")
        self.assertTrue(matched)
        _, matched = articles_search._score_search_row({"title": "", "text": "إطلاق نار"}, "اطلاق", field="body")
        self.assertTrue(matched)

    def test_a_field_search_only_looks_in_that_field(self):
        self.assertTrue(articles_search._score_search_row(self.ROW, "gaza", field="title")[1])
        self.assertFalse(articles_search._score_search_row(self.ROW, "fighting", field="title")[1])
        self.assertFalse(articles_search._score_search_row(self.ROW, "clashes", field="body")[1])
        self.assertTrue(articles_search._score_search_row(self.ROW, "fighting", field="all")[1])

    def test_a_field_search_that_finds_nothing_has_no_closest_anyway_fallback(self):
        with patch.object(articles_search, "_search_query_embedding", return_value=[]):
            ranked, _ = articles_search._rank_search_rows([dict(self.ROW)], "nothing-here", "title")
        self.assertEqual(ranked, [])

    def test_unknown_field_means_everything(self):
        self.assertEqual(articles_search.normalize_search_field("bogus"), "all")


if __name__ == "__main__":
    unittest.main()


class KeywordSqlTests(unittest.TestCase):
    """The keyword half of a search is decided in SQL over every article, so
    its fold table has to agree with analysis.figure_counts.fold() - the one
    articles_search re-checks every candidate with."""

    def test_every_listed_spelling_folds_to_its_key(self):
        from analysis.figure_counts import fold
        from services.articles import articles_query

        for folded, variants in articles_query._SPELLING_VARIANTS.items():
            for char in variants:
                self.assertEqual(fold(char), folded, f"U+{ord(char):04X}")

    def test_variant_pattern_matches_every_spelling_python_folds_together(self):
        import re as regex
        from analysis.figure_counts import fold
        from services.articles import articles_query

        # Postgres ARE and Python agree on these classes and quantifiers.
        cases = {
            "السعوديه": ["السعودية", "السُّعُودِيَّة", "ألسعوديه", "السعـــودية"],
            "اطلاق": ["إطلاق", "اطلاق", "إِطْلَاق"],
            "1200": ["1,200", "١٢٠٠", "1 200", "١٬٢٠٠", "1 200"],
            # The Arabic comma used as a thousands separator folds away too.
            "10000": ["10,000", "١٠،٠٠٠", "١٠٬٠٠٠"],
        }
        for term, spellings in cases.items():
            pattern = regex.compile(articles_query._variant_pattern(term))
            for spelling in spellings:
                self.assertIn(term, fold(spelling), spelling)
                self.assertTrue(pattern.search(spelling.lower()), f"{term!r} vs {spelling!r}")

    def test_ascii_words_take_a_substring_test_and_others_a_variant_regex(self):
        from services.articles import articles_query

        sql, params = articles_query._keyword_clause(("gaza strikes", ["gaza", "strikes"]), "title", None)
        self.assertNotIn("~", sql)
        self.assertEqual(params, ["gaza", "strikes"])
        sql, params = articles_query._keyword_clause(("غزة 1200", ["غزه", "1200"]), "body", [5, 6])
        self.assertEqual(sql.count("f.b ~ %s"), 2)
        self.assertIn("id = any(%s)", sql)
        self.assertEqual(params[-1], [5, 6])

    def test_paged_reads_break_published_ties_by_id(self):
        from services.articles import articles_query

        captured = []
        with patch.object(articles_query.config, "DATABASE_URL", "postgresql://x"), \
             patch.object(articles_query.db, "fetch_all", side_effect=lambda sql, params=(): captured.append(sql) or []), \
             patch.object(articles_query.db, "fetch_one", return_value={"total": 0}):
            articles_query._fetch_articles(limit=10, offset=0)
        self.assertIn("order by published_at desc nulls last, id desc", " ".join(captured[0].split()))

    def test_search_reads_every_keyword_match_not_just_the_newest_scan(self):
        rows = [{"id": i, "title": "News today" if i % 2 else "Other", "text": ""} for i in range(1, 3001)]
        matching = [row["id"] for row in rows if row["title"].startswith("News")]

        def fetch_all(**kwargs):
            if kwargs.get("select") == "id":
                return [{"id": i} for i in range(1, articles_search.SEARCH_SCAN_LIMIT + 1)]
            wanted = set(kwargs.get("article_ids") or [])
            return [row for row in rows if row["id"] in wanted]

        with patch.object(articles_search, "keyword_match_ids", return_value=matching) as ids, \
             patch.object(articles_search, "_fetch_all_articles", side_effect=fetch_all):
            found, total = articles_search.search_results(search="news", project_id=2, search_in="title")
        self.assertEqual(total, 1500)
        self.assertEqual({row["id"] for row in found}, set(matching))
        self.assertEqual(ids.call_args.args[:3], (("news", ["news"]), "title", None))
