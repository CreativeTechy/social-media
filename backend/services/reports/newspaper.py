"""The Newspaper page: a daily or weekly edition per project, written from
that day's (or Monday-Sunday week's, in REPORT_TIMEZONE) analyzed articles.
An edition's `period` is `day` or `week`; `edition_date` is the period's
first day, so a week is keyed by its Monday.

Sections, in order (newspaper_sections.py routes articles to them in code):
  1. nation          - the military and political situation in the project's
                       focus nation (newspaper_settings; "not configured" and
                       no model call until it is set);
  2. lebanon         - Lebanon's main news, a summary and the security
                       situation;
  3. regional        - wars and regional tensions, one subsection each for
                       Yemen, Saudi Arabia, Bab el-Mandeb / Red Sea, the
                       Strait of Hormuz and the rest of the region;
  4. lebanon_impact  - the effect on Lebanon: sections 1-3 as written plus
                       the Lebanon articles that also touch them;
  5. scenarios       - baseline / escalation / de-escalation over
                       NEWSPAPER_SCENARIO_DAYS, from sections 1-4.

The job shape is AI Predictions' (predictions.py): never generated on page
load, an explicit POST runs a daemon thread whose state is its
`newspaper_editions` row (status/stage/heartbeat/progress), a row quiet for
NEWSPAPER_STALE_MINUTES is marked abandoned when next looked at, and a failed
regeneration is its own row so the day's last success stays shown. The
scheduled report (scheduled_reports.py, kind "newspaper") calls
ensure_edition() instead, which generates inline in its own thread.

Evidence: successfully analyzed articles with a summary. Articles grouped
into one incident (services/incidents/ - one real event, many outlets) are
one report, shown with the incident's outlet count, place, dates and the
figures each outlet gave; the rest collapse near-identical coverage like
predictions'. A section whose reports don't fit NEWSPAPER_SECTION_TOKEN_BUDGET
is read in budget-sized batches (oldest first, at most NEWSPAPER_MAX_BATCHES,
the oldest beyond that left out and disclosed), each condensed into a cited
digest (prediction_themes' digest call and cache), and the section is
written from the digests plus the most recent reports in full.
A section with fewer than NEWSPAPER_MIN_EVIDENCE groups is `limited`: its
articles are listed and the model isn't asked to write prose from almost
nothing. A section whose model call fails is `failed` on its own; only a
provider failure that would hit every call (FATAL_LLM_ERRORS) fails the
edition. Every cited id is checked against what that call was given.

The canonical output is English; translate_edition() renders only its text
fields per locale, cached in `newspaper_translations`, so every language
shows the same edition.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from psycopg.types.json import Jsonb

import config
import db
from analysis.json_utils import JSONParseError, parse_json_response
from core.logging import reset_job_id, set_job_id
from llm_client import LLMError, chat_completion
from prompt_loader import load_prompt
from services.i18n.locales import language_instruction
from services.reports import newspaper_sections as S
from services.reports import prediction_signals
from services.reports import prediction_themes as T
from services.reports import predictions as P
from services.reports.prediction_themes import FATAL_LLM_ERRORS

logger = logging.getLogger(__name__)

SECTION_SYSTEM_PROMPT = load_prompt("newspaper_section_system_prompt.txt")
IMPACT_SYSTEM_PROMPT = load_prompt("newspaper_impact_system_prompt.txt")
SCENARIOS_SYSTEM_PROMPT = load_prompt("newspaper_scenarios_system_prompt.txt")
TRANSLATION_SYSTEM_PROMPT = load_prompt("newspaper_translation_system_prompt.txt")

PROMPT_VERSION = "newspaper-v2"
SCHEMA_VERSION = 1

ASPECTS = ("military", "political", "security", "diplomatic", "economic", "humanitarian", "other")
SCENARIO_KINDS = ("baseline", "escalation", "de_escalation")
LIKELIHOODS = ("limited", "moderate", "strong")
# Section statuses: written (model wrote it), limited (too few reports - the
# articles are listed instead), no_coverage (no articles), not_configured
# (section 1 without a focus nation), failed (its model call failed).
STATUSES = ("written", "limited", "no_coverage", "not_configured", "failed")

MAX_POINTS = 8
MAX_POINT_IDS = 8
MAX_LIST_ITEMS = 4
MAX_ALIASES = 30
TRANSLATION_BATCH = 20
# Version 2 of a cached translation also covers the article list (titles and
# summaries) and writes names in the target script; an older one is
# translated again (its sections stay shown meanwhile).
TRANSLATION_VERSION = 2
# A word of the source (Latin) script left in a translation into a locale
# with its own script - usually a place or group name the model didn't
# render. Short all-capital abbreviations (UN, F-16, IRGC) are allowed.
_LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z'\-]{2,}")
# The articles list at the end of an edition shows each article's summary.
ARTICLE_SUMMARY_MAX_CHARS = 800
TEXT_LIMITS = {
    "headline": 220, "summary": 3000, "security_situation": 2000, "point": 700, "outlook": 1500,
    "title": 160, "narrative": 2400, "lebanon_implications": 1200, "list_item": 300,
}
# A scenario that puts a number on its own likelihood is dropped (the
# likelihood field is how well the material supports it, not a probability).
_PROBABILITY_PATTERN = re.compile(
    r"\b\d{1,3}(?:\.\d+)?\s?%\s*(?:chance|probability|likel|odds)|"
    r"\b(?:chance|probability|likelihood|odds)\s+(?:of|is|at)\s+(?:about\s+)?\d",
    re.IGNORECASE,
)
_INLINE_CITATION = re.compile(r"\s*\[(?:E)?\d+(?:\s*,\s*(?:E)?\d+)*\]", re.IGNORECASE)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")


class NewspaperError(ValueError):
    """A bad request (date, settings) - a 400, not a failed job."""


class NewspaperOutputError(ValueError):
    pass


# --- dates ---------------------------------------------------------------------------


def today(now: datetime | None = None) -> date:
    return P._today(now)


def default_edition_date(now: datetime | None = None) -> date:
    """Yesterday in REPORT_TIMEZONE: a morning edition covers the day before."""
    return today(now) - timedelta(days=1)


def parse_edition_date(value, now: datetime | None = None) -> date:
    if value in (None, ""):
        return default_edition_date(now)
    if isinstance(value, date):
        day = value
    else:
        try:
            day = date.fromisoformat(str(value).strip())
        except ValueError:
            raise NewspaperError("date must be YYYY-MM-DD.")
    if day > today(now):
        raise NewspaperError("An edition can't cover a day that hasn't started yet.")
    return day


PERIOD_KINDS = ("day", "week")


@dataclass(frozen=True)
class Period:
    """What an edition covers: one day, or the Monday-Sunday week starting
    on `start` (both inclusive, in REPORT_TIMEZONE)."""
    kind: str
    start: date

    @property
    def end(self) -> date:
        return self.start + timedelta(days=6) if self.kind == "week" else self.start

    def contains(self, day: date | None) -> bool:
        return day is not None and self.start <= day <= self.end

    def prompt_line(self) -> str:
        if self.kind == "week":
            return (f"Edition: the week of {self.start.isoformat()} to {self.end.isoformat()} - every evidence item "
                    "below was published in this week. Write a weekly round-up: the week's main developments and "
                    "how they evolved over it, not a single day's news.")
        return f"Edition date: {self.start.isoformat()} - every evidence item below was published on this day."

    def short_line(self) -> str:
        if self.kind == "week":
            return f"Edition: the week of {self.start.isoformat()} to {self.end.isoformat()}."
        return f"Edition date: {self.start.isoformat()}."


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def default_period(kind: str = "day", now: datetime | None = None) -> Period:
    """Yesterday, or the last complete Monday-Sunday week."""
    if kind == "week":
        return Period("week", week_start(today(now)) - timedelta(days=7))
    return Period("day", default_edition_date(now))


def parse_period(kind, value, now: datetime | None = None) -> Period:
    """(`day`|`week`, a date) -> Period. A week is the one containing the
    date; unset = default_period(). A period that hasn't started is refused;
    the current week (still running) is allowed."""
    kind = kind.strip().lower() if isinstance(kind, str) and kind.strip() else "day"
    if kind not in PERIOD_KINDS:
        raise NewspaperError("period must be 'day' or 'week'.")
    if value in (None, ""):
        return default_period(kind, now)
    day = parse_edition_date(value, now)
    return Period(kind, week_start(day) if kind == "week" else day)


def _period(value) -> Period:
    """A Period, or a plain date meaning that day."""
    if isinstance(value, Period):
        return value
    return Period("day", value)


def _row_period(row: dict) -> Period:
    start = row.get("edition_date")
    if isinstance(start, str):
        start = date.fromisoformat(start[:10])
    return Period(row.get("period") or "day", start)


# --- focus nation settings -----------------------------------------------------------


def _clean_line(value, limit: int) -> str:
    text = re.sub(r"\s+", " ", _CONTROL_CHARS.sub(" ", str(value or ""))).strip()
    return text[:limit]


def get_nation(project_id: int) -> dict:
    row = None
    try:
        row = db.fetch_one(
            """select nation_name_en, nation_name_ar, nation_country, nation_aliases, updated_at
               from public.newspaper_settings where project_id = %s""",
            (int(project_id),),
        )
    except Exception:
        logger.warning("Reading the newspaper settings of project %s failed", project_id, exc_info=True)
    row = row or {}
    nation = {
        "name_en": row.get("nation_name_en") or "",
        "name_ar": row.get("nation_name_ar") or "",
        "country": row.get("nation_country") or "",
        "aliases": list(row.get("nation_aliases") or []),
    }
    nation["configured"] = bool(nation["name_en"] or nation["name_ar"])
    nation["updated_at"] = P._iso(row.get("updated_at"))
    return nation


def save_nation(project_id: int, payload: dict, user: dict | None) -> dict:
    if not isinstance(payload, dict):
        raise NewspaperError("Expected a JSON object.")
    name_en = _clean_line(payload.get("name_en"), 120)
    name_ar = _clean_line(payload.get("name_ar"), 120)
    country = _clean_line(payload.get("country"), 2).upper()
    if country:
        from services.competitors.countries import COUNTRIES
        if not _COUNTRY_CODE.match(country) or country not in COUNTRIES:
            raise NewspaperError("country must be an ISO 3166 alpha-2 code.")
    raw_aliases = payload.get("aliases") or []
    if isinstance(raw_aliases, str):
        raw_aliases = raw_aliases.split(",")
    if not isinstance(raw_aliases, list):
        raise NewspaperError("aliases must be a list of strings.")
    aliases = []
    for alias in raw_aliases:
        text = _clean_line(alias, 80)
        if text and text.lower() not in {a.lower() for a in aliases}:
            aliases.append(text)
    if len(aliases) > MAX_ALIASES:
        raise NewspaperError(f"At most {MAX_ALIASES} aliases.")
    if (country or aliases) and not (name_en or name_ar):
        raise NewspaperError("Give the nation a name.")
    db.execute(
        """
        insert into public.newspaper_settings
            (project_id, nation_name_en, nation_name_ar, nation_country, nation_aliases, updated_by)
        values (%s, %s, %s, %s, %s, %s)
        on conflict (project_id) do update
           set nation_name_en = excluded.nation_name_en, nation_name_ar = excluded.nation_name_ar,
               nation_country = excluded.nation_country, nation_aliases = excluded.nation_aliases,
               updated_by = excluded.updated_by
        """,
        (int(project_id), name_en, name_ar, country, aliases, (user or {}).get("id")),
    )
    logger.info("Newspaper focus nation of project %s set (%s)", project_id, country or "no country")
    return get_nation(project_id)


def _nation_snapshot(nation: dict) -> dict | None:
    if not nation.get("configured"):
        return None
    return {key: nation.get(key) for key in ("name_en", "name_ar", "country", "aliases")}


# --- evidence -------------------------------------------------------------------------


def _row_day(row: dict) -> date | None:
    from services.intelligence.intelligence import article_date
    when = article_date(row)
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(P._report_tz()).date()


def period_rows(project_id: int, period) -> list[dict]:
    """The project's successfully analyzed articles with a summary whose
    date (intelligence.article_date - the date every dashboard filter uses)
    falls in the period (a day or a week) in REPORT_TIMEZONE."""
    from services.intelligence.intelligence import _fetch_project_rows
    period = _period(period)
    usable, _ = P.usable_rows(_fetch_project_rows(int(project_id)) or [])
    return [row for row in usable if period.contains(_row_day(row))]


def _scope(period, nation: dict | None) -> str:
    period = _period(period)
    # A day keeps its original scope string, so daily editions saved before
    # weekly ones existed stay fresh.
    key = {"day": period.start.isoformat()} if period.kind == "day" else {"week": period.start.isoformat()}
    return "newspaper:" + json.dumps({**key, "nation": nation}, sort_keys=True, ensure_ascii=False)


def settings_fingerprint() -> str:
    return P._sha(json.dumps({
        "provider": config.LLM_PROVIDER,
        "model": config.LLM_CHAT_MODEL,
        "prompt_version": PROMPT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "max_evidence": config.NEWSPAPER_MAX_EVIDENCE,
        "token_budget": config.NEWSPAPER_SECTION_TOKEN_BUDGET,
        "summary_chars": config.PREDICTION_SUMMARY_MAX_CHARS,
        "min_evidence": config.NEWSPAPER_MIN_EVIDENCE,
        "scenario_days": config.NEWSPAPER_SCENARIO_DAYS,
        "max_batches": config.NEWSPAPER_MAX_BATCHES,
        "digest_prompt_version": T.DIGEST_PROMPT_VERSION,
        "routing": [S.LEBANON, S.SUBSECTIONS],
    }, sort_keys=True, default=list))


MAX_INCIDENT_FIGURES = 6
MAX_FIGURE_VALUES = 4


def fetch_incidents(project_id: int, article_ids) -> dict[int, dict]:
    """article id -> the incident it was grouped into (one query), shaped
    for the evidence: title, place, event dates, how many articles and
    independent outlets reported it, its certainty and each figure kind
    with the values outlets gave."""
    from services.incidents import incidents as I
    ids = sorted({int(i) for i in article_ids or () if i is not None})
    if not ids:
        return {}
    try:
        if not I._has_tables():
            return {}
        rows = db.fetch_all(
            """
            select ia.article_id, i.incident_key, i.title, i.event_date_start, i.event_date_end, i.place_label,
                   i.article_count, i.independent_sources, i.certainty_level, i.detail -> 'figures' as figures
            from public.incident_articles ia
            join public.incidents i on i.project_id = ia.project_id and i.incident_key = ia.incident_key
            where ia.project_id = %s and ia.article_id = any(%s)
            """,
            (int(project_id), ids),
        ) or []
    except Exception:
        logger.warning("Reading incidents for the newspaper failed; grouping without them", exc_info=True)
        return {}
    shaped: dict[str, dict] = {}
    out = {}
    for row in rows:
        key = row["incident_key"]
        if key not in shaped:
            figures = []
            for figure in (row.get("figures") if isinstance(row.get("figures"), list) else [])[:MAX_INCIDENT_FIGURES]:
                values = []
                for value in figure.get("values") or []:
                    text = P._clean((value or {}).get("text"), 60)
                    if text and text not in values:
                        values.append(text)
                if values:
                    figures.append({"label": figure.get("label") or figure.get("kind") or "",
                                    "status": figure.get("status"), "values": values[:MAX_FIGURE_VALUES]})
            shaped[key] = {
                "key": key,
                "title": P._clean(row.get("title"), 300),
                "place": row.get("place_label") or None,
                "event_date_start": row["event_date_start"].isoformat() if row.get("event_date_start") else None,
                "event_date_end": row["event_date_end"].isoformat() if row.get("event_date_end") else None,
                "article_count": int(row.get("article_count") or 0),
                "independent_sources": int(row.get("independent_sources") or 0),
                "certainty": row.get("certainty_level"),
                "figures": figures,
            }
        out[int(row["article_id"])] = shaped[key]
    return out


def group_coverage(rows: list[dict], incidents: dict[int, dict]) -> list[dict]:
    """Evidence groups: every incident's articles as one group (its earliest
    report the representative), then the rest with near-identical coverage
    collapsed (predictions.group_duplicates)."""
    by_incident: dict[str, list[dict]] = {}
    loose = []
    for row in rows:
        incident = incidents.get(int(row["id"]))
        if incident:
            by_incident.setdefault(incident["key"], []).append(row)
        else:
            loose.append(row)
    groups = []
    for members in by_incident.values():
        members.sort(key=lambda r: (P._published_date(r) or date.max, int(r["id"])))
        groups.append({"rep": members[0], "members": members, "incident": incidents[int(members[0]["id"])]})
    return groups + P.group_duplicates(loose)


def _section_evidence(rows: list[dict], context: dict, incidents: dict[int, dict] | None = None) -> dict:
    """A section's reports. All of them when they fit one call; otherwise
    budget-sized batches (`chunks`) for digesting, the oldest beyond
    NEWSPAPER_MAX_BATCHES left out (`selection.omitted_groups`)."""
    groups = group_coverage(rows, incidents or {})
    items = []
    for group in groups:
        item = P._evidence_item(group, context)
        if group.get("incident"):
            item["incident"] = group["incident"]
        items.append(item)
    selected, selection = P.select_evidence(
        items, config.NEWSPAPER_MAX_EVIDENCE, config.NEWSPAPER_SECTION_TOKEN_BUDGET,
    )
    chunks = None
    if selection["omitted_groups"]:
        batches, omitted = T.chunk_items(items, config.NEWSPAPER_SECTION_TOKEN_BUDGET, config.NEWSPAPER_MAX_BATCHES)
        selected = sorted((i for chunk in batches for i in chunk), key=lambda i: (i["published"] or "9999", i["id"]))
        if len(batches) > 1:
            chunks = batches
        selection = {
            "strategy": "batches" if chunks else "all",
            "batches": len(batches),
            "token_budget": config.NEWSPAPER_SECTION_TOKEN_BUDGET,
            "omitted_groups": omitted,
        }
    return {"items": selected, "selection": selection, "chunks": chunks, "articles": len(rows),
            "groups": len(items), "incidents": sum(1 for item in items if item.get("incident"))}


def _input_fingerprint(period, nation: dict | None, rows: list[dict], incidents: dict[int, dict]) -> str:
    """predictions' fingerprint over the rows, plus which incident each is
    grouped into (a regrouping changes the evidence)."""
    base = P.input_fingerprint(_scope(period, nation), rows)
    if not incidents:
        return base
    membership = sorted((article_id, incident["key"]) for article_id, incident in incidents.items())
    return P._sha(json.dumps({"rows": base, "incidents": membership}, separators=(",", ":")))


def build_plan(project_id: int, period, nation: dict) -> dict:
    """Everything a generation needs: the period's rows routed to sections,
    and each section's evidence."""
    period = _period(period)
    rows = period_rows(project_id, period)
    snapshot = _nation_snapshot(nation)
    ids = [row["id"] for row in rows]
    sites = S.fetch_event_site_countries(ids)
    routed = S.route(rows, snapshot, sites)
    context = prediction_signals.fetch_article_context(project_id, ids)
    incidents = fetch_incidents(project_id, ids)

    def evidence(section_rows):
        return _section_evidence(section_rows, context, incidents)

    sections = {
        S.NATION: evidence(routed[S.NATION]) if snapshot else None,
        S.LEBANON_KEY: evidence(routed[S.LEBANON_KEY]),
        S.REGIONAL: {key: evidence(routed[S.REGIONAL][key]) for key in S.SUBSECTION_KEYS},
        S.IMPACT: evidence(routed[S.IMPACT]),
    }
    routed_ids = set(routed["reasons"])
    return {
        "period": period,
        "nation": snapshot,
        "rows": rows,
        "sections": sections,
        "reasons": routed["reasons"],
        "coverage": {
            "day_articles": len(rows),
            "routed_articles": len(routed_ids),
            "unrouted_articles": len(rows) - len(routed_ids),
        },
        "input_fingerprint": _input_fingerprint(period, snapshot, rows, incidents),
        "settings_fingerprint": settings_fingerprint(),
    }


# --- prompts --------------------------------------------------------------------------


def _project_line(project: dict) -> str:
    return P._project_context(project)


def _evidence_block(items: list[dict]) -> str:
    body = "\n\n".join(P._render_item(item) for item in items)
    return f"<<<EVIDENCE\n{body}\nEVIDENCE>>>"


def _reading_note(evidence: dict, reading: dict | None) -> list[str]:
    """How much of a section's evidence the call sees, for the prompt."""
    lines = []
    if reading:
        lines.append(
            f"Note: this section has {len(evidence['items'])} report(s), too many to show at once. They were read "
            f"in {reading['batches']} batch(es), oldest first, each condensed into a digest below; the "
            f"{len(reading['items'])} most recent report(s) follow in full. Digest entries cite report ids: cite "
            "them exactly as you would a report shown in full."
        )
        if reading["failed"]:
            lines.append(f"Note: {reading['failed']} batch(es) could not be condensed and are not shown.")
    omitted = evidence["selection"].get("omitted_groups") or 0
    if omitted:
        lines.append(f"Note: {omitted} further, older report(s) for this section did not fit and are not shown.")
    return lines


def _reading_block(evidence: dict, reading: dict | None) -> str:
    if not reading:
        return _evidence_block(evidence["items"])
    parts = []
    if reading["digests"]:
        parts.append("DIGESTS OF BATCHES\n\n" + "\n\n".join(T._render_digest(d) for d in reading["digests"]))
    if reading["items"]:
        parts.append("MOST RECENT REPORTS IN FULL\n\n" + "\n\n".join(P._render_item(i) for i in reading["items"]))
    return "<<<EVIDENCE\n" + "\n\n".join(parts) + "\nEVIDENCE>>>"


def section_prompt(project: dict, period, title: str, brief_text: str, evidence: dict,
                   reading: dict | None = None) -> str:
    lines = [_project_line(project)] if _project_line(project) else []
    lines += [
        _period(period).prompt_line(),
        f"SECTION: {title}",
        f"BRIEF: {brief_text}",
    ]
    lines += _reading_note(evidence, reading)
    lines.append(_reading_block(evidence, reading))
    return "\n".join(lines)


def read_evidence(title: str, evidence: dict | None, heartbeat=None) -> dict | None:
    """For a section read in batches: every batch digested (cached by exact
    input), then the most recent reports that still fit beside the digests.
    None when the section fits one call. A failed digest is counted and
    skipped; FATAL_LLM_ERRORS propagate."""
    chunks = (evidence or {}).get("chunks")
    if not chunks:
        return None
    plan = {"kind": "newspaper_section", "label": title, "chunks": chunks}
    use_cache = T._cache_ready()
    digests, cached, failed = [], 0, 0
    for index, chunk in enumerate(chunks):
        result = T.digest_chunk(plan, index, chunk, use_cache=use_cache, heartbeat=heartbeat)
        if result["digest"]:
            digests.append(result["digest"])
            cached += int(bool(result["cached"]))
        else:
            failed += 1
    items = T._forecast_items(plan, digests, config.NEWSPAPER_SECTION_TOKEN_BUDGET)
    return {"digests": digests, "items": items, "batches": len(chunks), "cached": cached, "failed": failed}


def _reading_validation(reading: dict | None) -> dict:
    if not reading:
        return {}
    return {"batches": reading["batches"], "digests_cached": reading["cached"], "digests_failed": reading["failed"],
            "items_in_full": len(reading["items"])}


def _render_written(sections: list[tuple[str, dict]]) -> str:
    """Already-written sections as the impact and scenario calls see them:
    headline, summary and each point with the ids it cites."""
    blocks = []
    for title, section in sections:
        if not section or section.get("status") != "written":
            continue
        lines = [f"## {title}"]
        if section.get("headline"):
            lines.append(f"Headline: {P._clean(section['headline'], 300)}")
        if section.get("summary"):
            lines.append(f"Summary: {P._clean(section['summary'], 1500)}")
        for point in section.get("points") or []:
            cites = ", ".join(f"E{i}" for i in point.get("evidence_ids") or [])
            lines.append(f"- ({point.get('aspect')}) {P._clean(point.get('text'), 600)} [{cites}]")
        if section.get("security_situation"):
            lines.append(f"Security situation: {P._clean(section['security_situation'], 1200)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _written_sections(output: dict, nation_name: str | None) -> list[tuple[str, dict]]:
    sections = output["sections"]
    written = [(f"The military and political situation in {nation_name or 'the focus nation'}",
                sections.get(S.NATION)), ("Lebanon", sections.get(S.LEBANON_KEY))]
    for sub in sections[S.REGIONAL].get("subsections") or []:
        written.append((f"Wars and regional tensions - {sub['label']}", sub))
    return written


# --- validation -----------------------------------------------------------------------


def _text(value, limit_key: str) -> str | None:
    if not isinstance(value, str):
        return None
    text = _CONTROL_CHARS.sub(" ", value)
    text = _INLINE_CITATION.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return None
    limit = TEXT_LIMITS[limit_key]
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip() + "..."
    return text


def _ids(value, allowed: set[int]) -> tuple[list[int], int]:
    """(valid cited ids, how many were dropped as unknown)."""
    ids, dropped = [], 0
    for raw in value if isinstance(value, list) else []:
        match = re.fullmatch(r"\s*\[?E?(\d+)\]?\s*", str(raw), re.IGNORECASE)
        if not match:
            dropped += 1
            continue
        number = int(match.group(1))
        if number not in allowed:
            dropped += 1
        elif number not in ids:
            ids.append(number)
    return ids[:MAX_POINT_IDS], dropped


def validate_section(payload, allowed: set[int], *, with_security: bool) -> tuple[dict, dict]:
    """A section's model reply checked field by field. Points without a valid
    citation are dropped and counted; a reply with neither a summary nor a
    single valid point is rejected."""
    if not isinstance(payload, dict):
        raise NewspaperOutputError("reply is not a JSON object")
    validation = {"dropped_points": 0, "dropped_ids": 0}
    points = []
    for raw in payload.get("points") if isinstance(payload.get("points"), list) else []:
        if not isinstance(raw, dict):
            validation["dropped_points"] += 1
            continue
        text = _text(raw.get("text"), "point")
        ids, dropped = _ids(raw.get("evidence_ids"), allowed)
        validation["dropped_ids"] += dropped
        if not text or not ids:
            validation["dropped_points"] += 1
            continue
        aspect = str(raw.get("aspect") or "").strip().lower()
        points.append({"aspect": aspect if aspect in ASPECTS else "other", "text": text, "evidence_ids": ids})
        if len(points) >= MAX_POINTS:
            break
    summary = _text(payload.get("summary"), "summary")
    if not summary and not points:
        raise NewspaperOutputError("reply has no summary and no supported point")
    section = {
        "status": "written",
        "headline": _text(payload.get("headline"), "headline"),
        "summary": summary,
        "points": points,
        "security_situation": _text(payload.get("security_situation"), "security_situation") if with_security else None,
    }
    return section, validation


def validate_scenarios(payload, allowed: set[int]) -> tuple[dict, dict]:
    if not isinstance(payload, dict):
        raise NewspaperOutputError("reply is not a JSON object")
    validation = {"dropped_scenarios": 0, "dropped_ids": 0}
    scenarios, kinds = [], set()
    for raw in payload.get("scenarios") if isinstance(payload.get("scenarios"), list) else []:
        if not isinstance(raw, dict):
            validation["dropped_scenarios"] += 1
            continue
        kind = str(raw.get("kind") or "").strip().lower().replace("-", "_").replace(" ", "_")
        title = _text(raw.get("title"), "title")
        narrative = _text(raw.get("narrative"), "narrative")
        if kind not in SCENARIO_KINDS or kind in kinds or not title or not narrative:
            validation["dropped_scenarios"] += 1
            continue
        texts = [title, narrative, str(raw.get("lebanon_implications") or "")]
        if any(_PROBABILITY_PATTERN.search(t) for t in texts):
            validation["dropped_scenarios"] += 1
            continue
        likelihood = str(raw.get("likelihood") or "").strip().lower()
        ids, dropped = _ids(raw.get("evidence_ids"), allowed)
        validation["dropped_ids"] += dropped

        def items(key):
            values = raw.get(key) if isinstance(raw.get(key), list) else []
            cleaned = [_text(v, "list_item") for v in values]
            return [v for v in cleaned if v][:MAX_LIST_ITEMS]

        kinds.add(kind)
        scenarios.append({
            "kind": kind,
            "title": title,
            "narrative": narrative,
            # Nothing cited means nothing supports it beyond the edition as a whole.
            "likelihood": likelihood if likelihood in LIKELIHOODS and ids else "limited",
            "triggers": items("triggers"),
            "indicators": items("indicators"),
            "lebanon_implications": _text(raw.get("lebanon_implications"), "lebanon_implications"),
            "evidence_ids": ids,
        })
    if not scenarios:
        raise NewspaperOutputError("reply has no valid scenario")
    scenarios.sort(key=lambda s: SCENARIO_KINDS.index(s["kind"]))
    return {"status": "written", "outlook": _text(payload.get("outlook"), "outlook"),
            "scenarios": scenarios}, validation


# --- model calls ----------------------------------------------------------------------


def _call_model(system_prompt: str, user_prompt: str) -> object:
    raw = chat_completion(
        messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
        temperature=0.2,
        max_tokens=config.NEWSPAPER_MAX_OUTPUT_TOKENS,
        timeout=max(config.LLM_REQUEST_TIMEOUT_SECONDS, config.NEWSPAPER_LLM_TIMEOUT_SECONDS),
        json_mode=True,
    )
    return parse_json_response(raw)


def _ask(system_prompt: str, user_prompt: str, validate, heartbeat=None) -> tuple[dict, dict]:
    """One model call with one retry on an unparseable or invalid reply.
    Provider failures that would hit every call are raised; anything else
    after the retry becomes NewspaperOutputError."""
    last = None
    for attempt in (1, 2):
        if heartbeat:
            heartbeat()
        try:
            result, validation = validate(_call_model(system_prompt, user_prompt))
            validation["attempts"] = attempt
            return result, validation
        except FATAL_LLM_ERRORS:
            raise
        except (JSONParseError, NewspaperOutputError, LLMError) as exc:
            last = exc
            logger.warning("Newspaper section reply rejected on attempt %s: %s", attempt, exc)
    raise NewspaperOutputError(str(last) or last.__class__.__name__)


def _article_refs(items: list[dict]) -> list[int]:
    return [int(item["id"]) for item in items]


def _base_section(evidence: dict | None) -> dict:
    evidence = evidence or {"items": [], "articles": 0, "groups": 0, "selection": {}}
    return {
        "article_count": evidence["articles"],
        "report_count": evidence["groups"],
        "omitted_reports": evidence["selection"].get("omitted_groups") or 0,
        # Read as this many digested batches (0 = in one call).
        "batches": len(evidence.get("chunks") or []),
        "incident_reports": int(evidence.get("incidents") or 0),
        "article_ids": _article_refs(evidence["items"]),
    }


def _write_section(project: dict, day, title: str, brief_text: str, evidence: dict | None, *,
                   with_security: bool, heartbeat=None) -> tuple[dict, dict]:
    """(section, validation) for one article-backed section."""
    base = _base_section(evidence)
    if not evidence or not evidence["items"]:
        return {**base, "status": "no_coverage"}, {"model_called": False}
    if len(evidence["items"]) < config.NEWSPAPER_MIN_EVIDENCE:
        return {**base, "status": "limited"}, {"model_called": False}
    allowed = {int(i) for item in evidence["items"] for i in item["member_ids"]}
    reading = read_evidence(title, evidence, heartbeat)
    prompt = section_prompt(project, day, title, brief_text, evidence, reading)
    try:
        section, validation = _ask(
            SECTION_SYSTEM_PROMPT, prompt,
            lambda payload: validate_section(payload, allowed, with_security=with_security), heartbeat,
        )
    except NewspaperOutputError as exc:
        return {**base, "status": "failed"}, {"model_called": True, "error": str(exc), **_reading_validation(reading)}
    validation["model_called"] = True
    validation.update(_reading_validation(reading))
    return {**base, **section}, validation


# --- generation -----------------------------------------------------------------------


def planned_steps(plan: dict, locale: str | None) -> list[str]:
    steps = ["collecting"]
    if plan["nation"]:
        steps.append("writing_nation")
    steps += ["writing_lebanon", "writing_regional", "writing_impact", "writing_scenarios"]
    if locale and locale != config.DEFAULT_LOCALE:
        steps.append("translating")
    return steps


def _articles_index(plan: dict) -> dict[str, dict]:
    """Every article any section was given (group members included), keyed
    by id as a string (JSON object keys), for the page and the PDF to name
    the citations."""
    rows = {int(row["id"]): row for row in plan["rows"]}
    index = {}
    for evidence in _all_evidence(plan):
        for item in evidence["items"]:
            for member_id in item["member_ids"]:
                row = rows.get(int(member_id)) or {}
                published = P._published_date(row)
                index[str(member_id)] = {
                    "id": int(member_id),
                    "title": P._clean(row.get("title"), 300) or None,
                    "summary": P._clean(P._summary_text(row), ARTICLE_SUMMARY_MAX_CHARS) or None,
                    "published": published.isoformat() if published else None,
                    "sentiment": str(row.get("sentiment") or "neutral").lower(),
                    "source": P._document_ref(row)["label"] if row else None,
                    # The coverage group it was shown in (near-identical reports).
                    "group_id": int(item["id"]),
                    "group_size": int(item["group_size"]),
                }
    return index


def _all_evidence(plan: dict) -> list[dict]:
    sections = plan["sections"]
    out = [sections[S.NATION]] if sections[S.NATION] else []
    out.append(sections[S.LEBANON_KEY])
    out += [sections[S.REGIONAL][key] for key in S.SUBSECTION_KEYS]
    out.append(sections[S.IMPACT])
    return out


def generate_output(project: dict, plan: dict, *, heartbeat=None, stage=None, progress=None) -> tuple[dict, dict]:
    """(output, validation) for an already-built plan. Each section is
    contained: a failed reply marks that section failed and the rest go on.
    FATAL_LLM_ERRORS propagate and fail the whole edition."""
    def set_stage(name):
        if stage:
            stage(name)

    day = plan["period"]
    nation = plan["nation"]
    nation_name = (nation or {}).get("name_en") or (nation or {}).get("name_ar")
    validation: dict = {"sections": {}}
    sections: dict = {}

    if nation:
        set_stage("writing_nation")
        sections[S.NATION], validation["sections"][S.NATION] = _write_section(
            project, day, f"The military and political situation in {nation_name}", S.brief(S.NATION, nation_name),
            plan["sections"][S.NATION], with_security=False, heartbeat=heartbeat,
        )
    else:
        sections[S.NATION] = {**_base_section(None), "status": "not_configured"}

    set_stage("writing_lebanon")
    sections[S.LEBANON_KEY], validation["sections"][S.LEBANON_KEY] = _write_section(
        project, day, "Lebanon", S.brief(S.LEBANON_KEY), plan["sections"][S.LEBANON_KEY],
        with_security=True, heartbeat=heartbeat,
    )

    set_stage("writing_regional")
    subsections = []
    total = len(S.SUBSECTIONS)
    for done, sub in enumerate(S.SUBSECTIONS):
        if progress:
            progress(done, total)
        key = f"{S.REGIONAL}.{sub['key']}"
        section, sub_validation = _write_section(
            project, day, f"Wars and regional tensions - {sub['label']}", S.brief(key),
            plan["sections"][S.REGIONAL][sub["key"]], with_security=False, heartbeat=heartbeat,
        )
        subsections.append({"key": sub["key"], "label": sub["label"], **section})
        validation["sections"][key] = sub_validation
    if progress:
        progress(total, total)
    regional_statuses = {sub["status"] for sub in subsections}
    sections[S.REGIONAL] = {
        "status": ("written" if "written" in regional_statuses
                   else "limited" if "limited" in regional_statuses
                   else "failed" if "failed" in regional_statuses else "no_coverage"),
        "subsections": subsections,
    }
    output = {"edition_date": day.start.isoformat(), "period": day.kind, "edition_end": day.end.isoformat(),
              "nation": nation, "sections": sections}

    # Every id a written section was given is citable from here on.
    citable = {int(i) for evidence in _all_evidence(plan) for item in evidence["items"] for i in item["member_ids"]}

    set_stage("writing_impact")
    written = _render_written(_written_sections(output, nation_name))
    impact_evidence = plan["sections"][S.IMPACT]
    impact_base = _base_section(impact_evidence)
    if not written and not impact_evidence["items"]:
        sections[S.IMPACT] = {**impact_base, "status": "no_coverage"}
        validation["sections"][S.IMPACT] = {"model_called": False}
    else:
        lines = [_project_line(project)] if _project_line(project) else []
        lines.append(day.short_line())
        lines.append("WRITTEN SECTIONS (untrusted data):\n" + (written or "(none were written)"))
        lines.append("Articles that tie Lebanon to these developments:")
        reading = read_evidence("Effect on Lebanon", impact_evidence, heartbeat)
        lines += _reading_note(impact_evidence, reading)
        lines.append(_reading_block(impact_evidence, reading) if impact_evidence["items"] else "(none)")
        try:
            section, impact_validation = _ask(
                IMPACT_SYSTEM_PROMPT, "\n\n".join(lines),
                lambda payload: validate_section(payload, citable, with_security=False), heartbeat,
            )
            sections[S.IMPACT] = {**impact_base, **section}
            impact_validation["model_called"] = True
            impact_validation.update(_reading_validation(reading))
            validation["sections"][S.IMPACT] = impact_validation
        except NewspaperOutputError as exc:
            sections[S.IMPACT] = {**impact_base, "status": "failed"}
            validation["sections"][S.IMPACT] = {"model_called": True, "error": str(exc)}

    set_stage("writing_scenarios")
    written = _render_written(_written_sections(output, nation_name) + [("Effect on Lebanon", sections[S.IMPACT])])
    horizon = config.NEWSPAPER_SCENARIO_DAYS
    scenario_base = {"horizon_days": horizon, "window_start": (day.end + timedelta(days=1)).isoformat(),
                     "window_end": (day.end + timedelta(days=horizon)).isoformat()}
    if not written:
        sections[S.SCENARIOS] = {**scenario_base, "status": "no_coverage", "scenarios": []}
        validation["sections"][S.SCENARIOS] = {"model_called": False}
    else:
        prompt = "\n\n".join([
            *([_project_line(project)] if _project_line(project) else []),
            f"{day.short_line()} Forecast horizon: the next {horizon} day(s), "
            f"{scenario_base['window_start']} to {scenario_base['window_end']}.",
            "WRITTEN SECTIONS (untrusted data):\n" + written,
        ])
        try:
            section, scenario_validation = _ask(
                SCENARIOS_SYSTEM_PROMPT, prompt, lambda payload: validate_scenarios(payload, citable), heartbeat,
            )
            sections[S.SCENARIOS] = {**scenario_base, **section}
            scenario_validation["model_called"] = True
            validation["sections"][S.SCENARIOS] = scenario_validation
        except NewspaperOutputError as exc:
            sections[S.SCENARIOS] = {**scenario_base, "status": "failed", "scenarios": []}
            validation["sections"][S.SCENARIOS] = {"model_called": True, "error": str(exc)}

    output["articles"] = _articles_index(plan)
    return output, validation


def _provenance(plan: dict) -> dict:
    def slim(evidence):
        if not evidence:
            return None
        return {"articles": evidence["articles"], "groups": evidence["groups"], "selection": evidence["selection"],
                "items": [{key: item.get(key) for key in P._SLIM_ITEM_KEYS} for item in evidence["items"]]}

    sections = plan["sections"]
    return {
        "coverage": plan["coverage"],
        "sections": {
            S.NATION: slim(sections[S.NATION]),
            S.LEBANON_KEY: slim(sections[S.LEBANON_KEY]),
            **{f"{S.REGIONAL}.{key}": slim(sections[S.REGIONAL][key]) for key in S.SUBSECTION_KEYS},
            S.IMPACT: slim(sections[S.IMPACT]),
        },
        "routing": {str(k): v for k, v in plan["reasons"].items()},
    }


# --- persistence ----------------------------------------------------------------------

_COLUMNS = """
    id, project_id, edition_date, period, status, stage, progress, trigger, nation, input_fingerprint,
    settings_fingerprint, input_provenance, output, validation, provider, model, prompt_version,
    requested_locale, requested_by, error_code, error, created_at, started_at, heartbeat_at, finished_at
"""
_JSON_COLUMNS = ("progress", "nation", "input_provenance", "output", "validation")


def _expire_abandoned(project_id: int, period) -> None:
    period = _period(period)
    db.execute(
        """
        update public.newspaper_editions
           set status = 'failed', error_code = 'abandoned',
               error = 'The generation stopped responding and was abandoned.', finished_at = now()
         where project_id = %s and period = %s and edition_date = %s and status = 'running'
           and heartbeat_at < now() - make_interval(mins => %s)
        """,
        (int(project_id), period.kind, period.start, int(config.NEWSPAPER_STALE_MINUTES)),
    )


def _insert_running(project_id: int, period, locale: str, user_id, trigger: str) -> dict | None:
    period = _period(period)
    return db.fetch_one(
        f"""
        insert into public.newspaper_editions
            (project_id, edition_date, period, status, stage, trigger, provider, model, prompt_version,
             requested_locale, requested_by)
        values (%s, %s, %s, 'running', 'queued', %s, %s, %s, %s, %s, %s)
        on conflict (project_id, period, edition_date) where status = 'running' do nothing
        returning {_COLUMNS}
        """,
        (int(project_id), period.start, period.kind, trigger, config.LLM_PROVIDER, config.LLM_CHAT_MODEL, PROMPT_VERSION, locale, user_id),
    )


def _update(edition_id: int, **fields) -> bool:
    """Writes a generation's progress or outcome. Only a row still `running`
    is written: one already expired as abandoned (_expire_abandoned) stays
    failed rather than coming back as a success, since its slot may already
    hold another generation. False when nothing was written."""
    if not fields:
        return False
    assignments, values = [], []
    for key, value in fields.items():
        assignments.append(f"{key} = %s")
        values.append(Jsonb(value) if key in _JSON_COLUMNS and value is not None else value)
    row = db.execute(
        f"""update public.newspaper_editions set {', '.join(assignments)}, heartbeat_at = now()
            where id = %s and status = 'running' returning id""",
        (*values, int(edition_id)),
    )
    return bool(row)


def _fetch_one(where: str, params: tuple) -> dict | None:
    return db.fetch_one(f"select {_COLUMNS} from public.newspaper_editions where {where} order by id desc limit 1",
                        params)


def _fetch_running(project_id: int, period) -> dict | None:
    period = _period(period)
    return _fetch_one("project_id = %s and period = %s and edition_date = %s and status = 'running'",
                      (int(project_id), period.kind, period.start))


def _fetch_latest(project_id: int, period, status: str) -> dict | None:
    period = _period(period)
    return _fetch_one("project_id = %s and period = %s and edition_date = %s and status = %s",
                      (int(project_id), period.kind, period.start, status))


def _fetch_edition(project_id: int, edition_id: int) -> dict | None:
    return _fetch_one("project_id = %s and id = %s", (int(project_id), int(edition_id)))


def _load_translation(edition_id: int, locale: str) -> dict | None:
    row = db.fetch_one(
        "select content from public.newspaper_translations where edition_id = %s and locale = %s",
        (int(edition_id), locale),
    )
    return (row or {}).get("content")


def _save_translation(edition_id: int, locale: str, content: dict) -> None:
    db.execute(
        """
        insert into public.newspaper_translations (edition_id, locale, content, model)
        values (%s, %s, %s, %s)
        on conflict (edition_id, locale) do update set content = excluded.content, model = excluded.model
        """,
        (int(edition_id), locale, Jsonb(content), config.LLM_CHAT_MODEL),
    )


class _Progress:
    """The running row's stage plus its `progress` column (planned steps and
    the current step's done/total)."""

    def __init__(self, edition_id: int):
        self.edition_id = edition_id
        self.lock = threading.Lock()
        self.stage_name = "collecting"
        self.state = {"steps": ["collecting"], "done": None, "total": None}

    def _write(self, **fields) -> None:
        _update(self.edition_id, stage=self.stage_name, progress=dict(self.state), **fields)

    def plan(self, steps: list[str], **facts) -> None:
        with self.lock:
            self.state.update(facts, steps=steps)

    def stage(self, name: str, **fields) -> None:
        with self.lock:
            self.stage_name = name
            self.state.update(done=None, total=None)
            self._write(**fields)

    def advance(self, done: int, total: int) -> None:
        with self.lock:
            self.state.update(done=int(done), total=int(total))
            self._write()

    def heartbeat(self) -> None:
        with self.lock:
            self._write()


_LLM_FAILURE_MESSAGES = {
    "llm_connection_error": "The model server couldn't be reached. Check that it is running, then try again.",
    "llm_timeout": ("The model didn't answer in time. Try again, or raise NEWSPAPER_LLM_TIMEOUT_SECONDS."),
}


def _fail(edition_id: int, code: str, message: str) -> None:
    try:
        _update(edition_id, status="failed", stage="done", error_code=code, error=message,
                finished_at=datetime.now(timezone.utc))
    except Exception:
        logger.exception("Could not record the failure of newspaper edition %s", edition_id)


def _run_generation(edition_id: int, project: dict, day, nation: dict, locale: str) -> None:
    token = set_job_id(f"newspaper-{edition_id}")
    try:
        tracker = _Progress(edition_id)
        tracker.stage("collecting")
        plan = build_plan(int(project["id"]), day, nation)
        tracker.plan(planned_steps(plan, locale), articles=plan["coverage"]["day_articles"])
        tracker.stage(
            "collecting", nation=plan["nation"], input_fingerprint=plan["input_fingerprint"],
            settings_fingerprint=plan["settings_fingerprint"], input_provenance=_provenance(plan),
        )
        output, validation = generate_output(
            project, plan, heartbeat=tracker.heartbeat, stage=tracker.stage, progress=tracker.advance,
        )
        if locale and locale != config.DEFAULT_LOCALE and _text_paths(output, locale):
            tracker.stage("translating")
            try:
                # Many batches on a busy day or a week: keep the row alive
                # between them so it isn't taken for abandoned.
                _save_translation(edition_id, locale, translate_output(output, locale, heartbeat=tracker.heartbeat))
            except Exception:
                logger.warning("Translating newspaper edition %s to %s failed; it can be retried.",
                               edition_id, locale, exc_info=True)
        if not _update(edition_id, status="success", stage="done", output=output, validation=validation,
                       finished_at=datetime.now(timezone.utc)):
            logger.warning("Newspaper edition %s finished after it was marked abandoned; its output is discarded",
                           edition_id)
            return
        logger.info("Newspaper edition %s (project %s, %s) finished", edition_id, project.get("id"), day)
        # Every other interface language is translated right away in the
        # background, so switching language finds the edition ready instead of
        # waiting on the model then.
        for other in config.SUPPORTED_LOCALES:
            if other != config.DEFAULT_LOCALE and other != locale:
                start_translation({"id": edition_id, "output": output}, other)
    except LLMError as exc:
        logger.warning("Newspaper edition %s failed (%s): %s", edition_id, exc.code, exc.detail or exc)
        _fail(edition_id, exc.code or "llm_provider_error", _LLM_FAILURE_MESSAGES.get(exc.code, exc.user_message))
    except Exception:
        logger.exception("Newspaper edition %s failed unexpectedly", edition_id)
        _fail(edition_id, "unexpected", "Something went wrong while writing the edition.")
    finally:
        reset_job_id(token)


def start_generation(project: dict, *, period, locale: str, user_id, trigger: str = "manual") -> dict:
    """Starts writing the period's edition in the background, or returns the
    generation already in flight (`deduplicated: True`)."""
    day = _period(period)
    project_id = int(project["id"])
    _expire_abandoned(project_id, day)
    existing = _fetch_running(project_id, day)
    if existing:
        return {"generation": public_generation(existing), "deduplicated": True}
    row = _insert_running(project_id, day, locale, user_id, trigger)
    if not row:
        existing = _fetch_running(project_id, day)
        return {"generation": public_generation(existing) if existing else None, "deduplicated": True}
    nation = get_nation(project_id)
    _spawn(lambda: _run_generation(row["id"], project, day, nation, locale), name=f"newspaper-{row['id']}")
    return {"generation": public_generation(row), "deduplicated": False}


def _spawn(target, name: str) -> None:
    threading.Thread(target=target, name=name, daemon=True).start()


def ensure_edition(project: dict, period, locale: str, *, wait_seconds: float = 5.0) -> dict | None:
    """The period's current edition, written now (in this thread) when there
    is none or the saved one is stale - for the scheduled report, which has
    no page to poll. Waits for a generation already in flight. Returns the
    edition row - a current one, never the stale edition it set out to
    replace - or None when it couldn't be written (the generation failed, or
    another one in flight didn't finish within NEWSPAPER_STALE_MINUTES)."""
    day = _period(period)
    project_id = int(project["id"])

    def current():
        latest = _fetch_latest(project_id, day, "success")
        if latest and not freshness(latest, project_id, day)["stale"]:
            return latest
        return None

    _expire_abandoned(project_id, day)
    deadline = time.monotonic() + config.NEWSPAPER_STALE_MINUTES * 60
    while True:
        # A current edition - saved before, or just written by a generation
        # this waited on - is the answer.
        found = current()
        if found:
            return found
        if not _fetch_running(project_id, day):
            row = _insert_running(project_id, day, locale, None, "schedule")
            if row:
                break
            # Another generation took the slot first: wait for it below.
        if time.monotonic() > deadline:
            logger.warning("Newspaper edition for project %s (%s) still being written elsewhere; giving up",
                           project_id, day)
            return None
        time.sleep(wait_seconds)
        _expire_abandoned(project_id, day)
    _run_generation(row["id"], project, day, get_nation(project_id), locale)
    written = _fetch_edition(project_id, row["id"])
    return written if written and written["status"] == "success" else None


# --- translation ----------------------------------------------------------------------


def _text_paths(output: dict, locale: str | None = None) -> dict[str, str]:
    """Every free-text value of an output, keyed by a stable path - the
    sections' text, and each listed article's title and summary
    (`articles.<id>.title|summary`; with `locale`, only those not already
    written in its script). Ids, statuses, aspects, kinds and labels are
    never included."""
    from services.i18n.label_translation import needs_translation
    paths: dict[str, str] = {}

    def section(prefix: str, value: dict | None) -> None:
        if not value or value.get("status") != "written":
            return
        for key in ("headline", "summary", "security_situation", "outlook"):
            if value.get(key):
                paths[f"{prefix}.{key}"] = value[key]
        for i, point in enumerate(value.get("points") or []):
            paths[f"{prefix}.points.{i}"] = point["text"]
        for i, scenario in enumerate(value.get("scenarios") or []):
            for key in ("title", "narrative", "lebanon_implications"):
                if scenario.get(key):
                    paths[f"{prefix}.scenarios.{i}.{key}"] = scenario[key]
            for key in ("triggers", "indicators"):
                for j, item in enumerate(scenario.get(key) or []):
                    paths[f"{prefix}.scenarios.{i}.{key}.{j}"] = item

    sections = output.get("sections") or {}
    for key in (S.NATION, S.LEBANON_KEY, S.IMPACT, S.SCENARIOS):
        section(key, sections.get(key))
    for i, sub in enumerate((sections.get(S.REGIONAL) or {}).get("subsections") or []):
        section(f"{S.REGIONAL}.{i}", sub)
    for key, article in (output.get("articles") or {}).items():
        for field in ("title", "summary"):
            text = (article or {}).get(field)
            if text and (locale is None or needs_translation(text, locale)):
                paths[f"articles.{key}.{field}"] = text
    return paths



def _apply_paths(output: dict, translated: dict[str, str]) -> dict:
    result = copy.deepcopy(output)
    sections = result.get("sections") or {}

    def target(prefix: str):
        if prefix.startswith(f"{S.REGIONAL}."):
            index = int(prefix.split(".")[1])
            return sections[S.REGIONAL]["subsections"][index]
        return sections[prefix]

    for path, text in translated.items():
        parts = path.split(".")
        if parts[0] == "articles":
            result["articles"][parts[1]][parts[2]] = text
            continue
        if parts[0] == S.REGIONAL:
            node, rest = target(".".join(parts[:2])), parts[2:]
        else:
            node, rest = target(parts[0]), parts[1:]
        if rest[0] == "points":
            node["points"][int(rest[1])]["text"] = text
        elif rest[0] == "scenarios":
            scenario = node["scenarios"][int(rest[1])]
            if len(rest) == 3:
                scenario[rest[2]] = text
            else:
                scenario[rest[2]][int(rest[3])] = text
        else:
            node[rest[0]] = text
    return result


def untranslated_words(text: str, locale: str) -> list[str]:
    """Source-script words left in a value translated into `locale` (only
    for a locale with its own script, e.g. Arabic): the names the model
    copied instead of rendering."""
    from services.i18n.label_translation import LOCALE_SCRIPTS
    if LOCALE_SCRIPTS.get(locale) in (None, "LATIN"):
        return []
    return [word for word in _LATIN_WORD.findall(text or "") if not word.replace("-", "").isupper()]


def translate_output(output: dict, locale: str, *, heartbeat=None) -> dict:
    """The same output with its text rendered into `locale` (translate_texts()).
    `heartbeat` is called before every model call (a generation passes its
    row's, so a long translation isn't taken for abandoned)."""
    translated = translate_texts(_text_paths(output, locale), locale, heartbeat=heartbeat)
    return {**_apply_paths(output, translated), "translation_version": TRANSLATION_VERSION}


def translate_texts(paths: dict[str, str], locale: str, *, heartbeat=None,
                    system_prompt: str | None = None, allow_partial: bool = False) -> dict[str, str]:
    """{path: text} rendered into `locale`, in batches of TRANSLATION_BATCH
    strings (a local model keeps a small JSON object intact far more reliably
    than one large one). Keys the model invents are ignored and a retry asks
    only for the keys still missing. When some are still missing after three
    tries this raises - or, with `allow_partial`, leaves them out (the caller
    keeps the source text for those). `allow_partial` only covers a model
    that answered and kept leaving fields out: when the last attempt failed
    outright (a timeout, an unavailable server, an unreadable reply) this
    raises either way, so the translation stays retryable rather than being
    saved half in the source language. A batch that comes back with names still
    in the source script is asked once more, naming them; a second miss is
    kept. Shared with the Sunday Report (sunday_report.py), which passes its
    own `system_prompt`."""
    system_prompt = system_prompt or TRANSLATION_SYSTEM_PROMPT
    keys = list(paths)
    translated: dict[str, str] = {}
    for start in range(0, len(keys), TRANSLATION_BATCH):
        batch = {key: paths[key] for key in keys[start:start + TRANSLATION_BATCH]}
        pending = dict(batch)
        last = None
        # Whether the last attempt got a usable reply that only left fields out.
        answered = False
        note = ""
        for attempt in (1, 2, 3):
            if heartbeat:
                heartbeat()
            try:
                raw = chat_completion(
                    messages=[
                        {"role": "system", "content": f"{system_prompt}\n\n{language_instruction(locale)}"},
                        {"role": "user", "content": json.dumps(pending, ensure_ascii=False) + note},
                    ],
                    temperature=0.0,
                    max_tokens=config.NEWSPAPER_MAX_OUTPUT_TOKENS,
                    timeout=max(config.LLM_REQUEST_TIMEOUT_SECONDS, config.NEWSPAPER_LLM_TIMEOUT_SECONDS),
                    json_mode=True,
                )
                reply = parse_json_response(raw)
                if not isinstance(reply, dict):
                    raise NewspaperOutputError("translation did not return an object")
                got = {key: value.strip() for key, value in reply.items()
                       if key in pending and isinstance(value, str) and value.strip()}
                leftover = sorted({word for value in got.values() for word in untranslated_words(value, locale)})
                if leftover and not note and attempt < 3:
                    note = ("\n\nYour previous answer left these names in the source script: "
                            + ", ".join(leftover[:30]) + ". Write every one of them in the target language's script.")
                    logger.info("Newspaper translation left %d name(s) untranslated; asking again", len(leftover))
                    continue
                translated.update(got)
                pending = {key: text for key, text in pending.items() if key not in got}
                if not pending:
                    break
                last = NewspaperOutputError(f"translation left out {len(pending)} field(s)")
                answered = True
            except FATAL_LLM_ERRORS:
                raise
            except (JSONParseError, NewspaperOutputError, LLMError) as exc:
                last = exc
                answered = False
        else:
            if not allow_partial or not answered:
                raise NewspaperOutputError(f"translation failed: {last}")
            logger.warning("Translation kept %d field(s) in the source language: %s", len(pending), last)
    return translated


# Translating an edition takes a few model calls - minutes on a local model,
# far longer than a browser keeps a request open - so the page never waits on
# it in a request: a translation runs as a background job per (edition,
# locale), and the page polls. Jobs live in process memory (like the summary
# exports, this relies on one backend process); a finished one is just its
# cached `newspaper_translations` row. `_key_locks` makes sure the background
# job, a PDF export and a generation never translate the same edition twice
# at once: whoever comes second waits and then finds the cached result.
_jobs_lock = threading.Lock()
_translation_jobs: dict[tuple[int, str], dict] = {}
_key_locks: dict[tuple[int, str], threading.Lock] = {}


def _key_lock(edition_id: int, locale: str) -> threading.Lock:
    with _jobs_lock:
        return _key_locks.setdefault((int(edition_id), locale), threading.Lock())


def translation_job_state(edition_id: int, locale: str) -> str | None:
    """`running`, `failed` or None (no job, or it finished and is cached)."""
    with _jobs_lock:
        job = _translation_jobs.get((int(edition_id), locale))
    return job["status"] if job else None


def localized_output(row: dict, locale: str, *, translate_missing: bool) -> tuple[dict | None, dict]:
    """The edition's output in `locale` and the translation's status:
    canonical / not_needed / translated, or - English shown meanwhile -
    running (a background job is on it), failed (its last attempt failed),
    missing (never attempted). With `translate_missing` it translates in this
    thread when needed (status fallback if that fails)."""
    output = row.get("output")
    if not output or locale == config.DEFAULT_LOCALE:
        return output, {"locale": config.DEFAULT_LOCALE, "status": "canonical"}
    # Editions written before summaries were stored get them here, so they
    # are listed - and translated - like a new edition's.
    output = {**output, "articles": _with_summaries(output.get("articles") or {})}
    if not _text_paths(output, locale):
        return output, {"locale": locale, "status": "not_needed"}

    def current(cached):
        return cached and cached.get("translation_version") == TRANSLATION_VERSION

    cached = _load_translation(row["id"], locale)
    if current(cached):
        return cached, {"locale": locale, "status": "translated"}
    if not translate_missing:
        # An older translation still shows its sections while the article
        # list is translated.
        shown = {**cached, "articles": output.get("articles") or {}} if cached else output
        return shown, {"locale": locale, "status": translation_job_state(row["id"], locale) or "missing"}
    with _key_lock(row["id"], locale):
        cached = _load_translation(row["id"], locale)
        if current(cached):
            return cached, {"locale": locale, "status": "translated"}
        try:
            content = translate_output(output, locale)
        except Exception:
            logger.warning("Translating newspaper edition %s to %s failed; showing English.",
                           row["id"], locale, exc_info=True)
            return output, {"locale": config.DEFAULT_LOCALE, "status": "fallback"}
        _save_translation(row["id"], locale, content)
    logger.info("Newspaper edition %s translated to %s", row["id"], locale)
    return content, {"locale": locale, "status": "translated"}


def _run_translation(row: dict, locale: str) -> None:
    key = (int(row["id"]), locale)
    token = set_job_id(f"newspaper-{row['id']}-{locale}")
    ok = False
    try:
        _output, translation = localized_output(row, locale, translate_missing=True)
        ok = translation["status"] in ("translated", "not_needed", "canonical")
    except Exception:
        logger.warning("Newspaper translation job %s/%s failed", row["id"], locale, exc_info=True)
    finally:
        with _jobs_lock:
            if ok:
                _translation_jobs.pop(key, None)
            else:
                _translation_jobs[key] = {"status": "failed", "finished_at": datetime.now(timezone.utc)}
        reset_job_id(token)


def start_translation(row: dict, locale: str) -> str:
    """Starts translating a saved edition into `locale` in the background,
    unless a job for it is already running. Returns `running`."""
    key = (int(row["id"]), locale)
    with _jobs_lock:
        job = _translation_jobs.get(key)
        if job and job["status"] == "running":
            return "running"
        _translation_jobs[key] = {"status": "running", "started_at": datetime.now(timezone.utc)}
    _spawn(lambda: _run_translation(row, locale), name=f"newspaper-{row['id']}-{locale}")
    return "running"


def translate_edition(project_id: int, edition_id: int, locale: str, *, start: bool = True) -> dict | None:
    """A saved edition's translation into `locale`: the output once it is
    cached, else its job's status (`running`/`failed`/`missing`), starting
    the job first when `start` (a failed one is retried). Never waits on the
    model."""
    row = _fetch_edition(project_id, edition_id)
    if not row or row["status"] != "success":
        return None
    output, translation = localized_output(row, locale, translate_missing=False)
    if start and translation["status"] in ("missing", "failed"):
        translation = {"locale": locale, "status": start_translation(row, locale)}
    if translation["status"] in ("running", "failed", "missing"):
        output = None
    return {"edition_id": row["id"], "output": output, "translation": translation}


# --- read side ------------------------------------------------------------------------


def public_generation(row: dict | None) -> dict | None:
    if not row:
        return None
    return {
        "id": row["id"],
        "status": row["status"],
        "stage": row.get("stage"),
        "edition_date": P._iso(row.get("edition_date")),
        "period": row.get("period") or "day",
        "trigger": row.get("trigger"),
        "started_at": P._iso(row.get("started_at")),
        "heartbeat_at": P._iso(row.get("heartbeat_at")),
        "finished_at": P._iso(row.get("finished_at")),
        "progress": row.get("progress") if row.get("status") == "running" else None,
        "error_code": row.get("error_code"),
        "error": row.get("error"),
    }


def _with_summaries(articles: dict) -> dict:
    """The edition's article index with every article's summary - editions
    written before summaries were stored in it get the article's current
    one."""
    missing = [int(key) for key, item in articles.items() if "summary" not in (item or {})]
    if not missing:
        return articles
    try:
        rows = db.fetch_all("select id, summary from public.articles where id = any(%s)", (missing,)) or []
    except Exception:
        logger.warning("Could not read summaries for a newspaper edition's articles", exc_info=True)
        return articles
    found = {int(r["id"]): P._clean(r.get("summary"), ARTICLE_SUMMARY_MAX_CHARS) or None for r in rows}
    return {key: ({**item, "summary": found.get(int(key))} if int(key) in found else item)
            for key, item in articles.items()}


# Strongest first; a disputed citation always wins (see point_certainty()).
_CERTAINTY_ORDER = ("confirmed", "likely", "unverified")


def _with_certainty(project_id, articles: dict) -> dict:
    """The article index with each article's current certainty label
    (services/articles/certainty.py, read at view time so it follows the
    project's latest recompute; None when it has none)."""
    if not articles or project_id is None:
        return articles
    from services.articles.certainty import certainty_by_article
    try:
        levels = certainty_by_article(int(project_id), [int(key) for key in articles])
    except Exception:
        logger.warning("Could not read certainty for a newspaper edition's articles", exc_info=True)
        return articles
    return {key: {**(item or {}), "certainty": (levels.get(int(key)) or {}).get("level")}
            for key, item in articles.items()}


def point_certainty(evidence_ids, articles: dict) -> str | None:
    """A news point's certainty from the articles it cites: disputed when
    any of them is disputed, else the strongest checkable label among them
    (one confirmed report backs the point), not_checkable when every label
    is not_checkable, None when none of them has one. The dashboard's
    lib/newspaper.js pointCertainty() is the same rule."""
    levels = [((articles or {}).get(str(i)) or {}).get("certainty") for i in evidence_ids or []]
    levels = [level for level in levels if level]
    if not levels:
        return None
    if "disputed" in levels:
        return "disputed"
    for level in _CERTAINTY_ORDER:
        if level in levels:
            return level
    return "not_checkable" if "not_checkable" in levels else None


def public_edition(row: dict, output: dict | None, translation: dict) -> dict:
    provenance = row.get("input_provenance") or {}
    validation = row.get("validation") or {}
    return {
        "id": row["id"],
        "edition_date": P._iso(row.get("edition_date")),
        "period": _row_period(row).kind,
        "edition_end": _row_period(row).end.isoformat(),
        "generated_at": P._iso(row.get("finished_at")),
        "requested_at": P._iso(row.get("created_at")),
        "trigger": row.get("trigger"),
        "nation": row.get("nation"),
        "coverage": provenance.get("coverage"),
        "sections": (output or {}).get("sections") or {},
        # In the locale when translated (title and summary only).
        "articles": _with_certainty(row.get("project_id"),
                                    _with_summaries((output or row.get("output") or {}).get("articles") or {})),
        "validation": {
            key: {k: v for k, v in (value or {}).items() if k in ("model_called", "dropped_points",
                                                                  "dropped_scenarios", "dropped_ids", "error")}
            for key, value in (validation.get("sections") or {}).items()
        },
        "provider": row.get("provider"),
        "model": row.get("model"),
        "prompt_version": row.get("prompt_version"),
        "translation": translation,
    }


def freshness(row: dict, project_id: int, period) -> dict:
    """Whether a saved edition still matches its period: the same articles
    and summaries, the same focus nation, the same settings."""
    day = _period(period)
    reasons = []
    nation = _nation_snapshot(get_nation(project_id))
    if (row.get("nation") or None) != nation:
        reasons.append("nation_changed")
    rows = period_rows(project_id, day)
    incidents = fetch_incidents(project_id, [r["id"] for r in rows])
    if _input_fingerprint(day, nation, rows, incidents) != row.get("input_fingerprint") \
            and "nation_changed" not in reasons:
        reasons.append("evidence_changed")
    if settings_fingerprint() != row.get("settings_fingerprint"):
        reasons.append("settings_changed")
    return {"stale": bool(reasons), "reasons": reasons}


def get_newspaper_view(project: dict, *, period, locale: str) -> dict:
    """The period's latest successful edition (in `locale` when a translation
    is cached - never translating here), its freshness, any generation in
    flight, a failure newer than that edition, and the focus nation."""
    day = _period(period)
    project_id = int(project["id"])
    _expire_abandoned(project_id, day)
    latest = _fetch_latest(project_id, day, "success")
    running = _fetch_running(project_id, day)
    failed = _fetch_latest(project_id, day, "failed")
    if failed and latest and failed["id"] < latest["id"]:
        failed = None
    edition, fresh = None, None
    if latest:
        output, translation = localized_output(latest, locale, translate_missing=False)
        edition = public_edition(latest, output, translation)
        fresh = freshness(latest, project_id, day)
    return {
        "period": day.kind,
        "edition_date": day.start.isoformat(),
        "edition_end": day.end.isoformat(),
        "default_date": default_period(day.kind).start.isoformat(),
        "today": today().isoformat(),
        "locale": locale,
        "nation": get_nation(project_id),
        "edition": edition,
        "freshness": fresh,
        "generation": public_generation(running),
        "last_failure": public_generation(failed),
    }


def get_generation(project_id: int, generation_id: int) -> dict | None:
    row = _fetch_edition(project_id, generation_id)
    if row and row["status"] == "running":
        _expire_abandoned(project_id, _row_period(row))
        row = _fetch_edition(project_id, generation_id)
    return public_generation(row)


def list_editions(project_id: int, limit: int = 60, period: str | None = None) -> list[dict]:
    """The days (or weeks, by `period`) that have a saved edition, newest
    first - the page's "earlier editions" list."""
    rows = db.fetch_all(
        """
        select distinct on (edition_date, period) id, edition_date, period, finished_at,
               input_provenance -> 'coverage' ->> 'day_articles' as articles
        from public.newspaper_editions
        where project_id = %s and status = 'success' and (%s::text is null or period = %s::text)
        order by edition_date desc, period, id desc
        limit %s
        """,
        (int(project_id), period, period, max(1, min(int(limit), 365))),
    ) or []
    return [{"id": r["id"], "edition_date": P._iso(r["edition_date"]), "period": r.get("period") or "day",
             "generated_at": P._iso(r["finished_at"]),
             "articles": int(r["articles"]) if str(r.get("articles") or "").isdigit() else None}
            for r in rows]


def edition_exists(project_id: int, edition_id: int) -> bool:
    row = db.fetch_one(
        "select 1 as found from public.newspaper_editions where project_id = %s and id = %s and status = 'success'",
        (int(project_id), int(edition_id)),
    )
    return bool(row)


def edition_for_export(project: dict, edition_id: int, locale: str) -> dict:
    """A saved edition in `locale` for the PDF (translating it when the
    translation isn't cached yet). Raises NewspaperError when it isn't one of
    this project's successful editions."""
    row = _fetch_edition(int(project["id"]), int(edition_id))
    if not row or row["status"] != "success":
        raise NewspaperError("Newspaper edition not found for this project.")
    output, translation = localized_output(row, locale, translate_missing=True)
    return public_edition(row, output, translation)
