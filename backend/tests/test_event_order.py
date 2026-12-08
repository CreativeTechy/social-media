import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from fastapi.testclient import TestClient

import main
from services.auth import auth
from services.events import event_order
from services.intelligence import evidence_links

FAKE_USER = {"id": 1, "username": "admin", "role_id": 1, "status": "active"}
DAYS = {1: "2026-11-02", 2: "2026-10-28", 3: None, 4: "2026-11-02", 5: "2026-11-09"}


class OrderByEventDayTests(unittest.TestCase):
    def test_latest_event_first_ties_by_newest_id_undated_last(self):
        self.assertEqual(event_order.order_by_event_day([1, 2, 3, 4, 5], DAYS), [5, 4, 1, 2, 3])

    def test_ascending_keeps_undated_last(self):
        self.assertEqual(event_order.order_by_event_day([1, 2, 3, 4, 5], DAYS, descending=False), [2, 1, 4, 5, 3])


class MatchingSearchIdsTests(unittest.TestCase):
    def test_no_search_means_no_narrowing(self):
        self.assertIsNone(event_order.matching_search_ids(3, [1, 2], "  "))

    def test_searches_only_the_given_ids_without_the_closest_anyway_fallback(self):
        with patch.object(event_order, "search_results", return_value=([{"id": 2}], 1)) as searching:
            self.assertEqual(event_order.matching_search_ids(3, [1, 2], "Taiz"), {2})
        kwargs = searching.call_args.kwargs
        self.assertEqual((kwargs["article_ids"], kwargs["closest_fallback"], kwargs["search_in"]), ([1, 2], False, "all"))

    def test_nothing_to_search_in(self):
        with patch.object(event_order, "search_results") as searching:
            self.assertEqual(event_order.matching_search_ids(3, [], "Taiz"), set())
        searching.assert_not_called()


class _Resolution:
    def __init__(self, label, name_en, name_ar):
        self.label, self.name_en, self.name_ar = label, name_en, name_ar


class _Resolver:
    def resolve(self, name):
        return _Resolution("Hezbollah", "Hezbollah", "حزب الله") if name == "Hizbullah" else None


class _Place:
    def __init__(self, place_key, name, name_en, name_ar, parent_key=None):
        self.place_key, self.name, self.name_en, self.name_ar, self.parent_key = place_key, name, name_en, name_ar, parent_key


class EventSearchTests(unittest.TestCase):
    ROWS = [
        {"id": 1, "title": "Strike on a market", "text": "Body.", "insight_json": {
            "event": {"what": "An airstrike hit a market", "type": "airstrike_shelling", "event_date": "2026-11-02"},
            "actors": [{"name": "Hizbullah", "role": "claimed"}],
            "claims": [{"text": "Twelve were killed", "attributed_to": "health ministry"}]}},
        {"id": 2, "title": "مسيرة", "text": "", "insight_json": '{"event": {"what": "خرج المتظاهرون", "type": "protest"}}'},
        {"id": 3, "title": "Quiet day", "text": "", "insight_json": {}},
    ]

    def _search(self, search, **kwargs):
        places = [_Place("osm:n1", "Haddah", "Haddah", "حدة", "gn:1"), _Place("gn:1", "Sanaa", "Sanaa", "صنعاء")]
        mentions = [{"article_id": 2, "mention_text": "حي حدة", "parent_hint": "", "country_hint": "", "place_key": "osm:n1"}]
        with patch("services.actors.resolver.shared_resolver", return_value=_Resolver()), \
             patch("services.geo.map_data._mention_rows", return_value=mentions), \
             patch("services.geo.gazetteer.active_places_with_ancestors", return_value=places), \
             patch("services.i18n.label_translation._load_cached", return_value={"مسيرة": "March in Taiz"}), \
             patch.object(event_order, "matching_search_ids", return_value={3}) as meaning:
            found = event_order.event_search_ids(7, [dict(row) for row in self.ROWS], search, **kwargs)
        return found, meaning

    def test_searches_analysis_fields_actors_places_translations_and_dates(self):
        cases = {
            "airstrike market": {1},    # what happened
            "health ministry": {1},     # a claim's attribution
            "حزب الله": {1},             # the actor's canonical Arabic name
            "hezbollah": {1},
            "المتظاهرون": {2},           # Arabic "what happened"
            "Sanaa": {2},               # the city a mentioned neighborhood sits in
            "صنعاء": {2},
            "march taiz": {2},          # the title as the page shows it translated
            "2026-11-02": {1},          # the event date
        }
        for search, expected in cases.items():
            with self.subTest(search=search):
                found, _ = self._search(search, locale="en", semantic=False)
                self.assertEqual(found, expected)

    def test_every_word_has_to_appear(self):
        found, _ = self._search("airstrike Sanaa", semantic=False)
        self.assertEqual(found, set())

    def test_event_types_matched_by_label_count(self):
        found, _ = self._search("Shelling", event_types=["protest"], semantic=False)
        self.assertEqual(found, {1, 2})

    def test_meaning_match_only_over_what_the_words_missed(self):
        found, meaning = self._search("airstrike")
        self.assertEqual(found, {1, 3})
        self.assertEqual(meaning.call_args.args[1], [2, 3])

    def test_no_search(self):
        self.assertIsNone(event_order.event_search_ids(7, self.ROWS, " "))


class EventDateSortRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        main.app.dependency_overrides[auth.get_current_user] = lambda: FAKE_USER
        cls._patchers = [
            patch("services.auth.auth._enforce_csrf"),
            patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view"}),
            patch("services.auth.permissions_store.user_is_full_access", return_value=True),
            patch("main._ensure_project_visible"),
            patch("main.article_certainty.certainty_by_article", return_value={}),
        ]
        for patcher in cls._patchers:
            patcher.start()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        main.app.dependency_overrides.clear()
        for patcher in cls._patchers:
            patcher.stop()

    @staticmethod
    def _listing(**kwargs):
        # The database returns the page in its own order; the route restores it.
        rows = [{"id": article_id} for article_id in sorted(kwargs["article_ids"])]
        return {"articles": rows, "total": len(rows), "limit": kwargs["limit"], "offset": 0, "sort": "published.desc"}

    def _get(self, params, found=None):
        match = evidence_links.EvidenceMatch(
            article_ids=[1, 2, 3, 4, 5], event_days=dict(DAYS), rows={i: {"id": i} for i in DAYS},
        )
        with patch.object(evidence_links, "resolve_evidence", return_value=match) as resolve, \
             patch("main.list_articles", side_effect=self._listing) as listing, \
             patch.object(event_order, "event_search_ids", return_value=found) as searching:
            res = self.client.get("/api/articles", params={"project_id": 3, "event_type": "any", **params})
        return res, resolve, listing, searching

    def test_pages_the_match_by_event_day(self):
        res, resolve, listing, _ = self._get({"sort": "event_date.desc", "limit": 2, "offset": 1})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual([row["id"] for row in body["articles"]], [4, 1])
        self.assertEqual([row["event_day"] for row in body["articles"]], ["2026-11-02", "2026-11-02"])
        self.assertEqual((body["total"], body["sort"]), (5, "event_date.desc"))
        self.assertTrue(resolve.call_args.kwargs["with_event_days"])
        self.assertEqual(listing.call_args.kwargs["article_ids"], [4, 1])

    def test_a_search_narrows_before_paging(self):
        res, _, _, searching = self._get({
            "sort": "event_date.desc", "search": "Taiz", "locale": "ar", "search_event_types": "protest, riot",
        }, found={2, 3})
        body = res.json()
        self.assertEqual(([row["id"] for row in body["articles"]], body["total"]), ([2, 3], 2))
        self.assertEqual(searching.call_args.args[2], "Taiz")
        self.assertEqual(len(searching.call_args.args[1]), 5)
        self.assertEqual(searching.call_args.kwargs, {"locale": "ar", "event_types": ["protest", "riot"]})

    def test_other_sorts_are_untouched(self):
        _, resolve, listing, searching = self._get({"sort": "published.desc"})
        self.assertFalse(resolve.call_args.kwargs["with_event_days"])
        self.assertEqual(listing.call_args.kwargs["sort"], "published.desc")
        searching.assert_not_called()


if __name__ == "__main__":
    unittest.main()
