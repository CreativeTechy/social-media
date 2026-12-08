import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from services.events import events_export
from services.incidents import translation

ROWS = [
    {"id": 1, "title": "Strike on Haddah market", "published": "2026-11-02T08:00:00Z", "sentiment": "negative",
     "insight_json": {"event": {"what": "An airstrike hit a market", "type": "airstrike_shelling"}}},
    {"id": 2, "title": "مسيرة في تعز", "published": "2026-11-05", "sentiment": "neutral",
     "insight_json": '{"event": {"what": "خرج المتظاهرون في تعز", "type": "protest"}}'},
    {"id": 3, "title": "Undated report", "published": None, "created_at": None, "sentiment": "neutral",
     "insight_json": {"event": {"what": "", "type": "protest"}}},
]
MAP = {
    "gazetteer_ready": True,
    "roles": ["event_site"],
    "summary": {"articles_in_scope": 3, "articles_with_points": 2},
    "points": [
        {"place_key": "osm:n1", "label": "Haddah, Sanaa", "name": "Haddah", "country_code": "YE", "lat": 15.31,
         "lon": 44.18, "article_count": 1, "approximate": False, "dominant_sentiment": "negative",
         "sentiment": {"negative": 1}, "top_articles": [{"id": 1, "title": "Strike on Haddah market"}]},
        {"place_key": "geonames:2", "label": "تعز", "name": "تعز", "country_code": "YE", "lat": 13.58,
         "lon": 44.02, "article_count": 1, "approximate": True, "dominant_sentiment": "neutral",
         "sentiment": {"neutral": 1}, "top_articles": [{"id": 2, "title": "مسيرة في تعز"}]},
    ],
}


class CollectEventsTests(unittest.TestCase):
    def _collect(self, filters, locale="en"):
        with patch.object(events_export.evidence_links, "matching_rows", return_value=[dict(row) for row in ROWS]) as rows, \
                patch.object(events_export.map_data, "get_project_map", return_value=MAP) as project_map:
            return events_export.collect_events(3, filters, locale), rows, project_map

    def test_lists_the_pages_rows_newest_first_with_their_places(self):
        export, rows, project_map = self._collect({"event_type": None, "date": "2026-11-01..2026-11-07"})
        self.assertEqual([article["id"] for article in export["articles"]], [2, 1, 3])
        self.assertEqual(export["total"], 3)
        first = export["articles"][1]
        self.assertEqual((first["event_type"], first["what"], first["day"], first["places"]),
                         ("airstrike_shelling", "An airstrike hit a market", "2026-11-02", ["Haddah, Sanaa"]))
        self.assertEqual(export["articles"][0]["event_type"], "protest")
        # "All event types" is the `any` bucket; the map gets the same filters.
        self.assertEqual(rows.call_args.kwargs["filters"], {"event_type": "any", "event_date": "2026-11-01..2026-11-07"})
        self.assertEqual(project_map.call_args.kwargs["filters"], {"event_type": "any", "event_date": "2026-11-01..2026-11-07"})
        self.assertIsNone(project_map.call_args.kwargs["article_limit"])

    def test_lists_and_dates_by_the_event_day(self):
        # Published 11-05 about something that happened 10-28: dated and
        # ordered by the day it happened, latest event first like the page.
        rows = [dict(ROWS[0]), {**ROWS[1], "insight_json": {"event": {"type": "protest", "event_date": "2026-10-28"}}}]
        with patch.object(events_export.evidence_links, "matching_rows", return_value=rows), \
                patch.object(events_export.map_data, "get_project_map", return_value=MAP):
            export = events_export.collect_events(3, {}, "en")
        self.assertEqual([(article["id"], article["day"]) for article in export["articles"]],
                         [(1, "2026-11-02"), (2, "2026-10-28")])

    def test_a_search_narrows_the_list_like_the_pages_search_box(self):
        with patch.object(events_export.event_order, "event_search_ids", return_value={2}) as searching:
            export, _, _ = self._collect({"search": "تعز", "search_event_types": ["protest"]}, locale="ar")
        self.assertEqual([article["id"] for article in export["articles"]], [2])
        self.assertEqual(export["total"], 1)
        self.assertEqual(searching.call_args.args[0], 3)
        self.assertEqual([row["id"] for row in searching.call_args.args[1]], [1, 2, 3])
        self.assertEqual(searching.call_args.args[2], "تعز")
        self.assertEqual(searching.call_args.kwargs, {"locale": "ar", "event_types": ["protest"]})

    def test_a_picked_place_narrows_the_list_but_not_the_map(self):
        export, rows, project_map = self._collect({"event_type": "protest", "place": "geonames:2"})
        self.assertEqual(rows.call_args.kwargs["filters"],
                         {"event_type": "protest", "place": "geonames:2", "place_roles": "event_site"})
        self.assertEqual(project_map.call_args.kwargs["filters"], {"event_type": "protest"})
        self.assertEqual(export["place_label"], "تعز")

    def test_caps_the_list_but_keeps_the_full_count(self):
        with patch.object(events_export, "EXPORT_MAX_ARTICLES", 2):
            export, _, _ = self._collect({})
        self.assertEqual((len(export["articles"]), export["total"]), (2, 3))

    def test_a_failed_map_only_leaves_the_map_out(self):
        with patch.object(events_export.evidence_links, "matching_rows", return_value=[dict(ROWS[0])]), \
                patch.object(events_export.map_data, "get_project_map", side_effect=RuntimeError("down")):
            export = events_export.collect_events(3, {}, "en")
        self.assertIsNone(export["map"])
        self.assertEqual(export["articles"][0]["places"], [])

    def test_date_bounds_open_ends(self):
        self.assertEqual(events_export.date_bounds("2026-11-01..2026-11-07"), ("2026-11-01", "2026-11-07"))
        self.assertEqual(events_export.date_bounds("2026-11-01..9999-12-31"), ("2026-11-01", None))
        self.assertEqual(events_export.date_bounds("0001-01-01..2026-11-07"), (None, "2026-11-07"))
        self.assertEqual(events_export.date_bounds(None), (None, None))


class EventTypeCountsTests(unittest.TestCase):
    def test_counts_only_the_types_the_articles_report_busiest_first(self):
        rows = [dict(row) for row in ROWS] + [
            {"id": 4, "insight_json": {"event": {"type": "not_a_type"}}},
            {"id": 5, "insight_json": {}},
        ]
        with patch.object(events_export.evidence_links, "matching_rows", return_value=rows) as matching:
            counts = events_export.event_type_counts(3, date="2026-11-01..2026-11-07")
        self.assertEqual(counts, [{"type": "protest", "total": 2}, {"type": "airstrike_shelling", "total": 1}])
        self.assertEqual(matching.call_args.kwargs["filters"], {"event_type": "any", "event_date": "2026-11-01..2026-11-07"})

    def test_route(self):
        import main
        from fastapi.testclient import TestClient
        from services.auth import auth

        main.app.dependency_overrides[auth.get_current_user] = lambda: {"id": 1, "username": "admin", "role_id": 1, "status": "active"}
        self.addCleanup(main.app.dependency_overrides.clear)
        with patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view"}), \
                patch("services.auth.permissions_store.user_is_full_access", return_value=True), \
                patch.object(main, "_ensure_project_visible"), \
                patch.object(events_export, "event_type_counts", return_value=[{"type": "protest", "total": 2}]) as counting:
            client = TestClient(main.app)
            ok = client.get("/api/projects/3/events/types?date=2026-11-01..2026-11-07")
            bad = client.get("/api/projects/3/events/types?date=yesterday")
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json(), {"types": [{"type": "protest", "total": 2}]})
        self.assertEqual(counting.call_args.kwargs["date"], "2026-11-01..2026-11-07")
        self.assertEqual(bad.status_code, 400)


class LocalizeEventsTests(unittest.TestCase):
    def _export(self):
        with patch.object(events_export.evidence_links, "matching_rows", return_value=[dict(row) for row in ROWS]), \
                patch.object(events_export.map_data, "get_project_map", return_value=MAP):
            return events_export.collect_events(3, {"place": "osm:n1"}, "ar")

    def test_arabic_report_translates_every_latin_text_and_leaves_arabic_alone(self):
        export = self._export()
        asked = []

        def translate(project_id, labels, locale):
            asked.extend(labels)
            return {label: f"[ar] {label}" for label in labels}

        with patch.object(translation, "translate_labels", side_effect=translate):
            result = events_export.localize_events(3, export, "ar")
        by_id = {article["id"]: article for article in export["articles"]}
        self.assertEqual(by_id[1]["title"], "[ar] Strike on Haddah market")
        self.assertEqual(by_id[1]["what"], "[ar] An airstrike hit a market")
        self.assertEqual(by_id[1]["places"], ["[ar] Haddah, Sanaa"])
        self.assertEqual(export["place_label"], "[ar] Haddah, Sanaa")
        self.assertEqual(by_id[2]["title"], "مسيرة في تعز")
        self.assertNotIn("مسيرة في تعز", asked)
        # Titles and places are asked before "what happened".
        self.assertLess(asked.index("Haddah, Sanaa"), asked.index("An airstrike hit a market"))
        self.assertEqual(result, {"translated": 4, "untranslated": 0})

    def test_a_text_the_model_cannot_translate_is_counted(self):
        export = self._export()
        with patch.object(translation, "translate_labels", side_effect=lambda _p, labels, _l: {label: label for label in labels}):
            result = events_export.localize_events(3, export, "ar")
        self.assertEqual(result, {"translated": 0, "untranslated": 4})
        self.assertEqual(export["articles"][1]["title"], "Strike on Haddah market")

    def test_english_report_translates_the_arabic_texts_only(self):
        export = self._export()
        with patch.object(translation, "translate_labels",
                          side_effect=lambda _p, labels, _l: {label: "Taiz march" for label in labels}) as translate:
            events_export.localize_events(3, export, "en")
        sent = [label for call in translate.call_args_list for label in call.args[1]]
        self.assertTrue(sent)
        self.assertTrue(all(any("؀" <= char <= "ۿ" for char in label) for label in sent))


class EventsPdfTests(unittest.TestCase):
    EXPORT = {
        "articles": [
            {"id": 1, "title": "غارة على سوق حدة", "what": "أصابت غارة جوية سوقًا", "event_type": "airstrike_shelling",
             "day": "2026-11-02", "sentiment": "negative", "places": ["حدة، صنعاء"]},
            {"id": 3, "title": "CNN: تقرير", "what": "", "event_type": None, "day": None, "sentiment": "neutral",
             "places": []},
        ],
        "total": 5,
        "map": MAP,
        "place_label": "حدة، صنعاء",
    }

    def _html(self, locale, **kwargs):
        from services.reports.pdf_renderer import _build_events_html

        return _build_events_html(
            {"id": 3, "name": "مراقبة اليمن" if locale == "ar" else "Yemen watch"}, self.EXPORT,
            filters={"event_type": "airstrike_shelling", "place": "osm:n1", "date_from": "2026-11-01",
                     "date_to": "2026-11-07"},
            locale=locale, type_labels={"airstrike_shelling": "غارة جوية / قصف" if locale == "ar" else "Airstrike / shelling"},
            generated_at="2026-11-09T10:00:00+00:00", images={"YE": "news-map-0.png"}, **kwargs,
        )

    def test_arabic_report_is_arabic_throughout_and_right_to_left(self):
        html = self._html("ar", untranslated=2)
        self.assertIn('dir="rtl"', html)
        self.assertIn("الأحداث - مراقبة اليمن", html)
        for text in ("نوع الحدث: غارة جوية / قصف", "المكان: حدة، صنعاء", "مقالات الأحداث", "الأحدث 2 من أصل 5",
                     "خريطة الأحداث", "اليمن - عدد المقالات: 2", "أصابت غارة جوية سوقًا", "تعذّرت ترجمة 2 من النصوص",
                     "المعرّف", "العنوان وما حدث", "غير معروف", "الفترة: من 1 نوفمبر 2026 إلى 7 نوفمبر 2026",
                     "2 نوفمبر 2026", "تاريخ التصدير: 9 نوفمبر 2026، الساعة 10:00 بالتوقيت العالمي"):
            self.assertIn(text, html)
        for english in ("Event type", "Period", "Title", "Exported", "Unknown", "Events Map", "All event types", "UTC"):
            self.assertNotIn(english, html)
        # No ISO date inside Arabic text: Story's bidi reverses its parts.
        self.assertNotIn("2026-11-0", html)
        # Arabic tables are written right-to-left by hand: the date column
        # comes first in the markup, the ID last.
        header = html[html.index('<table class="events-articles">'):]
        self.assertLess(header.index("التاريخ"), header.index("المعرّف"))
        # A cell starting with Latin letters still hugs the right edge.
        self.assertIn('style="text-align: right;">CNN: تقرير</p>', html)

    def test_english_report(self):
        html = self._html("en")
        self.assertIn('dir="ltr"', html)
        for text in ("Events - Yemen watch", "Event type: Airstrike / shelling", "The newest 2 of 5 articles", "Events Map"):
            self.assertIn(text, html)
        self.assertNotIn("could not be translated", html)

    def test_renders_a_pdf_with_the_map_in_both_languages(self):
        import fitz
        from services.reports.pdf_renderer import render_events_pdf

        for locale in ("en", "ar"):
            with self.subTest(locale=locale):
                pdf = render_events_pdf({"id": 3, "name": "Yemen"}, self.EXPORT, filters={}, locale=locale)
                doc = fitz.open(stream=pdf, filetype="pdf")
                try:
                    self.assertTrue(any(page.get_images() for page in doc))
                finally:
                    doc.close()

    def test_no_articles(self):
        html = self._html("ar").split("مقالات الأحداث")[0]
        self.assertTrue(html)
        from services.reports.pdf_renderer import _build_events_html
        empty = _build_events_html({"id": 3}, {"articles": [], "total": 0, "map": None}, filters={}, locale="ar",
                                   type_labels={}, generated_at="2026-11-09T10:00:00+00:00", images={})
        self.assertIn("لا توجد مقالات تتناول حدثًا ضمن هذه المرشحات.", empty)
        self.assertIn("كل أنواع الأحداث", empty)
        self.assertIn("كل الأوقات", empty)


class EventsExportRouteTests(unittest.TestCase):
    def test_export_job_collects_translates_then_renders(self):
        import main
        from fastapi.testclient import TestClient
        from services.auth import auth
        from services.reports import pdf_renderer, summary_export_jobs

        main.app.dependency_overrides[auth.get_current_user] = lambda: {"id": 1, "username": "admin", "role_id": 1, "status": "active"}
        self.addCleanup(main.app.dependency_overrides.clear)
        stages = []

        def run_now(*, project_id, user_id, work, dedupe_key=None):
            pdf, filename = work(lambda stage, done=None, total=None: stages.append(stage))
            return {"export_id": "job-1", "status": "done", "filename": filename, "pdf": pdf}

        export = {"articles": [], "total": 0, "map": None, "place_label": None}
        with patch("services.auth.auth._enforce_csrf"), \
                patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view"}), \
                patch("services.auth.permissions_store.user_is_full_access", return_value=True), \
                patch.object(main, "_ensure_project_visible"), \
                patch.object(main, "get_project", return_value={"id": 3, "name": "Yemen watch"}), \
                patch.object(main.page_exports, "localize_project_names", return_value=[{"display_name": "مراقبة اليمن"}]), \
                patch.object(events_export, "collect_events", return_value=export) as collecting, \
                patch.object(events_export, "localize_events", return_value={"translated": 1, "untranslated": 2}) as localizing, \
                patch.object(pdf_renderer, "render_events_pdf", return_value=b"%PDF-1.7") as render, \
                patch.object(summary_export_jobs, "start_export", side_effect=run_now):
            client = TestClient(main.app)
            response = client.post(
                "/api/projects/3/events/exports?event_type=protest&date=2026-11-01..9999-12-31&place=osm:n1&locale=ar",
                json={"event_type_labels": {"protest": "احتجاج", "bad": 5}},
            )
            every_type = client.post("/api/projects/3/events/exports?event_type=any")
            bad_date = client.post("/api/projects/3/events/exports?date=last-week")
            bad_type = client.post("/api/projects/3/events/exports?event_type=DROP%20TABLE")
            bad_locale = client.post("/api/projects/3/events/exports?locale=fr")
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["filename"], "Yemen-watch-events-protest-2026-11-01_to_now-ar.pdf")
        self.assertEqual(collecting.call_args_list[0].args,
                         (3, {"event_type": "protest", "date": "2026-11-01..9999-12-31", "place": "osm:n1",
                              "search": None}, "ar"))
        self.assertEqual(localizing.call_args_list[0].args[:3], (3, export, "ar"))
        self.assertEqual(stages[-1], "rendering")
        self.assertIn("translating_events", stages)
        kwargs = render.call_args_list[0].kwargs
        self.assertEqual(render.call_args_list[0].args[0]["name"], "مراقبة اليمن")
        self.assertEqual((kwargs["locale"], kwargs["untranslated"]), ("ar", 2))
        self.assertEqual(kwargs["event_type_labels"], {"protest": "احتجاج"})
        self.assertEqual((kwargs["filters"]["date_from"], kwargs["filters"]["date_to"]), ("2026-11-01", None))
        self.assertEqual(every_type.status_code, 202)
        self.assertIsNone(collecting.call_args_list[1].args[1]["event_type"])
        self.assertEqual(bad_date.status_code, 400)
        self.assertEqual(bad_type.status_code, 400)
        self.assertEqual(bad_locale.status_code, 400)


if __name__ == "__main__":
    unittest.main()
