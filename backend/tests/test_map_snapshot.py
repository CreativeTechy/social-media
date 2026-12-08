"""services/reports/map_snapshot.py - the news map drawn for the summary PDF."""

import math
import unittest

import fitz

from services.reports import map_snapshot
from services.reports.pdf_renderer import SENTIMENT_COLORS

SANAA = {"place_key": "geonames:71137", "name": "Sanaa", "label": "Sanaa", "lat": 15.35, "lon": 44.2,
         "article_count": 24, "dominant_sentiment": "negative", "approximate": False,
         "sentiment": {"positive": 2, "negative": 20, "neutral": 2, "mixed": 0}}
HADDA = {"place_key": "osm:n200", "name": "Hadda", "label": "Hadda, Sanaa", "lat": 15.31, "lon": 44.19,
         "article_count": 6, "dominant_sentiment": "positive", "approximate": False,
         "sentiment": {"positive": 6, "negative": 0, "neutral": 0, "mixed": 0}}
TAIZ = {"place_key": "geonames:taiz", "name": "Taiz", "label": "Taiz", "lat": 13.58, "lon": 44.02,
        "article_count": 12, "dominant_sentiment": "positive", "approximate": True,
        "sentiment": {"positive": 12, "negative": 0, "neutral": 0, "mixed": 0}}
ADEN = {"place_key": "geonames:aden", "name": "Aden", "label": "Aden", "lat": 12.78, "lon": 45.03,
        "article_count": 2, "dominant_sentiment": "neutral", "approximate": True, "sentiment": {}}


class CircleRadiusTests(unittest.TestCase):
    def test_matches_the_dashboard_scale(self):
        # newsMap.js' circleRadius() stops, scaled to print.
        scale = map_snapshot._RADIUS_SCALE
        self.assertAlmostEqual(map_snapshot.circle_radius(1), 7 * scale)
        self.assertAlmostEqual(map_snapshot.circle_radius(25), 14 * scale)
        self.assertAlmostEqual(map_snapshot.circle_radius(10_000), 26 * scale)
        self.assertAlmostEqual(map_snapshot.circle_radius(9), 10.5 * scale)


class SpreadOverlappingTests(unittest.TestCase):
    def setUp(self):
        self.view = map_snapshot._View([SANAA, HADDA, TAIZ, ADEN])

    @staticmethod
    def _assert_apart(test, items):
        for index, a in enumerate(items):
            for b in items[index + 1:]:
                distance = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
                test.assertGreaterEqual(
                    distance, map_snapshot.circle_radius(a["count"]) + map_snapshot.circle_radius(b["count"]) - 0.01,
                    (a["key"], b["key"]))

    def test_every_place_keeps_its_own_circle(self):
        items = map_snapshot.spread_overlapping([HADDA, SANAA, TAIZ], self.view)
        self.assertEqual([(item["key"], item["count"]) for item in items],
                         [("geonames:71137", 24), ("geonames:taiz", 12), ("osm:n200", 6)])
        self._assert_apart(self, items)

    def test_a_moved_circle_remembers_its_place_and_the_bigger_one_moves_less(self):
        items = {item["key"]: item for item in map_snapshot.spread_overlapping([HADDA, SANAA], self.view)}
        sanaa, hadda = items["geonames:71137"], items["osm:n200"]
        self.assertEqual((hadda["anchor_x"], hadda["anchor_y"]), self.view.project(HADDA["lon"], HADDA["lat"]))
        moved = lambda item: math.hypot(item["x"] - item["anchor_x"], item["y"] - item["anchor_y"])
        self.assertGreater(moved(hadda), moved(sanaa))

    def test_places_far_apart_stay_put(self):
        for item in map_snapshot.spread_overlapping([TAIZ, ADEN], self.view):
            self.assertEqual((item["x"], item["y"]), (item["anchor_x"], item["anchor_y"]))
        items = {item["key"]: item for item in map_snapshot.spread_overlapping([TAIZ, ADEN], self.view)}
        self.assertTrue(items["geonames:taiz"]["approximate"])
        # No per-sentiment counts: the point's own dominant sentiment stands.
        self.assertEqual(items["geonames:aden"]["dominant_sentiment"], "neutral")

    def test_neighbouring_places_and_places_on_the_same_spot_are_separated(self):
        """Aley, Baabda and Hazmieh (real data) sit a few km apart, and two
        places can resolve to the very same coordinates."""
        points = [
            {"place_key": "aley", "name": "Aley", "lat": 33.80528, "lon": 35.6, "article_count": 1},
            {"place_key": "baabda", "name": "Baabda", "lat": 33.8341, "lon": 35.54373, "article_count": 1},
            {"place_key": "hazmieh", "name": "Hazmieh", "lat": 33.854099, "lon": 35.5374, "article_count": 1},
            {"place_key": "twin", "name": "Twin", "lat": 33.854099, "lon": 35.5374, "article_count": 1},
            {"place_key": "tripoli", "name": "Tripoli", "lat": 34.43352, "lon": 35.84415, "article_count": 1},
        ]
        items = map_snapshot.spread_overlapping(points, map_snapshot._View(points))
        self.assertEqual(len(items), 5)
        self._assert_apart(self, items)
        for item in items:
            radius = map_snapshot.circle_radius(item["count"])
            self.assertTrue(radius <= item["x"] <= map_snapshot.WIDTH_PT - radius)
            self.assertTrue(radius <= item["y"] <= map_snapshot.HEIGHT_PT - radius)


class PlanLabelsTests(unittest.TestCase):
    def test_names_the_busiest_and_counts_the_rest(self):
        items = [
            {"key": "a", "count": 40, "name": "Sanaa", "x": 100, "y": 50},
            {"key": "b", "count": 30, "name": "Crater", "x": 100, "y": 150},
            {"key": "c", "count": 20, "name": "Taiz", "x": 100, "y": 250},
            {"key": "d", "count": 4, "name": "Saada", "x": 400, "y": 250},
            {"key": "e", "count": 1, "name": "Marib", "x": 400, "y": 50},
        ]
        plan = map_snapshot.plan_labels(items, top_places=2)
        self.assertEqual([(entry["key"], entry["text"]) for entry in plan["names"]], [("a", "Sanaa 40"), ("b", "Crater 30")])
        # Taiz's circle holds its count; Saada's 4 articles draw a circle too
        # small for one, and Marib is under the 3-article threshold anyway.
        self.assertEqual(plan["counts"], ["c"])

    def test_a_name_that_would_cover_another_point_moves_or_drops(self):
        items = [
            {"key": "a", "count": 24, "name": "Sanaa", "x": 200, "y": 150},
            {"key": "b", "count": 1, "name": "East", "x": 230, "y": 150},
        ]
        plan = map_snapshot.plan_labels(items, top_places=1)
        self.assertEqual(plan["names"][0]["side"], "left")

    def test_labels_stay_inside_the_picture(self):
        plan = map_snapshot.plan_labels([{"key": "a", "count": 5, "name": "Edge", "x": map_snapshot.WIDTH_PT - 5, "y": 150}])
        for entry in plan["names"]:
            self.assertLessEqual(entry["box"][2], map_snapshot.WIDTH_PT)
            self.assertGreaterEqual(entry["box"][0], 0)


class AreaGroupsTests(unittest.TestCase):
    # The same places as mapSnapshots.test.js' areaGroups tests: the
    # dashboard has to split them the same way for its pictures to match.
    POINTS = [
        {"place_key": "geonames:sanaa", "lat": 15.35, "lon": 44.21, "article_count": 4},
        {"place_key": "osm:hadda", "lat": 15.31, "lon": 44.19, "article_count": 1},
        {"place_key": "osm:far-edge", "lat": 15.52, "lon": 44.25, "article_count": 1},
        {"place_key": "geonames:aden", "lat": 12.78, "lon": 45.04, "article_count": 6},
        {"place_key": "geonames:taiz", "lat": 13.58, "lon": 44.02, "article_count": 2},
        {"place_key": "nowhere", "article_count": 9},
    ]

    def test_chains_nearby_places_into_one_area_busiest_first(self):
        areas = map_snapshot.area_groups(self.POINTS)
        self.assertEqual([[point["place_key"] for point in area] for area in areas], [
            ["nowhere"],
            ["geonames:aden"],
            ["geonames:sanaa", "osm:far-edge", "osm:hadda"],
            ["geonames:taiz"],
        ])
        self.assertEqual(map_snapshot.area_key("YE", areas[2]), "YE~geonames:sanaa")

    def test_does_not_depend_on_the_order_of_the_points(self):
        keys = lambda points: [map_snapshot.area_key("YE", area) for area in map_snapshot.area_groups(points)]
        self.assertEqual(keys(list(reversed(self.POINTS))), keys(self.POINTS))


class RenderMapPngTests(unittest.TestCase):
    def test_draws_a_png_at_print_resolution(self):
        for locale in ("en", "ar"):
            png = map_snapshot.render_map_png([SANAA, HADDA, TAIZ, ADEN], sentiment_colors=SENTIMENT_COLORS, locale=locale)
            self.assertTrue(png.startswith(b"\x89PNG"), locale)
            pix = fitz.Pixmap(png)
            self.assertEqual(pix.width, round(map_snapshot.WIDTH_PT * map_snapshot.RENDER_DPI / 72))

    def test_a_picture_drawn_elsewhere_is_flattened_and_sized_to_print_width(self):
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 1570, 900), True)
        pix.clear_with(200)
        prepared = fitz.Pixmap(map_snapshot.prepare_map_image(pix.tobytes("png")))
        self.assertFalse(prepared.alpha)
        self.assertEqual((prepared.width, prepared.height), (1570, 900))
        self.assertAlmostEqual(prepared.width * 72 / prepared.xres, map_snapshot.WIDTH_PT, delta=1)
        with self.assertRaises(Exception):
            map_snapshot.prepare_map_image(b"\x89PNG\r\n\x1a\nbroken")

    def test_nothing_to_draw_without_coordinates(self):
        self.assertIsNone(map_snapshot.render_map_png([], sentiment_colors=SENTIMENT_COLORS))
        self.assertIsNone(map_snapshot.render_map_png([dict(SANAA, lat=None)], sentiment_colors=SENTIMENT_COLORS))

    def test_the_view_keeps_some_context_around_a_single_place(self):
        view = map_snapshot._View([SANAA])
        self.assertGreaterEqual(view.span_x, map_snapshot._MIN_SPAN_DEG)
        self.assertLess(view.span_x, 3)
        x, y = view.project(SANAA["lon"], SANAA["lat"])
        self.assertAlmostEqual(x, map_snapshot.WIDTH_PT / 2, delta=1)
        self.assertAlmostEqual(y, map_snapshot.HEIGHT_PT / 2, delta=1)

    def test_each_map_is_zoomed_to_its_own_points(self):
        lebanon = [{"lat": 33.8, "lon": 35.6}, {"lat": 34.43, "lon": 35.84}]
        region = map_snapshot._View(lebanon)
        whole = map_snapshot._View([*lebanon, {"lat": 15.35, "lon": 44.2}])
        self.assertLess(region.span_x * 5, whole.span_x)

    def test_the_bundled_outlines_load(self):
        countries = map_snapshot._country_outlines()
        self.assertTrue(any(country["iso"] == "YE" for country in countries))

    def test_country_names(self):
        self.assertEqual(map_snapshot.country_name("ye"), "Yemen")
        self.assertEqual(map_snapshot.country_name("YE", "ar"), "اليمن")
        self.assertEqual(map_snapshot.country_name("ZZ"), "ZZ")
        self.assertIsNone(map_snapshot.country_name(None))


if __name__ == "__main__":
    unittest.main()
