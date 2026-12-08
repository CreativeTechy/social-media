"""services/reports/pdf_renderer.py smoke tests. The deep PyMuPDF/Arabic/RTL/
pagination verification lives in that module's own docstring (done via real
rendered PDFs during development, not re-derived here) - these tests just
guard the contract: valid PDF bytes out, no crash on missing/empty sections,
and that document-derived content is escaped rather than interpreted."""

import os
import unittest

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from services.reports.pdf_renderer import (
    _build_html,
    _comparison_html,
    _executive_summary_html,
    _idea_comparisons_html,
    _map_html,
    map_regions,
    _processing_location_label,
    _sentiment_html,
    _top_articles_html,
    _trust_tag_html,
    render_competitor_report_pdf,
    render_consolidated_competitor_report_pdf,
    render_summary_pdf,
)

MINIMAL_REPORT_DATA = {
    "project": {"id": 1, "name": "Acme"},
    "scope": {"type": "period", "period": "30d", "run_id": None, "analysis_date_label": "Last 30 days", "timezone": "UTC"},
    "generated_at": "2026-03-05T12:00:00+00:00",
    "counts": {"total": 0, "analyzed": 0, "pending": 0, "processing": 0, "failed": 0, "partial": 0},
    "sentiment": {
        "positive": {"count": 0, "pct": 0.0}, "negative": {"count": 0, "pct": 0.0},
        "neutral": {"count": 0, "pct": 0.0}, "mixed": {"count": 0, "pct": 0.0},
        "net_sentiment": 0, "analyzed_total": 0,
    },
    "executive_summary": {"text": None, "cached": False},
    "top_articles": [],
    "top_articles_fallback_used": False,
}

MINIMAL_COMPARISON = {
    "status": "unavailable", "reason": "No previous analysis run exists.",
    "current_date": "2026-03-05", "previous_date": "2026-03-04", "timezone": "UTC",
    "current_scope_label": "Analysis #2", "previous_scope_label": "Analysis #1",
    "metrics": {"current": None, "previous": None, "deltas": None, "coverage": None},
    "narrative": None, "evidence": [],
}


class RenderSummaryPdfTests(unittest.TestCase):
    def test_comparison_heading_refers_to_the_last_run(self):
        html = _comparison_html(MINIMAL_COMPARISON)
        self.assertIn("Variation from Last Run", html)
        self.assertNotIn("Variation from Yesterday", html)

    def test_renders_valid_pdf_bytes_for_an_empty_report(self):
        pdf_bytes = render_summary_pdf(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON)
        self.assertIsInstance(pdf_bytes, bytes)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_arabic_report_uses_rtl_layout_and_arabic_fixed_labels(self):
        html = _build_html(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, locale="ar")
        self.assertIn('<html lang="ar"><body dir="rtl">', html)
        self.assertIn("ملخص التقرير", html)
        self.assertIn("الملخص التنفيذي", html)
        self.assertIn("توزيع المشاعر", html)
        self.assertNotIn("<h2>Executive Summary</h2>", html)
        pdf_bytes = render_summary_pdf(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, locale="ar")
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_handles_a_populated_report_with_a_comparison_narrative(self):
        report_data = {
            **MINIMAL_REPORT_DATA,
            "counts": {"total": 12, "analyzed": 10, "pending": 1, "processing": 0, "failed": 1, "partial": 0},
            "sentiment": {
                "positive": {"count": 6, "pct": 60.0}, "negative": {"count": 2, "pct": 20.0},
                "neutral": {"count": 2, "pct": 20.0}, "mixed": {"count": 0, "pct": 0.0},
                "net_sentiment": 40, "analyzed_total": 10,
            },
            "executive_summary": {"text": "Overall sentiment trended positive this period.", "cached": True},
            "top_articles": [
                {"rank": 1, "article_id": 5, "title": "مقال باللغة العربية - Mixed title", "short_summary": "s",
                 "sentiment": "positive", "source": "doc.pdf", "reference": "/articles/5",
                 "relevance_score": 0.9, "ranking_method": "relevance_score"},
            ],
            "top_articles_fallback_used": False,
        }
        comparison = {
            **MINIMAL_COMPARISON,
            "status": "ok", "reason": None,
            "metrics": {
                "current": {"total": 10, "positive": 6, "negative": 2, "neutral": 2, "mixed": 0, "net_sentiment": 40},
                "previous": {"total": 8, "positive": 3, "negative": 3, "neutral": 2, "mixed": 0, "net_sentiment": 0},
                "deltas": {"total": 2, "positive": 3, "negative": -1, "neutral": 0, "mixed": 0, "net_sentiment": 40},
                "coverage": {"current_ids": 10, "previous_ids": 8, "common": 6, "added": 4, "removed": 2, "sampled": False},
            },
            "narrative": "Ideas & Themes:\nSentiment strengthened around delivery speed.",
            "evidence": [{"point": "Delivery speed praised more often.", "article_ids": [5]}],
        }
        pdf_bytes = render_summary_pdf(report_data, comparison)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_sentiment_footer_names_its_base_and_the_market_reports_left_out(self):
        """With market reports excluded the shares are over the rest, so the
        footer says what they are of and how many reports were not counted."""
        sentiment = {
            "positive": {"count": 1, "pct": 50.0}, "negative": {"count": 1, "pct": 50.0},
            "neutral": {"count": 0, "pct": 0.0}, "mixed": {"count": 0, "pct": 0.0},
            "net_sentiment": 0, "sentiment_total": 2, "analyzed_total": 5, "market_reports": 3,
        }
        html = _sentiment_html({"sentiment": sentiment})
        self.assertIn("based on 2 of 5 analyzed article(s)", html)
        self.assertIn("3 market report(s) not counted in sentiment", html)
        html_ar = _sentiment_html({"sentiment": sentiment}, locale="ar")
        self.assertIn("استنادًا إلى 2 من أصل 5 مقالة محلَّلة", html_ar)
        self.assertIn("تقارير أسواق غير محتسبة في المشاعر: 3", html_ar)

    def test_sentiment_footer_unchanged_without_market_reports(self):
        html = _sentiment_html(MINIMAL_REPORT_DATA)
        self.assertIn("based on 0 analyzed article(s)", html)
        self.assertNotIn("market report", html)

    def test_llm_failed_comparison_still_renders(self):
        comparison = {**MINIMAL_COMPARISON, "status": "llm_failed", "reason": "Something went wrong while generating the AI narrative."}
        pdf_bytes = render_summary_pdf(MINIMAL_REPORT_DATA, comparison)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_document_derived_content_is_escaped_not_interpreted(self):
        """A malicious/odd title must render as literal text, never be
        interpreted as HTML markup by the Story engine."""
        report_data = {
            **MINIMAL_REPORT_DATA,
            "top_articles": [
                {"rank": 1, "article_id": 1, "title": "<script>alert(1)</script>", "short_summary": "<b>bold</b> & stuff",
                 "sentiment": "negative", "source": "doc.pdf", "reference": "/articles/1",
                 "relevance_score": None, "ranking_method": "fallback_recency"},
            ],
            "top_articles_fallback_used": True,
        }
        pdf_bytes = render_summary_pdf(report_data, MINIMAL_COMPARISON)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            text = "".join(page.get_text() for page in doc)
        finally:
            doc.close()
        self.assertIn("alert(1)", text)
        self.assertIn("bold", text)

    def test_missing_optional_keys_do_not_crash(self):
        pdf_bytes = render_summary_pdf({}, {})
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_an_executive_summary_llm_failure_still_renders_a_pdf(self):
        """report_data.build_report_data() degrades an LLM failure to
        executive_summary={"text": None, "error": ...} rather than raising -
        the PDF must still build, disclosing the failure instead of just
        going blank."""
        report_data = {
            **MINIMAL_REPORT_DATA,
            "executive_summary": {"text": None, "cached": False, "error": "The assistant hit an unexpected error."},
        }
        pdf_bytes = render_summary_pdf(report_data, MINIMAL_COMPARISON)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))


class ExecutiveSummaryHtmlTests(unittest.TestCase):
    def test_renders_the_text_when_present_even_alongside_a_stale_error(self):
        html = _executive_summary_html({"executive_summary": {"text": "All good.", "error": "stale error"}})
        self.assertIn("All good.", html)
        self.assertNotIn("stale error", html)

    def test_renders_the_failure_reason_when_no_text_is_available(self):
        html = _executive_summary_html({"executive_summary": {"text": None, "error": "Couldn't reach the model."}})
        self.assertIn("unavailable", html)
        self.assertIn("Couldn&#x27;t reach the model.", html)

    def test_renders_the_generic_placeholder_when_neither_text_nor_error_is_set(self):
        html = _executive_summary_html({"executive_summary": {"text": None, "cached": False}})
        self.assertIn("No executive summary available.", html)


IDEA_COMPARISONS = {
    "project_wide": True, "error": None,
    "items": [{
        "idea": "Petrol price", "type": "claim", "diverges": True, "summary": "EIA and the memo differ.",
        "claims": [
            {"source": "eia.gov", "source_tier": {"tier": "trusted", "is_default": False}, "claim": "$98",
             "article_id": 1, "title": "EIA weekly", "reference": "/articles/1"},
            {"source": "memo.pdf", "source_tier": {"tier": "unknown", "is_default": True}, "claim": None,
             "article_id": 2, "title": "<i>Memo</i>", "reference": "/articles/2"},
        ],
    }],
}


class TrustTierTests(unittest.TestCase):
    def test_labels_match_the_sources_tab_and_flag_seeded_defaults(self):
        self.assertIn(">Trusted<", _trust_tag_html({"tier": "trusted", "is_default": False}))
        self.assertIn("Trusted (default)", _trust_tag_html({"tier": "trusted", "is_default": True}))
        self.assertIn("Untrusted (default)", _trust_tag_html({"tier": "untrusted", "is_default": True}))
        # "Not yet assessed" is already a statement about the default - no suffix.
        self.assertIn(">Not yet assessed<", _trust_tag_html({"tier": "unknown", "is_default": True}))
        self.assertIn("Not yet assessed", _trust_tag_html(None))
        self.assertIn("Not yet assessed", _trust_tag_html({"tier": "bogus"}))

    def test_top_article_source_carries_its_tier(self):
        html = _top_articles_html({"top_articles": [{
            "rank": 1, "article_id": 1, "title": "t", "short_summary": "s", "sentiment": "neutral",
            "source": "bbc.co.uk", "reference": "/articles/1", "relevance_score": 0.5,
            "source_tier": {"tier": "mixed", "is_default": False},
        }]})
        self.assertIn("bbc.co.uk", html)
        self.assertIn(">Mixed<", html)


class TopArticlePublishedDateTests(unittest.TestCase):
    def test_renders_formatted_published_date(self):
        html = _top_articles_html({"top_articles": [{
            "rank": 1, "article_id": 1, "title": "t", "short_summary": "s", "sentiment": "neutral",
            "source": "doc.pdf", "reference": "/articles/1", "relevance_score": 0.5,
            "published_at": "2026-02-01T00:00:00+00:00",
        }]})
        self.assertIn("Published: Feb 01, 2026", html)

    def test_falls_back_to_unknown_date_when_missing(self):
        html = _top_articles_html({"top_articles": [{
            "rank": 1, "article_id": 1, "title": "t", "short_summary": "s", "sentiment": "neutral",
            "source": "doc.pdf", "reference": "/articles/1", "relevance_score": 0.5,
            "published_at": None,
        }]})
        self.assertIn("Published: Unknown date", html)


class IdeaComparisonsHtmlTests(unittest.TestCase):
    def test_is_the_last_pdf_section(self):
        html = _build_html(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON)
        idea_heading = html.index("<h2>Idea Comparisons</h2>")
        self.assertGreater(idea_heading, html.index("<h2>Variation from Last Run</h2>"))
        self.assertNotIn("<h2>", html[idea_heading + 1:])

    def test_renders_each_claim_with_source_and_tier(self):
        html = _idea_comparisons_html({"idea_comparisons": IDEA_COMPARISONS})
        self.assertIn("Petrol price", html)
        self.assertIn("Sources disagree", html)
        self.assertIn("$98", html)
        self.assertIn("eia.gov", html)
        self.assertIn(">Trusted<", html)
        self.assertIn("No specific figure stated", html)
        self.assertIn("&lt;i&gt;Memo&lt;/i&gt;", html)
        self.assertIn("whole project", html)

    def test_empty_and_error_states(self):
        self.assertIn("No idea was discussed", _idea_comparisons_html({}))
        html = _idea_comparisons_html({"idea_comparisons": {"items": [], "error": "Model down.", "project_wide": False}})
        self.assertIn("Idea comparisons unavailable - Model down.", html)
        self.assertNotIn("No idea was discussed", html)
        self.assertIn("this analysis run", html)

    def test_full_pdf_renders_the_section(self):
        pdf_bytes = render_summary_pdf({**MINIMAL_REPORT_DATA, "idea_comparisons": IDEA_COMPARISONS}, MINIMAL_COMPARISON)
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            text = "".join(page.get_text() for page in doc)
        finally:
            doc.close()
        self.assertIn("Idea Comparisons", text)
        self.assertIn("$98", text)
        self.assertIn("Trusted", text)


MINIMAL_FINDING = {
    "id": 7, "project_id": 1, "competitor_id": 3,
    "competitor_name": "Acme Foods", "headline": "Launched a new delivery tier",
    "whats_up": "They rolled out same-day delivery in three cities.",
    "impact": "Our own delivery SLA now looks slow by comparison.",
    "impact_level": "high", "actions": [], "signals": [], "evidence": [],
    "confidence": 0.8, "confidence_reason": "Multiple independent stories.",
    "article_count": 3, "story_count": 2, "validation_status": "pending",
    "analysis_model": "llama3.1:8b", "period_start": None, "period_end": None,
    "generated_at": "2026-03-05T12:00:00+00:00",
}


class RenderCompetitorReportPdfTests(unittest.TestCase):
    def test_renders_valid_pdf_bytes_for_a_finding_with_no_evidence(self):
        pdf_bytes = render_competitor_report_pdf(MINIMAL_FINDING, [])
        self.assertIsInstance(pdf_bytes, bytes)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_missing_optional_keys_do_not_crash(self):
        pdf_bytes = render_competitor_report_pdf({}, [])
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_evidence_appendix_groups_by_document_and_includes_excerpts(self):
        finding = {
            **MINIMAL_FINDING,
            "evidence": [
                {"article_id": 1, "url": "document://competitor-document/9/article/1",
                 "title": "Q3 memo", "source": "q3-memo.pdf", "published_at": "2026-02-01T00:00:00+00:00",
                 "excerpt": "Same-day delivery launched in Riyadh, Jeddah, and Dammam."},
                {"article_id": 2, "url": "document://competitor-document/9/article/2",
                 "title": "Q3 memo follow-up", "source": "q3-memo.pdf", "published_at": None,
                 "excerpt": "Pricing unchanged."},
            ],
        }
        rejected = [{"id": 5, "url": "https://example.com/a", "title": "Unrelated story",
                     "source": "example.com", "rejected_reason": "not_about_competitor", "dated": "2026-01-01"}]
        pdf_bytes = render_competitor_report_pdf(finding, rejected)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            text = "".join(page.get_text() for page in doc)
        finally:
            doc.close()
        self.assertIn("Evidence Appendix", text)
        self.assertIn("q3-memo.pdf", text)
        self.assertIn("Same-day delivery launched", text)
        self.assertIn("Unrelated story", text)
        self.assertIn("not about competitor", text)

    def test_document_derived_content_is_escaped_not_interpreted(self):
        finding = {
            **MINIMAL_FINDING,
            "whats_up": "<script>alert(1)</script>",
            "evidence": [{"article_id": 1, "url": "u", "title": "<b>bold</b>", "source": "doc.pdf",
                          "published_at": None, "excerpt": "e"}],
        }
        pdf_bytes = render_competitor_report_pdf(finding, [])
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            text = "".join(page.get_text() for page in doc)
        finally:
            doc.close()
        self.assertIn("alert(1)", text)
        self.assertIn("bold", text)


RUN = {"id": 11, "project_id": 1, "sequence_number": 2, "started_at": "2026-03-05T09:00:00+00:00",
       "finished_at": "2026-03-05T12:00:00+00:00"}

SECOND_FINDING = {
    **MINIMAL_FINDING, "id": 8, "competitor_id": 4, "competitor_name": "Beta Bites",
    "headline": "Cut prices across the board",
}


class RenderConsolidatedCompetitorReportPdfTests(unittest.TestCase):
    def test_renders_valid_pdf_bytes_for_a_run_with_findings(self):
        pdf_bytes = render_consolidated_competitor_report_pdf(
            RUN, [MINIMAL_FINDING, SECOND_FINDING], {3: [], 4: []},
        )
        self.assertIsInstance(pdf_bytes, bytes)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_missing_optional_keys_do_not_crash(self):
        pdf_bytes = render_consolidated_competitor_report_pdf({}, [], {})
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_cover_page_lists_every_competitor_and_each_gets_its_own_section(self):
        pdf_bytes = render_consolidated_competitor_report_pdf(
            RUN, [MINIMAL_FINDING, SECOND_FINDING], {3: [], 4: []},
        )
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            text = "".join(page.get_text() for page in doc)
        finally:
            doc.close()
        self.assertIn("Analysis #2", text)
        self.assertIn("Acme Foods", text)
        self.assertIn("Beta Bites", text)
        self.assertIn("Launched a new delivery tier", text)
        self.assertIn("Cut prices across the board", text)

    def test_rejected_evidence_is_scoped_to_its_own_competitor(self):
        """A competitor with no rejected evidence must not show another
        competitor's filtered-out articles - `rejected_by_competitor` is
        keyed by competitor_id and must be looked up per finding, not
        flattened across the whole run."""
        rejected_by_competitor = {
            3: [{"id": 1, "url": "https://example.com/a", "title": "Unrelated to Acme",
                 "source": "example.com", "rejected_reason": "not_about_competitor", "dated": "2026-01-01"}],
            4: [],
        }
        pdf_bytes = render_consolidated_competitor_report_pdf(
            RUN, [MINIMAL_FINDING, SECOND_FINDING], rejected_by_competitor,
        )
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            pages_text = [page.get_text() for page in doc]
        finally:
            doc.close()
        full_text = "".join(pages_text)
        self.assertIn("Unrelated to Acme", full_text)
        # Beta Bites' own report section (its actual header, not the cover
        # page's TOC mention of the name) must not carry Acme's
        # rejected-evidence row.
        beta_section = full_text[full_text.index("Competitor Report - Beta Bites"):]
        self.assertNotIn("Unrelated to Acme", beta_section)

    def test_document_derived_content_is_escaped_not_interpreted(self):
        finding = {**MINIMAL_FINDING, "whats_up": "<script>alert(1)</script>"}
        pdf_bytes = render_consolidated_competitor_report_pdf(RUN, [finding], {3: []})
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            text = "".join(page.get_text() for page in doc)
        finally:
            doc.close()
        self.assertIn("alert(1)", text)


class SourceArticlesListTests(unittest.TestCase):
    REPORT = {
        **MINIMAL_REPORT_DATA,
        "source_article_ids": [7, 9],
        "source_articles": [
            {"id": 7, "title": "Price hike <b>", "short_summary": "s", "published_at": "2026-02-01T00:00:00+00:00"},
            {"id": 9, "title": "", "short_summary": "Only a summary", "published_at": None},
        ],
    }

    def test_lists_id_title_or_summary_and_published_date(self):
        html = _build_html(self.REPORT, MINIMAL_COMPARISON)
        self.assertIn("Articles Used in This Report (2)", html)
        self.assertIn("#7", html)
        self.assertIn("Price hike &lt;b&gt;", html)
        self.assertIn("Feb 01, 2026", html)
        self.assertIn("Only a summary", html)
        self.assertIn("Unknown", html)

    def test_arabic_table_runs_right_to_left(self):
        """The Story engine doesn't mirror table columns under dir="rtl", so
        the Arabic table is written in reverse: ID rightmost, date leftmost,
        with left-to-right cell text still pinned to the right edge."""
        import fitz
        doc = fitz.open(stream=render_summary_pdf(self.REPORT, MINIMAL_COMPARISON, locale="ar"), filetype="pdf")
        try:
            words = doc[-1].get_text("words")
        finally:
            doc.close()
        x_of = {w[4]: w[0] for w in words}
        self.assertGreater(x_of["#9"], x_of["2026-02-01"])
        self.assertGreater(x_of["#7"], x_of["summary"])
        # "#9" hugs the right edge rather than the left of its cell.
        self.assertGreater(x_of["#9"], 450)

    def test_english_table_keeps_left_to_right_order(self):
        html = _build_html(self.REPORT, MINIMAL_COMPARISON)
        self.assertLess(html.index("#7"), html.index("Price hike"))
        self.assertLess(html.index("Price hike"), html.index("Feb 01, 2026"))
        self.assertNotIn("text-align: right", html[html.index("Articles Used"):])

    def test_can_be_left_out(self):
        html = _build_html(self.REPORT, MINIMAL_COMPARISON, include_article_list=False)
        self.assertNotIn("Articles Used in This Report", html)
        self.assertNotIn("Only a summary", html)

    def test_renders_into_the_pdf(self):
        import fitz
        doc = fitz.open(stream=render_summary_pdf(self.REPORT, MINIMAL_COMPARISON), filetype="pdf")
        try:
            text = "".join(page.get_text() for page in doc)
        finally:
            doc.close()
        self.assertIn("Only a summary", text)


class NewsMapSectionTests(unittest.TestCase):
    MAP = {
        "gazetteer_ready": True,
        "roles": ["event_site"],
        "summary": {"articles_in_scope": 9, "articles_with_points": 5},
        "points": [
            {"place_key": "geonames:71137", "name": "Sanaa", "label": "Sanaa", "country_code": "YE",
             "lat": 15.35, "lon": 44.2, "article_count": 2, "dominant_sentiment": "negative", "approximate": False,
             "top_articles": [
                 {"id": 11, "title": "Raid on Sanaa", "published": "2026-10-20T08:00:00", "sentiment": "negative"},
                 {"id": 12, "title": "Talks in Sanaa and Aden", "published": "2026-10-18", "sentiment": "neutral"},
             ]},
            {"place_key": "osm:n1", "name": "Crater", "label": "Crater, Aden", "country_code": "YE",
             "lat": 12.78, "lon": 45.04, "article_count": 1, "dominant_sentiment": None, "approximate": True,
             "top_articles": [
                 {"id": 12, "title": "Talks in Sanaa and Aden", "published": "2026-10-18", "sentiment": "neutral"},
             ]},
            {"place_key": "geonames:276781", "name": "Beirut", "label": "Beirut", "country_code": "LB",
             "lat": 33.89, "lon": 35.5, "article_count": 1, "dominant_sentiment": "positive", "approximate": False,
             "top_articles": [
                 {"id": 21, "title": "Beirut port <script>", "published": None, "sentiment": "positive"},
             ]},
        ],
    }

    @staticmethod
    def _pages(pdf_bytes):
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            return [(page.get_text(), len(page.get_images()), page.get_drawings()) for page in doc]
        finally:
            doc.close()

    def test_regions_are_countries_busiest_first_each_with_its_articles(self):
        regions = map_regions(self.MAP["points"])
        self.assertEqual([(region["key"], region["name"], region["article_count"]) for region in regions],
                         [("YE", "Yemen", 2), ("LB", "Lebanon", 1)])
        # An article placed at two places in the country is listed once,
        # with both places, newest first.
        self.assertEqual([(article["id"], article["places"]) for article in regions[0]["articles"]],
                         [(11, ["Sanaa"]), (12, ["Sanaa", "Crater"])])

    def test_places_without_a_country_come_last(self):
        points = [*self.MAP["points"], {"place_key": "x", "name": "Somewhere", "article_count": 9,
                                        "top_articles": [{"id": 1}, {"id": 2}, {"id": 3}]}]
        self.assertEqual([region["key"] for region in map_regions(points)], ["YE", "LB", "other"])
        self.assertEqual(map_regions(points, "ar")[-1]["name"], "أماكن أخرى")

    def test_one_map_per_country_each_on_its_own_page_over_its_article_titles(self):
        pages = self._pages(render_summary_pdf(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, map_data=self.MAP))
        map_pages = [index for index, (text, images, _) in enumerate(pages) if images]
        self.assertEqual(len(map_pages), 2)
        yemen, lebanon = (pages[index][0] for index in map_pages)
        self.assertTrue(yemen.lstrip().startswith("Where Events Happened"))
        self.assertIn("5 of 9 articles placed on the map", yemen)
        self.assertIn("Yemen (2 articles)", yemen)
        self.assertIn("Raid on Sanaa", yemen)
        self.assertIn("Talks in Sanaa and Aden", yemen)
        self.assertIn("Sanaa, Crater", yemen)
        self.assertNotIn("Beirut port", yemen)
        self.assertTrue(lebanon.lstrip().startswith("Lebanon (1 article)"))
        self.assertIn("Beirut port <script>", lebanon)

    def test_detailed_maps_add_a_closer_map_per_area_each_over_its_own_articles(self):
        regions = map_regions(self.MAP["points"], detailed=True)
        yemen, lebanon = regions
        # Sanaa and Crater (Aden) are far apart: two areas. Lebanon has one
        # place, so its own map is already the close one.
        self.assertEqual([(area["key"], area["name"]) for area in yemen["areas"]],
                         [("YE~geonames:71137", "Sanaa"), ("YE~osm:n1", "Crater")])
        self.assertEqual(lebanon["areas"], [])
        self.assertEqual(map_regions(self.MAP["points"])[0]["areas"], [])

        pages = self._pages(render_summary_pdf(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, map_data=self.MAP,
                                               detailed_maps=True))
        map_pages = [text for text, images, _ in pages if images]
        self.assertEqual(len(map_pages), 4)
        overview, sanaa, crater, beirut = map_pages
        self.assertIn("Yemen (2 articles)", overview)
        self.assertIn("A closer map of each area", overview)
        self.assertNotIn("Raid on Sanaa", overview)
        self.assertTrue(sanaa.lstrip().startswith("Sanaa - Yemen (2 articles)"))
        self.assertIn("Raid on Sanaa", sanaa)
        self.assertTrue(crater.lstrip().startswith("Crater - Yemen (1 article)"))
        self.assertNotIn("Raid on Sanaa", crater)
        self.assertIn("Talks in Sanaa and Aden", crater)
        self.assertTrue(beirut.lstrip().startswith("Lebanon (1 article)"))

    def test_titles_are_escaped(self):
        html = _build_html(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, map_section=_map_html(self.MAP, "en"))
        self.assertIn("Beirut port &lt;script&gt;", html)
        self.assertNotIn("<script>", html)

    def test_a_long_article_list_is_capped(self):
        from services.reports import pdf_renderer
        many = [{"id": index, "title": f"Story {index}"} for index in range(pdf_renderer.MAP_REGION_ARTICLES + 5)]
        point = dict(self.MAP["points"][0], top_articles=many)
        html = _map_html({**self.MAP, "points": [point]}, "en")
        self.assertIn("And 5 more article(s).", html)
        self.assertEqual(html.count("<tr>"), pdf_renderer.MAP_REGION_ARTICLES + 1)

    def test_arabic(self):
        pages = self._pages(render_summary_pdf(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, locale="ar", map_data=self.MAP))
        self.assertEqual(sum(images for _, images, _ in pages), 2)
        html = _map_html(self.MAP, "ar")
        self.assertIn("اليمن", html)
        self.assertIn("لبنان", html)

    def test_left_out_without_a_gazetteer_or_map_data(self):
        for map_data in (None, {"gazetteer_ready": False, "points": []}):
            html = _build_html(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, map_section=_map_html(map_data, "en"))
            self.assertNotIn("Where Events Happened", html)
            pages = self._pages(render_summary_pdf(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, map_data=map_data))
            self.assertEqual(sum(images for _, images, _ in pages), 0)

    def test_says_so_when_nothing_in_scope_is_located(self):
        html = _map_html({**self.MAP, "points": []}, "en")
        self.assertIn("No located articles in this scope.", html)
        self.assertNotIn("<img", html)

    def test_the_dashboards_own_picture_is_used_for_its_country(self):
        import fitz
        from unittest.mock import patch
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 1570, 900), False)
        pix.clear_with(10)
        supplied = {"LB": pix.tobytes("png")}
        with patch("services.reports.map_snapshot.render_map_png", wraps=__import__(
                "services.reports.map_snapshot", fromlist=["render_map_png"]).render_map_png) as drawn:
            pdf = render_summary_pdf(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, map_data=self.MAP, map_images=supplied)
        # Only Yemen is drawn here; Lebanon is the supplied picture.
        self.assertEqual(drawn.call_count, 1)
        self.assertEqual([point["place_key"] for point in drawn.call_args.args[0]], ["geonames:71137", "osm:n1"])
        doc = fitz.open(stream=pdf, filetype="pdf")
        try:
            lebanon = next(page for page in doc if "Beirut port" in page.get_text())
            xref = lebanon.get_images()[0][0]
            image = fitz.Pixmap(doc, xref)
            self.assertEqual((image.width, image.height), (1570, 900))
            # Printed at the content width, not at the picture's pixel size.
            self.assertLess(lebanon.get_image_rects(xref)[0].width, 530)
        finally:
            doc.close()

    def test_an_unreadable_supplied_picture_falls_back_to_the_own_drawing(self):
        pages = self._pages(render_summary_pdf(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, map_data=self.MAP,
                                               map_images={"LB": b"\x89PNG\r\n\x1a\nbroken"}))
        self.assertEqual(sum(images for _, images, _ in pages), 2)

    def test_a_map_that_fails_to_draw_still_exports_the_article_tables(self):
        from unittest.mock import patch
        with patch("services.reports.map_snapshot.render_map_png", side_effect=RuntimeError("boom")):
            pages = self._pages(render_summary_pdf(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, map_data=self.MAP))
        text = "".join(text for text, _, _ in pages)
        self.assertIn("Where Events Happened", text)
        self.assertIn("Raid on Sanaa", text)
        self.assertIn("Beirut port", text)
        self.assertEqual(sum(images for _, images, _ in pages), 0)

    def test_sentiment_bars_are_not_repainted_on_the_next_page(self):
        """Story repaints a table cell's background on the following page
        when the content after the table breaks onto it - the map section's
        page break did, and so did any export long enough to overflow."""
        pages = self._pages(render_summary_pdf(MINIMAL_REPORT_DATA, MINIMAL_COMPARISON, map_data=self.MAP))
        track = (0.933, 0.933, 0.933)

        def tracks(drawings):
            return [d for d in drawings if d.get("fill") and all(abs(a - b) < 0.01 for a, b in zip(d["fill"], track))]

        self.assertEqual(len(tracks(pages[0][2])), 4)
        for _, _, drawings in pages[1:]:
            self.assertEqual(tracks(drawings), [])


class ProcessingLocationLabelTests(unittest.TestCase):
    def test_defaults_to_local_ollama(self):
        # Test suite sets OPENAI_API_KEY but config still defaults LLM_PROVIDER
        # to "ollama" unless the environment overrides it.
        label = _processing_location_label()
        self.assertIn("This machine", label)


if __name__ == "__main__":
    unittest.main()


class RenderIncidentsPdfTests(unittest.TestCase):
    INCIDENT = {
        "incident_key": "inc-4", "title": "Airstrike <b>on</b> a market", "event_type": "airstrike_shelling",
        "event_date_start": "2026-10-02", "event_date_end": "2026-10-03",
        "place": {"label_en": "Haddah, Sanaa", "label_ar": "حدة، صنعاء"},
        "sites": [{"label_en": "Haddah, Sanaa", "label_ar": "حدة، صنعاء", "articles": 4}],
        "actors": [{"label": "Houthis", "name_en": "Houthis", "name_ar": "الحوثيون", "articles": 4},
                   {"label": "Mohammed Ali", "articles": 1}],
        "article_count": 5, "independent_sources": 3, "has_conflicts": True,
        "certainty": {"level": "disputed"},
        "articles": [{"id": 1, "title": "Twelve killed", "source": "reuters.com",
                      "published": "2026-10-02T08:00:00+00:00", "sentiment": "negative"}],
    }

    def _html(self, locale="en", **kwargs):
        from services.reports.pdf_renderer import _build_incidents_html
        return _build_incidents_html(
            {"id": 3, "name": "Yemen"}, kwargs.pop("incidents", [self.INCIDENT]), total=kwargs.pop("total", 1),
            filters=kwargs.pop("filters", {}), locale=locale,
            type_labels={"airstrike_shelling": "Airstrike / shelling"}, generated_at="2026-11-09T10:00:00+00:00",
        )

    def test_each_incident_shows_date_certainty_places_actors_and_articles(self):
        html = self._html(filters={"date_from": "2026-10-01", "date_to": "2026-10-31", "conflicts_only": True})
        for text in ("Oct 02, 2026 – Oct 03, 2026", "Certainty: Disputed", "Conflicting figures",
                     "Airstrike / shelling", "Haddah, Sanaa (4)", "Houthis (4)", "Mohammed Ali (1)",
                     "Twelve killed", "reuters.com", "Articles: 5 from 3 independent sources", "and 4 more",
                     "Period: Oct 01, 2026 – Oct 31, 2026", "Only conflicting figures"):
            self.assertIn(text, html)
        # Document-derived text is escaped.
        self.assertIn("Airstrike &lt;b&gt;on&lt;/b&gt; a market", html)
        self.assertNotIn("<b>on</b>", html)

    def test_arabic_uses_arabic_names_and_rtl(self):
        html = self._html("ar")
        self.assertIn('dir="rtl"', html)
        self.assertIn("الحوثيون (4)", html)
        self.assertIn("حدة، صنعاء (4)", html)
        self.assertIn("متنازع عليه", html)
        # An English name in the Arabic report still hugs the right edge.
        self.assertIn('<p class="incident-line" dir="auto" style="text-align: right;">Mohammed Ali (1)</p>', html)

    def test_a_capped_export_says_how_many_matched(self):
        self.assertIn("The 1 largest of 240 incidents", self._html(total=240))

    def test_renders_pdf_bytes_even_with_nothing_matching(self):
        from services.reports.pdf_renderer import render_incidents_pdf
        self.assertIn("No incidents match.", self._html(incidents=[], total=0))
        for locale in ("en", "ar"):
            pdf = render_incidents_pdf({"id": 3, "name": "Yemen"}, [self.INCIDENT], total=1, locale=locale)
            self.assertTrue(pdf.startswith(b"%PDF"))

    def test_translated_names_are_used_and_untranslated_text_is_disclosed(self):
        from services.reports.pdf_renderer import _build_incidents_html
        incident = {**self.INCIDENT,
                    "actors": [{"label": "Mohammed Ali", "display_name": "محمد علي", "articles": 1}],
                    "sites": [{"label_en": "Old Port", "display_label": "الميناء القديم", "articles": 2}]}
        html = _build_incidents_html({"id": 3, "name": "اليمن"}, [incident], total=1, filters={}, locale="ar",
                                     type_labels={}, generated_at="2026-11-09T10:00:00+00:00", untranslated=2)
        self.assertIn("محمد علي (1)", html)
        self.assertIn("الميناء القديم (2)", html)
        self.assertIn("تعذّرت ترجمة 2 من النصوص", html)
        self.assertNotIn("تعذّرت ترجمة", self._html("ar"))
