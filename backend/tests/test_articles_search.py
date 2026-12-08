import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from services.articles import articles_search


class BulkScanPagingTests(unittest.TestCase):
    """SEARCH_SCAN_LIMIT is a hard ceiling on how much of the corpus one
    search ever ranks in memory - _fetch_all_articles is this module's own
    bounded reader, distinct from articles_query.MAX_LIMIT which caps a single
    *API* page. A 900-article project exported 100 articles once because a
    bulk reader silently treated a short page as "no more rows" at the wrong
    cap; these pin the paging contract that regression came from."""

    def _fake_db(self, total, columns=("id", "url", "title")):
        rows_all = [{column: f"{column}-{i}" for column in columns} for i in range(total)]

        def fetch_all(sql, params=()):
            limit, offset = params[-2], params[-1]
            return rows_all[offset:offset + limit]

        return fetch_all

    def _run(self, total, call):
        patchers = [
            patch("services.articles.articles_query.config.DATABASE_URL", "postgresql://x"),
            patch("services.articles.articles_query.db.fetch_all", side_effect=self._fake_db(total)),
            patch("services.articles.articles_query.db.fetch_one", return_value={"total": total}),
        ]
        for patcher in patchers:
            patcher.start()
        try:
            return call()
        finally:
            for patcher in patchers:
                patcher.stop()

    def test_search_scan_reaches_its_own_limit_not_the_api_page_cap(self):
        rows = self._run(900, lambda: articles_search._fetch_all_articles(limit=articles_search.SEARCH_SCAN_LIMIT))
        self.assertEqual(len(rows), 900)

    def test_search_scan_still_stops_at_search_scan_limit(self):
        rows = self._run(2500, lambda: articles_search._fetch_all_articles(limit=articles_search.SEARCH_SCAN_LIMIT))
        self.assertEqual(len(rows), articles_search.SEARCH_SCAN_LIMIT)

    def test_source_host_is_resolved_once_not_once_per_page(self):
        """list_article_ids_for_source_host has no index to work with - it
        scans every one of the project's articles. A scan spanning several
        500-row pages (900 rows here) must not redo that full scan on each
        page - see the comment in _fetch_all_articles."""
        with patch(
            "services.articles.articles_search.list_article_ids_for_source_host", return_value=[1, 2, 3],
        ) as mock_resolve:
            self._run(
                900,
                lambda: articles_search._fetch_all_articles(
                    project_id=1, source_host="nytimes.com", limit=articles_search.SEARCH_SCAN_LIMIT,
                ),
            )
        mock_resolve.assert_called_once_with(1, "nytimes.com")


class ScoreSearchRowTests(unittest.TestCase):
    def test_exact_phrase_hit_matches_and_scores_highest(self):
        row = {"title": "Stellantis battery recall", "summary": "", "text": ""}
        score, matched = articles_search._score_search_row(row, "Stellantis battery recall")
        self.assertTrue(matched)
        self.assertGreater(score, 0.9)

    def test_every_keyword_token_must_hit_not_just_one(self):
        """A query like "Stellantis battery" must not match every article
        merely because "Stellantis" (a project's every title) appears alone."""
        row = {"title": "Stellantis quarterly earnings", "summary": "", "text": ""}
        score, matched = articles_search._score_search_row(row, "Stellantis battery")
        self.assertFalse(matched)

    def test_no_overlap_does_not_match(self):
        row = {"title": "Unrelated headline", "summary": "", "text": ""}
        score, matched = articles_search._score_search_row(row, "Stellantis battery")
        self.assertEqual(score, 0.0)
        self.assertFalse(matched)

    def test_empty_blob_does_not_match(self):
        row = {"title": "", "summary": "", "text": ""}
        score, matched = articles_search._score_search_row(row, "Stellantis")
        self.assertEqual(score, 0.0)
        self.assertFalse(matched)


class RankSearchRowsTests(unittest.TestCase):
    def test_matched_rows_are_returned_ranked_by_score(self):
        rows = [
            {"id": 1, "title": "Stellantis quarterly earnings", "summary": "", "text": ""},
            {"id": 2, "title": "Stellantis battery recall widens", "summary": "", "text": ""},
        ]
        ranked, matched = articles_search._rank_search_rows(rows, "Stellantis battery recall")
        self.assertEqual([row["id"] for row in ranked], [2])
        self.assertEqual(matched, ranked)

    def test_no_matches_falls_back_to_the_closest_by_meaning(self):
        rows = [{"id": 1, "title": "Unrelated headline", "summary": "", "text": "", "embedding_json": [0.1, 0.9]}]
        ranked, matched = articles_search._rank_search_rows(rows, "Stellantis battery recall", query_embedding=[1.0, 0.0])
        self.assertEqual(ranked, rows)
        self.assertEqual(matched, rows)

    def test_fallback_is_flagged_and_real_matches_are_not(self):
        unrelated = [{"id": 1, "title": "Unrelated headline", "summary": "", "text": "", "embedding_json": [0.1, 0.9]}]
        *_, used = articles_search._rank_search_rows_detail(unrelated, "kkkkkkkkkk", query_embedding=[1.0, 0.0])
        self.assertTrue(used)
        hit = [{"id": 2, "title": "Stellantis battery recall widens", "summary": "", "text": ""}]
        *_, used = articles_search._rank_search_rows_detail(hit, "Stellantis battery recall", query_embedding=[1.0, 0.0])
        self.assertFalse(used)

    def test_no_matches_and_no_embedding_finds_nothing(self):
        # Without a query embedding every score is zero; "closest anyway"
        # would just be the newest articles.
        rows = [{"id": 1, "title": "Unrelated headline", "summary": "", "text": ""}]
        ranked, matched = articles_search._rank_search_rows(rows, "Stellantis battery recall", query_embedding=[])
        self.assertEqual(ranked, [])
        self.assertEqual(matched, [])

    def test_empty_search_returns_rows_unranked(self):
        rows = [{"id": 1, "title": "Anything"}]
        ranked, matched = articles_search._rank_search_rows(rows, "")
        self.assertEqual(ranked, rows)
        self.assertEqual(matched, [])


class SemanticFloorTests(unittest.TestCase):
    """A meaning match has to stand out from the query's similarity to the
    rest of the corpus, not just clear a fixed cosine: multilingual-e5 puts
    gibberish like "kkkkkkkkkk" at ~0.78 to over half a real project."""

    def _rows(self, scores):
        # 2-d unit vectors whose cosine with [1, 0] is exactly `score`.
        import math
        return [
            {"id": index, "title": "Unrelated headline", "summary": "", "text": "",
             "embedding_json": [score, math.sqrt(1 - score * score)]}
            for index, score in enumerate(scores, start=1)
        ]

    def test_a_query_close_to_everything_matches_nothing(self):
        rows = self._rows([0.79, 0.80, 0.81, 0.79, 0.80, 0.82, 0.78, 0.80, 0.81, 0.83, 0.79, 0.80])
        ranked, matched = articles_search._rank_search_rows(
            rows, "kkkkkkkkkk", query_embedding=[1.0, 0.0], closest_fallback=False,
        )
        self.assertEqual((ranked, matched), ([], []))

    def test_a_match_that_stands_out_from_the_corpus_still_counts(self):
        rows = self._rows([0.79, 0.80, 0.81, 0.79, 0.80, 0.90, 0.78, 0.80, 0.81, 0.77, 0.79, 0.80])
        ranked, _ = articles_search._rank_search_rows(
            rows, "airstrike in Gaza", query_embedding=[1.0, 0.0], closest_fallback=False,
        )
        self.assertEqual([row["id"] for row in ranked], [6])

    def test_the_fixed_threshold_still_applies_when_the_corpus_is_far(self):
        rows = self._rows([0.30, 0.31, 0.29, 0.30, 0.32, 0.60, 0.30, 0.31, 0.28, 0.30, 0.29, 0.30])
        ranked, _ = articles_search._rank_search_rows(
            rows, "airstrike in Gaza", query_embedding=[1.0, 0.0], closest_fallback=False,
        )
        self.assertEqual(ranked, [])

    def test_too_few_candidates_add_the_margin_to_the_threshold(self):
        with patch.object(articles_search.config, "SEARCH_SEMANTIC_MATCH_THRESHOLD", 0.78),              patch.object(articles_search.config, "SEARCH_SEMANTIC_MIN_MARGIN", 0.08):
            self.assertAlmostEqual(articles_search._semantic_floor([0.8, 0.81]), 0.86)

    def test_keyword_matches_do_not_depend_on_the_floor(self):
        rows = self._rows([0.79, 0.80, 0.81, 0.79, 0.80, 0.82, 0.78, 0.80, 0.81, 0.83, 0.79, 0.80])
        rows[0]["title"] = "Stellantis battery recall"
        ranked, _ = articles_search._rank_search_rows(
            rows, "battery recall", query_embedding=[1.0, 0.0], closest_fallback=False,
        )
        self.assertEqual([row["id"] for row in ranked], [1])

    def test_a_filter_never_raises_the_floor(self):
        """Narrowing the list to on-topic articles (an event type, a place)
        must not drop a match that passes the filter: the floor's median is
        measured over the unfiltered scan, not the filtered pool."""
        whole = self._rows([0.84] + [0.72] * 40 + [0.85] * 9)
        unfiltered, _ = articles_search._rank_search_rows(
            whole, "ceasefire talks", query_embedding=[1.0, 0.0], closest_fallback=False,
        )
        filtered_pool = [whole[0], *whole[41:], whole[1], whole[2]]
        filtered, _, _ = articles_search._rank_search_rows_detail(
            filtered_pool, "ceasefire talks", query_embedding=[1.0, 0.0], closest_fallback=False,
            baseline_rows=whole,
        )
        expected = {1, *range(42, 51)}
        self.assertEqual({row["id"] for row in unfiltered}, expected)
        self.assertEqual({row["id"] for row in filtered}, expected)

    def test_a_filtered_search_measures_the_floor_on_the_unfiltered_scan(self):
        whole = self._rows([0.84] + [0.72] * 40 + [0.85] * 9)
        pool = [whole[0], *whole[41:], whole[1], whole[2]]

        def fake_fetch(**kwargs):
            if kwargs.get("article_ids") is not None and kwargs.get("select") != "id":
                return pool  # the filtered candidates
            if kwargs.get("select") == "id, embedding_json":
                self.assertEqual(set(kwargs) - {"project_id", "select", "order"}, set())
                return whole  # the unfiltered baseline
            return [{"id": row["id"]} for row in pool]

        with patch("services.articles.articles_search._fetch_all_articles", side_effect=fake_fetch),              patch("services.articles.articles_search.keyword_match_ids", return_value=[]),              patch("services.articles.articles_search._search_query_embedding", return_value=[1.0, 0.0]):
            ranked, _ = articles_search.search_results(
                search="ceasefire talks", project_id=3, article_ids=[row["id"] for row in pool],
                closest_fallback=False,
            )
        self.assertEqual({row["id"] for row in ranked}, {1, *range(42, 51)})

    def test_an_unfiltered_search_reads_no_separate_baseline(self):
        self.assertIsNone(articles_search._semantic_baseline_rows({"project_id": 3, "sentiment": None, "status": ""}))

    def test_keyword_hits_never_move_the_floor_so_a_filter_only_narrows(self):
        """Older keyword hits are on-topic for the query; counting them into
        the unfiltered median would raise the floor above what a filtered
        search (measured on the scan alone) uses, so adding a filter could
        add meaning matches. Both paths measure the newest unfiltered scan."""
        scan = self._rows([0.72] * 40 + [0.83] * 5)  # ids 41-45: on topic, no keyword
        older_hits = self._rows([0.86] * 105)[45:]  # ids 46-105: keyword hits
        for row in older_hits:
            row["title"] = "Gaza update"
        universe = {row["id"]: row for row in (*scan, *older_hits)}
        negative = set(range(41, 76))

        def passes(row_id, kwargs):
            return kwargs.get("sentiment") != "negative" or row_id in negative

        def fake_fetch(**kwargs):
            if kwargs.get("select") == "id, embedding_json":
                return scan
            if kwargs.get("select") == "id":
                return [{"id": row["id"]} for row in scan if passes(row["id"], kwargs)]
            return [universe[row_id] for row_id in kwargs["article_ids"]]

        def fake_keyword_ids(*_args, **kwargs):
            return [row["id"] for row in older_hits if passes(row["id"], kwargs)]

        def search(**filters):
            with patch("services.articles.articles_search._fetch_all_articles", side_effect=fake_fetch), \
                 patch("services.articles.articles_search.keyword_match_ids", side_effect=fake_keyword_ids), \
                 patch("services.articles.articles_search._search_query_embedding", return_value=[1.0, 0.0]):
                ranked, _ = articles_search.search_results(
                    search="gaza", project_id=3, closest_fallback=False, **filters,
                )
            return {row["id"] for row in ranked}

        unfiltered = search()
        filtered = search(sentiment="negative")
        self.assertTrue(set(range(41, 46)) <= unfiltered)
        self.assertTrue(filtered <= unfiltered)
        self.assertEqual(filtered, negative & unfiltered)


class SearchResultsTests(unittest.TestCase):
    def test_ranks_the_bulk_scan_against_the_search_term(self):
        rows = [
            {"id": 1, "title": "Stellantis quarterly earnings", "summary": "", "text": ""},
            {"id": 2, "title": "Stellantis battery recall widens", "summary": "", "text": ""},
        ]
        # The SQL keyword pass only narrows candidates; the ranking here still
        # decides what matches.
        with patch("services.articles.articles_search._fetch_all_articles", return_value=rows), \
             patch("services.articles.articles_search.keyword_match_ids", return_value=[1, 2]):
            ranked, total = articles_search.search_results(search="Stellantis battery recall")
        self.assertEqual([row["id"] for row in ranked], [2])
        self.assertEqual(total, 1)

    def test_no_search_term_returns_the_full_scan_unranked(self):
        rows = [{"id": 1, "title": "Anything"}]
        with patch("services.articles.articles_search._fetch_all_articles", return_value=rows):
            ranked, total = articles_search.search_results()
        self.assertEqual(ranked, rows)
        self.assertEqual(total, 1)


if __name__ == "__main__":
    unittest.main()
