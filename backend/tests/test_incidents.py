import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from services.actors.registry import Actor
from services.actors.resolver import ActorResolver
from services.geo.gazetteer import Place
from services.geo.geocoder import Geocoder
from services.geo import map_data
from services.incidents import figures, incidents


def _place(key, level, name, parent=None, cc="YE", lat=15.35, lon=44.2):
    return Place(place_key=key, level=level, name=name, country_code=cc, lat=lat, lon=lon, parent_key=parent)


PLACES = [
    _place("c:ye", "country", "Yemen"),
    _place("g:sanaa", "governorate", "Sanaa Governorate", "c:ye"),
    _place("g:taiz", "governorate", "Taiz Governorate", "c:ye"),
    _place("city:sanaa", "city", "Sanaa", "g:sanaa"),
    _place("n:hadda", "neighborhood", "Hadda", "city:sanaa", lat=15.32, lon=44.19),
    _place("n:tahrir", "neighborhood", "Tahrir", "city:sanaa", lat=15.36, lon=44.21),
    _place("city:taiz", "city", "Taiz", "g:taiz", lat=13.58, lon=44.02),
    _place("city:arhab", "city", "Arhab", "g:sanaa", lat=15.6, lon=44.3),
]

RESOLVER = ActorResolver([
    Actor(actor_key="houthis", name_en="Houthis", name_ar="الحوثيون", type="armed_group", country="YE",
          aliases=("Ansar Allah", "Ansarallah")),
    Actor(actor_key="saudi_coalition", name_en="Saudi-led coalition", name_ar="التحالف", type="military", country="SA",
          aliases=()),
])


def _dt(day, hour=9):
    return datetime(2026, 3, day, hour, tzinfo=timezone.utc)


def _row(id_, *, what="Airstrike hits market", event_date="2026-03-10", published=None, actors=(),
         host=None, figures_=(), story_id=None, body_hash=None, status="success", category="event_report",
         title=None, event_type=None):
    event = {"what": what, "event_date": event_date} if what else None
    if event and event_type:
        event["type"] = event_type
    return {
        "id": id_, "url": f"https://{host or f'outlet{id_}.example'}/a/{id_}", "source": "upload.jsonl",
        "source_url": "document://project-document/1", "source_provenance": {}, "author": None,
        "story_id": story_id, "body_hash": body_hash or f"hash-{id_}", "title": title or f"Article {id_}",
        "analysis_status": status, "published_at": published or _dt(10), "sentiment": "negative",
        "article_category": category, "event": event,
        "actors": [{"name": name, "type": "armed_group"} for name in actors],
        "figures": [{"label": label, "value": value} for label, value in figures_],
    }


def _assess(rows, sites, embeddings=None, tiers=None, **kwargs):
    tiers = tiers or {}

    def fake_tiers(rows, project_id=None):
        result = {}
        for row in rows:
            key = incidents.source_group_identity(
                row.get("url"), row.get("source"), row.get("source_url"), row.get("source_provenance"),
            )[0]
            result[key] = tiers.get(key.removeprefix("real:"), "unknown")
        return result

    kwargs.setdefault("window_days", 2)
    kwargs.setdefault("min_articles", 2)
    kwargs.setdefault("high", 0.8)
    kwargs.setdefault("low", 0.65)
    with patch.object(incidents, "trust_tier_by_source_key", side_effect=fake_tiers):
        return incidents.assess_project(1, rows, sites, Geocoder(PLACES), embeddings or {}, RESOLVER, **kwargs)


def _members(result):
    return sorted(sorted(inc["members"]) for inc in result)


class ParseAmountTests(unittest.TestCase):
    def test_plain_and_separators(self):
        self.assertEqual(figures.parse_amount("12")["low"], 12)
        self.assertEqual(figures.parse_amount("1,200 people")["low"], 1200)
        self.assertEqual(figures.parse_amount("١٢ قتيلا")["low"], 12)

    def test_bounds_and_ranges(self):
        self.assertEqual(figures.parse_amount("at least 30"), {"low": 30, "high": None, "approx": False})
        self.assertEqual(figures.parse_amount("ما لا يقل عن 30"), {"low": 30, "high": None, "approx": False})
        self.assertEqual(figures.parse_amount("12-15"), {"low": 12, "high": 15, "approx": False})
        self.assertEqual(figures.parse_amount("about 40")["approx"], True)
        self.assertEqual(figures.parse_amount("2 million")["low"], 2_000_000)
        self.assertEqual(figures.parse_amount("3 آلاف")["low"], 3000)

    def test_no_number_is_none(self):
        self.assertIsNone(figures.parse_amount("dozens"))
        self.assertIsNone(figures.parse_amount("عشرات"))

    def test_kinds(self):
        self.assertEqual(figures.kind_of("people killed"), "killed")
        self.assertEqual(figures.kind_of("قتلى"), "killed")
        self.assertEqual(figures.kind_of("wounded"), "injured")
        self.assertEqual(figures.kind_of("الجرحى"), "injured")
        self.assertIsNone(figures.kind_of("budget"))

    def test_structured_figure_wins(self):
        figure = figures.read_figure({"label": "deaths", "value": "dozens", "kind": "killed", "number": 31})
        self.assertEqual((figure["kind"], figure["low"], figure["high"]), ("killed", 31.0, 31.0))


class StructuredFigureTests(unittest.TestCase):
    """Structured extraction's figure shape (analysis/figure_counts.py) is
    read as is, not re-parsed from the text."""

    def test_min_max_and_arrested_are_read_from_the_extraction_shape(self):
        exact = figures.read_figure({"label": "killed", "value": "eleven", "kind": "killed", "min": 11, "max": 11})
        self.assertEqual((exact["kind"], exact["low"], exact["high"]), ("killed", 11.0, 11.0))
        at_least = figures.read_figure({"label": "held", "value": "at least 30", "kind": "arrested",
                                        "min": 30, "max": None, "approximate": False})
        self.assertEqual((at_least["kind"], at_least["low"], at_least["high"]), ("detained", 30.0, None))
        about = figures.read_figure({"label": "injured", "value": "about 40", "kind": "injured",
                                     "min": 40, "max": 40, "approximate": True})
        self.assertTrue(about["approx"])


class CompareTests(unittest.TestCase):
    def _report(self, id_, origin, value, published, label="killed"):
        return {"article_id": id_, "origin": origin, "source": origin, "published_at": published,
                "figures": [figures.read_figure({"label": label, "value": value})]}

    def test_same_time_disagreement(self):
        rows = figures.compare([self._report(1, "a", "12", _dt(10, 9)), self._report(2, "b", "20", _dt(10, 15))])
        self.assertEqual(rows[0]["status"], "disagree")
        self.assertEqual([v["article_id"] for v in rows[0]["values"]], [1, 2])

    def test_rising_toll_is_not_a_dispute(self):
        rows = figures.compare([self._report(1, "a", "12", _dt(10)), self._report(2, "b", "20", _dt(12))])
        self.assertEqual(rows[0]["status"], "changed_over_time")

    def test_overlapping_values_agree(self):
        rows = figures.compare([
            self._report(1, "a", "at least 12", _dt(10)),
            self._report(2, "b", "15", _dt(10)),
            self._report(3, "c", "about 14", _dt(10)),
        ])
        self.assertEqual(rows[0]["status"], "consistent")

    def test_same_origin_never_disagrees_with_itself(self):
        rows = figures.compare([self._report(1, "a", "12", _dt(10, 9)), self._report(2, "a", "20", _dt(10, 10))])
        self.assertEqual(rows[0]["status"], "changed_over_time")

    def test_arabic_and_english_labels_compare(self):
        rows = figures.compare([
            self._report(1, "a", "12", _dt(10), label="killed"),
            self._report(2, "b", "30", _dt(10), label="قتلى"),
        ])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "disagree")


class EventDayTests(unittest.TestCase):
    def test_precise_event_date(self):
        self.assertEqual(incidents.event_day({"event_date": "2026-03-09"}, _dt(10)), (_dt(9).date(), True))

    def test_month_only_keeps_publish_day_inside_the_month(self):
        self.assertEqual(incidents.event_day({"event_date": "2026-03"}, _dt(10)), (_dt(10).date(), False))

    def test_falls_back_to_publish_day(self):
        self.assertEqual(incidents.event_day({}, _dt(10)), (_dt(10).date(), False))
        self.assertEqual(incidents.event_day({}, None), (None, False))


class GroupingTests(unittest.TestCase):
    def test_same_place_same_day_shared_actor_groups(self):
        rows = [
            _row(1, actors=["Houthis"]),
            _row(2, actors=["Ansar Allah"], published=_dt(10, 14)),
            _row(3, actors=["الحوثيون"], published=_dt(11)),
        ]
        sites = {1: ["n:hadda"], 2: ["city:sanaa"], 3: ["n:hadda"]}
        result = _assess(rows, sites)
        self.assertEqual(_members(result), [[1, 2, 3]])
        incident = result[0]
        self.assertEqual(incident["incident_key"], "inc-1")
        self.assertEqual(incident["first_article_id"], 1)
        self.assertEqual(incident["place"]["place_key"], "n:hadda")
        self.assertEqual(incident["independent_sources"], 3)
        self.assertEqual([a["actor_key"] for a in incident["detail"]["actors"]], ["houthis"])

    def test_different_cities_never_group(self):
        rows = [_row(1, actors=["Houthis"]), _row(2, actors=["Houthis"])]
        self.assertEqual(_assess(rows, {1: ["city:sanaa"], 2: ["city:taiz"]}), [])

    def test_outside_the_date_window_never_groups(self):
        rows = [_row(1, actors=["Houthis"]), _row(2, actors=["Houthis"], event_date="2026-03-20", published=_dt(20))]
        self.assertEqual(_assess(rows, {1: ["city:sanaa"], 2: ["city:sanaa"]}), [])

    def test_same_city_needs_positive_evidence(self):
        # Same city, publish day only (no precise date), no actors, no
        # embeddings: nothing says these are one event.
        rows = [_row(1, event_date=""), _row(2, event_date="")]
        self.assertEqual(_assess(rows, {1: ["city:sanaa"], 2: ["city:sanaa"]}), [])

    def test_different_actors_and_text_split_same_city(self):
        rows = [_row(1, actors=["Houthis"]), _row(2, actors=["Saudi-led coalition"])]
        embeddings = {1: [1.0, 0.0], 2: [0.0, 1.0]}
        self.assertEqual(_assess(rows, {1: ["city:sanaa"], 2: ["city:sanaa"]}, embeddings), [])

    def test_conflicting_event_types_never_group(self):
        rows = [_row(1, actors=["Houthis"], event_type="airstrike"),
                _row(2, actors=["Houthis"], event_type="protest")]
        self.assertEqual(_assess(rows, {1: ["city:sanaa"], 2: ["city:sanaa"]}), [])

    def test_governorate_only_needs_actors_or_close_text(self):
        rows = [_row(1), _row(2)]
        sites = {1: ["city:sanaa"], 2: ["city:arhab"]}  # both in Sanaa Governorate
        self.assertEqual(_assess(rows, sites), [])
        rows = [_row(1, actors=["Houthis"]), _row(2, actors=["Houthis"])]
        self.assertEqual(_members(_assess(rows, sites, {1: [1.0, 0.1], 2: [1.0, 0.12]})), [[1, 2]])

    def test_syndicated_copy_always_joins(self):
        rows = [_row(1, actors=["Houthis"], event_date="2026-03-11"), _row(2, story_id="s1"),
                _row(3, story_id="s1", event_date="")]
        sites = {1: ["city:sanaa"], 2: ["city:sanaa"], 3: ["city:taiz"]}
        result = _assess(rows, sites)
        self.assertEqual(_members(result), [[2, 3]])

    def test_needs_an_event_and_a_site(self):
        rows = [_row(1, actors=["Houthis"]), _row(2, actors=["Houthis"], what=""), _row(3, actors=["Houthis"])]
        self.assertEqual(_assess(rows, {1: ["city:sanaa"], 2: ["city:sanaa"]}), [])

    def test_opinion_and_failed_articles_are_left_out(self):
        rows = [_row(1, actors=["Houthis"]), _row(2, actors=["Houthis"], category="opinion"),
                _row(3, actors=["Houthis"], status="failed")]
        self.assertEqual(_assess(rows, {i: ["city:sanaa"] for i in (1, 2, 3)}), [])


class DescribeTests(unittest.TestCase):
    def test_conflicting_figures_make_it_disputed(self):
        rows = [
            _row(1, actors=["Houthis"], figures_=[("killed", "12")], published=_dt(10, 9)),
            _row(2, actors=["Houthis"], figures_=[("قتلى", "30")], published=_dt(10, 12)),
        ]
        result = _assess(rows, {1: ["city:sanaa"], 2: ["city:sanaa"]},
                         tiers={"outlet1.example": "trusted", "outlet2.example": "trusted"})
        incident = result[0]
        self.assertEqual(incident["certainty"]["level"], "disputed")
        self.assertTrue(incident["has_conflicts"])
        self.assertEqual(incident["detail"]["figures"][0]["status"], "disagree")

    def test_corroborated_by_trusted_sources(self):
        rows = [_row(1, actors=["Houthis"]), _row(2, actors=["Houthis"])]
        result = _assess(rows, {1: ["city:sanaa"], 2: ["city:sanaa"]},
                         tiers={"outlet1.example": "trusted"})
        self.assertEqual(result[0]["certainty"]["level"], "confirmed")

    def test_one_publisher_counts_once(self):
        rows = [_row(1, actors=["Houthis"], host="same.example"),
                _row(2, actors=["Houthis"], host="same.example", published=_dt(10, 15))]
        result = _assess(rows, {1: ["city:sanaa"], 2: ["city:sanaa"]})
        self.assertEqual(result[0]["independent_sources"], 1)
        self.assertEqual(len(result[0]["detail"]["outlets"][0]["articles"]), 2)
        self.assertEqual(result[0]["certainty"]["level"], "unverified")

    def test_timeline_counts_new_sources_per_day(self):
        rows = [
            _row(1, actors=["Houthis"], published=_dt(10)),
            _row(2, actors=["Houthis"], published=_dt(10, 15)),
            _row(3, actors=["Houthis"], published=_dt(11), host="outlet1.example"),
        ]
        result = _assess(rows, {i: ["city:sanaa"] for i in (1, 2, 3)})
        self.assertEqual(result[0]["detail"]["timeline"], [
            {"date": "2026-03-10", "articles": 2, "sources": 2, "new_sources": 2},
            {"date": "2026-03-11", "articles": 1, "sources": 1, "new_sources": 0},
        ])

    def test_first_report_is_the_earliest_published(self):
        rows = [_row(1, actors=["Houthis"], published=_dt(11)), _row(2, actors=["Houthis"], published=_dt(10))]
        result = _assess(rows, {1: ["city:sanaa"], 2: ["city:sanaa"]})
        self.assertEqual(result[0]["first_article_id"], 2)
        self.assertEqual(result[0]["incident_key"], "inc-1")


class MapIncidentsTests(unittest.TestCase):
    def test_point_lists_its_incidents(self):
        rows = [{"id": 1, "title": "a", "published": "2026-03-10"}, {"id": 2, "title": "b", "published": "2026-03-10"}]
        mentions = [
            {"article_id": 1, "place_key": "city:sanaa", "role": "event_site", "match_method": "exact"},
            {"article_id": 2, "place_key": "city:sanaa", "role": "event_site", "match_method": "exact"},
        ]
        summary = {"incident_key": "inc-1", "title": "Airstrike", "article_count": 4, "independent_sources": 3,
                   "certainty": {"level": "likely"}, "has_conflicts": False, "event_date_start": "2026-03-10"}
        result = map_data.build_map(rows, mentions, Geocoder(PLACES), incident_of={1: summary, 2: summary})
        self.assertEqual(result["points"][0]["incidents"], [{
            "incident_key": "inc-1", "title": "Airstrike", "article_count": 4, "independent_sources": 3,
            "certainty": "likely", "has_conflicts": False, "event_date_start": "2026-03-10", "articles_here": 2,
        }])

    def test_no_incidents_is_an_empty_list(self):
        rows = [{"id": 1, "title": "a"}]
        mentions = [{"article_id": 1, "place_key": "city:sanaa", "role": "event_site", "match_method": "exact"}]
        self.assertEqual(map_data.build_map(rows, mentions, Geocoder(PLACES))["points"][0]["incidents"], [])


class ArticleFilterTests(unittest.TestCase):
    """GET /api/articles?incident=: an incident's "View all" opens exactly
    its own articles, narrowed further by any other filter already applied."""

    def test_filter_is_the_incidents_articles_intersected_with_any_match(self):
        import main
        from fastapi import HTTPException

        with patch.object(incidents, "article_ids_for_incident", return_value=[4, 7, 9]) as lookup:
            self.assertEqual(main._with_incident_filter(3, None, "inc-4"), [4, 7, 9])
            self.assertEqual(main._with_incident_filter(3, [1, 7, 9], "inc-4"), [7, 9])
            lookup.assert_called_with(3, "inc-4")
        self.assertEqual(main._with_incident_filter(3, [1, 2], "  "), [1, 2])
        with self.assertRaises(HTTPException):
            main._with_incident_filter(None, None, "inc-4")

    def test_listing_pages_and_searches_in_the_query(self):
        calls = []

        def fetch_all(query, params=None):
            calls.append((" ".join(query.split()), params))
            return []

        with patch.object(incidents, "_has_tables", return_value=True), \
                patch.object(incidents.db, "fetch_all", side_effect=fetch_all), \
                patch.object(incidents.db, "fetch_one", return_value={"n": 42}) as fetch_one:
            incidents.list_incidents(3, limit=25, offset=50, conflicts_only=True, query="50%_off",
                                     event_types=["airstrike_shelling", " "])
            total = incidents.count_matching_incidents(3, conflicts_only=True, query="50%_off",
                                                       event_types=["airstrike_shelling"])
        query, params = calls[0]
        self.assertIn("has_conflicts", query)
        self.assertIn("title ilike %s", query)
        self.assertIn("event_type = any(%s)", query)
        self.assertTrue(query.endswith("limit %s offset %s"))
        # LIKE wildcards in the search are matched literally.
        self.assertEqual(params, (3, "%50\\%\\_off%", "%50\\%\\_off%", "%50\\%\\_off%", ["airstrike_shelling"], 25, 50))
        self.assertEqual(total, 42)
        count_query, count_params = fetch_one.call_args.args
        self.assertIn("count(*)", count_query)
        self.assertEqual(count_params, params[:-2])

    def test_no_search_lists_everything_and_clamps_the_page(self):
        with patch.object(incidents, "_has_tables", return_value=True), \
                patch.object(incidents.db, "fetch_all", return_value=[]) as fetch_all:
            incidents.list_incidents(3, limit=9999, offset=-5)
        query, params = fetch_all.call_args.args
        self.assertNotIn("ilike", query)
        self.assertEqual(params, (3, 500, 0))

    def test_route_passes_paging_and_search_and_returns_the_total(self):
        import main
        from fastapi.testclient import TestClient
        from services.auth import auth

        main.app.dependency_overrides[auth.get_current_user] = lambda: {"id": 1, "username": "admin", "role_id": 1, "status": "active"}
        self.addCleanup(main.app.dependency_overrides.clear)
        with patch("services.auth.auth._enforce_csrf"),                 patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view"}),                 patch("services.auth.permissions_store.user_is_full_access", return_value=True),                 patch.object(main, "_ensure_project_visible"),                 patch.object(incidents, "list_incidents", return_value=[]) as listing,                 patch.object(incidents, "count_matching_incidents", return_value=73) as count,                 patch.object(incidents, "incident_counts", return_value={"total": 90}):
            response = TestClient(main.app).get("/api/projects/3/incidents?limit=25&offset=25&q=sanaa&event_types=protest,riot")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 73)
        filters = {"conflicts_only": False, "query": "sanaa", "event_types": ["protest", "riot"],
                   "date_from": None, "date_to": None}
        listing.assert_called_once_with(3, limit=25, offset=25, **filters)
        count.assert_called_once_with(3, **filters)

    def test_date_range_keeps_incidents_overlapping_it(self):
        from datetime import date
        with patch.object(incidents, "_has_tables", return_value=True),                 patch.object(incidents.db, "fetch_all", return_value=[]) as fetch_all:
            incidents.list_incidents(3, limit=25, date_from=date(2026, 11, 2), date_to=date(2026, 11, 8))
        query, params = fetch_all.call_args.args
        # Overlap: the incident ends on/after the start and starts on/before the end,
        # falling back to its publish days when it has no event date.
        self.assertIn("coalesce(event_date_end, event_date_start, (last_published_at", query)
        self.assertIn(">= %s", query)
        self.assertIn("coalesce(event_date_start, (first_published_at", query)
        self.assertIn("<= %s", query)
        self.assertEqual(params, (3, date(2026, 11, 2), date(2026, 11, 8), 25, 0))
        with patch.object(incidents, "_has_tables", return_value=True),                 patch.object(incidents.db, "fetch_all", return_value=[]) as fetch_all:
            incidents.list_incidents(3, limit=25, date_from=date(2026, 11, 2))
        query, params = fetch_all.call_args.args
        self.assertNotIn("<= %s", query)
        self.assertEqual(params, (3, date(2026, 11, 2), 25, 0))

    def test_route_parses_the_date_range(self):
        import main
        from datetime import date
        from fastapi.testclient import TestClient
        from services.auth import auth

        main.app.dependency_overrides[auth.get_current_user] = lambda: {"id": 1, "username": "admin", "role_id": 1, "status": "active"}
        self.addCleanup(main.app.dependency_overrides.clear)
        with patch("services.auth.auth._enforce_csrf"),                 patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view"}),                 patch("services.auth.permissions_store.user_is_full_access", return_value=True),                 patch.object(main, "_ensure_project_visible"),                 patch.object(incidents, "list_incidents", return_value=[]) as listing,                 patch.object(incidents, "count_matching_incidents", return_value=0),                 patch.object(incidents, "incident_counts", return_value={"total": 0}):
            client = TestClient(main.app)
            response = client.get("/api/projects/3/incidents?date_from=2026-11-01&date_to=2026-11-30")
            reversed_range = client.get("/api/projects/3/incidents?date_from=2026-11-30&date_to=2026-11-01")
            malformed = client.get("/api/projects/3/incidents?date_from=yesterday")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(listing.call_args.kwargs["date_from"], date(2026, 11, 1))
        self.assertEqual(listing.call_args.kwargs["date_to"], date(2026, 11, 30))
        self.assertEqual(reversed_range.status_code, 400)
        self.assertEqual(malformed.status_code, 422)

    def test_export_lists_the_filtered_incidents_with_their_articles(self):
        from datetime import date
        incident_row = {
            "incident_key": "inc-4", "title": "Airstrike in Haddah", "event_type": "airstrike_shelling",
            "event_date_start": date(2026, 10, 2), "event_date_end": date(2026, 10, 3), "article_count": 3,
            "independent_sources": 2, "certainty_level": "disputed", "has_conflicts": True,
            "first_published_at": None, "last_published_at": None,
            "detail": {"place": {"label_en": "Haddah, Sanaa"}, "certainty_reasons": ["figures_disagree"],
                       "sites": [{"label_en": "Haddah, Sanaa", "articles": 3}],
                       "actors": [{"label": "Houthis", "articles": 2}]},
        }
        members = [
            {"incident_key": "inc-4", "id": 7, "title": "First", "url": "https://www.reuters.com/a", "source": "f.jsonl",
             "source_provenance": None, "published_at": datetime(2026, 10, 2, tzinfo=timezone.utc), "sentiment": "negative"},
            {"incident_key": "inc-4", "id": 8, "title": "Second", "url": "document://x", "source": "upload.pdf",
             "source_provenance": None, "published_at": None, "sentiment": None},
        ]
        calls = []

        def fetch_all(query, params=None):
            calls.append((" ".join(query.split()), params))
            return [incident_row] if len(calls) == 1 else members

        with patch.object(incidents, "_has_tables", return_value=True), \
                patch.object(incidents, "EXPORT_MAX_ARTICLES", 1), \
                patch.object(incidents.db, "fetch_all", side_effect=fetch_all):
            exported = incidents.incidents_for_export(3, conflicts_only=True, date_from=date(2026, 10, 1))
        query, params = calls[0]
        self.assertIn("has_conflicts", query)
        self.assertEqual(params, (3, date(2026, 10, 1), incidents.EXPORT_MAX_INCIDENTS))
        self.assertEqual(calls[1][1], (3, ["inc-4"]))
        [incident] = exported
        self.assertEqual(incident["certainty"]["level"], "disputed")
        self.assertEqual(incident["sites"][0]["label_en"], "Haddah, Sanaa")
        self.assertEqual(incident["actors"][0]["label"], "Houthis")
        # Capped list, full count kept.
        self.assertEqual(incident["article_count"], 3)
        self.assertEqual([a["id"] for a in incident["articles"]], [7])
        self.assertEqual(incident["articles"][0]["source"], "reuters.com")

    def test_export_job_translates_then_renders_the_filtered_incidents(self):
        import main
        from datetime import date
        from fastapi.testclient import TestClient
        from services.auth import auth
        from services.incidents import translation
        from services.reports import pdf_renderer, summary_export_jobs

        main.app.dependency_overrides[auth.get_current_user] = lambda: {"id": 1, "username": "admin", "role_id": 1, "status": "active"}
        self.addCleanup(main.app.dependency_overrides.clear)
        stages = []

        dedupe_keys = []

        def run_now(*, project_id, user_id, work, dedupe_key=None):
            dedupe_keys.append(dedupe_key)
            pdf, filename = work(lambda stage, done=None, total=None: stages.append(stage))
            return {"export_id": "job-1", "status": "done", "filename": filename, "pdf": pdf}

        with patch("services.auth.auth._enforce_csrf"), \
                patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view"}), \
                patch("services.auth.permissions_store.user_is_full_access", return_value=True), \
                patch.object(main, "_ensure_project_visible"), \
                patch.object(main, "get_project", return_value={"id": 3, "name": "Yemen watch"}), \
                patch.object(main.page_exports, "localize_project_names", return_value=[{"display_name": "مراقبة اليمن"}]), \
                patch.object(incidents, "incidents_for_export", return_value=[{"title": "x"}]) as exporting, \
                patch.object(incidents, "count_matching_incidents", return_value=9), \
                patch.object(translation, "localize_incidents", return_value={"translated": 1, "untranslated": 2}) as localizing, \
                patch.object(pdf_renderer, "render_incidents_pdf", return_value=b"%PDF-1.7") as render, \
                patch.object(summary_export_jobs, "start_export", side_effect=run_now):
            client = TestClient(main.app)
            response = client.post(
                "/api/projects/3/incidents/exports?date_from=2026-10-01&date_to=2026-10-31&conflicts_only=true&locale=ar",
                json={"event_type_labels": {"protest": "احتجاج", "bad": 5}},
            )
            reversed_range = client.post("/api/projects/3/incidents/exports?date_from=2026-10-31&date_to=2026-10-01")
            bad_locale = client.post("/api/projects/3/incidents/exports?locale=fr")
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["filename"], "Yemen-watch-incidents-2026-10-01_to_2026-10-31-ar.pdf")
        filters = exporting.call_args.kwargs
        self.assertEqual((filters["date_from"], filters["date_to"], filters["conflicts_only"]),
                         (date(2026, 10, 1), date(2026, 10, 31), True))
        self.assertEqual(localizing.call_args.args[:3], (3, [{"title": "x"}], "ar"))
        self.assertEqual(stages[-1], "rendering")
        self.assertIn("translating_incidents", stages)
        project_shown = render.call_args.args[0]
        self.assertEqual(project_shown["name"], "مراقبة اليمن")
        self.assertEqual(render.call_args.kwargs["total"], 9)
        self.assertEqual(render.call_args.kwargs["locale"], "ar")
        self.assertEqual(render.call_args.kwargs["untranslated"], 2)
        self.assertEqual(render.call_args.kwargs["event_type_labels"], {"protest": "احتجاج"})
        self.assertEqual(reversed_range.status_code, 400)
        self.assertEqual(bad_locale.status_code, 400)
        # Keyed on what the PDF depends on, so a repeat click reuses a running job.
        self.assertTrue(dedupe_keys[0].startswith("incidents:"))
        self.assertIn('"ar"', dedupe_keys[0])
        self.assertIn("2026-10-01", dedupe_keys[0])

    def test_a_running_export_is_reused_for_the_same_user_and_key(self):
        import threading
        from services.reports import summary_export_jobs

        release = threading.Event()
        self.addCleanup(release.set)

        def slow(progress):
            release.wait(5)
            return b"%PDF", "x.pdf"

        first = summary_export_jobs.start_export(project_id=3, user_id=1, work=slow, dedupe_key="k")
        again = summary_export_jobs.start_export(project_id=3, user_id=1, work=slow, dedupe_key="k")
        other_user = summary_export_jobs.start_export(project_id=3, user_id=2, work=slow, dedupe_key="k")
        other_key = summary_export_jobs.start_export(project_id=3, user_id=1, work=slow, dedupe_key="k2")
        no_key = summary_export_jobs.start_export(project_id=3, user_id=1, work=slow)
        no_key_again = summary_export_jobs.start_export(project_id=3, user_id=1, work=slow)
        self.assertEqual(again["export_id"], first["export_id"])
        self.assertTrue(again["deduplicated"])
        self.assertNotIn("deduplicated", first)
        self.assertEqual(len({first["export_id"], other_user["export_id"], other_key["export_id"],
                              no_key["export_id"], no_key_again["export_id"]}), 5)

    def test_export_job_status_and_file_are_only_for_its_owner(self):
        import main
        from fastapi.testclient import TestClient
        from services.auth import auth
        from services.reports import summary_export_jobs

        main.app.dependency_overrides[auth.get_current_user] = lambda: {"id": 1, "username": "admin", "role_id": 1, "status": "active"}
        self.addCleanup(main.app.dependency_overrides.clear)
        job = {"id": "job-1", "status": "done", "stage": "done", "done": None, "total": None, "error": None,
               "filename": "x.pdf", "pdf": b"%PDF-1.7"}
        with patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view"}), \
                patch("services.auth.permissions_store.user_is_full_access", return_value=True), \
                patch.object(main, "_ensure_project_visible"), \
                patch.object(summary_export_jobs, "get_export",
                             side_effect=lambda export_id, **kw: job if export_id == "job-1" else None):
            client = TestClient(main.app)
            status = client.get("/api/projects/3/incidents/exports/job-1")
            file = client.get("/api/projects/3/incidents/exports/job-1/file")
            missing = client.get("/api/projects/3/incidents/exports/other")
        self.assertEqual(status.json()["status"], "done")
        self.assertEqual(file.content, b"%PDF-1.7")
        self.assertEqual(file.headers["content-type"], "application/pdf")
        self.assertEqual(missing.status_code, 404)

    def test_localize_incidents_translates_what_is_not_in_the_locale(self):
        from services.incidents import translation

        incident = {
            "title": "Airstrike on a market",
            "place": {"label_en": "Haddah, Sanaa", "label_ar": "حدة، صنعاء"},
            "sites": [{"label_en": "Haddah, Sanaa", "label_ar": "حدة، صنعاء"}, {"label_en": "Old Port", "label_ar": None}],
            "actors": [{"name_en": "Houthis", "name_ar": "الحوثيون", "label": "Houthis"},
                       {"label": "Mohammed Ali"}],
            "articles": [{"title": "Twelve killed"}, {"title": "غارة على سوق"}],
        }
        calls = []

        def translate(project_id, labels, locale):
            calls.append(list(labels))
            known = {"Airstrike on a market": "غارة على سوق", "Twelve killed": "مقتل اثني عشر",
                     "Mohammed Ali": "محمد علي"}
            return {label: known.get(label, label) for label in labels}

        progress = []
        with patch.object(translation, "translate_labels", side_effect=translate):
            result = translation.localize_incidents(3, [incident], "ar",
                                                    progress=lambda done, total: progress.append((done, total)))
        # Only text not already in Arabic goes to the model; registry actors use their own Arabic name.
        self.assertEqual(calls, [["Airstrike on a market", "Mohammed Ali", "Old Port", "Twelve killed"]])
        self.assertEqual(incident["title"], "غارة على سوق")
        self.assertEqual([a["title"] for a in incident["articles"]], ["مقتل اثني عشر", "غارة على سوق"])
        self.assertEqual([a["display_name"] for a in incident["actors"]], ["الحوثيون", "محمد علي"])
        self.assertEqual(incident["place"]["display_label"], "حدة، صنعاء")
        # A text the model couldn't translate keeps its wording and is counted.
        self.assertEqual(incident["sites"][1]["display_label"], "Old Port")
        self.assertEqual(result, {"translated": 3, "untranslated": 1})
        self.assertEqual(progress[-1], (4, 4))

    def test_localize_incidents_counts_a_translation_keeping_an_acronym_as_translated(self):
        from services.incidents import translation
        incident = {"title": "CNN: strike hits Rafah", "place": None, "sites": [], "actors": [], "articles": []}
        with patch.object(translation, "translate_labels",
                          side_effect=lambda pid, labels, loc: {label: "CNN: غارة على رفح" for label in labels}):
            result = translation.localize_incidents(3, [incident], "ar")
        self.assertEqual(incident["title"], "CNN: غارة على رفح")
        self.assertEqual(result, {"translated": 1, "untranslated": 0})

    def test_localize_incidents_is_bounded_and_puts_incident_texts_before_headlines(self):
        from services.incidents import translation
        incident = {
            "title": "Zeta incident", "place": None, "sites": [], "actors": [{"label": "Yankee group"}],
            "articles": [{"title": "Alpha headline"}, {"title": "Beta headline"}],
        }
        sent = []

        def translate(pid, labels, loc):
            sent.extend(labels)
            return {label: "مترجم" for label in labels}

        with patch.object(translation, "MAX_TEXTS", 3), patch.object(translation, "CHUNK", 1), \
                patch.object(translation, "translate_labels", side_effect=translate):
            result = translation.localize_incidents(3, [incident], "ar")
        # Incident-level texts first, then headlines, cut at the budget.
        self.assertEqual(sent, ["Yankee group", "Zeta incident", "Alpha headline"])
        self.assertEqual(incident["articles"][1]["title"], "Beta headline")
        self.assertEqual(result, {"translated": 3, "untranslated": 1})

        # Past the deadline no further chunk starts; the rest keep their wording.
        incident = {"title": "Zeta incident", "place": None, "sites": [], "actors": [],
                    "articles": [{"title": "Alpha headline"}]}
        sent.clear()
        clock = iter([0.0, 1.0, 1000.0, 1000.0])
        with patch.object(translation, "CHUNK", 1), patch.object(translation, "DEADLINE_SECONDS", 10), \
                patch.object(translation, "_now", side_effect=lambda: next(clock)), \
                patch.object(translation, "translate_labels", side_effect=translate):
            result = translation.localize_incidents(3, [incident], "ar")
        self.assertEqual(sent, ["Zeta incident"])
        self.assertEqual(incident["articles"][0]["title"], "Alpha headline")
        self.assertEqual(result, {"translated": 1, "untranslated": 1})

    def test_localize_incidents_makes_no_call_when_everything_is_in_the_locale(self):
        from services.incidents import translation
        incident = {"title": "Port closure", "place": None, "sites": [], "actors": [{"label": "Navy"}],
                    "articles": [{"title": "Port shut"}]}
        with patch.object(translation, "translate_labels") as translate:
            result = translation.localize_incidents(3, [incident], "en")
        translate.assert_not_called()
        self.assertEqual(result, {"translated": 0, "untranslated": 0})
        self.assertEqual(incident["actors"][0]["display_name"], "Navy")

    def test_counts_cover_every_incident_by_level(self):
        rows = [
            {"certainty_level": "disputed", "n": 2, "conflicts": 2},
            {"certainty_level": "likely", "n": 5, "conflicts": 0},
        ]
        with patch.object(incidents, "_has_tables", return_value=True), \
                patch.object(incidents.db, "fetch_all", return_value=rows):
            counts = incidents.incident_counts(3)
        self.assertEqual(counts["total"], 7)
        self.assertEqual(counts["with_conflicts"], 2)
        self.assertEqual(counts["by_certainty"]["likely"], 5)
        self.assertEqual(counts["by_certainty"]["confirmed"], 0)


if __name__ == "__main__":
    unittest.main()
