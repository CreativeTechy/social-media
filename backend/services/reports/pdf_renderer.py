"""Renders the Reports page's Export Summary as a PDF, given the two dicts
built elsewhere: `report_data` (services/reports/report_data.py's
build_report_data) and `comparison` (yesterday_comparison.py's run-over-run
"variation from last run" result). This module owns layout only - it never
queries the database or calls the LLM.

Uses PyMuPDF's Story engine (MuPDF's built-in HTML+CSS layout engine, via
fitz.Story) rather than the low-level page.insert_text/insert_textbox calls,
because Story is the layer that actually does bidi reordering and Arabic
glyph shaping (joined letterforms) and reflows content across pages. The
low-level text-insertion calls do neither and were ruled out during
verification.

No custom font is embedded. MuPDF ships its own internal Arabic-capable
fallback font and Story's automatic font-fallback reaches it whenever the
CSS leaves font-family unset (or generic, e.g. "sans-serif") and no
@font-face overrides it - confirmed against this project's actual mixed
Arabic/English content (see module docstring below for the verification
notes). That fallback is compiled into the MuPDF/PyMuPDF library itself, not
supplied by the OS, so it is expected to render identically on the Linux
backend container as it did in local verification on Windows - nothing here
references a Windows system font (e.g. C:\\Windows\\Fonts\\tahoma.ttf), which
would have been a licensing problem to ship in the repo.

Known extraction nuance (not a rendering defect): re-extracting Arabic text
from the produced PDF via page.get_text() yields Arabic in *presentation-form*
Unicode (the shaped, contextual glyph forms MuPDF's HarfBuzz-based shaper
actually drew - U+FB50-FDFF / U+FE70-FEFF) rather than the original
*logical-form* Arabic (U+0600-U+06FF) that was fed in. This is a known
characteristic of extracting text that engine shaped for RTL rendering, not
mojibake: the characters are still correct, readable Arabic (copy/paste
renders correctly), just not byte-identical to the input string. Exact
substring search against the original Arabic string will not reliably match
extracted PDF text as a result; if that ever matters, it needs an explicit
Unicode NFKC-style normalization step downstream, not a rendering fix here.
"""

from __future__ import annotations

import html
import io
import logging
import unicodedata
from datetime import datetime, timezone

import fitz

import config

logger = logging.getLogger(__name__)

PAGE_SIZE = "a4"
MARGIN_LEFT = 36
MARGIN_RIGHT = 36
MARGIN_TOP = 40
MARGIN_BOTTOM = 46  # leaves room for the page-number footer stamped after layout
MAX_PAGES = 500  # sanity guard against a pathological infinite-layout loop

SENTIMENT_COLORS = {
    "positive": "#2e7d32",
    "negative": "#c62828",
    "neutral": "#757575",
    "mixed": "#b8860b",
}

SENTIMENT_LABELS = {
    "positive": "Positive",
    "negative": "Negative",
    "neutral": "Neutral",
    "mixed": "Mixed",
}

# Same labels as the Sources tab (dashboard/src/components/SourcesPage.jsx's
# TRUST_TIER_META), so a tier reads identically on the page it's set on.
TRUST_TIER_COLORS = {
    "trusted": "#2e7d32",
    "mixed": "#b8860b",
    "untrusted": "#c62828",
    "unknown": "#757575",
}

TRUST_TIER_LABELS = {
    "trusted": "Trusted",
    "mixed": "Mixed",
    "untrusted": "Untrusted",
    "unknown": "Not yet assessed",
}

# services/articles/certainty.py's levels; same hues as the dashboard badge.
CERTAINTY_COLORS = {
    "confirmed": "#0f766e",
    "likely": "#1d4ed8",
    "unverified": "#6b7280",
    "disputed": "#c2410c",
    "not_checkable": "#6d28d9",
}

CERTAINTY_LABELS = {
    "confirmed": "Confirmed",
    "likely": "Likely",
    "unverified": "Unverified",
    "disputed": "Disputed",
    "not_checkable": "Not checkable",
}

AR_CERTAINTY_LABELS = {
    "confirmed": "مؤكد",
    "likely": "مرجّح",
    "unverified": "غير مؤكد",
    "disputed": "متنازع عليه",
    "not_checkable": "غير قابل للتحقق",
}

AR_SENTIMENT_LABELS = {
    "positive": "إيجابي",
    "negative": "سلبي",
    "neutral": "محايد",
    "mixed": "متباين",
}

AR_TRUST_TIER_LABELS = {
    "trusted": "موثوق",
    "mixed": "مختلط",
    "untrusted": "غير موثوق",
    "unknown": "لم يُقيَّم بعد",
}

BASE_CSS = """
* { font-family: sans-serif; }
body { font-size: 10.5px; line-height: 1.45; color: #1a1a1a; }
/* No explicit text-align for RTL: the Story engine mirrors left/right under
   dir="rtl" (text-align:right lays text out at the LEFT edge), so the plain
   rules below already read right-aligned in an Arabic report. */
h1 { font-size: 18px; margin: 0 0 4px 0; }
h2 { font-size: 13.5px; margin: 16px 0 6px 0; padding-bottom: 3px;
     border-bottom: 1px solid #cccccc; }
h3 { font-size: 11.5px; margin: 10px 0 4px 0; }
p { margin: 4px 0; }
.subtitle { color: #444444; font-size: 10px; margin: 2px 0; }
.muted { color: #666666; font-size: 9.5px; }
.note { color: #7a5b00; background-color: #fff6e0; border: 1px solid #f0dca0;
        padding: 5px 8px; font-size: 9.5px; margin: 6px 0; }
.unavailable { color: #7a1f1f; background-color: #fdecea;
               border: 1px solid #f3c6c2; padding: 6px 8px; font-size: 10px;
               margin: 6px 0; }

table { width: 100%; border-collapse: collapse; margin: 4px 0 10px 0; }
th, td { border: 1px solid #dddddd; padding: 4px 6px; text-align: left;
         font-size: 9.5px; vertical-align: top; }
th { background-color: #f2f2f2; font-weight: bold; }

table.stats td { text-align: center; }
table.stats .stat-value { font-size: 14px; font-weight: bold; display: block; }
table.stats .stat-label { font-size: 8.5px; color: #555555; }

table.bars td { border: none; padding: 3px 4px; }
.bar-label { width: 70px; font-size: 9.5px; }
.bar-pct { width: 110px; text-align: right; font-size: 9.5px; white-space: nowrap; }
/* The gray track is an inner div, not the cell's own background: Story
   repaints a table cell's background at the same spot on the next page
   whenever the content after the table breaks onto a new page. */
.bar-track { background-color: #eeeeee; }
.bar-fill { height: 10px; }

.article-block { margin: 6px 0 10px 0; padding-bottom: 8px;
                  border-bottom: 1px solid #eeeeee; }
.article-title { font-size: 11px; font-weight: bold; margin: 0 0 2px 0; }
.article-meta { font-size: 9px; color: #555555; margin: 0 0 3px 0; }
/* display:inline (not inline-block, which the Story HTML/CSS engine
   expands to a full-width block instead of a compact badge - verified
   during throwaway testing) keeps this a small inline badge. */
.sentiment-tag { display: inline; padding: 1px 5px; border-radius: 3px;
                  font-size: 8.5px; color: #ffffff; }

.evidence-item { font-size: 9.5px; margin: 3px 0; }

.trust-tag { display: inline; padding: 1px 5px; border-radius: 3px;
             font-size: 8px; color: #ffffff; }
.comparison-block { margin: 6px 0 10px 0; padding-bottom: 8px;
                    border-bottom: 1px solid #eeeeee; }
.comparison-idea { font-size: 11px; font-weight: bold; margin: 0 0 3px 0; }
.divergence-tag { display: inline; padding: 1px 5px; border-radius: 3px;
                  font-size: 8.5px; color: #ffffff; }

.consolidated-section { page-break-before: always; }

.map-section { page-break-before: always; }
.map-legend { font-size: 9px; color: #555555; margin: 4px 0; }
.map-dot { font-size: 11px; }
.map-ring { color: #757575; font-size: 11px; }
.map-region-break { page-break-before: always; }
.map-region h3 { margin-top: 10px; }
table.map-articles { font-size: 9px; }
.toc-item { font-size: 10px; margin: 3px 0; }

.incident-block { margin: 10px 0 12px 0; padding-bottom: 8px; border-bottom: 1px solid #dddddd; }
.incident-title { font-size: 12px; font-weight: bold; margin: 0 0 3px 0; }
.incident-line { font-size: 9.5px; margin: 2px 0; }
.incident-label { font-weight: bold; color: #333333; }
.conflict-tag { display: inline; padding: 1px 5px; border-radius: 3px; font-size: 8px;
                color: #ffffff; background-color: #c2410c; }
table.incident-articles { font-size: 9px; }
table.incident-who-where td { width: 50%; }
/* No header fill in the incidents report: Story repaints a th background
   at stray spots on later pages once many tables follow one another, so
   headers there are bold over a heavier rule instead. */
body.incidents-report th { background-color: transparent; border-bottom: 1.5px solid #999999; }

table.events-articles { font-size: 9px; }
.events-title { font-size: 9.5px; font-weight: bold; margin: 0; }
.events-what { font-size: 8.5px; color: #555555; margin: 2px 0 0 0; }
.events-place { font-size: 9px; margin: 0; }
.events-list-break { page-break-before: always; }
/* Story repaints a block's background at the top of the next page after a
   forced page break; the note keeps only its border here. */
body.events-report .note { background-color: transparent; }

.np-subsection { font-size: 12px; font-weight: bold; margin: 12px 0 4px 0; color: #333333; }
.np-subhead { font-size: 10px; font-weight: bold; margin: 8px 0 2px 0; color: #333333; }
.np-point { margin: 4px 0 6px 0; }
.np-aspect { font-size: 8.5px; font-weight: bold; color: #555555; margin: 0; }
.np-point-text { margin: 1px 0; }
.np-certainty { font-weight: bold; }
.np-certainty-confirmed { color: #0f766e; }
.np-certainty-likely { color: #1d4ed8; }
.np-certainty-unverified { color: #4b5563; }
.np-certainty-disputed { color: #c2410c; }
.np-certainty-not_checkable { color: #6d28d9; }
.np-article-summary { font-size: 8.5px; color: #333333; margin: 0; }
.np-scenario { margin: 8px 0 10px 0; padding-bottom: 6px; border-bottom: 1px solid #eeeeee; }
"""

def _esc(value) -> str:
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _esc_multiline(value) -> str:
    """Escape then convert blank-line-separated paragraphs to <p> blocks, and
    single newlines within a paragraph to <br>, for free-text LLM narrative."""
    text = str(value or "").strip()
    if not text:
        return ""
    paragraphs = [p.strip() for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]
    if not paragraphs:
        paragraphs = [text]
    blocks = []
    for para in paragraphs:
        escaped = _esc(para).replace("\n", "<br/>")
        blocks.append(f'<p dir="auto">{escaped}</p>')
    return "".join(blocks)


def _fmt_iso(value: str | None, locale: str = "en") -> str:
    if not value:
        return "غير معروف" if locale == "ar" else "Unknown"
    text = str(value)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        parsed = parsed.astimezone(timezone.utc)
        if locale == "ar":
            return parsed.strftime("%Y-%m-%d %H:%M UTC")
        return parsed.strftime("%b %d, %Y %H:%M UTC")
    except (ValueError, TypeError):
        return _esc(text)


def _fmt_num(value, default="0") -> str:
    if value is None:
        return default
    return _esc(value)


def _esc_or(value, default="Unknown") -> str:
    if value is None or value == "":
        return default
    return _esc(value)


def _sentiment_tag_html(sentiment: str, locale: str = "en") -> str:
    key = str(sentiment or "neutral").lower()
    color = SENTIMENT_COLORS.get(key, "#757575")
    labels = AR_SENTIMENT_LABELS if locale == "ar" else SENTIMENT_LABELS
    label = labels.get(key, key.title() or ("محايد" if locale == "ar" else "Neutral"))
    return f'<span class="sentiment-tag" style="background-color:{color};">{_esc(label)}</span>'


def _trust_tag_html(source_tier: dict | None, locale: str = "en") -> str:
    """Tier badge for a source. A tier that is only the seeded default (no
    operator has reviewed it) is marked as such, so "Trusted" from the
    curated allowlist doesn't read as a human's judgment."""
    source_tier = source_tier or {}
    key = str(source_tier.get("tier") or "unknown").lower()
    if key not in TRUST_TIER_LABELS:
        key = "unknown"
    labels = AR_TRUST_TIER_LABELS if locale == "ar" else TRUST_TIER_LABELS
    label = labels[key]
    if key != "unknown" and source_tier.get("is_default"):
        label += " (افتراضي)" if locale == "ar" else " (default)"
    return f'<span class="trust-tag" style="background-color:{TRUST_TIER_COLORS[key]};">{_esc(label)}</span>'


def _certainty_tag_html(level: str | None, locale: str = "en") -> str:
    """Certainty badge for an article, or nothing before the project's
    first certainty recompute."""
    if level not in CERTAINTY_LABELS:
        return ""
    labels = AR_CERTAINTY_LABELS if locale == "ar" else CERTAINTY_LABELS
    prefix = "اليقين: " if locale == "ar" else "Certainty: "
    return f'<span class="trust-tag" style="background-color:{CERTAINTY_COLORS[level]};">{_esc(prefix + labels[level])}</span>'


def _header_html(report_data: dict, locale: str = "en") -> str:
    project = report_data.get("project") or {}
    scope = report_data.get("scope") or {}
    project_name = project.get("name") or (("المشروع " if locale == "ar" else "Project ") + str(project.get("id", "")))
    analysis_label = scope.get("analysis_date_label") or ("نطاق التقرير غير معروف" if locale == "ar" else "Unknown reporting scope")
    if locale == "ar":
        if scope.get("type") == "run":
            sequence = scope.get("run_sequence_number")
            run_label = f"عملية التحليل رقم {sequence}" if sequence else "عملية تحليل"
            analysis_label = f'{run_label} - {scope.get("run_date")}' if scope.get("run_date") else run_label
        elif scope.get("type") == "period":
            period_labels = {"7d": "آخر 7 أيام", "30d": "آخر 30 يومًا", "all": "كل الوقت"}
            analysis_label = period_labels.get(scope.get("period"), "آخر 30 يومًا")
            if scope.get("through_date"):
                analysis_label += f' (حتى {scope["through_date"]})'
    tz = scope.get("timezone") or "UTC"
    generated_at = _fmt_iso(report_data.get("generated_at"), locale)

    if locale == "ar":
        return f"""
<h1 dir="auto">ملخص التقرير - {_esc(project_name)}</h1>
<p class="subtitle" dir="auto">نطاق التقرير: {_esc(analysis_label)} ({_esc(tz)})</p>
<p class="subtitle">تاريخ التصدير: {generated_at} (وقت التصدير، وهو مختلف عن تاريخ نطاق التقرير أعلاه)</p>
"""

    return f"""
<h1 dir="auto">Export Summary - {_esc(project_name)}</h1>
<p class="subtitle" dir="auto">Reporting scope: {_esc(analysis_label)} ({_esc(tz)})</p>
<p class="subtitle">Exported: {generated_at} (export timestamp, distinct from the reporting scope's analysis date above)</p>
"""


def _counts_html(report_data: dict, locale: str = "en") -> str:
    counts = report_data.get("counts") or {}
    fields = (
        [("total", "الإجمالي ضمن النطاق"), ("analyzed", "مُحلَّل"), ("pending", "قيد الانتظار"),
         ("processing", "قيد المعالجة"), ("failed", "فشل"), ("partial", "جزئي")]
        if locale == "ar" else
        [("total", "Total in Scope"), ("analyzed", "Analyzed"), ("pending", "Pending"),
         ("processing", "Processing"), ("failed", "Failed"), ("partial", "Partial")]
    )
    cells = "".join(
        f'<td><span class="stat-value">{_fmt_num(counts.get(key))}</span>'
        f'<span class="stat-label">{_esc(label)}</span></td>'
        for key, label in fields
    )
    heading = "نظرة عامة" if locale == "ar" else "Overview"
    return f'<h2>{heading}</h2><table class="stats"><tr>{cells}</tr></table>'


def _executive_summary_html(report_data: dict, locale: str = "en") -> str:
    summary = report_data.get("executive_summary") or {}
    text = summary.get("text")
    error = summary.get("error")
    if text:
        body = _esc_multiline(text)
        if locale == "ar" and summary.get("locale_fallback"):
            body += '<div class="note">تعذّرت ترجمة هذا الملخص حاليًا، لذا يظهر النص الإنجليزي المتاح.</div>'
    elif error:
        # Distinct from "nothing generated yet" - this is report_data.py's
        # own build_report_data() disclosing that generating it was actually
        # attempted and failed (an LLM outage, most commonly), the same way
        # _comparison_html discloses a failure in its own section rather than
        # silently rendering nothing.
        message = "ملخص الذكاء الاصطناعي غير متاح" if locale == "ar" else "AI executive summary unavailable"
        body = f'<div class="unavailable">{message} - {_esc(error)}</div>'
    else:
        message = "لا يتوفر ملخص تنفيذي." if locale == "ar" else "No executive summary available."
        body = f'<p class="muted">{message}</p>'
    heading = "الملخص التنفيذي" if locale == "ar" else "Executive Summary"
    return f'<h2>{heading}</h2>{body}'


PREDICTION_STRENGTH_COLORS = {"limited": "#b45309", "moderate": "#2563eb", "strong": "#15803d"}
PREDICTION_STRENGTH_LABELS = {
    "en": {"limited": "Limited evidence", "moderate": "Moderate evidence", "strong": "Strong evidence"},
    "ar": {"limited": "أدلة محدودة", "moderate": "أدلة متوسطة", "strong": "أدلة قوية"},
}
PREDICTION_STALE_REASONS = {
    "en": {
        "evidence_changed": "the articles or their summaries in this scope have changed",
        "settings_changed": "the model or prediction settings have changed",
        "anchor_moved": "the forecast date has moved on since it was generated",
    },
    "ar": {
        "evidence_changed": "تغيّرت المقالات أو ملخصاتها في هذا النطاق",
        "settings_changed": "تغيّر النموذج أو إعدادات التوقعات",
        "anchor_moved": "تغيّر تاريخ التوقع منذ إنشائها",
    },
}


def _bullet_list(entries: list[str], ar: bool) -> str:
    """Already-escaped entries as a bulleted list. The Story engine doesn't
    mirror <ul> bullets under dir="rtl", so Arabic gets bullet paragraphs."""
    if not entries:
        return ""
    if ar:
        return "".join(f'<p dir="rtl">• {entry}</p>' for entry in entries)
    return "<ul>" + "".join(f'<li dir="auto">{entry}</li>' for entry in entries) + "</ul>"


def _prediction_evidence_list(ids: list, evidence: dict, locale: str) -> str:
    ar = locale == "ar"
    entries = []
    for article_id in ids or []:
        item = evidence.get(article_id) or {}
        title = item.get("title") or ("(بلا عنوان)" if ar else "(untitled)")
        date = _fmt_date(item.get("published"), locale) if item.get("published") else ("تاريخ غير معروف" if ar else "date unknown")
        group_size = int(item.get("group_size") or 1)
        if ar:
            # " · " rather than parentheses: brackets next to an
            # original-language (often Latin) title mirror the wrong way
            # inside a right-to-left line.
            parts = [f"#{article_id}", title, date]
            if group_size > 1:
                parts.append(f"مجموعة من {group_size} تقارير متطابقة تقريبًا")
            entries.append(" · ".join(_esc(p) for p in parts))
        else:
            group = f" - group of {group_size} near-identical reports" if group_size > 1 else ""
            entries.append(f"#{_esc(article_id)} {_esc(title)} ({_esc(date)}){_esc(group)}")
    return _bullet_list(entries, ar)


def _predictions_html(report_data: dict, locale: str = "en") -> str:
    """The AI Predictions section: exactly the saved version the Reports page
    showed (main._summary_predictions), with its dates, coverage and
    uncertainty - or a plain statement that none was included."""
    section = report_data.get("predictions")
    if section is None:
        return ""
    ar = locale == "ar"
    heading = "توقعات الذكاء الاصطناعي" if ar else "AI Predictions"
    status = section.get("status")
    if status == "absent":
        message = ("لا توجد توقعات محفوظة لهذا النطاق، ولم يُنشئ التصدير توقعات جديدة. أنشئها من صفحة التقارير ثم أعد التصدير."
                   if ar else "No saved AI predictions exist for this scope; the export does not generate new ones. "
                              "Generate them on the Reports page, then export again.")
        return f'<h2>{heading}</h2><p class="muted">{message}</p>'
    if status == "generating":
        message = ("كانت التوقعات لهذا النطاق قيد الإنشاء عند التصدير. أعد التصدير بعد اكتمالها لتضمينها."
                   if ar else "AI predictions for this scope were still being generated when this report was exported. "
                              "Export again once they finish to include them.")
        return f'<h2>{heading}</h2><div class="note">{message}</div>'
    if status != "included" or not section.get("version"):
        message = "تعذّر تحميل التوقعات المحفوظة لهذا التقرير." if ar else "The saved predictions for this report could not be loaded."
        return f'<h2>{heading}</h2><div class="unavailable">{message}</div>'

    version = section["version"]
    freshness = section.get("freshness") or {}
    coverage = version.get("coverage") or {}
    evidence = {item.get("id"): item for item in version.get("evidence") or []}
    parts = [f"<h2>{heading}</h2>"]

    def fmt(value):
        return _fmt_date(value, locale) if value else ("غير معروف" if ar else "unknown")

    horizon = version.get("horizon_days")
    if ar:
        parts.append(
            f'<p class="subtitle">الأفق: {_esc(horizon)} يومًا · نافذة التوقع: {fmt(version.get("forecast_start"))} - '
            f'{fmt(version.get("forecast_end"))} · تاريخ الارتكاز: {fmt(version.get("forecast_anchor"))}</p>'
            f'<p class="subtitle">نطاق تواريخ نشر الأدلة: {fmt(version.get("evidence_start"))} - '
            f'{fmt(version.get("evidence_cutoff"))} · أُنشئت في: {_fmt_iso(version.get("generated_at"), locale)}</p>'
        )
    else:
        parts.append(
            f'<p class="subtitle">Horizon: {_esc(horizon)} days · Forecast window: {fmt(version.get("forecast_start"))} - '
            f'{fmt(version.get("forecast_end"))} · Anchor date: {fmt(version.get("forecast_anchor"))}</p>'
            f'<p class="subtitle">Evidence published: {fmt(version.get("evidence_start"))} - '
            f'{fmt(version.get("evidence_cutoff"))} · Generated: {_fmt_iso(version.get("generated_at"), locale)}</p>'
        )

    if section.get("source") == "latest":
        note = ("لم تكن صفحة التقارير تعرض توقعات عند التصدير، لذا أُدرجت أحدث نسخة محفوظة لهذا النطاق."
                if ar else "The Reports page wasn't showing predictions when this was exported, so the latest saved "
                           "version for this scope is included.")
        parts.append(f'<div class="note">{_esc(note)}</div>')

    if version.get("is_run_snapshot"):
        anchor = fmt(version.get("forecast_anchor"))
        if version.get("is_historical"):
            note = (f"نظرة تاريخية مبنية على لقطة عملية التحليل بتاريخ {anchor}، وليست توقعًا حاليًا. "
                    "وليست اختبارًا رجعيًا خاليًا من التسرّب: قد يعرف النموذج أحداثًا لاحقة."
                    if ar else
                    f"Historical outlook based on the analysis run snapshot of {anchor} - not a current forecast. "
                    "It is not a leakage-free backtest: the model may know of later events.")
        else:
            note = (f"نظرة مبنية على لقطة عملية التحليل بتاريخ {anchor}." if ar
                    else f"Outlook based on the analysis run snapshot of {anchor}.")
        parts.append(f'<div class="note">{_esc(note)}</div>')

    if freshness.get("stale"):
        reasons = PREDICTION_STALE_REASONS["ar" if ar else "en"]
        listed = "، ".join(reasons.get(r, r) for r in freshness.get("reasons") or []) if ar else \
            "; ".join(reasons.get(r, r) for r in freshness.get("reasons") or [])
        note = (f"قد تكون هذه التوقعات قديمة: {listed}. أعد إنشاءها من صفحة التقارير لتحديثها."
                if ar else f"These predictions may be out of date: {listed}. Regenerate them on the Reports page to refresh them.")
        parts.append(f'<div class="note">{_esc(note)}</div>')

    if (version.get("translation") or {}).get("status") == "fallback" and ar:
        parts.append('<div class="note">تعذّرت ترجمة التوقعات حاليًا، لذا يظهر النص الإنجليزي.</div>')

    selection = coverage.get("selection") or {}
    if ar:
        coverage_text = (
            f"مبنية على {coverage.get('supplied_groups', 0)} عنصر أدلة تمثل {coverage.get('supplied_articles', 0)} "
            f"من أصل {coverage.get('usable_articles', 0)} مقالة صالحة (دُمجت {coverage.get('duplicates_collapsed', 0)} "
            f"تغطية مكررة؛ {coverage.get('undated_supplied', 0)} بلا تاريخ نشر؛ {coverage.get('old_supplied', 0)} أقدم من 90 يومًا)."
        )
        if selection.get("strategy") == "sentiment_round_robin_recent":
            coverage_text += (f" استُبعد {selection.get('omitted_groups', 0)} عنصرًا لتناسب حجم المدخلات، مع اختيار "
                              "الأحدث بالتناوب بين فئات المشاعر.")
    else:
        coverage_text = (
            f"Based on {coverage.get('supplied_groups', 0)} evidence items standing for {coverage.get('supplied_articles', 0)} "
            f"of {coverage.get('usable_articles', 0)} usable articles ({coverage.get('duplicates_collapsed', 0)} near-duplicate "
            f"reports collapsed; {coverage.get('undated_supplied', 0)} without a publication date; "
            f"{coverage.get('old_supplied', 0)} older than 90 days)."
        )
        if selection.get("strategy") == "sentiment_round_robin_recent":
            coverage_text += (f" {selection.get('omitted_groups', 0)} items were left out to fit the input budget, "
                              "keeping the most recent of each sentiment in turn.")
    validation = version.get("validation") or {}
    themes = [theme.get("label") for theme in validation.get("themes") or [] if theme.get("label")]
    if themes:
        coverage_text += (f" التوقع محورًا محورًا: {'، '.join(themes)}." if ar
                          else f" Forecast theme by theme: {'; '.join(themes)}.")
    review = validation.get("review") or {}
    if review.get("reviewed"):
        kept, revised, dropped = (int(review.get(k) or 0) for k in ("kept", "revised", "dropped"))
        coverage_text += (f" تحقق كل توقع من أدلته: أُبقي {kept}، عُدّل {revised}، استُبعد {dropped}." if ar
                          else f" Each prediction was checked against its evidence: {kept} kept, {revised} revised, "
                               f"{dropped} dropped.")
    parts.append(f'<p class="muted" dir="auto">{_esc(coverage_text)}</p>')
    parts.append(
        '<p class="muted">'
        + ("قوة الأدلة تصف مدى دعم المقالات المستشهد بها لكل توقع، وليست احتمال حدوثه."
           if ar else "Evidence strength describes how well the cited articles support each outlook. "
                      "It is not the probability that the outcome will happen.")
        + "</p>"
    )

    if version.get("outcome") == "insufficient_evidence":
        reason = version.get("insufficient_reason") or (
            "لا توجد أدلة مستقلة كافية في هذا النطاق." if ar else "There is not enough independent evidence in this scope.")
        label = "الأدلة غير كافية للتوقع" if ar else "Not enough evidence for predictions"
        parts.append(f'<p dir="auto"><b>{label}:</b> {_esc(reason)}</p>')
        return "".join(parts)

    strength_labels = PREDICTION_STRENGTH_LABELS["ar" if ar else "en"]
    labels = {
        "timeframe": "الإطار الزمني" if ar else "Timeframe",
        "theme": "المحور" if ar else "Theme",
        "reasoning": "الاستدلال" if ar else "Reasoning",
        "strength": "تفسير قوة الأدلة" if ar else "Why this evidence strength",
        "evidence": "المقالات الداعمة" if ar else "Supporting articles",
        "assumptions": "الافتراضات الرئيسية" if ar else "Key assumptions",
        "alternative": "نتيجة بديلة" if ar else "Alternative outcome",
        "contradicting": "أدلة متعارضة" if ar else "Contradicting evidence",
        "supporting": "مؤشرات تدعم التوقع" if ar else "Signals that would support it",
        "weakening": "مؤشرات تضعفه" if ar else "Signals that would weaken it",
    }
    for index, prediction in enumerate(version.get("predictions") or [], start=1):
        strength = prediction.get("evidence_strength")
        tag = (f'<span class="sentiment-tag" style="background-color:{PREDICTION_STRENGTH_COLORS.get(strength, "#757575")};">'
               f'{_esc(strength_labels.get(strength, strength))}</span>')
        support = len(prediction.get("evidence_ids") or [])
        contra = len(prediction.get("contradicting_evidence_ids") or [])
        meta = [f'{labels["timeframe"]}: {fmt(prediction.get("timeframe_start"))} - {fmt(prediction.get("timeframe_end"))}']
        if prediction.get("theme"):
            meta.append(f'{labels["theme"]}: {_esc(prediction["theme"])}')
        meta.append(f"{support} مقالات داعمة" if ar else f"{support} supporting")
        if contra:
            meta.append(f"{contra} متعارضة" if ar else f"{contra} contradicting")
        block = [
            f'<p class="article-title" dir="auto">{index}. {_esc(prediction.get("statement"))}</p>',
            f'<p class="article-meta" dir="auto">{" · ".join(meta)} {tag}</p>',
            f'<p dir="auto"><b>{labels["reasoning"]}:</b> {_esc(prediction.get("reasoning"))}</p>',
            f'<p dir="auto"><b>{labels["strength"]}:</b> {_esc(prediction.get("strength_explanation"))}</p>',
            f'<p><b>{labels["evidence"]}:</b></p>{_prediction_evidence_list(prediction.get("evidence_ids"), evidence, locale)}',
        ]
        if prediction.get("assumptions"):
            block.append(f'<p><b>{labels["assumptions"]}:</b></p>'
                         + _bullet_list([_esc(a) for a in prediction["assumptions"]], ar))
        block.append(f'<p dir="auto"><b>{labels["alternative"]}:</b> {_esc(prediction.get("alternative_outcome"))}</p>')
        if prediction.get("contradicting_evidence_ids"):
            block.append(f'<p><b>{labels["contradicting"]}:</b></p>'
                         f'{_prediction_evidence_list(prediction["contradicting_evidence_ids"], evidence, locale)}')
        for key in ("supporting_signals", "weakening_signals"):
            if prediction.get(key):
                block.append(f'<p><b>{labels[key.split("_")[0]]}:</b></p>'
                             + _bullet_list([_esc(s) for s in prediction[key]], ar))
        parts.append(f'<div class="article-block">{"".join(block)}</div>')
    return "".join(parts)


def _top_articles_html(report_data: dict, locale: str = "en") -> str:
    articles = report_data.get("top_articles") or []
    fallback_note = ""
    if report_data.get("top_articles_fallback_used"):
        fallback_note = (
            '<div class="note">لم تتوفر درجات الصلة لهذا النطاق؛ رُتبت المقالات أدناه حسب الأحدث.</div>'
            if locale == "ar" else
            '<div class="note">Relevance scores were not available for this scope - '
            "articles below are ordered by recency instead.</div>"
        )

    if not articles:
        heading = "أبرز المقالات" if locale == "ar" else "Top Articles"
        empty = "لا تتوفر مقالات لهذا النطاق." if locale == "ar" else "No articles available for this scope."
        return f'<h2>{heading}</h2>{fallback_note}<p class="muted">{empty}</p>'

    blocks = []
    for item in articles:
        rank = item.get("rank")
        title = item.get("title") or ("(بلا عنوان)" if locale == "ar" else "(untitled)")
        summary = item.get("short_summary") or ""
        sentiment = item.get("sentiment") or "neutral"
        source = item.get("source") or ("مصدر غير معروف" if locale == "ar" else "Unknown source")
        reference = item.get("reference") or ""
        score = item.get("relevance_score")
        if locale == "ar":
            score_label = f"الصلة {score:.2f}" if isinstance(score, (int, float)) else "الصلة غير متاحة"
        else:
            score_label = f"relevance {score:.2f}" if isinstance(score, (int, float)) else "relevance n/a"
        source_label = "المصدر" if locale == "ar" else "Source"
        published_heading = "تاريخ النشر" if locale == "ar" else "Published"
        published_label = (
            _fmt_iso(item.get("published_at"), locale)
            if item.get("published_at") else ("تاريخ غير معروف" if locale == "ar" else "Unknown date")
        )

        blocks.append(f"""
<div class="article-block">
  <p class="article-title" dir="auto">{_esc(rank)}. {_esc(title)} {_sentiment_tag_html(sentiment, locale)} {_certainty_tag_html(item.get("certainty"), locale)}</p>
  <p class="article-meta" dir="auto">{source_label}: {_esc(source)} {_trust_tag_html(item.get("source_tier"), locale)} &bull; {_esc(score_label)} &bull; {published_heading}: {_esc(published_label)} &bull; {_esc(reference)}</p>
  <p dir="auto">{_esc(summary)}</p>
</div>
""")

    heading = "أبرز المقالات" if locale == "ar" else "Top Articles"
    return f'<h2>{heading}</h2>{fallback_note}{"".join(blocks)}'


def _sentiment_html(report_data: dict, locale: str = "en") -> str:
    sentiment = report_data.get("sentiment") or {}
    rows = []
    for key in ("positive", "negative", "neutral", "mixed"):
        bucket = sentiment.get(key) or {}
        count = bucket.get("count", 0)
        pct = bucket.get("pct", 0.0)
        width = max(0.0, min(100.0, float(pct or 0.0)))
        color = SENTIMENT_COLORS.get(key, "#757575")
        rows.append(f"""
<tr>
  <td class="bar-label">{_esc((AR_SENTIMENT_LABELS if locale == "ar" else SENTIMENT_LABELS)[key])}</td>
  <td class="bar-cell"><div class="bar-track"><div class="bar-fill" style="width:{width}%;background-color:{color};">&#160;</div></div></td>
  <td class="bar-pct">{_esc(pct)}% ({_fmt_num(count)})</td>
</tr>
""")
    net = sentiment.get("net_sentiment", 0)
    analyzed_total = sentiment.get("analyzed_total", 0)
    # Market reports left out of sentiment (SENTIMENT_MARKET_REPORTS=exclude,
    # report_data._sentiment_breakdown()): the shares are over the rest, so
    # say so and how many were left out - as the dashboard's card does.
    market_reports = int(sentiment.get("market_reports") or 0)
    sentiment_total = sentiment.get("sentiment_total", analyzed_total - market_reports)
    table = f'<table class="bars">{"".join(rows)}</table>'
    if locale == "ar":
        if market_reports:
            base = (
                f'استنادًا إلى {_fmt_num(sentiment_total)} من أصل {_fmt_num(analyzed_total)} مقالة محلَّلة'
                f' &bull; تقارير أسواق غير محتسبة في المشاعر: {_fmt_num(market_reports)}'
            )
        else:
            base = f'استنادًا إلى {_fmt_num(analyzed_total)} مقالة محلَّلة'
        footer = f'<p class="muted">صافي المشاعر: {_esc(net)} &bull; {base}</p>'
        heading = "توزيع المشاعر"
    else:
        if market_reports:
            base = (
                f'based on {_fmt_num(sentiment_total)} of {_fmt_num(analyzed_total)} analyzed article(s)'
                f' &bull; {_fmt_num(market_reports)} market report(s) not counted in sentiment'
            )
        else:
            base = f'based on {_fmt_num(analyzed_total)} analyzed article(s)'
        footer = f'<p class="muted">Net sentiment: {_esc(net)} &bull; {base}</p>'
        heading = "Sentiment Breakdown"
    return f"<h2>{heading}</h2>{table}{footer}"


def _idea_comparisons_html(report_data: dict, locale: str = "en") -> str:
    section = report_data.get("idea_comparisons") or {}
    items = section.get("items") or []
    error = section.get("error")

    parts = ["<h2>مقارنات الأفكار</h2>" if locale == "ar" else "<h2>Idea Comparisons</h2>"]
    if section.get("project_wide"):
        parts.append(
            ('<p class="muted">أفكار ناقشها أكثر من مصدر على مستوى المشروع بالكامل '
             '(ولا تقتصر على فترة التقرير أعلاه).</p>')
            if locale == "ar" else
            '<p class="muted">Ideas more than one source discussed, across the whole project '
            '(not limited to the reporting period above).</p>'
        )
    else:
        parts.append(
            '<p class="muted">أفكار ناقشها أكثر من مصدر في عملية التحليل هذه.</p>'
            if locale == "ar" else
            '<p class="muted">Ideas more than one source discussed in this analysis run.</p>'
        )
    if error:
        message = "مقارنات الأفكار غير متاحة" if locale == "ar" else "Idea comparisons unavailable"
        parts.append(f'<div class="unavailable">{message} - {_esc(error)}</div>')
    if not items:
        if not error:
            parts.append(
                '<p class="muted">لم يناقش أكثر من مصدر أي فكرة ضمن هذا النطاق.</p>'
                if locale == "ar" else
                '<p class="muted">No idea was discussed by more than one source in this scope.</p>'
            )
        return "".join(parts)

    header = (
        "<tr><th>المصدر</th><th>درجة الثقة</th><th>الادعاء</th><th>المقالة</th></tr>"
        if locale == "ar" else
        "<tr><th>Source</th><th>Trust tier</th><th>Claim</th><th>Article</th></tr>"
    )
    for item in items:
        if item.get("diverges"):
            tag_label = "المصادر تختلف" if locale == "ar" else "Sources disagree"
            tag = f'<span class="divergence-tag" style="background-color:{SENTIMENT_COLORS["negative"]};">{tag_label}</span>'
        else:
            tag_label = "المصادر تتفق" if locale == "ar" else "Sources agree"
            tag = f'<span class="divergence-tag" style="background-color:{SENTIMENT_COLORS["positive"]};">{tag_label}</span>'
        rows = []
        for claim in item.get("claims") or []:
            claim_text = claim.get("claim")
            no_figure = "لم يُذكر رقم محدد" if locale == "ar" else "No specific figure stated"
            claim_html = _esc(claim_text) if claim_text else f'<span class="muted">{no_figure}</span>'
            rows.append(
                f'<tr><td dir="auto">{_esc(claim.get("source") or ("مصدر غير معروف" if locale == "ar" else "Unknown source"))}</td>'
                f'<td>{_trust_tag_html(claim.get("source_tier"), locale)}</td>'
                f'<td dir="auto">{claim_html}</td>'
                f'<td dir="auto">{_esc(claim.get("title"))} <span class="muted">{_esc(claim.get("reference"))}</span></td></tr>'
            )
        summary = item.get("summary")
        parts.append(f"""
<div class="comparison-block">
  <p class="comparison-idea" dir="auto">{_esc(item.get("idea"))} {tag}</p>
  {_esc_multiline(summary) if summary else ""}
  <table>{header}{"".join(rows)}</table>
</div>
""")
    return "".join(parts)


def _metrics_row_html(label: str, metrics: dict | None, locale: str = "en") -> str:
    if not metrics:
        no_data = "لا توجد بيانات" if locale == "ar" else "No data"
        return f'<tr><td>{_esc(label)}</td><td colspan="6" class="muted">{no_data}</td></tr>'
    cells = "".join(
        f"<td>{_fmt_num(metrics.get(key))}</td>"
        for key in ("total", "positive", "negative", "neutral", "mixed", "net_sentiment")
    )
    return f"<tr><td>{_esc(label)}</td>{cells}</tr>"


def _comparison_html(comparison: dict | None, locale: str = "en") -> str:
    comparison = comparison or {}
    status = comparison.get("status") or "unavailable"
    reason = comparison.get("reason")
    metrics = comparison.get("metrics") or {}
    current_metrics = metrics.get("current")
    previous_metrics = metrics.get("previous")
    deltas = metrics.get("deltas")
    coverage = metrics.get("coverage")

    current_date = comparison.get("current_date") or ""
    previous_date = comparison.get("previous_date") or ""
    if locale == "ar":
        current_sequence = comparison.get("current_sequence_number")
        previous_sequence = comparison.get("previous_sequence_number")
        current_label = f"عملية التحليل رقم {current_sequence}" if current_sequence else "عملية التحليل المحددة"
        previous_label = f"عملية التحليل رقم {previous_sequence}" if previous_sequence else "عملية التحليل السابقة"
    else:
        current_label = comparison.get("current_scope_label") or ""
        previous_label = comparison.get("previous_scope_label") or ""
    tz = comparison.get("timezone") or "UTC"

    if locale == "ar":
        parts = ["<h2>التغيّر منذ آخر عملية تحليل</h2>"]
        parts.append(
            f'<p class="subtitle">العملية المحددة: {_esc(current_label)} ({_esc(current_date)}) مقابل '
            f'العملية السابقة: {_esc(previous_label)} ({_esc(previous_date)}) &bull; {_esc(tz)}</p>'
        )
    else:
        parts = ["<h2>Variation from Last Run</h2>"]
        parts.append(
            f'<p class="subtitle">Selected run: {_esc(current_label)} ({_esc(current_date)}) vs. '
            f"Previous run: {_esc(previous_label)} ({_esc(previous_date)}) &bull; {_esc(tz)}</p>"
        )

    if status != "ok":
        if locale == "ar":
            message = "سرد الذكاء الاصطناعي غير متاح" if status == "llm_failed" else "المقارنة غير متاحة"
            reason_messages = {
                "no_run_selected": "اختر عملية تحليل لمقارنتها بالعملية السابقة.",
                "no_current_articles": "لا توجد مقالات محلَّلة في عملية التحليل المحددة.",
                "invalid_previous_run": "عملية التحليل المحددة للمقارنة غير متاحة.",
                "no_previous_run": "لا توجد عملية تحليل سابقة ذات نتائج محفوظة لهذا المشروع.",
                "no_previous_articles": "لا تحتوي عملية التحليل السابقة على مقالات محلَّلة بنجاح.",
            }
            localized_reason = reason_messages.get(comparison.get("reason_code"))
            reason_html = f" - {_esc(localized_reason)}" if localized_reason else ""
        else:
            message = "AI narrative unavailable" if status == "llm_failed" else "Comparison unavailable"
            reason_html = f" - {_esc(reason)}" if reason else ""
        parts.append(f'<div class="unavailable">{_esc(message)}{reason_html}</div>')

    if current_metrics is not None or previous_metrics is not None:
        header = (
            "<tr><th>النطاق</th><th>الإجمالي</th><th>إيجابي</th><th>سلبي</th><th>محايد</th><th>متباين</th><th>الصافي</th></tr>"
            if locale == "ar" else
            "<tr><th>Scope</th><th>Total</th><th>Positive</th><th>Negative</th>"
            "<th>Neutral</th><th>Mixed</th><th>Net</th></tr>"
        )
        selected_label = "العملية المحددة" if locale == "ar" else "Selected run"
        previous_row_label = "العملية السابقة" if locale == "ar" else "Previous run"
        rows = _metrics_row_html(selected_label, current_metrics, locale) + _metrics_row_html(previous_row_label, previous_metrics, locale)
        if deltas:
            rows += _metrics_row_html("التغيّر" if locale == "ar" else "Delta", deltas, locale)
        parts.append(f"<table>{header}{rows}</table>")

    if coverage:
        if locale == "ar":
            coverage_text = (
                f'<p class="muted">التغطية: {_fmt_num(coverage.get("common"))} مقالة مشتركة بين العمليتين، '
                f'{_fmt_num(coverage.get("added"))} مضافة، {_fmt_num(coverage.get("removed"))} محذوفة '
                f'(المحددة: {_fmt_num(coverage.get("current_ids"))}، السابقة: {_fmt_num(coverage.get("previous_ids"))})'
                + (" - عينة" if coverage.get("sampled") else "") + "</p>"
            )
        else:
            coverage_text = (
                '<p class="muted">Coverage: '
                f"{_fmt_num(coverage.get('common'))} article(s) common to both runs, "
                f"{_fmt_num(coverage.get('added'))} added, {_fmt_num(coverage.get('removed'))} removed "
                f"(selected: {_fmt_num(coverage.get('current_ids'))} ids, previous: {_fmt_num(coverage.get('previous_ids'))} ids)"
                + (" - sampled" if coverage.get("sampled") else "") + "</p>"
            )
        parts.append(coverage_text)

    if status == "ok":
        narrative = comparison.get("narrative")
        if narrative:
            heading = "السرد" if locale == "ar" else "Narrative"
            parts.append(f'<h3>{heading}</h3>{_esc_multiline(narrative)}')
            if locale == "ar" and comparison.get("locale_fallback"):
                parts.append('<div class="note">تعذّرت ترجمة هذا السرد حاليًا، لذا يظهر النص الإنجليزي المتاح.</div>')
        else:
            parts.append('<p class="muted">لا يتوفر سرد.</p>' if locale == "ar" else '<p class="muted">No narrative available.</p>')

    evidence = comparison.get("evidence") or []
    if evidence:
        items = []
        for entry in evidence:
            point = entry.get("point") or ""
            article_ids = entry.get("article_ids") or []
            ids_label = ", ".join(str(i) for i in article_ids) if article_ids else ("لا يوجد" if locale == "ar" else "none")
            articles_label = "المقالات" if locale == "ar" else "articles"
            items.append(
                f'<p class="evidence-item" dir="auto">&bull; {_esc(point)} '
                f'<span class="muted">({articles_label}: {_esc(ids_label)})</span></p>'
            )
        heading = "الأدلة" if locale == "ar" else "Evidence"
        parts.append(f'<h3>{heading}</h3>{"".join(items)}')

    return "".join(parts)


def _fmt_date(value: str | None, locale: str = "en") -> str:
    if not value:
        return "غير معروف" if locale == "ar" else "Unknown"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return _esc(value)
    return parsed.strftime("%Y-%m-%d") if locale == "ar" else parsed.strftime("%b %d, %Y")


def _first_strong_direction(text: str) -> str | None:
    """"ltr"/"rtl" for the first character with a strong bidi direction, or
    None for text with none (digits, "#", punctuation)."""
    for char in text:
        kind = unicodedata.bidirectional(char)
        if kind == "L":
            return "ltr"
        if kind in ("R", "AL"):
            return "rtl"
    return None


def _rtl_table_cell(value, rtl: bool, nowrap: bool = False) -> str:
    """One <td> whose text hugs the right edge of an Arabic table. The Story
    engine resolves each cell's direction from its own text and mirrors
    text-align only for right-to-left text, so a cell starting with Latin
    letters or holding no letters at all ("#7") would otherwise sit at the
    left edge - those get an explicit text-align:right."""
    text = str(value)
    styles = ["white-space: nowrap"] if nowrap else []
    if rtl and _first_strong_direction(text) != "rtl":
        styles.append("text-align: right")
    style = f' style="{"; ".join(styles)};"' if styles else ""
    return f'<td dir="auto"{style}>{_esc(text)}</td>'


def _source_articles_html(report_data: dict, locale: str = "en") -> str:
    """The optional closing list: one row per in-scope article (id, title or
    short summary when untitled, published date). Falls back to the bare id
    list for a report_data built before `source_articles` existed."""
    articles = report_data.get("source_articles")
    if articles is None:
        articles = [{"id": i} for i in report_data.get("source_article_ids") or []]
    if not articles:
        return ""
    ar = locale == "ar"
    heading = "المقالات المستخدمة في هذا التقرير" if ar else "Articles Used in This Report"
    id_label = "المعرّف" if ar else "ID"
    text_label = "العنوان / الملخص" if ar else "Title / Summary"
    date_label = "تاريخ النشر" if ar else "Published"
    untitled = "(بلا عنوان)" if ar else "(untitled)"
    # MuPDF's Story engine mirrors text alignment under dir="rtl" but not
    # table column order, so an Arabic table is written right-to-left by
    # hand: ID first from the right, published date last.
    def table_row(cells: list[str]) -> str:
        return "<tr>" + "".join(reversed(cells) if ar else cells) + "</tr>"

    rows = []
    for item in articles:
        text = item.get("title") or item.get("short_summary") or untitled
        rows.append(table_row([
            _rtl_table_cell(f"#{item.get('id')}", ar, nowrap=True),
            _rtl_table_cell(text, ar),
            _rtl_table_cell(_fmt_date(item.get("published_at"), locale), ar, nowrap=True),
        ]))
    header = table_row([
        f'<th style="width: 50px;">{id_label}</th>',
        f'<th>{text_label}</th>',
        f'<th style="width: 80px;">{date_label}</th>',
    ])
    count_label = f"({_fmt_num(len(articles))})"
    return f'<h2>{heading} {count_label}</h2><table>{header}{"".join(rows)}</table>'


MAP_REGION_ARTICLES = 100


def map_image_name(index: int) -> str:
    return f"news-map-{index}.png"


def _articles_at(points: list[dict]) -> tuple[list[dict], int]:
    """(articles, article_count): every distinct article at these places,
    newest first, each with the places it was placed at."""
    articles: dict = {}
    for point in points:
        place = point.get("name") or point.get("label")
        for article in point.get("top_articles") or []:
            entry = articles.setdefault(article.get("id"), {**article, "places": []})
            if place and place not in entry["places"]:
                entry["places"].append(place)
    ordered = sorted(
        articles.values(),
        key=lambda article: (bool(article.get("published")), str(article.get("published") or "")),
        reverse=True,
    )
    return ordered, len(ordered) or sum(int(point.get("article_count") or 0) for point in points)


def map_regions(points: list[dict], locale: str = "en", detailed: bool = False) -> list[dict]:
    """The map's points grouped by country, busiest first:
    [{key, name, points, articles, article_count, areas}]. `articles` is
    every distinct article at the region's places (newest first), each with
    the places it was placed at. Points with no country code share one
    "other places" region. With `detailed`, a country whose places fall in
    more than one area (map_snapshot.area_groups()) lists those areas, each
    shaped like a region with its own key, for a closer map apiece; `areas`
    is empty otherwise."""
    from services.reports.map_snapshot import area_groups, area_key, country_name

    grouped: dict[str, list[dict]] = {}
    for point in points or []:
        grouped.setdefault(str(point.get("country_code") or "").strip().upper(), []).append(point)

    ar = locale == "ar"
    regions = []
    for key, region_points in grouped.items():
        articles, article_count = _articles_at(region_points)
        other = "أماكن أخرى" if ar else "Other places"
        region_key = key or "other"
        areas = []
        groups = area_groups(region_points) if detailed else []
        if len(groups) > 1:
            for group in groups:
                area_articles, area_count = _articles_at(group)
                place = group[0].get("name") or group[0].get("label") or other
                if len(group) > 1:
                    place = f"{place} وما حولها" if ar else f"Around {place}"
                areas.append({
                    "key": area_key(region_key, group), "name": place, "points": group,
                    "articles": area_articles, "article_count": area_count,
                })
        regions.append({
            "key": region_key,
            "name": country_name(key, locale) if key else other,
            "points": region_points,
            "articles": articles,
            "article_count": article_count,
            "areas": areas,
        })
    # "Other places" last, whatever its size.
    regions.sort(key=lambda region: (region["key"] == "other", -region["article_count"], region["name"]))
    return regions


def _map_region_html(region: dict, locale: str, image: str | None, first: bool,
                     country: str | None = None, table: bool = True) -> str:
    """One country or area: its snapshot, then the articles placed there.
    `country` names an area's country in its heading; `table=False` is a
    country overview whose areas follow with their own tables."""
    ar = locale == "ar"
    count = _fmt_num(region["article_count"])
    noun = "مقالة" if ar else ("article" if region["article_count"] == 1 else "articles")
    name = f'{region["name"]} - {country}' if country else region["name"]
    heading = f'{_esc(name)} ({count} {noun})'
    picture = f'<img src="{image}"/>' if image else ""
    if not table:
        note = ("تليها خريطة أقرب لكل منطقة مع مقالاتها." if ar
                else "A closer map of each area, with its articles, follows.")
        css_class = "map-region" if first else "map-region map-region-break"
        return f'<div class="{css_class}"><h3>{heading}</h3>{picture}<p class="muted">{note}</p></div>'

    def table_row(cells: list[str]) -> str:
        # Arabic tables are written right-to-left by hand, as in
        # _source_articles_html.
        return "<tr>" + "".join(reversed(cells) if ar else cells) + "</tr>"

    untitled = "(بلا عنوان)" if ar else "(untitled)"
    separator = "، " if ar else ", "
    articles = region["articles"]
    rows = []
    for article in articles[:MAP_REGION_ARTICLES]:
        sentiment = article.get("sentiment")
        rows.append(table_row([
            _rtl_table_cell(f"#{article.get('id')}", ar, nowrap=True),
            _rtl_table_cell(article.get("title") or untitled, ar),
            _rtl_table_cell(separator.join(article.get("places") or []), ar),
            f'<td>{_sentiment_tag_html(sentiment, locale) if sentiment else "&#8212;"}</td>',
            _rtl_table_cell(_fmt_date(article.get("published"), locale), ar, nowrap=True),
        ]))
    table = ""
    if rows:
        header = table_row([
            f'<th style="width: 40px;">{"المعرّف" if ar else "ID"}</th>',
            f'<th>{"العنوان" if ar else "Title"}</th>',
            f'<th style="width: 90px;">{"المكان" if ar else "Place"}</th>',
            f'<th style="width: 70px;">{"المشاعر" if ar else "Sentiment"}</th>',
            f'<th style="width: 70px;">{"تاريخ النشر" if ar else "Published"}</th>',
        ])
        table = f'<table class="map-articles">{header}{"".join(rows)}</table>'
    more = ""
    if len(articles) > MAP_REGION_ARTICLES:
        rest = _fmt_num(len(articles) - MAP_REGION_ARTICLES)
        more = (f'<p class="muted">و{rest} مقالات أخرى.</p>' if ar
                else f'<p class="muted">And {rest} more article(s).</p>')
    # Every country after the first starts a page: Story shrinks an image to
    # whatever height is left on the current page rather than moving it to
    # the next, so a map starting low on a page would print postage-stamp
    # sized.
    css_class = "map-region" if first else "map-region map-region-break"
    return f'<div class="{css_class}"><h3>{heading}</h3>{picture}{table}{more}</div>'


def _map_html(map_data: dict | None, locale: str = "en", images: dict[str, str] | None = None,
              detailed: bool = False) -> str:
    """Where events happened: one map picture per country with located
    articles (map_snapshot.py), each over a table of the articles placed
    there, so every point is also named in text. With `detailed`, a country
    spread over several areas gets an overview picture and then one closer
    picture per area, each over that area's own table. `images` maps a
    region or area key to its picture's archive name; one without gets the
    table only. Nothing at all without a gazetteer - there is no map to
    show, and the dashboard already explains why."""
    if not map_data or not map_data.get("gazetteer_ready"):
        return ""
    images = images or {}
    ar = locale == "ar"
    heading = "أين وقعت الأحداث" if ar else "Where Events Happened"
    points = map_data.get("points") or []
    summary = map_data.get("summary") or {}
    event_sites_only = list(map_data.get("roles") or []) == ["event_site"]
    if ar:
        scope = (f'{_fmt_num(summary.get("articles_with_points"))} من {_fmt_num(summary.get("articles_in_scope"))} '
                 "مقالة محددة على الخريطة")
        scope += " &bull; أماكن وقوع الأحداث فقط" if event_sites_only else " &bull; كل الأماكن المذكورة"
    else:
        scope = (f'{_fmt_num(summary.get("articles_with_points"))} of {_fmt_num(summary.get("articles_in_scope"))} '
                 "articles placed on the map")
        scope += " &bull; event sites only" if event_sites_only else " &bull; every place mentioned"
    if not points:
        empty = "لا توجد مقالات محددة الموقع ضمن هذا النطاق." if ar else "No located articles in this scope."
        return f'<h2>{heading}</h2><p class="muted">{scope}</p><p class="muted">{empty}</p>'

    labels = AR_SENTIMENT_LABELS if ar else SENTIMENT_LABELS
    swatches = " ".join(
        f'<span class="map-dot" style="color:{SENTIMENT_COLORS[key]};">&#9679;</span> {_esc(labels[key])}'
        for key in ("positive", "negative", "neutral", "mixed")
    )
    if ar:
        legend = (f"حجم الدائرة: عدد المقالات &bull; اللون: المشاعر الغالبة {swatches} &bull; "
                  '<span class="map-ring">&#9675;</span> حلقة مفرغة: موقع تقريبي على مستوى المدينة &bull; '
                  "الأماكن المتقاربة جدًا مرسومة متباعدة مع خط إلى موقعها الفعلي")
    else:
        legend = (f"Circle size: number of articles &bull; color: the dominant sentiment {swatches} &bull; "
                  '<span class="map-ring">&#9675;</span> hollow ring: placed at the city only &bull; '
                  "places too close together are drawn apart, with a line to their real location")

    blocks = []
    for region in map_regions(points, locale, detailed=detailed):
        blocks.append(_map_region_html(
            region, locale, images.get(region["key"]), first=not blocks, table=not region["areas"],
        ))
        blocks.extend(
            _map_region_html(area, locale, images.get(area["key"]), first=False, country=region["name"])
            for area in region["areas"]
        )
    regions = "".join(blocks)
    return (
        f'<div class="map-section"><h2>{heading}</h2><p class="muted">{scope}</p>'
        f'<p class="map-legend">{legend}</p>{regions}</div>'
    )


def _build_html(
    report_data: dict, comparison: dict, locale: str = "en", include_article_list: bool = True,
    map_section: str = "",
) -> str:
    report_data = report_data or {}
    comparison = comparison or {}
    sections = [
        _header_html(report_data, locale),
        _counts_html(report_data, locale),
        _executive_summary_html(report_data, locale),
        _predictions_html(report_data, locale),
        _top_articles_html(report_data, locale),
        _sentiment_html(report_data, locale),
        map_section,
        _comparison_html(comparison, locale),
        _idea_comparisons_html(report_data, locale),
        _source_articles_html(report_data, locale) if include_article_list else "",
    ]
    body = "\n".join(sections)
    direction = "rtl" if locale == "ar" else "ltr"
    return f'<html lang="{locale}"><body dir="{direction}">{body}</body></html>'


def _stamp_page_numbers(pdf_bytes: bytes, locale: str = "en") -> bytes:
    """Adds a centered "Page X of Y" footer to every page. Plain ASCII/digits
    only, so the low-level page.insert_text call (which does not shape
    Arabic) is fine here - nothing user-supplied ever reaches this text."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    total = doc.page_count
    for index, page in enumerate(doc, start=1):
        # fitz's low-level insert_text does not shape Arabic, so the Arabic
        # report uses a language-neutral numeric footer.
        label = f"{index} / {total}" if locale == "ar" else f"Page {index} of {total}"
        rect = page.rect
        text_width = fitz.get_text_length(label, fontname="helv", fontsize=8)
        x = (rect.width - text_width) / 2
        y = rect.height - 20
        page.insert_text((x, y), label, fontsize=8, fontname="helv", color=(0.35, 0.35, 0.35))
    try:
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()


def _render_story_pdf(html_doc: str, locale: str = "en", archive: "fitz.Archive | None" = None) -> bytes:
    """Lays out one already-built HTML document through fitz.Story and
    returns the finished PDF bytes. Shared by every renderer in this module
    so a new report type gets the same RTL/Arabic-safe pagination as the
    Export Summary PDF for free, rather than a second copy of this loop.
    `archive` holds the files an <img src> names (the news map)."""
    story = fitz.Story(html=html_doc, user_css=BASE_CSS, archive=archive)
    mediabox = fitz.paper_rect(PAGE_SIZE)
    where = mediabox + (MARGIN_LEFT, MARGIN_TOP, -MARGIN_RIGHT, -MARGIN_BOTTOM)

    buffer = io.BytesIO()
    writer = fitz.DocumentWriter(buffer)
    more = 1
    pages = 0
    while more:
        device = writer.begin_page(mediabox)
        more, _filled = story.place(where)
        story.draw(device)
        writer.end_page()
        pages += 1
        if pages >= MAX_PAGES:
            break
    writer.close()

    return _stamp_page_numbers(buffer.getvalue(), locale)


def _map_archive(map_data: dict | None, map_images: dict[str, bytes] | None, locale: str,
                 detailed: bool = False) -> tuple["fitz.Archive | None", dict[str, str]]:
    """(archive, {region/area key: archive name}): one picture per country
    (and per area with `detailed`) of map_data's points - the dashboard's own
    (`map_images`, {key: PNG}) where it sent one, else drawn by
    map_snapshot.py. A picture that fails both ways is simply left out."""
    archive = None
    images: dict[str, str] = {}
    supplied = map_images or {}
    if not (map_data and map_data.get("gazetteer_ready") and map_data.get("points")):
        return archive, images
    from services.reports.map_snapshot import prepare_map_image, render_map_png

    for region in map_regions(map_data["points"], locale, detailed=detailed):
        for key, points in [(region["key"], region["points"])] + [(area["key"], area["points"]) for area in region["areas"]]:
            png = None
            if key in supplied:
                try:
                    png = prepare_map_image(supplied[key])
                except Exception:
                    logger.warning("The dashboard's news map picture of %s could not be read; drawing it here instead.",
                                   key, exc_info=True)
            if png is None:
                try:
                    png = render_map_png(points, sentiment_colors=SENTIMENT_COLORS, locale=locale)
                except Exception:
                    logger.warning("Drawing the news map of %s for the PDF failed; exporting without it.",
                                   key, exc_info=True)
            if png:
                archive = archive or fitz.Archive()
                images[key] = map_image_name(len(images))
                archive.add(png, images[key])
    return archive, images


def render_summary_pdf(
    report_data: dict, comparison: dict, locale: str = "en", include_article_list: bool = True,
    map_data: dict | None = None, map_images: dict[str, bytes] | None = None, detailed_maps: bool = False,
) -> bytes:
    """Renders the Export Summary PDF for one project/scope. Both arguments
    are plain dicts already assembled by callers (report_data.py's
    build_report_data / yesterday_comparison.py) - every string value inside
    them is treated as untrusted, document-derived content and is
    html.escape()'d before it reaches the HTML template. Returns the PDF as
    bytes; this function performs no filesystem writes itself.
    `include_article_list` toggles the closing "Articles Used" table.
    `map_data` is map_data.get_project_map()'s result for the same scope;
    the "Where events happened" section, one map per country, is left out
    without it. `map_images` ({region key: PNG}) are the dashboard's own
    renderings of those maps (lib/mapSnapshots.js - the /map page's tiles,
    colors and labels); a country without one is drawn by map_snapshot.py.
    `detailed_maps` adds a closer map per area of a country (map_regions()),
    keyed "<region>~<place key>" in `map_images`. A map picture that fails
    to draw drops only that picture - its article table still renders."""
    archive, images = _map_archive(map_data, map_images, locale, detailed=detailed_maps)
    html_doc = _build_html(
        report_data or {}, comparison or {}, locale, include_article_list,
        map_section=_map_html(map_data, locale, images, detailed=detailed_maps),
    )
    return _render_story_pdf(html_doc, locale, archive)


def _incident_dates(incident: dict, locale: str) -> str:
    start, end = incident.get("event_date_start"), incident.get("event_date_end")
    if not start:
        start, end = incident.get("first_published_at"), incident.get("last_published_at")
    if not start:
        return "غير معروف" if locale == "ar" else "Unknown"
    first = _fmt_date(start, locale)
    last = _fmt_date(end, locale) if end else ""
    return first if not last or last == first else f"{first} – {last}"


def _incident_place(place: dict | None, locale: str) -> str:
    """`display_label` is services/incidents/translation.py's name in the
    report's language; without it, the gazetteer's own label for it."""
    if not place:
        return ""
    if place.get("display_label"):
        return place["display_label"]
    if locale == "ar":
        return place.get("label_ar") or place.get("label_en") or ""
    return place.get("label_en") or place.get("label_ar") or ""


def _incident_actor(actor: dict, locale: str) -> str:
    if actor.get("display_name"):
        return actor["display_name"]
    if locale == "ar":
        return actor.get("name_ar") or actor.get("label") or actor.get("name_en") or ""
    return actor.get("name_en") or actor.get("label") or actor.get("name_ar") or ""


def _incident_event_type(key: str | None, labels: dict[str, str]) -> str:
    if not key:
        return ""
    return labels.get(key) or key.replace("_", " ").capitalize()


def _aligned_p(text: str, ar: bool, css_class: str) -> str:
    """One paragraph that resolves its own direction (dir="auto") but still
    hugs the report's reading edge. The Story engine's bidi ignores marks
    like U+200F, so an English name inside an Arabic line (or the reverse)
    scrambles the parentheses around it - each name gets its own paragraph
    instead. Under an RTL paragraph Story mirrors text-align, so
    text-align:right reaches the left edge there: one rule fixes both
    mismatches (see _rtl_table_cell)."""
    direction = _first_strong_direction(text)
    mismatch = (direction != "rtl") if ar else (direction == "rtl")
    style = ' style="text-align: right;"' if mismatch else ""
    return f'<p class="{css_class}" dir="auto"{style}>{_esc(text)}</p>'


def _incident_table_row(cells: list[str], ar: bool) -> str:
    # The Story engine doesn't mirror column order under dir="rtl" (see
    # _source_articles_html), so an Arabic table is written right to left.
    return "<tr>" + "".join(reversed(cells) if ar else cells) + "</tr>"


def _incident_block_html(index: int, incident: dict, locale: str, type_labels: dict[str, str]) -> str:
    ar = locale == "ar"
    untitled = "(بلا عنوان)" if ar else "(untitled)"
    unknown = "غير معروف" if ar else "Unknown"
    tags = [_certainty_tag_html((incident.get("certainty") or {}).get("level"), locale)]
    if incident.get("has_conflicts"):
        tags.append(f'<span class="conflict-tag">{"أرقام متضاربة" if ar else "Conflicting figures"}</span>')

    def line(label: str, value: str) -> str:
        return (f'<p class="incident-line" dir="auto"><span class="incident-label">{_esc(label)}:</span> '
                f'{_esc(value)}</p>')

    lines = [line("التاريخ" if ar else "Date", _incident_dates(incident, locale))]
    event_type = _incident_event_type(incident.get("event_type"), type_labels)
    if event_type:
        lines.append(line("نوع الحدث" if ar else "Event type", event_type))
    # Places and actors/people side by side, one name per line with how
    # many of the incident's articles named it.
    places = [f"{_incident_place(site, locale)} ({int(site.get('articles') or 0)})"
              for site in incident.get("sites") or [] if _incident_place(site, locale)]
    if not places and _incident_place(incident.get("place"), locale):
        places = [_incident_place(incident.get("place"), locale)]
    actors = [f"{_incident_actor(actor, locale)} ({int(actor.get('articles') or 0)})"
              for actor in incident.get("actors") or [] if _incident_actor(actor, locale)]
    places_html = "".join(_aligned_p(place, ar, "incident-line") for place in places) or _esc(unknown)
    actors_html = ("".join(_aligned_p(actor, ar, "incident-line") for actor in actors)
                   or _esc("لا يوجد" if ar else "None named"))
    who_where = (
        '<table class="incident-who-where">'
        + _incident_table_row([f'<th>{"المكان" if ar else "Places"}</th>',
                               f'<th>{"الأطراف والأشخاص" if ar else "Actors and people"}</th>'], ar)
        + _incident_table_row([f"<td>{places_html}</td>", f"<td>{actors_html}</td>"], ar)
        + "</table>"
    )

    count = int(incident.get("article_count") or 0)
    sources = int(incident.get("independent_sources") or 0)
    heading = (f"المقالات: {count} من {sources} مصادر مستقلة" if ar
               else f"Articles: {count} from {sources} independent source{'' if sources == 1 else 's'}")
    articles_heading = f'<p class="incident-line"><span class="incident-label">{_esc(heading)}</span></p>'

    table = ""
    articles = incident.get("articles") or []
    if articles:
        header = _incident_table_row([
            f'<th style="width: 72px;">{"تاريخ النشر" if ar else "Published"}</th>',
            f'<th style="width: 110px;">{"المصدر" if ar else "Source"}</th>',
            f'<th>{"العنوان" if ar else "Title"}</th>',
            f'<th style="width: 52px;">{"المشاعر" if ar else "Sentiment"}</th>',
        ], ar)
        rows = [_incident_table_row([
            _rtl_table_cell(_fmt_date(article.get("published"), locale), ar, nowrap=True),
            _rtl_table_cell(article.get("source") or unknown, ar),
            _rtl_table_cell(article.get("title") or untitled, ar),
            f'<td>{_sentiment_tag_html(article.get("sentiment") or "neutral", locale)}</td>',
        ], ar) for article in articles]
        table = f'<table class="incident-articles">{header}{"".join(rows)}</table>'
        if count > len(articles):
            more = count - len(articles)
            table += f'<p class="muted">{f"و{more} مقالات أخرى" if ar else f"and {more} more"}</p>'

    title = f"{index}. {incident.get('title') or untitled}"
    return (
        f'<div class="incident-block">{_aligned_p(title, ar, "incident-title")}'
        f'<p class="incident-line">{" ".join(tag for tag in tags if tag)}</p>'
        f'{"".join(lines)}{who_where}{articles_heading}{table}</div>'
    )


def _incidents_period_text(filters: dict, locale: str) -> str:
    ar = locale == "ar"
    date_from, date_to = filters.get("date_from"), filters.get("date_to")
    if date_from and date_to:
        return f"{_fmt_date(str(date_from), locale)} – {_fmt_date(str(date_to), locale)}"
    if date_from:
        return f"{'من' if ar else 'From'} {_fmt_date(str(date_from), locale)}"
    if date_to:
        return f"{'حتى' if ar else 'Until'} {_fmt_date(str(date_to), locale)}"
    return "كل الأوقات" if ar else "All time"


def _build_incidents_html(project: dict, incidents: list[dict], *, total: int, filters: dict,
                          locale: str, type_labels: dict[str, str], generated_at: str,
                          untranslated: int = 0) -> str:
    ar = locale == "ar"
    name = project.get("name") or (("المشروع " if ar else "Project ") + str(project.get("id", "")))
    scope = [f"{'الفترة' if ar else 'Period'}: {_incidents_period_text(filters, locale)}"]
    if filters.get("query"):
        scope.append(f"{'البحث' if ar else 'Search'}: \"{filters['query']}\"")
    if filters.get("conflicts_only"):
        scope.append("الأرقام المتضاربة فقط" if ar else "Only conflicting figures")
    shown = len(incidents)
    if ar:
        count_text = f"{shown} حادثة" if shown == total else f"أكبر {shown} حادثة من أصل {total}"
    else:
        count_text = (f"{shown} incident{'' if shown == 1 else 's'}" if shown == total
                      else f"The {shown} largest of {total} incidents")

    parts = [
        f'<h1 dir="auto">{"الحوادث" if ar else "Incidents"} - {_esc(name)}</h1>',
        f'<p class="subtitle" dir="auto">{_esc(" · ".join(scope))}</p>',
        f'<p class="subtitle">{"تاريخ التصدير" if ar else "Exported"}: {_fmt_iso(generated_at, locale)}</p>',
        f'<p class="subtitle">{_esc(count_text)}</p>',
    ]
    if untranslated:
        parts.append(
            f'<p class="note">{f"تعذّرت ترجمة {untranslated} من النصوص (عناوين أو أسماء)، لذا تظهر كما كُتبت في المصدر." if ar else f"{untranslated} text(s) (titles or names) could not be translated and are shown as written in the source."}</p>'
        )
    if not incidents:
        parts.append(f'<p class="note">{"لا توجد حوادث مطابقة." if ar else "No incidents match."}</p>')
    else:
        untitled = "(بلا عنوان)" if ar else "(untitled)"
        labels = AR_CERTAINTY_LABELS if ar else CERTAINTY_LABELS
        header = _incident_table_row([
            '<th style="width: 22px;">#</th>',
            f'<th>{"الحادثة" if ar else "Incident"}</th>',
            f'<th style="width: 90px;">{"التاريخ" if ar else "Date"}</th>',
            f'<th style="width: 110px;">{"المكان" if ar else "Place"}</th>',
            f'<th style="width: 70px;">{"اليقين" if ar else "Certainty"}</th>',
            f'<th style="width: 44px;">{"المقالات" if ar else "Articles"}</th>',
        ], ar)
        rows = [_incident_table_row([
            _rtl_table_cell(str(index), ar, nowrap=True),
            _rtl_table_cell(incident.get("title") or untitled, ar),
            _rtl_table_cell(_incident_dates(incident, locale), ar),
            _rtl_table_cell(_incident_place(incident.get("place"), locale), ar),
            _rtl_table_cell(labels.get((incident.get("certainty") or {}).get("level"), ""), ar),
            _rtl_table_cell(str(int(incident.get("article_count") or 0)), ar, nowrap=True),
        ], ar) for index, incident in enumerate(incidents, start=1)]
        parts.append(f'<h2>{"نظرة عامة" if ar else "Overview"}</h2><table>{header}{"".join(rows)}</table>')
        parts.append(f'<h2>{"تفاصيل الحوادث" if ar else "Incident details"}</h2>')
        parts.extend(_incident_block_html(index, incident, locale, type_labels)
                     for index, incident in enumerate(incidents, start=1))
    direction = "rtl" if ar else "ltr"
    return f'<html lang="{locale}"><body class="incidents-report" dir="{direction}">{"".join(parts)}</body></html>'


def render_incidents_pdf(project: dict, incidents: list[dict], *, total: int, filters: dict | None = None,
                         locale: str = "en", event_type_labels: dict[str, str] | None = None,
                         untranslated: int = 0) -> bytes:
    """The Incidents page's export: an overview table, then one block per
    incident - its dates, certainty, event type, places, actors/people and
    its member articles (incidents.incidents_for_export(), already put in
    `locale` by services/incidents/translation.py). `filters` are the page's
    own (date_from/date_to, query, conflicts_only), described in the
    header; `total` is how many matched, so a capped export says so.
    `event_type_labels` names event types in `locale` (the dashboard sends
    its own labels); a missing one falls back to its key. `untranslated`
    texts that kept their original wording are disclosed in a note."""
    html_doc = _build_incidents_html(
        project or {}, incidents or [], total=int(total or 0), filters=filters or {}, locale=locale,
        type_labels=event_type_labels or {}, generated_at=datetime.now(timezone.utc).isoformat(),
        untranslated=int(untranslated or 0),
    )
    return _render_story_pdf(html_doc, locale)


AR_MONTHS = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر",
             "نوفمبر", "ديسمبر")


def _parse_when(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed


def _events_date(value, locale: str) -> str:
    """A day for the Events report. Arabic spells the month ("2 نوفمبر 2026"):
    an ISO date inside right-to-left text comes out of Story's bidi with its
    parts reversed ("07-11-2026"), while separate numbers around an Arabic
    word keep their reading order."""
    if locale != "ar":
        return _fmt_date(value, locale)
    parsed = _parse_when(value) if value else None
    if not parsed:
        return "غير معروف" if not value else _esc(value)
    return f"{parsed.day} {AR_MONTHS[parsed.month - 1]} {parsed.year}"


def _events_period_text(filters: dict, locale: str) -> str:
    ar = locale == "ar"
    date_from, date_to = filters.get("date_from"), filters.get("date_to")
    if date_from and date_to:
        return (f"من {_events_date(date_from, locale)} إلى {_events_date(date_to, locale)}" if ar
                else f"{_events_date(date_from, locale)} – {_events_date(date_to, locale)}")
    if date_from:
        return f"{'من' if ar else 'From'} {_events_date(date_from, locale)}"
    if date_to:
        return f"{'حتى' if ar else 'Until'} {_events_date(date_to, locale)}"
    return "كل الأوقات" if ar else "All time"


def _events_exported_text(generated_at: str, locale: str) -> str:
    if locale != "ar":
        return f"Exported: {_fmt_iso(generated_at, locale)}"
    parsed = _parse_when(generated_at)
    if not parsed:
        return "تاريخ التصدير: غير معروف"
    return f"تاريخ التصدير: {_events_date(generated_at, locale)}، الساعة {parsed:%H:%M} بالتوقيت العالمي"


def _events_map_html(map_data: dict | None, images: dict[str, str], locale: str) -> str:
    """The Events report's map: one picture per country of the event sites
    in scope, the busiest first. Its articles are listed once, in the table
    that follows, rather than again under every picture."""
    if not map_data or not map_data.get("gazetteer_ready"):
        return ""
    ar = locale == "ar"
    heading = "خريطة الأحداث" if ar else "Events Map"
    points = map_data.get("points") or []
    summary = map_data.get("summary") or {}
    placed, in_scope = _fmt_num(summary.get("articles_with_points")), _fmt_num(summary.get("articles_in_scope"))
    scope = (f"المقالات المحددة على الخريطة: {placed} من {in_scope} &bull; أماكن وقوع الأحداث فقط" if ar
             else f"{placed} of {in_scope} articles placed on the map &bull; event sites only")
    if not points:
        empty = "لا توجد أحداث محددة الموقع ضمن هذا النطاق." if ar else "No located events in this scope."
        return f'<h2>{heading}</h2><p class="muted">{scope}</p><p class="muted">{empty}</p>'
    labels = AR_SENTIMENT_LABELS if ar else SENTIMENT_LABELS
    swatches = " ".join(
        f'<span class="map-dot" style="color:{SENTIMENT_COLORS[key]};">&#9679;</span> {_esc(labels[key])}'
        for key in ("positive", "negative", "neutral", "mixed")
    )
    legend = (f"حجم الدائرة: عدد المقالات &bull; اللون: المشاعر الغالبة {swatches} &bull; "
              '<span class="map-ring">&#9675;</span> حلقة مفرغة: موقع تقريبي على مستوى المدينة' if ar
              else f"Circle size: number of articles &bull; color: the dominant sentiment {swatches} &bull; "
                   '<span class="map-ring">&#9675;</span> hollow ring: placed at the city only')
    blocks = []
    for region in map_regions(points, locale):
        count = _fmt_num(region["article_count"])
        # "عدد المقالات: N" rather than "N مقالة": Arabic number agreement
        # (مقالتان, 3 مقالات, 11 مقالة) is avoided, not guessed.
        region_heading = (f'{_esc(region["name"])} - عدد المقالات: {count}' if ar
                          else f'{_esc(region["name"])} ({count} article{"" if region["article_count"] == 1 else "s"})')
        image = images.get(region["key"])
        picture = f'<img src="{image}"/>' if image else ""
        # Every country after the first starts a page - see _map_region_html.
        css_class = "map-region" if not blocks else "map-region map-region-break"
        blocks.append(f'<div class="{css_class}"><h3>{region_heading}</h3>{picture}</div>')
    return f'<h2>{heading}</h2><p class="muted">{scope}</p><p class="map-legend">{legend}</p>{"".join(blocks)}'


def _events_table_html(articles: list[dict], locale: str, type_labels: dict[str, str]) -> str:
    ar = locale == "ar"
    untitled = "(بلا عنوان)" if ar else "(untitled)"
    header = _incident_table_row([
        f'<th style="width: 40px;">{"المعرّف" if ar else "ID"}</th>',
        f'<th>{"العنوان وما حدث" if ar else "Title and what happened"}</th>',
        f'<th style="width: 80px;">{"نوع الحدث" if ar else "Event type"}</th>',
        f'<th style="width: 95px;">{"المكان" if ar else "Place"}</th>',
        f'<th style="width: 62px;">{"التاريخ" if ar else "Date"}</th>',
    ], ar)
    rows = []
    for article in articles:
        title = _aligned_p(article.get("title") or untitled, ar, "events-title")
        what = _aligned_p(article["what"], ar, "events-what") if article.get("what") else ""
        places = "".join(_aligned_p(place, ar, "events-place") for place in article.get("places") or [])
        rows.append(_incident_table_row([
            _rtl_table_cell(f"#{article.get('id')}", ar, nowrap=True),
            f"<td>{title}{what}</td>",
            _rtl_table_cell(_incident_event_type(article.get("event_type"), type_labels) or "—", ar),
            f"<td>{places or _esc('—')}</td>",
            _rtl_table_cell(_events_date(article.get("day"), locale), ar, nowrap=True),
        ], ar))
    return f'<table class="events-articles">{header}{"".join(rows)}</table>'


def _build_events_html(project: dict, export: dict, *, filters: dict, locale: str, type_labels: dict[str, str],
                       generated_at: str, images: dict[str, str], untranslated: int = 0) -> str:
    ar = locale == "ar"
    name = project.get("name") or (("المشروع " if ar else "Project ") + str(project.get("id", "")))
    event_type = filters.get("event_type")
    type_text = (_incident_event_type(event_type, type_labels) if event_type and event_type != "any"
                 else ("كل أنواع الأحداث" if ar else "All event types"))
    scope = [
        f"{'نوع الحدث' if ar else 'Event type'}: {type_text}",
        f"{'الفترة' if ar else 'Period'}: {_events_period_text(filters, locale)}",
    ]
    if filters.get("place"):
        scope.append(f"{'المكان' if ar else 'Place'}: {export.get('place_label') or filters['place']}")
    if filters.get("search"):
        scope.append(f"{'البحث' if ar else 'Search'}: {filters['search']}")
    articles = export.get("articles") or []
    shown, total = len(articles), int(export.get("total") or 0)
    if ar:
        count_text = f"عدد المقالات: {shown}" if shown == total else f"الأحدث {shown} من أصل {total}"
    else:
        count_text = (f"{shown} article{'' if shown == 1 else 's'}" if shown == total
                      else f"The newest {shown} of {total} articles")

    parts = [
        f'<h1 dir="auto">{"الأحداث" if ar else "Events"} - {_esc(name)}</h1>',
        "".join(_aligned_p(line, ar, "subtitle") for line in scope),
        _aligned_p(_events_exported_text(generated_at, locale), ar, "subtitle"),
    ]
    if untranslated:
        parts.append(
            f'<p class="note">{f"تعذّرت ترجمة {untranslated} من النصوص (عناوين أو أوصاف أو أسماء أماكن)، لذا تظهر كما كُتبت في المصدر." if ar else f"{untranslated} text(s) (titles, descriptions or place names) could not be translated and are shown as written in the source."}</p>'
        )
    parts.append(_events_map_html(export.get("map"), images, locale))
    list_class = ' class="events-list-break"' if images else ""
    parts.append(f'<h2{list_class}>{"مقالات الأحداث" if ar else "Event Articles"} ({_esc(count_text)})</h2>')
    if not articles:
        parts.append(f'<p class="note">{"لا توجد مقالات تتناول حدثًا ضمن هذه المرشحات." if ar else "No articles report an event for these filters."}</p>')
    else:
        parts.append(_events_table_html(articles, locale, type_labels))
    direction = "rtl" if ar else "ltr"
    return (f'<html lang="{locale}"><body class="incidents-report events-report" dir="{direction}">'
            f'{"".join(parts)}</body></html>')


def render_events_pdf(project: dict, export: dict, *, filters: dict | None = None, locale: str = "en",
                      event_type_labels: dict[str, str] | None = None, map_images: dict[str, bytes] | None = None,
                      untranslated: int = 0) -> bytes:
    """The Events page's export (services/events/events_export.py): its
    filters, the map of the event sites in scope (one picture per country -
    the dashboard's own `map_images` where sent, else drawn here), then
    every listed event article with its event type, what happened, places
    and date, newest first. `export` is collect_events()'s result, already
    put in `locale` by localize_events(); `filters` carry event_type, place
    and the date range as date_from/date_to. `event_type_labels` names event
    types in `locale` (the dashboard sends its own); `untranslated` texts
    that kept their original wording are disclosed in a note."""
    export = export or {}
    archive, images = _map_archive(export.get("map"), map_images, locale)
    html_doc = _build_events_html(
        project or {}, export, filters=filters or {}, locale=locale, type_labels=event_type_labels or {},
        generated_at=datetime.now(timezone.utc).isoformat(), images=images, untranslated=int(untranslated or 0),
    )
    return _render_story_pdf(html_doc, locale, archive)


NEWSPAPER_LABELS = {
    "en": {
        "title": "Daily Newspaper",
        "title_week": "Weekly Newspaper",
        "edition": "Edition of",
        "edition_week": "Week of {start} to {end}",
        "generated": "Generated",
        "nation": "The Military and Political Situation in {nation}",
        "nation_generic": "The Military and Political Situation",
        "lebanon": "Lebanon: Main News, Summary and Security Situation",
        "regional": "Wars and Regional Tensions",
        "lebanon_impact": "The Effect on Lebanon",
        "scenarios": "Scenarios and Forecast",
        "sub": {"yemen": "Yemen", "saudi": "Saudi Arabia", "bab_el_mandeb": "Bab el-Mandeb and the Red Sea",
                "hormuz": "Strait of Hormuz", "other": "Other Regional Tensions"},
        "main_news": "Main news",
        "security": "Security situation",
        "sources": "Sources",
        "status": {
            "limited": "Too few reports for a written summary; the articles are listed below.",
            "no_coverage": "No articles covered this on the edition's day.",
            "not_configured": "The focus nation for this section hasn't been set for this project yet.",
            "failed": "This section could not be written; the other sections are unaffected.",
        },
        "aspect": {"military": "Military", "political": "Political", "security": "Security",
                   "diplomatic": "Diplomatic", "economic": "Economic", "humanitarian": "Humanitarian",
                   "other": "Other"},
        "kind": {"baseline": "Baseline", "escalation": "Escalation", "de_escalation": "De-escalation"},
        "likelihood": "Support in the evidence",
        "likelihood_values": {"limited": "Limited", "moderate": "Moderate", "strong": "Strong"},
        "outlook": "Outlook",
        "horizon": "Horizon: {start} – {end}",
        "triggers": "Triggers",
        "indicators": "Indicators to watch",
        "implications": "For Lebanon",
        "articles": "Articles used in this edition",
        "id": "ID", "article": "Title", "summary": "Summary", "source": "Source", "date": "Date",
        "count": "{count} article(s) analyzed for this day",
        "count_week": "{count} article(s) analyzed for this week",
        "disclaimer": ("Written by a language model only from this project's analyzed articles for the day. "
                       "Scenarios are not predictions of fact; 'support' describes the evidence, not a probability."),
        "untitled": "(untitled)",
        "unknown": "Unknown",
        "certainty": "Certainty",
        "certainty_levels": {"confirmed": "Confirmed", "likely": "Likely", "unverified": "Unverified",
                             "disputed": "Disputed", "not_checkable": "Not checkable"},
    },
    "ar": {
        "title": "الصحيفة اليومية",
        "title_week": "الصحيفة الأسبوعية",
        "edition": "عدد يوم",
        "edition_week": "أسبوع من {start} إلى {end}",
        "generated": "تاريخ الإعداد",
        "nation": "الوضع العسكري والسياسي في {nation}",
        "nation_generic": "الوضع العسكري والسياسي",
        "lebanon": "لبنان: أبرز الأخبار والملخص والوضع الأمني",
        "regional": "الحروب والتوترات الإقليمية",
        "lebanon_impact": "الانعكاسات على لبنان",
        "scenarios": "السيناريوهات والتوقعات",
        "sub": {"yemen": "اليمن", "saudi": "السعودية", "bab_el_mandeb": "باب المندب والبحر الأحمر",
                "hormuz": "مضيق هرمز", "other": "توترات إقليمية أخرى"},
        "main_news": "أبرز الأخبار",
        "security": "الوضع الأمني",
        "sources": "المصادر",
        "status": {
            "limited": "عدد التقارير قليل لكتابة ملخص، لذا تُذكر المقالات أدناه.",
            "no_coverage": "لم تتناول أي مقالة هذا الموضوع في يوم العدد.",
            "not_configured": "لم تُحدَّد الدولة المعنية بهذا القسم لهذا المشروع بعد.",
            "failed": "تعذّرت كتابة هذا القسم، ولم تتأثر بقية الأقسام.",
        },
        "aspect": {"military": "عسكري", "political": "سياسي", "security": "أمني", "diplomatic": "دبلوماسي",
                   "economic": "اقتصادي", "humanitarian": "إنساني", "other": "أخرى"},
        "kind": {"baseline": "السيناريو الأساسي", "escalation": "التصعيد", "de_escalation": "التهدئة"},
        "likelihood": "مدى الدعم في الأدلة",
        "likelihood_values": {"limited": "محدود", "moderate": "متوسط", "strong": "قوي"},
        "outlook": "النظرة العامة",
        "horizon": "الأفق: من {start} إلى {end}",
        "triggers": "عوامل التحفيز",
        "indicators": "مؤشرات للمتابعة",
        "implications": "بالنسبة إلى لبنان",
        "articles": "المقالات المستخدمة في هذا العدد",
        "id": "المعرّف", "article": "العنوان", "summary": "الملخص", "source": "المصدر", "date": "التاريخ",
        "count": "عدد المقالات المحلَّلة لهذا اليوم: {count}",
        "count_week": "عدد المقالات المحلَّلة لهذا الأسبوع: {count}",
        "disclaimer": ("أُعدّت هذه الصحيفة بواسطة نموذج لغوي من مقالات المشروع المحلَّلة لهذا اليوم فقط. "
                       "السيناريوهات ليست توقعات مؤكدة، و«مدى الدعم» يصف الأدلة وليس احتمالًا."),
        "untitled": "(بلا عنوان)",
        "unknown": "غير معروف",
        "certainty": "درجة اليقين",
        "certainty_levels": {"confirmed": "مؤكد", "likely": "مرجّح", "unverified": "غير مؤكد",
                             "disputed": "متنازع عليه", "not_checkable": "غير قابل للتحقق"},
    },
}


def _newspaper_generated_text(value, locale: str, labels: dict) -> str:
    if locale != "ar":
        return f"{labels['generated']}: {_fmt_iso(value, locale)}"
    parsed = _parse_when(value)
    if not parsed:
        return f"{labels['generated']}: {labels['unknown']}"
    return f"{labels['generated']}: {_events_date(value, locale)}، الساعة {parsed:%H:%M} بالتوقيت العالمي"


def _newspaper_refs(ids: list, labels: dict, ar: bool) -> str:
    if not ids:
        return ""
    joined = ("، " if ar else ", ").join(f"#{i}" for i in ids)
    return _aligned_p(f"{labels['sources']}: {joined}", ar, "muted")


def _newspaper_certainty(level: str | None, labels: dict) -> str:
    if not level:
        return ""
    name = labels["certainty_levels"].get(level, level)
    return f' · <span class="np-certainty np-certainty-{_esc(level)}">{_esc(labels["certainty"])}: {_esc(name)}</span>'


def _newspaper_points_html(points: list[dict], labels: dict, ar: bool, articles: dict | None = None) -> str:
    from services.reports.newspaper import point_certainty
    parts = []
    for point in points or []:
        aspect = labels["aspect"].get(point.get("aspect"), labels["aspect"]["other"])
        level = point_certainty(point.get("evidence_ids"), articles or {})
        parts.append('<div class="np-point">')
        parts.append(f'<p class="np-aspect" dir="auto">{_esc(aspect)}{_newspaper_certainty(level, labels)}</p>')
        parts.append(_aligned_p(point.get("text") or "", ar, "np-point-text"))
        parts.append(_newspaper_refs(point.get("evidence_ids"), labels, ar))
        parts.append("</div>")
    return "".join(parts)


def _newspaper_listed_html(section: dict, articles: dict, labels: dict, ar: bool) -> str:
    """A `limited` section: its articles, by title."""
    lines = []
    for article_id in section.get("article_ids") or []:
        article = articles.get(str(article_id)) or {}
        lines.append(_aligned_p(f"#{article_id} {article.get('title') or labels['untitled']}", ar, "np-point-text"))
    return "".join(lines)


def _newspaper_section_body(section: dict | None, articles: dict, labels: dict, ar: bool, *,
                            main_news: bool = False) -> str:
    section = section or {"status": "no_coverage"}
    status = section.get("status")
    if status != "written":
        note = f'<p class="note">{_esc(labels["status"].get(status, labels["status"]["no_coverage"]))}</p>'
        return note + (_newspaper_listed_html(section, articles, labels, ar) if status == "limited" else "")
    parts = []
    if section.get("headline"):
        parts.append(f'<h3 dir="auto">{_esc(section["headline"])}</h3>')
    parts.append(_esc_multiline(section.get("summary")))
    if section.get("points"):
        if main_news:
            parts.append(f'<p class="np-subhead" dir="auto">{_esc(labels["main_news"])}</p>')
        parts.append(_newspaper_points_html(section["points"], labels, ar, articles))
    if section.get("security_situation"):
        parts.append(f'<p class="np-subhead" dir="auto">{_esc(labels["security"])}</p>')
        parts.append(_esc_multiline(section["security_situation"]))
    return "".join(parts)


def _newspaper_scenarios_html(section: dict | None, labels: dict, locale: str) -> str:
    ar = locale == "ar"
    section = section or {"status": "no_coverage"}
    parts = []
    if section.get("window_start"):
        parts.append(_aligned_p(labels["horizon"].format(start=_events_date(section["window_start"], locale),
                                                         end=_events_date(section["window_end"], locale)),
                                ar, "subtitle"))
    if section.get("status") != "written":
        parts.append(f'<p class="note">{_esc(labels["status"].get(section.get("status"), labels["status"]["no_coverage"]))}</p>')
        return "".join(parts)
    if section.get("outlook"):
        parts.append(f'<p class="np-subhead" dir="auto">{_esc(labels["outlook"])}</p>')
        parts.append(_esc_multiline(section["outlook"]))
    for scenario in section.get("scenarios") or []:
        kind = labels["kind"].get(scenario.get("kind"), scenario.get("kind") or "")
        likelihood = labels["likelihood_values"].get(scenario.get("likelihood"), scenario.get("likelihood") or "")
        parts.append('<div class="np-scenario">')
        parts.append(f'<h3 dir="auto">{_esc(kind)}: {_esc(scenario.get("title"))}</h3>')
        parts.append(_aligned_p(f"{labels['likelihood']}: {likelihood}", ar, "muted"))
        parts.append(_esc_multiline(scenario.get("narrative")))
        for key, title in (("triggers", labels["triggers"]), ("indicators", labels["indicators"])):
            if scenario.get(key):
                parts.append(f'<p class="np-subhead" dir="auto">{_esc(title)}</p>')
                parts.append(_bullet_list([_esc(entry) for entry in scenario[key]], ar))
        if scenario.get("lebanon_implications"):
            parts.append(f'<p class="np-subhead" dir="auto">{_esc(labels["implications"])}</p>')
            parts.append(_esc_multiline(scenario["lebanon_implications"]))
        parts.append(_newspaper_refs(scenario.get("evidence_ids"), labels, ar))
        parts.append("</div>")
    return "".join(parts)


def newspaper_used_articles(articles: dict) -> list[dict]:
    """Every article the edition was given (cited or not), newest first then
    by id - the list at the end of the page and the PDF."""
    items = [item for item in (articles or {}).values() if item and item.get("id") is not None]
    items.sort(key=lambda item: int(item["id"]))
    items.sort(key=lambda item: item.get("published") or "", reverse=True)
    return items


def _newspaper_articles_table(items: list[dict], labels: dict, locale: str) -> str:
    ar = locale == "ar"
    header = _incident_table_row([
        f'<th style="width: 40px;">{labels["id"]}</th>',
        f'<th style="width: 150px;">{labels["article"]}</th>',
        f'<th>{labels["summary"]}</th>',
        f'<th style="width: 58px;">{labels["certainty"]}</th>',
        f'<th style="width: 62px;">{labels["date"]}</th>',
    ], ar)
    rows = []
    for article in items:
        rows.append(_incident_table_row([
            _rtl_table_cell(f"#{int(article['id'])}", ar, nowrap=True),
            f"<td>{_aligned_p(article.get('title') or labels['untitled'], ar, 'events-title')}</td>",
            f"<td>{_aligned_p(article.get('summary') or '-', ar, 'np-article-summary')}</td>",
            _rtl_table_cell(labels["certainty_levels"].get(article.get("certainty"), "-"), ar),
            _rtl_table_cell(_events_date(article.get("published"), locale) if article.get("published")
                            else labels["unknown"], ar, nowrap=True),
        ], ar))
    return f'<table class="events-articles">{header}{"".join(rows)}</table>'


def _build_newspaper_html(project: dict, edition: dict, *, locale: str, generated_at: str) -> str:
    ar = locale == "ar"
    labels = NEWSPAPER_LABELS["ar" if ar else "en"]
    sections = edition.get("sections") or {}
    articles = edition.get("articles") or {}
    nation = edition.get("nation") or {}
    nation_name = (nation.get("name_ar") or nation.get("name_en")) if ar else (nation.get("name_en") or nation.get("name_ar"))
    name = project.get("name") or (("المشروع " if ar else "Project ") + str(project.get("id", "")))
    coverage = edition.get("coverage") or {}

    weekly = edition.get("period") == "week"
    if weekly:
        edition_line = labels["edition_week"].format(start=_events_date(edition.get("edition_date"), locale),
                                                     end=_events_date(edition.get("edition_end"), locale))
    else:
        edition_line = f"{labels['edition']} {_events_date(edition.get('edition_date'), locale)}"
    parts = [
        f'<h1 dir="auto">{labels["title_week" if weekly else "title"]} - {_esc(name)}</h1>',
        _aligned_p(edition_line, ar, "subtitle"),
        _aligned_p(_newspaper_generated_text(edition.get("generated_at") or generated_at, locale, labels),
                   ar, "subtitle"),
        _aligned_p(labels["count_week" if weekly else "count"].format(count=int(coverage.get("day_articles") or 0)),
                   ar, "subtitle"),
        f'<p class="note">{_esc(labels["disclaimer"])}</p>',
    ]
    nation_title = labels["nation"].format(nation=nation_name) if nation_name else labels["nation_generic"]

    def heading(number: int, title: str) -> str:
        # Story's bidi puts a leading "1." at the far (left) end of an Arabic
        # heading, so the Arabic report leaves the numbers out.
        return f'<h2 dir="auto">{_esc(title) if ar else f"{number}. {_esc(title)}"}</h2>'

    parts.append(heading(1, nation_title))
    parts.append(_newspaper_section_body(sections.get("nation"), articles, labels, ar))
    parts.append(heading(2, labels["lebanon"]))
    parts.append(_newspaper_section_body(sections.get("lebanon"), articles, labels, ar, main_news=True))
    parts.append(heading(3, labels["regional"]))
    for sub in (sections.get("regional") or {}).get("subsections") or []:
        parts.append(f'<p class="np-subsection" dir="auto">{_esc(labels["sub"].get(sub.get("key"), sub.get("label") or ""))}</p>')
        parts.append(_newspaper_section_body(sub, articles, labels, ar))
    parts.append(heading(4, labels["lebanon_impact"]))
    parts.append(_newspaper_section_body(sections.get("lebanon_impact"), articles, labels, ar))
    parts.append(heading(5, labels["scenarios"]))
    parts.append(_newspaper_scenarios_html(sections.get("scenarios"), labels, locale))
    used = newspaper_used_articles(articles)
    if used:
        parts.append(f'<h2 class="events-list-break" dir="auto">{_esc(labels["articles"])} ({len(used)})</h2>')
        parts.append(_newspaper_articles_table(used, labels, locale))
    direction = "rtl" if ar else "ltr"
    return (f'<html lang="{locale}"><body class="incidents-report events-report newspaper-report" dir="{direction}">'
            f'{"".join(parts)}</body></html>')


def render_newspaper_pdf(project: dict, edition: dict, *, locale: str = "en") -> bytes:
    """The Newspaper page's export (services/reports/newspaper.py): one
    edition's five sections - already in `locale` (newspaper.edition_for_export)
    - then a table of every article the edition cites, by id, title, source
    and date (titles as written in the source)."""
    html_doc = _build_newspaper_html(project or {}, edition or {}, locale=locale,
                                     generated_at=datetime.now(timezone.utc).isoformat())
    return _render_story_pdf(html_doc, locale)


SUNDAY_LABELS = {
    "en": {
        "title": "Sunday Report",
        "week": "Week of {start} to {end}",
        "count": "{count} article(s) analyzed this week · {editions} of 7 daily editions read",
        "missing": "No daily edition could be written for: {days}",
        "disclaimer": ("Written by a language model from this project's daily newspaper editions and analyzed "
                       "articles. Indicators are counted in code from what the articles report, not market data; "
                       "scenario verdicts judge the forecasts against the articles only."),
        "summary": "Brief Summary",
        "changes": "What Changed This Week",
        "indicators": "Indicators",
        "scenarios": "Scenarios and What Happened",
        "calendar": "Calendar: The Coming Days",
        "misses": "What the Forecasts Got Wrong",
        "significance": {"high": "High significance", "medium": "Medium significance"},
        "why": "Why it matters",
        "sources": "Sources",
        "status": {
            "no_coverage": "Nothing to report for this section this week.",
            "failed": "This section could not be written; the other sections are unaffected.",
        },
        "market": "Markets and prices",
        "conflict": "Security indicators",
        "indicator": "Indicator", "value": "Value", "range": "Week's range", "change": "Change",
        "as_of": "As of", "mentions": "Reports",
        "not_reported": "Not reported this week",
        "not_reported_list": "Not reported this week: {names}",
        "percent_points": "pp",
        "market_groups": {"lebanon": "Lebanon", "energy": "Energy", "metals": "Metals", "agriculture": "Agriculture",
                          "currencies": "Currencies", "markets": "Financial markets", "shipping": "Shipping",
                          "global": "Global"},
        "market_names": {
            "usd_lbp": "US dollar", "gasoline_95": "Gasoline 95", "gasoline_98": "Gasoline 98", "diesel": "Diesel",
            "gas_cylinder": "Cooking gas", "brent": "Brent crude", "natural_gas": "Natural gas", "gold": "Gold",
            "silver": "Silver", "copper": "Copper", "iron_ore": "Iron ore", "steel": "Steel", "wheat": "Wheat",
            "corn": "Corn", "soybeans": "Soybeans", "dxy": "US dollar index (DXY)", "eur_usd": "EUR/USD",
            "sp500": "S&P 500", "dow_jones": "Dow Jones", "nasdaq": "Nasdaq", "tasi": "Tadawul (TASI)",
            "us_10y": "US 10-year yield", "vix": "VIX", "bitcoin": "Bitcoin", "baltic_dry": "Baltic Dry Index",
            "container_freight": "Container freight",
        },
        "market_units": {
            "per_usd": "LBP per USD", "per_20l": "20 L", "per_cylinder": "cylinder", "per_ounce": "ounce",
            "per_barrel": "barrel", "per_mmbtu": "MMBtu", "per_mwh": "MWh", "per_tonne": "tonne",
            "per_feu": "40-ft container", "index_points": "points", "usd_per_eur": "USD per EUR",
        },
        "geo_names": {"lebanon": "Lebanon", "iran": "Iran", "saudi": "Saudi Arabia", "yemen": "Yemen",
                      "bab_el_mandeb": "Bab el-Mandeb / Red Sea", "hormuz": "Strait of Hormuz"},
        "area": "Area", "articles": "Articles", "strikes": "Strike reports", "violent": "Violent-event reports",
        "incidents": "Incidents", "killed": "Killed (incidents)", "injured": "Injured (incidents)",
        "highest": "Highest single figure",
        "no_incidents": ("Incidents are not grouped for this project yet (no gazetteer), so killed and injured "
                         "can't be counted once each; the highest single figure an article gave is shown instead."),
        "verdicts": {"happened": "Happened", "partly": "Partly happened", "did_not_happen": "Did not happen",
                     "not_yet": "Not yet", "cannot_tell": "Cannot tell"},
        "kinds": {"baseline": "Baseline", "escalation": "Escalation", "de_escalation": "De-escalation"},
        "support": {"limited": "limited support", "moderate": "moderate support", "strong": "strong support"},
        "edition_of": "Edition of {date} · window {start} – {end}",
        "carried": "carried over from last week",
        "pending": "Its window has not started yet.",
        "scorecard": "Scorecard",
        "score": "Score over judged scenarios (happened 1, partly ½): {score}",
        "overstated": "Rated strongly supported, but only partly happened",
        "no_misses": "No scenario was judged wrong this week.",
        "date_unclear": "Date not fixed",
        "cal_kinds": {"speech": "Speech", "session": "Session", "visit": "Visit", "talks": "Talks", "court": "Court",
                      "election": "Election", "deadline": "Deadline", "summit": "Summit", "protest": "Protest",
                      "other": "Other"},
        "cal_status": {"scheduled": "Scheduled", "expected": "Expected", "threatened": "Threatened",
                       "conditional": "Conditional", "postponed": "Postponed", "cancelled": "Cancelled"},
        "cal_condition": "If: {condition}",
        "cal_outlets": "Reported by {count} outlets",
        "cal_carried": "Announced earlier",
        "cal_check": "Last week's calendar: did it happen?",
        "cal_announced": "Announced in",
        "cal_verdicts": {"happened": "Happened", "postponed": "Postponed", "cancelled": "Cancelled",
                         "did_not_happen": "Did not happen", "cannot_tell": "Can't tell"},
        "article_list": "Articles cited in this report",
        "id": "ID", "article": "Title", "summary_col": "Summary", "date": "Date",
        "untitled": "(untitled)", "unknown": "Unknown", "generated": "Generated",
    },
    "ar": {
        "title": "تقرير الأحد",
        "week": "أسبوع من {start} إلى {end}",
        "count": "عدد المقالات المحلَّلة هذا الأسبوع: {count} · الأعداد اليومية المقروءة: {editions} من 7",
        "missing": "تعذّرت كتابة العدد اليومي للأيام: {days}",
        "disclaimer": ("أُعدّ هذا التقرير بواسطة نموذج لغوي من أعداد الصحيفة اليومية ومقالات المشروع المحلَّلة. "
                       "المؤشرات محسوبة آليًا مما تذكره المقالات وليست بيانات سوق، وأحكام السيناريوهات مبنية على المقالات فقط."),
        "summary": "ملخص موجز",
        "changes": "ما الذي تغيّر هذا الأسبوع",
        "indicators": "المؤشرات",
        "scenarios": "السيناريوهات وما حدث فعلًا",
        "calendar": "الأجندة: الأيام المقبلة",
        "misses": "أين أخطأت التوقعات",
        "significance": {"high": "أهمية عالية", "medium": "أهمية متوسطة"},
        "why": "لماذا يهم",
        "sources": "المصادر",
        "status": {
            "no_coverage": "لا جديد في هذا القسم هذا الأسبوع.",
            "failed": "تعذّرت كتابة هذا القسم، ولم تتأثر بقية الأقسام.",
        },
        "market": "الأسواق والأسعار",
        "conflict": "المؤشرات الأمنية",
        "indicator": "المؤشر", "value": "القيمة", "range": "نطاق الأسبوع", "change": "التغيّر",
        "as_of": "بتاريخ", "mentions": "التقارير",
        "not_reported": "لم يُذكر هذا الأسبوع",
        "not_reported_list": "لم يُذكر هذا الأسبوع: {names}",
        "percent_points": "نقطة مئوية",
        "market_groups": {"lebanon": "لبنان", "energy": "الطاقة", "metals": "المعادن", "agriculture": "الزراعة",
                          "currencies": "العملات", "markets": "الأسواق المالية", "shipping": "الشحن",
                          "global": "عالميًا"},
        "market_names": {
            "usd_lbp": "الدولار الأميركي", "gasoline_95": "بنزين 95", "gasoline_98": "بنزين 98", "diesel": "المازوت",
            "gas_cylinder": "قارورة الغاز", "brent": "خام برنت", "natural_gas": "الغاز الطبيعي", "gold": "الذهب",
            "silver": "الفضة", "copper": "النحاس", "iron_ore": "خام الحديد", "steel": "الصلب", "wheat": "القمح",
            "corn": "الذرة", "soybeans": "فول الصويا", "dxy": "مؤشر الدولار (DXY)", "eur_usd": "اليورو مقابل الدولار",
            "sp500": "مؤشر S&P 500", "dow_jones": "مؤشر داو جونز", "nasdaq": "مؤشر ناسداك",
            "tasi": "مؤشر تداول (تاسي)", "us_10y": "عائد السندات الأميركية لأجل 10 سنوات", "vix": "مؤشر التقلب (VIX)",
            "bitcoin": "بيتكوين", "baltic_dry": "مؤشر البلطيق للشحن الجاف", "container_freight": "شحن الحاويات",
        },
        "market_units": {
            "per_usd": "ليرة للدولار", "per_20l": "20 ليترًا", "per_cylinder": "قارورة", "per_ounce": "أونصة",
            "per_barrel": "برميل", "per_mmbtu": "مليون وحدة حرارية", "per_mwh": "ميغاواط ساعة", "per_tonne": "طن",
            "per_feu": "حاوية 40 قدمًا", "index_points": "نقطة", "usd_per_eur": "دولار لليورو",
        },
        "geo_names": {"lebanon": "لبنان", "iran": "إيران", "saudi": "السعودية", "yemen": "اليمن",
                      "bab_el_mandeb": "باب المندب والبحر الأحمر", "hormuz": "مضيق هرمز"},
        "area": "المنطقة", "articles": "المقالات", "strikes": "تقارير الضربات", "violent": "تقارير أحداث عنف",
        "incidents": "الحوادث", "killed": "القتلى (الحوادث)", "injured": "الجرحى (الحوادث)",
        "highest": "أعلى رقم منفرد",
        "no_incidents": ("لم تُجمَّع الحوادث لهذا المشروع بعد (لا يوجد معجم أماكن)، لذا لا يمكن عدّ القتلى والجرحى "
                         "مرة واحدة لكل حادثة، ويُعرض بدلًا من ذلك أعلى رقم ذكرته مقالة واحدة."),
        "verdicts": {"happened": "حدث", "partly": "حدث جزئيًا", "did_not_happen": "لم يحدث",
                     "not_yet": "لم يحن بعد", "cannot_tell": "غير محسوم"},
        "kinds": {"baseline": "السيناريو الأساسي", "escalation": "التصعيد", "de_escalation": "التهدئة"},
        "support": {"limited": "دعم محدود", "moderate": "دعم متوسط", "strong": "دعم قوي"},
        "edition_of": "عدد {date} · الأفق من {start} إلى {end}",
        "carried": "منقول من الأسبوع الماضي",
        "pending": "لم يبدأ أفق هذا العدد بعد.",
        "scorecard": "بطاقة التقييم",
        "score": "النتيجة على السيناريوهات المحكومة (حدث 1، جزئيًا ½): {score}",
        "overstated": "قُدّر بدعم قوي لكنه حدث جزئيًا فقط",
        "no_misses": "لم يُحكم على أي سيناريو بالخطأ هذا الأسبوع.",
        "date_unclear": "موعد غير محدد",
        "cal_kinds": {"speech": "خطاب", "session": "جلسة", "visit": "زيارة", "talks": "مفاوضات", "court": "محكمة",
                      "election": "انتخابات", "deadline": "مهلة", "summit": "قمة", "protest": "احتجاج",
                      "other": "أخرى"},
        "cal_status": {"scheduled": "مقرر", "expected": "متوقع", "threatened": "تهديد",
                       "conditional": "مشروط", "postponed": "مؤجل", "cancelled": "ملغى"},
        "cal_condition": "بشرط: {condition}",
        "cal_outlets": "عدد الوسائل الإعلامية: {count}",
        "cal_carried": "أُعلن سابقًا",
        "cal_check": "أجندة الأسبوع الماضي: هل حدث ما أُعلن؟",
        "cal_announced": "أُعلن في",
        "cal_verdicts": {"happened": "حدث", "postponed": "أُجّل", "cancelled": "أُلغي",
                         "did_not_happen": "لم يحدث", "cannot_tell": "لا يمكن الجزم"},
        "article_list": "المقالات المذكورة في هذا التقرير",
        "id": "المعرّف", "article": "العنوان", "summary_col": "الملخص", "date": "التاريخ",
        "untitled": "(بلا عنوان)", "unknown": "غير معروف", "generated": "تاريخ الإعداد",
    },
}


def _sunday_number(value, decimals: int = 2) -> str:
    if value is None:
        return "-"
    if isinstance(value, float) and not value.is_integer():
        return f"{value:,.{decimals}f}"
    return f"{int(value):,}"


def _sunday_calendar_event(event: dict, labels: dict, locale: str, ar: bool, *, check: bool = False) -> str:
    """One calendar entry - or, with check=True, one of last week's entries
    and whether it happened."""
    when = _events_date(event["date"], locale) if event.get("date") else labels["date_unclear"]
    if event.get("date_text") and not check:
        when = f"{when} · {event['date_text']}"
    status = labels["cal_status"].get(event.get("status"), "")
    meta = " · ".join(filter(None, [labels["cal_kinds"].get(event.get("kind"), ""), status, event.get("actor"),
                                     event.get("where")]))
    extra = []
    if not check and int(event.get("outlets") or 0) > 1:
        extra.append(labels["cal_outlets"].format(count=int(event["outlets"])))
    if not check and event.get("carried"):
        extra.append(labels["cal_carried"])
    parts = ['<div class="np-point">', f'<p class="np-aspect" dir="auto">{_esc(when)}</p>',
             _aligned_p(event.get("title") or "", ar, "np-point-text")]
    if meta:
        parts.append(_aligned_p(meta, ar, "np-article-summary"))
    if event.get("condition"):
        parts.append(_aligned_p(labels["cal_condition"].format(condition=event["condition"]), ar, "np-article-summary"))
    if check:
        verdict = labels["cal_verdicts"].get(event.get("verdict"), event.get("verdict") or "")
        parts.append(_aligned_p(" - ".join(filter(None, [verdict, event.get("explanation")])), ar, "np-point-text"))
    elif extra:
        parts.append(_aligned_p(" · ".join(extra), ar, "muted"))
    parts.append(_newspaper_refs(event.get("evidence_ids"), labels, ar))
    if check and event.get("announced_ids"):
        joined = ("، " if ar else ", ").join(f"#{i}" for i in event["announced_ids"])
        parts.append(_aligned_p(f"{labels['cal_announced']}: {joined}", ar, "muted"))
    parts.append("</div>")
    return "".join(parts)


def _sunday_status(section: dict | None, labels: dict) -> str:
    status = (section or {}).get("status") or "no_coverage"
    return f'<p class="note">{_esc(labels["status"].get(status, labels["status"]["no_coverage"]))}</p>'


def _sunday_market_value(value, currency: str, decimals: int) -> str:
    number = _sunday_number(value, decimals)
    if currency == "%":
        return f"{number}%"
    return f"{number} {currency}".strip()


def _sunday_market_table(items: list[dict], labels: dict, locale: str) -> str:
    """The reported indicators under their group's name; the rest in one
    line after the table - most of the global ones go unreported most weeks."""
    ar = locale == "ar"
    header = _incident_table_row([
        f'<th>{labels["indicator"]}</th>', f'<th style="width: 90px;">{labels["value"]}</th>',
        f'<th style="width: 110px;">{labels["range"]}</th>', f'<th style="width: 70px;">{labels["change"]}</th>',
        f'<th style="width: 70px;">{labels["as_of"]}</th>', f'<th style="width: 40px;">{labels["mentions"]}</th>',
    ], ar)
    rows, missing, group = [], [], None
    for item in items:
        name = labels["market_names"].get(item.get("key"), item.get("key"))
        if item.get("status") != "reported":
            missing.append(name)
            continue
        if item.get("group") != group:
            group = item.get("group")
            rows.append(f'<tr><td colspan="6" dir="auto"{" style=\"text-align: right;\"" if ar else ""}>'
                        f'<b>{_esc(labels["market_groups"].get(group, group or ""))}</b></td></tr>')
        unit = labels["market_units"].get(item.get("unit"))
        decimals = int(item.get("decimals") or 2)
        currency = item.get("currency") or ""
        value = _sunday_market_value(item.get("value"), currency, decimals)
        spread = "-" if item.get("agree") else (f"{_sunday_market_value(item.get('low'), currency, decimals)} – "
                                               f"{_sunday_market_value(item.get('high'), currency, decimals)}")
        change = "-"
        if currency == "%" and item.get("change") is not None:
            change = f"{'+' if item['change'] > 0 else ''}{item['change']} {labels['percent_points']}"
        elif item.get("change_pct") is not None:
            change = f"{'+' if item['change_pct'] > 0 else ''}{item['change_pct']}%"
        rows.append(_incident_table_row([
            _rtl_table_cell(f"{name} ({unit})" if unit else name, ar), _rtl_table_cell(value, ar, nowrap=True),
            _rtl_table_cell(spread, ar), _rtl_table_cell(change, ar, nowrap=True),
            _rtl_table_cell(_events_date(item.get("as_of"), locale) if item.get("as_of") else "-", ar, nowrap=True),
            _rtl_table_cell(str(item.get("mentions") or 0), ar),
        ], ar))
    parts = [f'<table class="events-articles">{header}{"".join(rows)}</table>'] if rows else []
    if missing:
        separator = "، " if ar else ", "
        parts.append(f'<p class="note" dir="auto">'
                     f'{_esc(labels["not_reported_list"].format(names=separator.join(missing)))}</p>')
    return "".join(parts)


def _sunday_conflict_table(items: list[dict], labels: dict, locale: str, incidents_available: bool) -> str:
    ar = locale == "ar"
    header = _incident_table_row([
        f'<th>{labels["area"]}</th>', f'<th>{labels["articles"]}</th>', f'<th>{labels["strikes"]}</th>',
        f'<th>{labels["violent"]}</th>', f'<th>{labels["incidents"]}</th>', f'<th>{labels["killed"]}</th>',
        f'<th>{labels["injured"]}</th>', f'<th>{labels["highest"]}</th>',
    ], ar)
    rows = []
    for item in items:
        country = bool(item.get("country"))
        highest = item.get("highest_killed") or {}
        rows.append(_incident_table_row([
            _rtl_table_cell(labels["geo_names"].get(item.get("key"), item.get("key")), ar),
            _rtl_table_cell(str(item.get("articles") or 0), ar),
            _rtl_table_cell(str(item.get("strike_reports") or 0), ar),
            _rtl_table_cell(str(item.get("violent_reports") or 0), ar),
            _rtl_table_cell(str(item.get("incidents") or 0) if country else "-", ar),
            _rtl_table_cell(_sunday_number(item.get("killed")) if country and incidents_available else "-", ar),
            _rtl_table_cell(_sunday_number(item.get("injured")) if country and incidents_available else "-", ar),
            _rtl_table_cell(f"{_sunday_number(highest.get('value'))} (#{highest.get('article_id')})"
                            if highest else "-", ar, nowrap=True),
        ], ar))
    return f'<table class="events-articles">{header}{"".join(rows)}</table>'


def _sunday_review_html(review: dict, labels: dict, locale: str) -> str:
    ar = locale == "ar"
    if review.get("status") != "written":
        return _sunday_status(review, labels)
    parts = []
    for item in review.get("items") or []:
        line = labels["edition_of"].format(date=_events_date(item.get("edition_date"), locale),
                                           start=_events_date(item.get("window_start"), locale),
                                           end=_events_date(item.get("window_end"), locale))
        if item.get("carried"):
            line += f" · {labels['carried']}"
        parts.append(f'<p class="np-subsection" dir="auto">{_esc(line)}</p>')
        if item.get("status") == "pending":
            parts.append(f'<p class="note">{_esc(labels["pending"])}</p>')
        for scenario in item.get("scenarios") or []:
            kind = labels["kinds"].get(scenario.get("kind"), scenario.get("kind") or "")
            verdict = labels["verdicts"].get(scenario.get("verdict"), scenario.get("verdict") or "")
            support = labels["support"].get(scenario.get("likelihood"), "")
            parts.append('<div class="np-point">')
            parts.append(f'<p class="np-aspect" dir="auto">{_esc(kind)} · {_esc(support)} · {_esc(verdict)}</p>')
            parts.append(_aligned_p(scenario.get("title") or "", ar, "np-point-text"))
            if scenario.get("explanation"):
                parts.append(_aligned_p(scenario["explanation"], ar, "np-article-summary"))
            parts.append(_newspaper_refs(scenario.get("evidence_ids"), labels, ar))
            parts.append("</div>")
    return "".join(parts)


def _sunday_scorecard_html(card: dict, labels: dict, locale: str) -> str:
    ar = locale == "ar"
    verdicts = ("happened", "partly", "did_not_happen", "not_yet", "cannot_tell")
    header = _incident_table_row(["<th></th>"] + [f"<th>{labels['verdicts'][v]}</th>" for v in verdicts], ar)
    rows = []
    for kind, counts in (card.get("by_kind") or {}).items():
        rows.append(_incident_table_row([_rtl_table_cell(labels["kinds"].get(kind, kind), ar)]
                                        + [_rtl_table_cell(str(counts.get(v, 0)), ar) for v in verdicts], ar))
    parts = [f'<p class="np-subhead" dir="auto">{_esc(labels["scorecard"])}</p>',
             f'<table class="events-articles">{header}{"".join(rows)}</table>']
    if card.get("score") is not None:
        parts.append(_aligned_p(labels["score"].format(score=card["score"]), ar, "muted"))
    return "".join(parts)


def _build_sunday_report_html(project: dict, report: dict, *, locale: str, generated_at: str) -> str:
    ar = locale == "ar"
    labels = SUNDAY_LABELS["ar" if ar else "en"]
    name = project.get("name") or (("المشروع " if ar else "Project ") + str(project.get("id", "")))
    editions = sum(1 for day in report.get("days") or [] if day.get("status") == "present")
    parts = [
        f'<h1 dir="auto">{labels["title"]} - {_esc(name)}</h1>',
        _aligned_p(labels["week"].format(start=_events_date(report.get("week_start"), locale),
                                         end=_events_date(report.get("week_end"), locale)), ar, "subtitle"),
        _aligned_p(_newspaper_generated_text(report.get("generated_at") or generated_at, locale,
                                             {"generated": labels["generated"], "unknown": labels["unknown"]}),
                   ar, "subtitle"),
        _aligned_p(labels["count"].format(count=int(report.get("articles_in_week") or 0), editions=editions),
                   ar, "subtitle"),
    ]
    if report.get("missing_days"):
        days = ("، " if ar else ", ").join(_events_date(d, locale) for d in report["missing_days"])
        parts.append(f'<p class="note">{_esc(labels["missing"].format(days=days))}</p>')
    parts.append(f'<p class="note">{_esc(labels["disclaimer"])}</p>')

    def heading(number: int, title: str) -> str:
        return f'<h2 dir="auto">{_esc(title) if ar else f"{number}. {_esc(title)}"}</h2>'

    articles = report.get("articles") or {}
    summary = report.get("summary") or {}
    newspaper_labels = NEWSPAPER_LABELS["ar" if ar else "en"]
    from services.reports.newspaper import point_certainty
    parts.append(heading(1, labels["summary"]))
    if summary.get("status") == "written":
        if summary.get("headline"):
            parts.append(f'<h3 dir="auto">{_esc(summary["headline"])}</h3>')
        parts.append(_esc_multiline(summary.get("summary")))
        parts.append(_newspaper_points_html(summary.get("points") or [], newspaper_labels, ar, articles))
    else:
        parts.append(_sunday_status(summary, labels))

    changes = report.get("changes") or {}
    parts.append(heading(2, labels["changes"]))
    if changes.get("status") == "written":
        for change in changes.get("items") or []:
            parts.append('<div class="np-scenario">')
            parts.append(f'<h3 dir="auto">{_esc(change.get("title"))}</h3>')
            certainty = _newspaper_certainty(point_certainty(change.get("evidence_ids"), articles), newspaper_labels)
            parts.append(f'<p class="np-aspect muted" dir="auto">'
                         f'{_esc(labels["significance"].get(change.get("significance"), ""))}{certainty}</p>')
            parts.append(_esc_multiline(change.get("what_changed")))
            if change.get("why_it_matters"):
                parts.append(f'<p class="np-subhead" dir="auto">{_esc(labels["why"])}</p>')
                parts.append(_esc_multiline(change["why_it_matters"]))
            parts.append(_newspaper_refs(change.get("evidence_ids"), labels, ar))
            parts.append("</div>")
    else:
        parts.append(_sunday_status(changes, labels))

    indicators = report.get("indicators") or {}
    parts.append(heading(3, labels["indicators"]))
    parts.append(f'<p class="np-subsection" dir="auto">{_esc(labels["market"])}</p>')
    parts.append(_sunday_market_table(indicators.get("market") or [], labels, locale))
    parts.append(f'<p class="np-subsection" dir="auto">{_esc(labels["conflict"])}</p>')
    parts.append(_sunday_conflict_table(indicators.get("conflict") or [], labels, locale,
                                        bool(indicators.get("incidents_available"))))
    if not indicators.get("incidents_available"):
        parts.append(f'<p class="note">{_esc(labels["no_incidents"])}</p>')

    review = report.get("scenario_review") or {}
    parts.append(heading(4, labels["scenarios"]))
    parts.append(_sunday_review_html(review, labels, locale))

    calendar = report.get("calendar") or {}
    parts.append(heading(5, labels["calendar"]))
    if calendar.get("status") != "written" or not calendar.get("events"):
        parts.append(_sunday_status(calendar if calendar.get("status") != "written" else {"status": "no_coverage"},
                                    labels))
    # A failed call still lists last week's events that are still to come.
    for event in calendar.get("events") or []:
        parts.append(_sunday_calendar_event(event, labels, locale, ar))
    check = calendar.get("check_back") or {}
    if check.get("items"):
        parts.append(f'<p class="np-subhead" dir="auto">{_esc(labels["cal_check"])}</p>')
        if check.get("status") == "failed":
            parts.append(_sunday_status(check, labels))
        for item in check["items"]:
            parts.append(_sunday_calendar_event(item, labels, locale, ar, check=True))

    missed = report.get("misses") or {}
    parts.append(heading(6, labels["misses"]))
    review_items = review.get("items") or []
    refs = missed.get("items") or []
    if missed.get("status") != "written":
        parts.append(_sunday_status(missed, labels))
    else:
        if not refs:
            parts.append(f'<p class="note">{_esc(labels["no_misses"])}</p>')
        for ref in refs:
            try:
                item = review_items[ref["item"]]
                scenario = item["scenarios"][ref["scenario"]]
            except (IndexError, KeyError, TypeError):
                continue
            kind = labels["kinds"].get(scenario.get("kind"), scenario.get("kind") or "")
            reason = labels["overstated"] if ref.get("reason") == "overstated" else labels["verdicts"]["did_not_happen"]
            parts.append('<div class="np-point">')
            parts.append(f'<p class="np-aspect" dir="auto">{_esc(_events_date(item.get("edition_date"), locale))} · '
                         f'{_esc(kind)} · {_esc(reason)}</p>')
            parts.append(_aligned_p(scenario.get("title") or "", ar, "np-point-text"))
            if scenario.get("explanation"):
                parts.append(_aligned_p(scenario["explanation"], ar, "np-article-summary"))
            parts.append(_newspaper_refs(scenario.get("evidence_ids"), labels, ar))
            parts.append("</div>")
        parts.append(_sunday_scorecard_html(missed.get("scorecard") or {}, labels, locale))

    used = newspaper_used_articles(articles)
    if used:
        parts.append(f'<h2 class="events-list-break" dir="auto">{_esc(labels["article_list"])} ({len(used)})</h2>')
        # The newspaper's table: id, title, summary, certainty, date.
        parts.append(_newspaper_articles_table(used, newspaper_labels, locale))
    direction = "rtl" if ar else "ltr"
    return (f'<html lang="{locale}"><body class="incidents-report events-report newspaper-report" dir="{direction}">'
            f'{"".join(parts)}</body></html>')


def render_sunday_report_pdf(project: dict, report: dict, *, locale: str = "en") -> bytes:
    """The Sunday Report page's export (services/reports/sunday_report.py):
    one saved report's six sections - already in `locale` - then the
    articles it cites (titles as written, unless translated)."""
    html_doc = _build_sunday_report_html(project or {}, report or {}, locale=locale,
                                         generated_at=datetime.now(timezone.utc).isoformat())
    return _render_story_pdf(html_doc, locale)


def _processing_location_label() -> str:
    """Where the analysis behind this report actually ran, for the evidence
    appendix - the same "nothing leaves the machine except the configured
    LLM" fact this fork is built around (see the project's CLAUDE.md), made
    legible to whoever the report is handed to. Read from the app's *current*
    configuration rather than a value captured at generation time (no such
    column exists on competitor_findings), so this describes the operator's
    present setup, not necessarily the exact run that produced this finding.
    """
    provider = config.COMPETITOR_ANALYSIS_LLM_PROVIDER
    if provider == "ollama":
        location = "This machine (self-hosted, via Ollama)"
    else:
        location = f"Hosted third-party API ({provider})"
    offloaded_stages = [
        label
        for label, provider_setting in (
            ("classification", config.CLASSIFICATION_PROVIDER),
        )
        if provider_setting == "hf_api"
    ]
    if offloaded_stages:
        location += f"; {', '.join(offloaded_stages)} analysis via the Hugging Face Inference API"
    return location


def _competitor_header_html(finding: dict) -> str:
    competitor_name = finding.get("competitor_name") or "Unknown competitor"
    headline = finding.get("headline") or ""
    generated_at = _fmt_iso(finding.get("generated_at"))

    period_html = ""
    if finding.get("period_start"):
        period_html = (
            f'<p class="subtitle">Period: {_fmt_iso(finding.get("period_start"))} '
            f'to {_fmt_iso(finding.get("period_end"))}</p>'
        )

    return f"""
<h1 dir="auto">Competitor Report - {_esc(competitor_name)}</h1>
<p class="subtitle" dir="auto">{_esc(headline)}</p>
{period_html}
<p class="subtitle">Generated: {generated_at}</p>
"""


_NOT_AVAILABLE_HTML = '<p class="muted">Not available.</p>'


def _competitor_body_html(finding: dict) -> str:
    whats_up_html = _esc_multiline(finding.get("whats_up")) or _NOT_AVAILABLE_HTML
    impact_html = _esc_multiline(finding.get("impact")) or _NOT_AVAILABLE_HTML
    parts = [
        f'<h2>What They’re Up To</h2>{whats_up_html}',
        f'<h2>How It Affects Us</h2>{impact_html}',
    ]

    parts.append("<h2>Suggested Actions</h2>")
    actions = finding.get("actions") or []
    if actions:
        blocks = []
        for index, item in enumerate(actions, start=1):
            rationale = item.get("rationale")
            meta = " &bull; ".join(
                _esc(value) for value in (item.get("urgency"), item.get("effort")) if value
            )
            blocks.append(f"""
<div class="article-block">
  <p class="article-title" dir="auto">{index}. {_esc(item.get("action"))}</p>
  {f'<p class="article-meta" dir="auto">{_esc(rationale)}</p>' if rationale else ""}
  {f'<p class="muted">{meta}</p>' if meta else ""}
</div>
""")
        parts.append("".join(blocks))
    else:
        parts.append('<p class="muted">No actions proposed - the evidence did not support a specific recommendation.</p>')

    signals = finding.get("signals") or []
    if signals:
        badges = " ".join(
            f'<span class="trust-tag" style="background-color:#555555;">{_esc(signal)}</span>'
            for signal in signals
        )
        parts.append(f"<h2>Signals</h2><p>{badges}</p>")

    return "".join(parts)


def _competitor_appendix_html(finding: dict, rejected_evidence: list[dict]) -> str:
    """The evidence appendix: which documents/excerpts this report actually
    rests on, when it was generated, and where the analysis ran - so a
    hand-off doesn't lose the detail a screenshot of the page would drop."""
    evidence = finding.get("evidence") or []
    parts = ["<h2>Evidence Appendix</h2>"]
    parts.append(
        f'<p class="subtitle">Generated: {_fmt_iso(finding.get("generated_at"))} &bull; '
        f'Processing location: {_esc(_processing_location_label())}</p>'
    )

    if not evidence:
        parts.append('<p class="muted">No evidence attached to this report.</p>')
    else:
        # Grouped by source - a document's filename for evidence split out of
        # an uploaded file (see competitor_document_articles.py), or the
        # outlet name for anything else - so a reader sees which documents
        # this report is actually built from, not just a flat excerpt list.
        grouped: dict[str, list[dict]] = {}
        for item in evidence:
            key = item.get("source") or "Unknown source"
            grouped.setdefault(key, []).append(item)

        parts.append(f'<p class="muted">Documents cited ({len(grouped)}):</p>')
        for source, items in grouped.items():
            parts.append(f'<h3 dir="auto">{_esc(source)}</h3>')
            for item in items:
                title = item.get("title") or item.get("url") or "(untitled)"
                published = (
                    _fmt_iso(item.get("published_at")) if item.get("published_at") else "Unknown date"
                )
                excerpt = item.get("excerpt") or ""
                parts.append(f"""
<div class="article-block">
  <p class="article-title" dir="auto">{_esc(title)}</p>
  <p class="article-meta">{f"Article #{int(item['article_id'])} &bull; " if item.get("article_id") is not None else ""}{published}</p>
  {f'<p class="evidence-item" dir="auto">{_esc(excerpt)}</p>' if excerpt else ""}
</div>
""")

    if rejected_evidence:
        parts.append(f"<h3>Filtered out ({len(rejected_evidence)})</h3>")
        rows = "".join(
            f'<tr><td dir="ltr">{"#" + str(item["id"]) if item.get("id") is not None else ""}</td>'
            f'<td dir="auto">{_esc(item.get("title") or item.get("url"))}</td>'
            f'<td dir="auto">{_esc(item.get("source"))}</td>'
            f'<td>{_esc(str(item.get("rejected_reason") or "").replace("_", " "))}</td>'
            f'<td>{_fmt_iso(item.get("dated"))}</td></tr>'
            for item in rejected_evidence
        )
        parts.append(
            f'<table><tr><th>ID</th><th>Title</th><th>Source</th><th>Reason excluded</th><th>Date</th></tr>{rows}</table>'
        )

    confidence = finding.get("confidence")
    confidence_label = f"{round(float(confidence) * 100)}%" if confidence is not None else "Not assessed"
    used_ids = sorted({int(i["article_id"]) for i in evidence if i.get("article_id") is not None})
    other_rows = [
        ("Validation status", _esc_or(finding.get("validation_status"))),
        ("Confidence", _esc(confidence_label)),
        ("Independent stories", _fmt_num(finding.get("story_count"))),
        ("Articles used", _fmt_num(finding.get("article_count"))),
        ("Article IDs used", _esc(", ".join(f"#{i}" for i in used_ids)) if used_ids else "Not recorded"),
        ("Analysis model", _esc_or(finding.get("analysis_model"))),
    ]
    other_html = "".join(
        f'<tr><td>{_esc(label)}</td><td dir="auto">{value}</td></tr>' for label, value in other_rows
    )
    parts.append(f"<h2>Other Information</h2><table>{other_html}</table>")

    return "".join(parts)


def _build_competitor_report_html(finding: dict, rejected_evidence: list[dict]) -> str:
    finding = finding or {}
    rejected_evidence = rejected_evidence or []
    sections = [
        _competitor_header_html(finding),
        _competitor_body_html(finding),
        _competitor_appendix_html(finding, rejected_evidence),
    ]
    return f"<html><body>{''.join(sections)}</body></html>"


def render_competitor_report_pdf(finding: dict, rejected_evidence: list[dict]) -> bytes:
    """Renders one competitor finding as a standalone PDF - the Competitor
    Report page's "Export report (PDF)" button. `finding` is the dict
    competitor_analysis.get_finding() returns (headline/whats_up/impact/
    actions/signals/evidence/...), `rejected_evidence` is
    competitor_analysis.rejected_evidence()'s filtered-out list. Every string
    value inside them is treated as untrusted, document-derived content and
    is html.escape()'d before it reaches the HTML template. Reuses the same
    fitz.Story pipeline as render_summary_pdf (via _render_story_pdf), so a
    hand-off from this page gets the same RTL/Arabic-safe layout as the
    Reports page's own export."""
    html_doc = _build_competitor_report_html(finding, rejected_evidence)
    return _render_story_pdf(html_doc)


def _consolidated_cover_html(run: dict, findings: list[dict]) -> str:
    """Cover page for the consolidated PDF: which run this covers and a table
    of contents naming every competitor whose report follows, so a reader
    handed a 30-page combined PDF can find one competitor without scrolling."""
    run = run or {}
    sequence = run.get("sequence_number")
    title = f"Analysis #{sequence}" if sequence is not None else "Competitor Analysis"
    generated_at = _fmt_iso(run.get("finished_at") or run.get("started_at"))

    toc_items = "".join(
        f'<p class="toc-item" dir="auto">&bull; {_esc(item.get("competitor_name") or "Unknown competitor")} '
        f'- {_esc(item.get("headline") or "")}</p>'
        for item in findings
    )
    if not toc_items:
        toc_items = '<p class="muted">No findings in this run.</p>'

    return f"""
<h1>Consolidated Competitor Report - {_esc(title)}</h1>
<p class="subtitle">Run finished: {generated_at}</p>
<p class="subtitle">Competitors covered: {_fmt_num(len(findings))}</p>
<h2>Contents</h2>
{toc_items}
"""


def _build_consolidated_competitor_report_html(
    run: dict, findings: list[dict], rejected_by_competitor: dict[int, list[dict]],
) -> str:
    findings = findings or []
    sections = [_consolidated_cover_html(run, findings)]
    for finding in findings:
        rejected = rejected_by_competitor.get(finding.get("competitor_id")) or []
        sections.append(
            '<div class="consolidated-section">'
            + _competitor_header_html(finding)
            + _competitor_body_html(finding)
            + _competitor_appendix_html(finding, rejected)
            + "</div>"
        )
    return f"<html><body>{''.join(sections)}</body></html>"


def render_consolidated_competitor_report_pdf(
    run: dict, findings: list[dict], rejected_by_competitor: dict[int, list[dict]],
) -> bytes:
    """Renders every competitor finding from one analysis run as a single
    combined PDF - a cover page/table of contents followed by one full
    competitor report per finding (each starting on its own page), reusing
    the same per-competitor sections as render_competitor_report_pdf so the
    consolidated PDF and the single-finding PDF never drift apart. `run` is
    analysis_runs_store.get_run()'s dict, `findings` is
    competitor_analysis.list_findings(..., analysis_run_id=run_id)'s list,
    and `rejected_by_competitor` maps competitor_id -> that competitor's
    competitor_analysis.rejected_evidence() list."""
    html_doc = _build_consolidated_competitor_report_html(run, findings, rejected_by_competitor)
    return _render_story_pdf(html_doc)
