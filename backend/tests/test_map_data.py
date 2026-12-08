import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from fastapi.testclient import TestClient

from services.auth import auth
from services.geo import map_data
from services.geo.geocoder import Geocoder
from services.intelligence import evidence_links
import main
from test_geo_gazetteer import SAUDI_PLACES, build_yemen

NOW = datetime.now(timezone.utc)


def _days_ago(days):
    return (NOW - timedelta(days=days)).isoformat()


ROWS = [
    {"id": 1, "title": "Raid on Sanaa", "sentiment": "negative", "published": _days_ago(1), "analysis_status": "success"},
    {"id": 2, "title": "Hadda strike", "sentiment": "negative", "published": _days_ago(3), "analysis_status": "success"},
    {"id": 3, "title": "Sanaa market reopens", "sentiment": "positive", "published": _days_ago(2), "analysis_status": "success"},
    {"id": 4, "title": "Unknown hamlet", "sentiment": "neutral", "published": _days_ago(4), "analysis_status": "success"},
    {"id": 5, "title": "Old story", "sentiment": "mixed", "published": _days_ago(90), "analysis_status": "success"},
]


def mention(article_id, text, place_key, method="exact", role="event_site", parent=None, confidence=0.8, snippet=None):
    return {"article_id": article_id, "mention_text": text, "parent_hint": parent, "country_hint": "Yemen",
            "role": role, "snippet": snippet, "place_key": place_key, "match_method": method, "confidence": confidence}


SANAA, HADDA = "geonames:71137", "osm:n200"
MENTIONS = [
    mention(1, "Sanaa", SANAA, "dominant_city", snippet="A raid on the capital, Sanaa", confidence=0.75),
    mention(2, "Hadda", HADDA, "exact_in_parent", parent="Sanaa", confidence=0.9),
    # Placed at Sanaa only by falling back from an unknown neighborhood.
    mention(2, "Shumaila", SANAA, "parent_fallback", parent="Sanaa", confidence=0.4),
    mention(3, "Sanaa", SANAA, "dominant_city"),
    mention(3, "Sanaa", SANAA, "dominant_city", role="source_origin"),
    mention(4, "Wadi Nowhere", None, "no_match", confidence=0),
    mention(4, "Wadi Nowhere", None, "no_match", confidence=0),
    mention(4, "The Ministry", None, "override_not_a_place", confidence=1.0),
    mention(5, "Sanaa", SANAA, "dominant_city"),
]


def geocoder():
    return Geocoder([*build_yemen(), *SAUDI_PLACES])


class ParseRolesTests(unittest.TestCase):
    def test_roles(self):
        self.assertEqual(map_data.parse_roles(None), ("event_site",))
        self.assertEqual(map_data.parse_roles("mentioned, event_site"), ("event_site", "mentioned"))
        self.assertEqual(map_data.parse_roles("all"), ("event_site", "mentioned", "source_origin"))
        self.assertEqual(map_data.parse_roles("nonsense"), ("event_site",))


class BuildMapTests(unittest.TestCase):
    def setUp(self):
        rows = [dict(row, locations_extracted_at=None if row["id"] == 4 else NOW) for row in ROWS]
        mentions = [item for item in MENTIONS if item["role"] == "event_site"]
        self.result = map_data.build_map(rows, mentions, geocoder())
        self.points = {point["place_key"]: point for point in self.result["points"]}

    def test_one_point_per_place_counting_distinct_articles(self):
        sanaa = self.points[SANAA]
        self.assertEqual(sanaa["article_count"], 4)
        self.assertEqual(sanaa["mention_count"], 4)
        self.assertEqual((sanaa["lat"], sanaa["lon"], sanaa["level"]), (15.3547, 44.2067, "city"))
        self.assertEqual(self.points[HADDA]["article_count"], 1)
        self.assertEqual(self.points[HADDA]["label"], "Haddah, Sanaa")

    def test_sentiment_mix_uses_the_dashboard_buckets(self):
        self.assertEqual(self.points[SANAA]["sentiment"], {"positive": 1, "negative": 2, "neutral": 0, "mixed": 1})
        self.assertEqual(self.points[SANAA]["dominant_sentiment"], "negative")

    def test_fallback_only_articles_are_flagged_approximate(self):
        sanaa = self.points[SANAA]
        self.assertEqual(sanaa["approximate_count"], 1)
        self.assertFalse(sanaa["approximate"])
        only_fallback = map_data.build_map(ROWS, [MENTIONS[2]], geocoder())["points"][0]
        self.assertTrue(only_fallback["approximate"])

    def test_approximate_points_name_what_they_stand_for(self):
        self.assertEqual(self.points[SANAA]["approximate_names"], [{"name": "Shumaila", "article_count": 1}])
        self.assertEqual(self.points[HADDA]["approximate_names"], [])

    def test_fallback_names_fold_spellings_and_skip_precisely_placed_articles(self):
        mentions = [
            mention(1, "Shumaila", SANAA, "parent_fallback", parent="Sanaa"),
            mention(2, "shumaila", SANAA, "parent_fallback", parent="Sanaa"),
            mention(2, "Old Quarter", SANAA, "parent_fallback", parent="Sanaa"),
            # Also named precisely, so not approximate here at all.
            mention(3, "Shumaila", SANAA, "parent_fallback", parent="Sanaa"),
            mention(3, "Sanaa", SANAA, "dominant_city"),
        ]
        point = map_data.build_map(ROWS, mentions, geocoder())["points"][0]
        self.assertEqual(point["approximate_count"], 2)
        self.assertEqual(point["approximate_names"], [
            {"name": "Shumaila", "article_count": 2}, {"name": "Old Quarter", "article_count": 1},
        ])

    def test_top_articles_are_the_most_recent_with_their_snippet(self):
        top = self.points[SANAA]["top_articles"]
        self.assertEqual([article["id"] for article in top], [1, 3, 2])
        self.assertEqual(top[0]["snippet"], "A raid on the capital, Sanaa")

    def test_the_article_list_can_be_capped_or_complete(self):
        rows = [dict(row, locations_extracted_at=NOW) for row in ROWS]
        mentions = [item for item in MENTIONS if item["role"] == "event_site"]
        capped = map_data.build_map(rows, mentions, geocoder(), article_limit=2)["points"][0]
        self.assertEqual([article["id"] for article in capped["top_articles"]], [1, 3])
        complete = map_data.build_map(rows, mentions, geocoder(), article_limit=None)["points"][0]
        self.assertEqual([article["id"] for article in complete["top_articles"]], [1, 3, 2, 5])

    def test_unplaced_mentions_are_grouped_and_not_a_place_is_left_out(self):
        self.assertEqual(self.result["unplaced"], [{
            "mention": "Wadi Nowhere", "parent_hint": None, "country_hint": "Yemen",
            "method": "no_match", "article_count": 1, "role": "event_site", "snippet": None,
            "articles": [{"id": 4, "title": "Unknown hamlet", "published": ROWS[3]["published"]}],
        }])

    def test_unplaced_entries_carry_context(self):
        mentions = [
            mention(4, "Wadi Nowhere", None, "no_match", snippet=None),
            mention(1, "Wadi Nowhere", None, "no_match", snippet="fighting near Wadi Nowhere"),
            mention(3, "Wadi Nowhere", None, "no_match"),
            mention(2, "Wadi Nowhere", None, "no_match"),
            mention(5, "Elsewhere", None, "ambiguous"),
        ]
        result = map_data.build_map(ROWS, mentions, geocoder())
        wadi = result["unplaced"][0]
        self.assertEqual(wadi["snippet"], "fighting near Wadi Nowhere")
        self.assertEqual(wadi["role"], "event_site")
        # Newest first, at most three.
        self.assertEqual([article["id"] for article in wadi["articles"]], [1, 3, 2])
        self.assertEqual(wadi["articles"][0]["title"], "Raid on Sanaa")
        self.assertEqual(result["summary"]["unplaced_total"], 2)

    def test_unplaced_rows_split_by_country_hint(self):
        # A correction is keyed by the country hint too, so one row must not
        # cover articles a single override couldn't reach.
        mentions = [
            mention(1, "Wadi Nowhere", None, "no_match"),
            dict(mention(2, "Wadi Nowhere", None, "no_match"), country_hint="Saudi Arabia"),
            dict(mention(3, "Wadi Nowhere", None, "no_match"), country_hint="YE"),
        ]
        rows = {(entry["country_hint"], entry["article_count"])
                for entry in map_data.build_map(ROWS, mentions, geocoder())["unplaced"]}
        self.assertEqual(rows, {("Yemen", 2), ("Saudi Arabia", 1)})

    def test_summary(self):
        self.assertEqual(self.result["summary"], {
            "articles_in_scope": 5, "articles_located": 4, "articles_with_points": 4,
            "points": 2, "mentions_placed": 5, "mentions_unplaced": 1, "unplaced_total": 1,
        })

    def test_arabic_labels(self):
        points = map_data.build_map(ROWS, [MENTIONS[1]], geocoder(), locale="ar")["points"]
        self.assertEqual(points[0]["label"], "حدة، صنعاء")

    def test_points_carry_the_city_they_are_listed_under(self):
        self.assertEqual((self.points[SANAA]["city_key"], self.points[SANAA]["city_label"]), (SANAA, "Sanaa"))
        self.assertEqual((self.points[HADDA]["city_key"], self.points[HADDA]["city_label"]), (SANAA, "Sanaa"))
        arabic = map_data.build_map(ROWS, [MENTIONS[1]], geocoder(), locale="ar")["points"][0]
        self.assertEqual(arabic["city_label"], "صنعاء")

    def test_each_point_carries_its_articles_per_day(self):
        sanaa = self.points[SANAA]["daily"]
        day = lambda days: _days_ago(days)[:10]  # noqa: E731
        self.assertEqual(list(sanaa), sorted([day(90), day(3), day(2), day(1)]))
        self.assertEqual(sanaa[day(3)], {
            "count": 1, "approximate": 1, "approximate_names": {"Shumaila": 1},
            "sentiment": {"positive": 0, "negative": 1, "neutral": 0, "mixed": 0},
        })
        self.assertNotIn("approximate_names", sanaa[day(1)])
        # Every article sits on exactly one day.
        self.assertEqual(sum(entry["count"] for entry in sanaa.values()), self.points[SANAA]["article_count"])
        self.assertEqual(self.points[SANAA]["top_articles"][0]["day"], day(1))

    def test_points_carry_their_event_types_and_the_busiest_one(self):
        def event(row, kind):
            return dict(row, locations_extracted_at=NOW, insight_json={"event": {"type": kind}})

        rows = [
            event(ROWS[0], "airstrike_shelling"), event(ROWS[1], "protest"),
            event(ROWS[2], "protest"), event(ROWS[3], "not_a_type"), dict(ROWS[4], locations_extracted_at=NOW),
        ]
        sanaa = next(point for point in map_data.build_map(rows, MENTIONS, geocoder())["points"]
                     if point["place_key"] == SANAA)
        # Article 4 never reaches Sanaa, an unknown type counts as none, and
        # article 5 reports no event.
        self.assertEqual(sanaa["event_types"], {"protest": 2, "airstrike_shelling": 1})
        self.assertEqual(sanaa["dominant_event_type"], "protest")
        self.assertEqual(sanaa["daily"][_days_ago(1)[:10]]["event_types"], {"airstrike_shelling": 1})
        self.assertNotIn("event_types", sanaa["daily"][_days_ago(90)[:10]])
        self.assertEqual({article["id"]: article["event_type"] for article in sanaa["top_articles"]},
                         {1: "airstrike_shelling", 3: "protest", 2: "protest"})
        self.assertIsNone(self.points[SANAA]["dominant_event_type"])

    def test_dominant_event_type_breaks_ties_alphabetically(self):
        self.assertEqual(map_data.dominant_event_type({"protest": 2, "armed_clash": 2, "crime": 1}), "armed_clash")
        self.assertIsNone(map_data.dominant_event_type({}))
        self.assertIsNone(map_data.dominant_event_type({"protest": 0}))

    def test_timeline_counts_placed_articles_per_day(self):
        timeline = self.result["timeline"]
        self.assertEqual((timeline["start"], timeline["end"]), (_days_ago(90)[:10], _days_ago(1)[:10]))
        self.assertEqual(sum(timeline["days"].values()), 4)
        self.assertEqual(timeline["undated"], 0)
        undated = [dict(ROWS[0], published=None, created_at=None)]
        result = map_data.build_map(undated, [MENTIONS[0]], geocoder())
        self.assertEqual(result["timeline"], {"start": None, "end": None, "days": {}, "undated": 1})
        self.assertEqual(result["points"][0]["daily"], {})

    def test_mentions_of_articles_outside_the_scope_are_ignored(self):
        result = map_data.build_map(ROWS[:1], MENTIONS, geocoder())
        self.assertEqual([point["article_count"] for point in result["points"]], [1])


class FakeLocationDb:
    """Answers map_data's two location queries from MENTIONS, honoring the
    article-id, role and place filters the SQL applies."""

    def fetch_all(self, query, params=None):
        query = " ".join(query.split())
        if "locations_extracted_at from articles" in query:
            return [{"id": article_id, "locations_extracted_at": NOW} for article_id in params[0]]
        article_ids, roles = set(params[0]), set(params[1])
        rows = [item for item in MENTIONS if item["article_id"] in article_ids and item["role"] in roles]
        if "select distinct m.article_id" in query:
            if "<> all(" in query:
                rows = [item for item in rows if item["match_method"] not in params[3]]
            return [{"article_id": article_id} for article_id in {item["article_id"] for item in rows if item["place_key"] == params[2]}]
        return rows


class MapAndEvidenceAgreeTests(unittest.TestCase):
    """A point's article_count is what its Articles-page link lists."""

    def setUp(self):
        fake = FakeLocationDb()
        patchers = [
            patch("services.intelligence.intelligence._fetch_project_rows", return_value=[dict(row) for row in ROWS]),
            patch("services.geo.map_data.db.fetch_all", side_effect=fake.fetch_all),
            patch("services.geo.map_data.article_locations.is_ready", return_value=True),
            patch("services.geo.map_data.gazetteer.active_places_with_ancestors",
                  return_value=[*build_yemen(), *SAUDI_PLACES]),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_mention_queries_only_count_articles_still_located(self):
        """An article whose text changed has locations_extracted_at reset;
        its leftover mentions must not reach the map or the place bucket."""
        queries = []
        original = map_data.db.fetch_all

        def spy(query, params=None):
            queries.append(" ".join(query.split()))
            return original(query, params)

        with patch("services.geo.map_data.db.fetch_all", side_effect=spy):
            map_data.get_project_map(3, period="all", roles=map_data.parse_roles("event_site"))
            map_data.article_ids_at_place([1, 2], "geonames:1", ("event_site",))
        mention_queries = [q for q in queries if "from article_location_mentions" in q]
        self.assertEqual(len(mention_queries), 2)
        for query in mention_queries:
            self.assertIn("a.locations_extracted_at is not null", query)

    def test_every_point_matches_its_evidence_link(self):
        for period, roles in (("30d", "event_site"), ("all", "event_site"), ("30d", "all"), ("7d", "event_site,source_origin")):
            result = map_data.get_project_map(3, period=period, roles=map_data.parse_roles(roles))
            self.assertTrue(result["points"], (period, roles))
            for point in result["points"]:
                match = evidence_links.resolve_evidence(3, period=period, filters={
                    "place": point["place_key"], "place_roles": roles,
                })
                self.assertEqual(len(match.article_ids), point["article_count"], (period, roles, point["place_key"]))

    def test_the_period_window_applies(self):
        all_time = map_data.get_project_map(3, period="all", roles=("event_site",))
        month = map_data.get_project_map(3, period="30d", roles=("event_site",))
        sanaa = {result: next(p for p in data["points"] if p["place_key"] == SANAA)["article_count"]
                 for result, data in (("all", all_time), ("30d", month))}
        self.assertEqual(sanaa, {"all": 4, "30d": 3})

    def test_chart_filters_narrow_the_map_too(self):
        result = map_data.get_project_map(3, period="all", filters={"sentiment": "positive"}, roles=("event_site",))
        self.assertEqual([(p["place_key"], p["article_count"]) for p in result["points"]], [(SANAA, 1)])

    def test_the_category_filter_narrows_the_map_and_agrees_with_its_link(self):
        rows = [dict(row, article_category="opinion" if row["id"] == 2 else "event_report") for row in ROWS]
        with patch("services.intelligence.intelligence._fetch_project_rows", return_value=rows):
            result = map_data.get_project_map(3, period="all", filters={"category": "opinion"}, roles=("event_site",))
            self.assertEqual(sorted((p["place_key"], p["article_count"]) for p in result["points"]),
                             sorted([(SANAA, 1), (HADDA, 1)]))
            for point in result["points"]:
                match = evidence_links.resolve_evidence(3, period="all", filters={
                    "category": "opinion", "place": point["place_key"],
                })
                self.assertEqual(len(match.article_ids), point["article_count"])

    def test_a_playback_window_matches_the_points_daily_counts_and_its_link(self):
        """The dashboard's timeline sums a point's `daily` over a window;
        the map and the Articles page asked for that window agree with it."""
        full = map_data.get_project_map(3, period="all", roles=("event_site",))
        start, end = _days_ago(3)[:10], _days_ago(1)[:10]
        window = map_data.get_project_map(3, period="all", filters={"date": f"{start}..{end}"}, roles=("event_site",))
        self.assertTrue(window["points"])
        for point in full["points"]:
            summed = sum(entry["count"] for day, entry in point["daily"].items() if start <= day <= end)
            windowed = next((p["article_count"] for p in window["points"] if p["place_key"] == point["place_key"]), 0)
            self.assertEqual(summed, windowed, point["place_key"])
            match = evidence_links.resolve_evidence(3, period="all", filters={
                "date": f"{start}..{end}", "place": point["place_key"],
            })
            self.assertEqual(len(match.article_ids), windowed, point["place_key"])

    def test_exact_only_drops_fallbacks_and_agrees_with_its_link(self):
        everything = map_data.get_project_map(3, period="all", roles=("event_site",))
        exact = map_data.get_project_map(3, period="all", roles=("event_site",), precision="exact")
        self.assertEqual(exact["precision"], "exact")
        counts = lambda data: {p["place_key"]: p["article_count"] for p in data["points"]}  # noqa: E731
        # Article 2 only reached Sanaa through the Shumaila fallback.
        self.assertEqual(counts(everything)[SANAA], 4)
        self.assertEqual(counts(exact)[SANAA], 3)
        for point in exact["points"]:
            self.assertEqual(point["approximate_count"], 0)
            match = evidence_links.resolve_evidence(3, period="all", filters={
                "place": point["place_key"], "place_precision": "exact",
            })
            self.assertEqual(len(match.article_ids), point["article_count"], point["place_key"])

    def test_place_bucket_defaults_to_event_sites(self):
        match = evidence_links.resolve_evidence(3, period="all", filters={"place": SANAA})
        self.assertEqual(sorted(match.article_ids), [1, 2, 3, 5])

    def test_without_a_gazetteer_the_map_is_empty_but_answers(self):
        with patch("services.geo.map_data.article_locations.is_ready", return_value=False):
            result = map_data.get_project_map(3, period="all")
        self.assertFalse(result["gazetteer_ready"])
        self.assertEqual(result["points"], [])
        self.assertEqual(result["summary"]["articles_in_scope"], 5)


FAKE_USER = {"id": 1, "username": "admin", "role_id": 1, "status": "active"}


class MapRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        main.app.dependency_overrides[auth.get_current_user] = lambda: FAKE_USER
        cls._patchers = [
            patch("services.auth.auth._enforce_csrf"),
            patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view"}),
            patch("services.auth.permissions_store.user_is_full_access", return_value=True),
            patch("main.get_project", return_value={"id": 3}),
        ]
        for patcher in cls._patchers:
            patcher.start()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        main.app.dependency_overrides.clear()
        for patcher in cls._patchers:
            patcher.stop()

    def test_passes_scope_filters_roles_and_locale(self):
        with patch("main.map_data.get_project_map", return_value={"points": []}) as mock_map:
            resp = self.client.get("/api/projects/3/map?period=7d&sentiment=negative&roles=all&locale=ar")
        self.assertEqual(resp.status_code, 200)
        kwargs = mock_map.call_args.kwargs
        self.assertEqual((kwargs["period"], kwargs["run_id"], kwargs["locale"]), ("7d", None, "ar"))
        self.assertEqual(kwargs["filters"]["sentiment"], "negative")
        self.assertIsNone(kwargs["filters"]["category"])
        self.assertEqual(kwargs["roles"], ("event_site", "mentioned", "source_origin"))

    def test_unknown_period_and_locale_are_400(self):
        self.assertEqual(self.client.get("/api/projects/3/map?period=forever").status_code, 400)
        self.assertEqual(self.client.get("/api/projects/3/map?locale=xx").status_code, 400)

    def test_a_run_from_another_project_is_refused(self):
        with patch("main.get_pipeline_run", return_value={"id": "r", "project_id": 9}):
            self.assertEqual(self.client.get("/api/projects/3/map?run_id=r").status_code, 400)
        with patch("main.get_pipeline_run", return_value=None):
            self.assertEqual(self.client.get("/api/projects/3/map?run_id=r").status_code, 404)

    def test_precision_reaches_the_map(self):
        with patch("main.map_data.get_project_map", return_value={"points": []}) as mock_map:
            self.client.get("/api/projects/3/map?period=all&precision=exact")
            self.assertEqual(mock_map.call_args.kwargs["precision"], "exact")
            self.client.get("/api/projects/3/map?period=all&precision=whatever")
            self.assertEqual(mock_map.call_args.kwargs["precision"], "all")

    def test_category_reaches_the_map(self):
        with patch("main.map_data.get_project_map", return_value={"points": []}) as mock_map:
            self.client.get("/api/projects/3/map?period=all&category=opinion")
        self.assertEqual(mock_map.call_args.kwargs["filters"]["category"], "opinion")

    def test_articles_listing_forwards_the_place_bucket(self):
        match = evidence_links.EvidenceMatch(article_ids=[1, 2])
        with patch("main.evidence_links.resolve_evidence", return_value=match) as mock_resolve, \
             patch("main.list_articles", return_value={"articles": [], "total": 0}):
            resp = self.client.get(f"/api/articles?project_id=3&period=30d&place={SANAA}&place_roles=all")
        self.assertEqual(resp.status_code, 200)
        filters = mock_resolve.call_args.kwargs["filters"]
        self.assertEqual((filters["place"], filters["place_roles"]), (SANAA, "all"))
        with patch("main.evidence_links.resolve_evidence", return_value=match) as mock_resolve,              patch("main.list_articles", return_value={"articles": [], "total": 0}):
            self.client.get(f"/api/articles?project_id=3&period=30d&place={SANAA}&place_precision=exact")
        self.assertEqual(mock_resolve.call_args.kwargs["filters"]["place_precision"], "exact")


if __name__ == "__main__":
    unittest.main()
