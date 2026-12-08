"""The Sunday Report: a weekly analysis per project, read from a
Monday-Sunday week's daily newspaper editions (services/reports/
newspaper.py) and the week's analyzed articles. The week is the newspaper's
own (newspaper.Period("week", monday), REPORT_TIMEZONE); the scheduled
report runs Monday 18:00 for the previous week. Missing daily editions are
written first (newspaper.ensure_edition) for every day that has ended; an
edition that still can't be written is listed as missing, never hidden.

Six sections:
  1. summary      - the week as a whole: headline, summary, up to 5 cited
                    points (one call over the editions' written sections).
  2. changes      - the 3-5 developments that changed the situation most,
                    picked by the model only from CANDIDATES built in code
                    (the week's incidents ranked by outlets, articles and
                    casualties, and the editions' headlines), each cited.
  3. indicators   - numbers counted in code, never written by the model
                    (sunday_indicators.py): the dollar in Lebanese pounds,
                    gold, Brent, Lebanon's pump prices - read from the
                    articles' figures - and per country/strait the articles,
                    strike and violent-event reports, incidents and the
                    killed/injured they add up to; each market value against
                    the previous week's report.
  4. scenario_review - every daily edition's three scenarios judged against
                    the articles published after it, up to the week's end
                    (one call per edition): happened / partly /
                    did_not_happen / not_yet (window still open, nothing yet)
                    / cannot_tell. A positive verdict must cite an article it
                    was shown; not_yet becomes did_not_happen once the window
                    has closed. Scenarios last week's report left `not_yet`
                    are carried over and judged again.
  5. calendar     - announced events after the cutoff (the week's end, or
                    yesterday while the week is running): one call over the
                    week's articles that look ahead most - a future event
                    date, or weighted wording like "scheduled for", "next
                    week", "من المقرر" (sunday_calendar.py). Relative timing
                    ("tomorrow", "within 48 hours") is read in code against
                    the citing article's date, and a citation must share
                    words with the event when the two are in the same script.
  6. misses       - derived from section 4, no call: every scenario that
                    did not happen and every strongly supported one that only
                    partly happened, plus a scorecard per scenario kind.

The job shape is the newspaper's: never generated on page load, an explicit
POST runs a daemon thread whose state is its `sunday_reports` row
(status/stage/heartbeat/progress; a ticker heartbeats it every minute, so a
row quiet for SUNDAY_REPORT_STALE_MINUTES belonged to a dead process), a
failed regeneration is its own row. A failed section is `failed` on its own;
only FATAL_LLM_ERRORS fail the report. Canonical English, translated per
locale into `sunday_report_translations` by a background job.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone

from psycopg.types.json import Jsonb

import config
import db
from analysis import labels
from analysis.figure_counts import fold
from analysis.json_utils import JSONParseError, parse_json_response
from core.logging import reset_job_id, set_job_id
from llm_client import LLMError, chat_completion
from prompt_loader import load_prompt
from services.reports import newspaper as N
from services.reports import newspaper_sections as S
from services.reports import predictions as P
from services.reports import sunday_calendar as CAL
from services.reports import sunday_indicators as IND
from services.reports.newspaper import Period
from services.reports.prediction_themes import FATAL_LLM_ERRORS

logger = logging.getLogger(__name__)

SUMMARY_SYSTEM_PROMPT = load_prompt("sunday_report_summary_system_prompt.txt")
CHANGES_SYSTEM_PROMPT = load_prompt("sunday_report_changes_system_prompt.txt")
JUDGE_SYSTEM_PROMPT = load_prompt("sunday_report_judge_system_prompt.txt")
CALENDAR_SYSTEM_PROMPT = load_prompt("sunday_report_calendar_system_prompt.txt")
CALENDAR_CHECK_SYSTEM_PROMPT = load_prompt("sunday_report_calendar_check_system_prompt.txt")
TRANSLATION_SYSTEM_PROMPT = load_prompt("sunday_report_translation_system_prompt.txt")

PROMPT_VERSION = "sunday-report-v3"  # 2: calendar cutoff, weighted candidates, timing and citation checks
# 3: calendar status, carried-over events and the check back
SCHEMA_VERSION = 3  # 2: the wider market indicators; 3: calendar status/outlets/names/check_back
TRANSLATION_VERSION = 2  # 2: calendar condition, check back and canonical names

STATUSES = ("written", "no_coverage", "failed")
VERDICTS = ("happened", "partly", "did_not_happen", "not_yet", "cannot_tell")
_VERDICT_ALIASES = {
    "happening": "happened", "occurred": "happened", "yes": "happened", "partial": "partly",
    "partially": "partly", "partially_happened": "partly", "did_not": "did_not_happen", "no": "did_not_happen",
    "not_happened": "did_not_happen", "didnt_happen": "did_not_happen", "too_early": "not_yet",
    "pending": "not_yet", "open": "not_yet", "unclear": "cannot_tell", "unknown": "cannot_tell",
}
SIGNIFICANCE = ("high", "medium")
CALENDAR_KINDS = labels.UPCOMING_KINDS
# How firm an announced event is. A later article's postponement or
# cancellation replaces the original announcement's status.
CALENDAR_STATUSES = ("scheduled", "expected", "threatened", "conditional", "postponed", "cancelled")
_CALENDAR_STATUS_ALIASES = {
    "planned": "scheduled", "announced": "scheduled", "confirmed": "scheduled", "set": "scheduled",
    "likely": "expected", "possible": "expected", "anticipated": "expected", "proposed": "expected",
    "threat": "threatened", "warned": "threatened", "ultimatum": "threatened",
    "conditioned": "conditional", "if": "conditional", "depends": "conditional",
    "delayed": "postponed", "deferred": "postponed", "rescheduled": "postponed",
    "canceled": "cancelled", "called_off": "cancelled", "scrapped": "cancelled",
}
# Did last week's calendar event take place?
CHECK_VERDICTS = ("happened", "postponed", "cancelled", "did_not_happen", "cannot_tell")
_CHECK_VERDICT_ALIASES = {
    "occurred": "happened", "took_place": "happened", "held": "happened", "yes": "happened",
    "delayed": "postponed", "deferred": "postponed", "canceled": "cancelled", "called_off": "cancelled",
    "no": "did_not_happen", "not_held": "did_not_happen", "did_not": "did_not_happen",
    "unclear": "cannot_tell", "unknown": "cannot_tell",
}
SCENARIO_KINDS = N.SCENARIO_KINDS
HEARTBEAT_SECONDS = 60

MAX_SUMMARY_POINTS = 5
MAX_CHANGES = 5
MAX_CANDIDATES = 40
MAX_INCIDENT_CANDIDATES = 12
MAX_CANDIDATE_IDS = 8
MAX_CALENDAR_EVENTS = 12
MAX_CALENDAR_REPLY_EVENTS = 20  # the model may list more; code merges, ranks and keeps MAX_CALENDAR_EVENTS
MAX_CHECK_BACK = 12
CHECK_ARTICLES_PER_EVENT = 5
PLACE_MIN_CONFIDENCE = 0.6
MAX_EVIDENCE_IDS = 8
JUDGE_SUMMARY_CHARS = 400
CALENDAR_SUMMARY_CHARS = 500
CALENDAR_SNIPPETS = 2  # body sentences with a forward-looking cue, per article
TEXT_LIMITS = {
    "headline": 200, "summary": 3000, "point": 600, "title": 200, "what_changed": 900,
    "why_it_matters": 700, "explanation": 600, "date_text": 80, "actor": 160, "where": 160,
    "condition": 300,
}

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INLINE_CITATION = re.compile(r"\s*\[(?:E)?\d+(?:\s*,\s*(?:E)?\d+)*\]", re.IGNORECASE)
_WORD = re.compile(r"\w{4,}", re.UNICODE)
_STOPWORDS = frozenset("""
    about after again also around before being between could continue continues during expected from further
    have into likely more report reported reports said says such than that their there these they this those
    under until week weeks will with within would scenario situation lebanon lebanese
""".split())
# Words that say what kind of calendar entry it is, not which one: sharing
# only these with an article doesn't make it support the event.
_CALENDAR_GENERIC = frozenset("""
    session sessions meeting meetings visit visits talks hearing hearings summit summits speech speeches
    deadline election elections protest protests scheduled planned expected announced upcoming hold held next
    official officials government
    جلسه اجتماع زياره محادثات قمه انتخابات موعد المقرر المرتقب
""".split())
_LATIN = re.compile(r"[a-z]")
_ARABIC = re.compile(r"[\u0600-\u06ff]")


class SundayReportError(ValueError):
    """A bad request (week) - a 400, not a failed job."""


class SundayReportOutputError(ValueError):
    pass


# --- weeks ---------------------------------------------------------------------------


def parse_week(value, now: datetime | None = None) -> Period:
    """Any day -> its Monday-Sunday week; unset = the last complete week."""
    try:
        return N.parse_period("week", value, now)
    except N.NewspaperError as exc:
        raise SundayReportError(str(exc)) from None


def default_week(now: datetime | None = None) -> Period:
    return N.default_period("week", now)


def week_days(week: Period) -> list[date]:
    return [week.start + timedelta(days=i) for i in range(7)]


# --- inputs ---------------------------------------------------------------------------


def fetch_week_editions(project_id: int, week: Period) -> dict[date, dict]:
    """day -> that day's latest successful daily edition."""
    rows = db.fetch_all(
        f"""
        select distinct on (edition_date) {N._COLUMNS}
        from public.newspaper_editions
        where project_id = %s and period = 'day' and status = 'success' and edition_date between %s and %s
        order by edition_date, id desc
        """,
        (int(project_id), week.start, week.end),
    ) or []
    out = {}
    for row in rows:
        day = row["edition_date"]
        if isinstance(day, str):
            day = date.fromisoformat(day[:10])
        out[day] = row
    return out


def day_statuses(week: Period, editions: dict[date, dict], today: date) -> list[dict]:
    """Each day of the week: `present` (an edition), `missing` (the day has
    ended, no edition) or `not_complete` (today or later)."""
    out = []
    for day in week_days(week):
        row = editions.get(day)
        coverage = ((row or {}).get("input_provenance") or {}).get("coverage") or {}
        out.append({
            "date": day.isoformat(),
            "status": "present" if row else ("missing" if day < today else "not_complete"),
            "edition_id": row["id"] if row else None,
            "generated_at": P._iso(row.get("finished_at")) if row else None,
            "articles": coverage.get("day_articles") if row else None,
        })
    return out


def missing_days(project_id: int, week: Period, today: date) -> list[date]:
    """The week's days that have ended without a daily edition."""
    editions = fetch_week_editions(project_id, week)
    return [day for day in week_days(week) if day < today and day not in editions]


def fill_missing_editions(project: dict, week: Period, *, today: date, progress=None) -> list[str]:
    """Writes every ended day of the week that has no daily edition
    (newspaper.ensure_edition, in this thread). Returns the days that still
    have none."""
    missing = missing_days(int(project["id"]), week, today)
    failed = []
    for done, day in enumerate(missing):
        if progress:
            progress(done, len(missing))
        try:
            if not N.ensure_edition(project, Period("day", day), config.DEFAULT_LOCALE):
                failed.append(day.isoformat())
        except FATAL_LLM_ERRORS:
            raise
        except Exception:
            logger.warning("Writing the %s edition for the Sunday Report failed", day, exc_info=True)
            failed.append(day.isoformat())
    if progress and missing:
        progress(len(missing), len(missing))
    return failed


def usable_rows_between(project_id: int, start: date, end: date) -> list[dict]:
    """The project's successfully analyzed articles with a summary whose
    date (REPORT_TIMEZONE) falls in [start, end]."""
    from services.intelligence.intelligence import _fetch_project_rows
    usable, _ = P.usable_rows(_fetch_project_rows(int(project_id)) or [])
    out = []
    for row in usable:
        day = N._row_day(row)
        if day is not None and start <= day <= end:
            out.append(row)
    return out


def _fetch_report(where: str, params: tuple) -> dict | None:
    return db.fetch_one(f"select {_COLUMNS} from public.sunday_reports where {where} order by id desc limit 1", params)


def _fetch_latest(project_id: int, week: Period, status: str) -> dict | None:
    return _fetch_report("project_id = %s and week_start = %s and status = %s", (int(project_id), week.start, status))


def _fetch_running(project_id: int, week: Period) -> dict | None:
    return _fetch_latest(project_id, week, "running")


def _fetch_by_id(project_id: int, report_id: int) -> dict | None:
    return _fetch_report("project_id = %s and id = %s", (int(project_id), int(report_id)))


def previous_report(project_id: int, week: Period) -> dict | None:
    """Last week's latest successful report (its market values and open
    scenarios carry over)."""
    try:
        return _fetch_latest(project_id, Period("week", week.start - timedelta(days=7)), "success")
    except Exception:
        logger.warning("Reading the previous Sunday Report failed", exc_info=True)
        return None


def _day_of(row: dict) -> date | None:
    return N._row_day(row)


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(fold(text or ""))} - _STOPWORDS


def _row_text(row: dict) -> str:
    return f"{row.get('title') or ''} {P._summary_text(row)}"


def _article_entry(row: dict) -> dict:
    day = _day_of(row)
    published = P._published_date(row) or day
    return {
        "id": int(row["id"]),
        "title": P._clean(row.get("title"), 300) or None,
        "summary": P._clean(P._summary_text(row), N.ARTICLE_SUMMARY_MAX_CHARS) or None,
        "published": published.isoformat() if published else None,
        "source": P._document_ref(row)["label"],
    }


def _edition_written(output: dict) -> str:
    """An edition's written sections (headline, summary, points with the ids
    they cite) as the newspaper's own impact/scenario calls see them."""
    nation = output.get("nation") or {}
    nation_name = nation.get("name_en") or nation.get("name_ar")
    sections = N._written_sections(output, nation_name)
    sections.append(("Effect on Lebanon", (output.get("sections") or {}).get(S.IMPACT)))
    return N._render_written(sections)


def _clip_lines(text: str, limit: int) -> str:
    """At most `limit` characters, cut at a line boundary."""
    if len(text) <= limit:
        return text
    kept, used = [], 0
    for line in text.splitlines():
        if used + len(line) + 1 > limit:
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join(kept) + "\n(... rest of this edition left out for length)"


def render_week(week: Period, editions: dict[date, dict], budget_tokens: int) -> str:
    """The WEEK block: each day's edition, every day an equal share of the
    budget (chars/4)."""
    per_day = max(400, (budget_tokens * 4) // 7)
    blocks = []
    for day in week_days(week):
        row = editions.get(day)
        heading = f"### {day.strftime('%A')} {day.isoformat()}"
        written = _edition_written(row.get("output") or {}) if row else ""
        blocks.append(f"{heading}\n{_clip_lines(written, per_day) if written else '(no edition for this day)'}")
    return "<<<WEEK\n" + "\n\n".join(blocks) + "\nWEEK>>>"


def _edition_ids(editions: dict[date, dict]) -> set[int]:
    ids = set()
    for row in editions.values():
        for key in ((row.get("output") or {}).get("articles") or {}):
            if str(key).isdigit():
                ids.add(int(key))
    return ids


# --- candidates for "what changed" ---------------------------------------------------


def _incident_score(incident: dict) -> float:
    killed = 0
    for figure in incident.get("figures") or []:
        if figure.get("label") and "kill" in str(figure.get("label")).lower():
            killed = 1
    return 2 * int(incident.get("independent_sources") or 0) + int(incident.get("article_count") or 0) + 3 * killed


def build_candidates(project_id: int, rows: list[dict], editions: dict[date, dict]) -> list[dict]:
    """[{id: "C1", kind: incident|headline, text, ids}]: the week's incidents
    (busiest first) then each edition's section headlines."""
    by_incident: dict[str, dict] = {}
    for article_id, incident in N.fetch_incidents(project_id, [row["id"] for row in rows]).items():
        entry = by_incident.setdefault(incident["key"], {"incident": incident, "ids": []})
        entry["ids"].append(int(article_id))
    incidents = sorted(by_incident.values(), key=lambda e: (_incident_score(e["incident"]), len(e["ids"])),
                       reverse=True)[:MAX_INCIDENT_CANDIDATES]
    candidates = []
    for entry in incidents:
        incident = entry["incident"]
        parts = [f"incident: {incident.get('title') or 'untitled'}"]
        if incident.get("place"):
            parts.append(f"place: {incident['place']}")
        if incident.get("event_date_start"):
            end = incident.get("event_date_end")
            parts.append(f"event date: {incident['event_date_start']}"
                         + (f" to {end}" if end and end != incident["event_date_start"] else ""))
        parts.append(f"{incident.get('article_count') or len(entry['ids'])} article(s) from "
                     f"{incident.get('independent_sources') or 1} independent outlet(s)")
        for figure in incident.get("figures") or []:
            parts.append(f"{figure.get('label')}: {' / '.join(figure.get('values') or [])}"
                         + (f" ({figure['status']})" if figure.get("status") else ""))
        candidates.append({"kind": "incident", "text": P._clean("; ".join(parts), 600),
                           "ids": sorted(entry["ids"])[:MAX_CANDIDATE_IDS], "key": incident["key"]})
    for day in sorted(editions):
        output = editions[day].get("output") or {}
        nation = output.get("nation") or {}
        written = N._written_sections(output, nation.get("name_en") or nation.get("name_ar"))
        written.append(("Effect on Lebanon", (output.get("sections") or {}).get(S.IMPACT)))
        for title, section in written:
            if not section or section.get("status") != "written":
                continue
            line = section.get("headline") or next((p.get("text") for p in section.get("points") or []), None)
            ids = []
            for point in section.get("points") or []:
                for i in point.get("evidence_ids") or []:
                    if int(i) not in ids:
                        ids.append(int(i))
            if line and ids:
                candidates.append({"kind": "headline", "text": P._clean(f"{day.isoformat()} - {title}: {line}", 400),
                                   "ids": ids[:MAX_CANDIDATE_IDS]})
    candidates = candidates[:MAX_CANDIDATES]
    for index, candidate in enumerate(candidates, start=1):
        candidate["id"] = f"C{index}"
    return candidates


def render_candidates(candidates: list[dict]) -> str:
    lines = [f"{c['id']} [{c['kind']}] {c['text']} | articles: {', '.join(f'E{i}' for i in c['ids'])}"
             for c in candidates]
    return "<<<CANDIDATES\n" + "\n".join(lines) + "\nCANDIDATES>>>"


# --- scenarios to judge --------------------------------------------------------------


def _iso_day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def judge_jobs(week: Period, editions: dict[date, dict], previous: dict | None) -> list[dict]:
    """One job per edition with written scenarios (this week's, then last
    week's left `not_yet`): {edition_id, edition_date, window_start,
    window_end, carried, outlook, scenarios: [{kind, title, narrative,
    likelihood, triggers, indicators}]}."""
    jobs = []
    for day in sorted(editions):
        row = editions[day]
        section = ((row.get("output") or {}).get("sections") or {}).get(S.SCENARIOS) or {}
        if section.get("status") != "written" or not section.get("scenarios"):
            continue
        jobs.append({
            "edition_id": int(row["id"]),
            "edition_date": day.isoformat(),
            "window_start": section.get("window_start") or (day + timedelta(days=1)).isoformat(),
            "window_end": section.get("window_end") or (day + timedelta(days=config.NEWSPAPER_SCENARIO_DAYS)).isoformat(),
            "carried": False,
            "outlook": section.get("outlook"),
            "scenarios": [{key: scenario.get(key) for key in ("kind", "title", "narrative", "likelihood",
                                                               "triggers", "indicators")}
                          for scenario in section["scenarios"] if scenario.get("kind") in SCENARIO_KINDS],
        })
    carried = []
    review = (((previous or {}).get("output") or {}).get("scenario_review") or {})
    # What the previous report judged up to: its own week's end, or - written
    # while that week was still running - the day before it was written. A
    # window ending after that was still open there, even one that ended
    # inside last week, so it is judged again here rather than dropped.
    judged_to = _iso_day(review.get("cutoff")) or week.start - timedelta(days=1)
    for item in review.get("items") or []:
        open_ones = [s for s in item.get("scenarios") or [] if s.get("verdict") == "not_yet"]
        end = _iso_day(item.get("window_end"))
        if not open_ones or end is None or end <= judged_to:
            continue
        carried.append({
            **{key: item.get(key) for key in ("edition_id", "edition_date", "window_start", "window_end", "outlook")},
            "carried": True,
            "scenarios": [{key: s.get(key) for key in ("kind", "title", "narrative", "likelihood", "triggers",
                                                        "indicators")} for s in open_ones],
        })
    return carried + jobs


def judge_window(job: dict, cutoff: date) -> tuple[date | None, date | None, bool]:
    """(first day, last day to read, whether the window has closed)."""
    start, end = _iso_day(job["window_start"]), _iso_day(job["window_end"])
    if start is None or end is None:
        return None, None, False
    return start, min(end, cutoff), end <= cutoff


def judge_articles(job: dict, rows: list[dict], cutoff: date) -> list[dict]:
    """The articles in the scenarios' window (up to the cutoff) that bear on
    them - shared content words, best match first - topped up with the most
    recent ones so the model sees the window's general picture."""
    start, last, _closed = judge_window(job, cutoff)
    if start is None or last is None or start > last:
        return []
    window = [row for row in rows if (day := _day_of(row)) is not None and start <= day <= last]
    limit = config.SUNDAY_REPORT_JUDGE_MAX_ARTICLES
    words = set()
    for scenario in job["scenarios"]:
        words |= _words(" ".join(str(scenario.get(k) or "") for k in ("title", "narrative")))
        for key in ("triggers", "indicators"):
            words |= _words(" ".join(str(v) for v in scenario.get(key) or []))
    scored = []
    for row in window:
        score = len(words & _words(_row_text(row)))
        scored.append((score, (_day_of(row) or date.min).isoformat(), int(row["id"]), row))
    relevant = sorted((s for s in scored if s[0] >= 2), key=lambda s: (s[0], s[1], s[2]), reverse=True)[:limit]
    chosen = {s[2] for s in relevant}
    recent = sorted((s for s in scored if s[2] not in chosen), key=lambda s: (s[1], s[2]), reverse=True)
    room = max(0, min(limit - len(relevant), limit // 2))
    picked = [s[3] for s in relevant] + [s[3] for s in recent[:room]]
    return sorted(picked, key=lambda r: ((_day_of(r) or date.min).isoformat(), int(r["id"])))


def _render_article(row: dict, summary_chars: int) -> str:
    day = _day_of(row)
    lines = [f"[E{int(row['id'])}] {day.isoformat() if day else 'undated'} - {P._clean(row.get('title'), 300)}",
             P._clean(P._summary_text(row), summary_chars)]
    return "\n".join(line for line in lines if line)


def _render_calendar_article(row: dict) -> str:
    """An article for the calendar call: title and summary, its reported
    event, what structured extraction says is still to come, and the body
    sentences that announce something (row["calendar_snippets"])."""
    lines = [_render_article(row, CALENDAR_SUMMARY_CHARS)]
    event = _insight_part(row, "event")
    if isinstance(event, dict) and event.get("what"):
        when = f" (event date {event['event_date']})" if event.get("event_date") else ""
        lines.append(f"Event: {P._clean(event['what'], 300)}{when}")
    for item in _upcoming(row):
        when = " / ".join(filter(None, (item.get("date"), item.get("date_text"))))
        who = f" - {P._clean(item['actor'], 120)}" if item.get("actor") else ""
        lines.append(f"Upcoming ({item.get('kind') or 'other'}, {when}): {P._clean(item['what'], 300)}{who}")
    for sentence in row.get("calendar_snippets") or []:
        lines.append(f"From the article: {sentence}")
    return "\n".join(lines)


def judge_prompt(job: dict, articles: list[dict], cutoff: date, closed: bool) -> str:
    scenarios = []
    for scenario in job["scenarios"]:
        lines = [f"- kind: {scenario['kind']}", f"  title: {P._clean(scenario.get('title'), 200)}",
                 f"  narrative: {P._clean(scenario.get('narrative'), 900)}"]
        for key in ("triggers", "indicators"):
            if scenario.get(key):
                lines.append(f"  {key}: " + "; ".join(P._clean(v, 200) for v in scenario[key]))
        scenarios.append("\n".join(lines))
    body = "\n\n".join(_render_article(row, JUDGE_SUMMARY_CHARS) for row in articles) or "(no articles)"
    return "\n\n".join([
        f"Edition date: {job['edition_date']}. Forecast window: {job['window_start']} to {job['window_end']}. "
        f"Cutoff: {cutoff.isoformat()} - the articles below were published from the window's start up to the cutoff. "
        + ("The window has closed." if closed else "The window has NOT closed yet."),
        "<<<SCENARIOS\n" + "\n".join(scenarios) + "\nSCENARIOS>>>",
        "<<<ARTICLES\n" + body + "\nARTICLES>>>",
        "Return the JSON object now.",
    ])


# --- calendar candidates -------------------------------------------------------------


def _insight_part(row: dict, key: str):
    insight = row.get("insight_json") if isinstance(row.get("insight_json"), dict) else {}
    return insight.get(key)


def _upcoming(row: dict) -> list[dict]:
    """Structured extraction's `upcoming` items (none for an article analyzed
    before the field existed)."""
    items = _insight_part(row, "upcoming")
    return [item for item in items if isinstance(item, dict) and item.get("what")] if isinstance(items, list) else []


def _calendar_text(row: dict) -> str:
    """What the calendar call is shown of an article, as one string."""
    event = _insight_part(row, "event")
    parts = [_row_text(row), (event.get("what") or "") if isinstance(event, dict) else ""]
    parts += [f"{item['what']} {item.get('actor') or ''}" for item in _upcoming(row)]
    parts += row.get("calendar_snippets") or []
    return " ".join(part for part in parts if part)


def _still_to_come(item: dict, cutoff: date) -> bool:
    """An `upcoming` item that isn't past by the cutoff: a stated day after
    it, a stated month not before it, or relative timing (read against the
    article's date at validation)."""
    stated = str(item.get("date") or "")
    if len(stated) == 10:
        day = _iso_day(stated)
        return day is not None and day > cutoff
    if len(stated) == 7:
        return stated >= cutoff.isoformat()[:7]
    return bool(item.get("date_text"))


def calendar_articles(rows: list[dict], cutoff: date) -> list[dict]:
    """The week's articles that look ahead the most: scored by their
    forward-looking wording (sunday_calendar.cue_score), with a large bonus
    when structured extraction says they are about something still to come -
    an `upcoming` item not past by the cutoff, or their event dated after it.
    Best score first, then newest; capped. An article that only says "will"
    or "session" doesn't qualify."""
    scored = []
    for row in rows:
        event = _insight_part(row, "event")
        event_day = _iso_day(event.get("event_date")) if isinstance(event, dict) else None
        score = CAL.cue_score(_calendar_text(row))
        if (event_day and event_day > cutoff) or any(_still_to_come(item, cutoff) for item in _upcoming(row)):
            score += CAL.EXTRACTED_BONUS
        elif score < CAL.MIN_CUE_SCORE:
            continue
        scored.append((score, (_day_of(row) or date.min).isoformat(), int(row["id"]), row))
    scored.sort(key=lambda item: item[:3], reverse=True)
    return [item[3] for item in scored[:config.SUNDAY_REPORT_CALENDAR_MAX_ARTICLES]]


def fetch_article_texts(article_ids: list[int]) -> dict[int, str]:
    """The articles' full text (the report's rows carry only title and
    summary)."""
    if not article_ids:
        return {}
    rows = db.fetch_all("select id, text from public.articles where id = any(%s)", ([int(i) for i in article_ids],))
    return {int(row["id"]): row.get("text") or "" for row in rows or []}


def with_calendar_snippets(rows: list[dict]) -> list[dict]:
    """Copies of the calendar's articles carrying `calendar_snippets`: the
    body sentences that announce something (sunday_calendar.cue_sentences),
    leaving out what the title and summary already say."""
    texts = fetch_article_texts([int(row["id"]) for row in rows])
    return [{**row, "calendar_snippets": CAL.cue_sentences(
        texts.get(int(row["id"])), already_shown=_row_text(row), limit=CALENDAR_SNIPPETS)} for row in rows]


# --- plan ----------------------------------------------------------------------------


def _scope(week: Period) -> str:
    return "sunday_report:" + week.start.isoformat()


def settings_fingerprint() -> str:
    return P._sha(json.dumps({
        "provider": config.LLM_PROVIDER,
        "model": config.LLM_CHAT_MODEL,
        "prompt_version": PROMPT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "budget": config.SUNDAY_REPORT_INPUT_TOKEN_BUDGET,
        "judge_articles": config.SUNDAY_REPORT_JUDGE_MAX_ARTICLES,
        "calendar_articles": config.SUNDAY_REPORT_CALENDAR_MAX_ARTICLES,
    }, sort_keys=True))


def input_fingerprint(week: Period, editions: dict[date, dict], rows: list[dict], previous: dict | None) -> str:
    return P._sha(json.dumps({
        "editions": sorted((day.isoformat(), int(row["id"])) for day, row in editions.items()),
        "rows": P.input_fingerprint(_scope(week), rows),
        "previous": int(previous["id"]) if previous else None,
    }, separators=(",", ":")))


def build_plan(project_id: int, week: Period, *, today: date | None = None) -> dict:
    today = today or N.today()
    editions = fetch_week_editions(project_id, week)
    previous = previous_report(project_id, week)
    jobs = judge_jobs(week, editions, previous)
    # Carried-over scenarios' evidence begins at their window's start: usually
    # last week, but earlier when last week's report was written mid-week and
    # left open a window that began before that week.
    starts = [day for job in jobs if (day := _iso_day(job.get("window_start"))) is not None]
    all_rows = usable_rows_between(project_id, min([week.start - timedelta(days=7), *starts]), week.end)
    rows = [row for row in all_rows if week.contains(_day_of(row))]
    site_countries = S.fetch_event_site_countries([row["id"] for row in rows])
    incidents = IND.fetch_week_incidents(project_id, week.start, week.end)
    cutoff = judge_cutoff(week, today)
    routed = S.route(rows, N.get_nation(project_id), site_countries)
    indicators = {
        "market": IND.attach_previous(IND.market_indicators(rows, _day_of),
                                      (((previous or {}).get("output") or {}).get("indicators") or {}).get("market")),
        "conflict": IND.conflict_indicators(rows, site_countries, incidents),
        "incidents_available": bool(incidents),
        "articles": len(rows),
    }
    return {
        "week": week,
        "today": today,
        "editions": editions,
        "days": day_statuses(week, editions, today),
        "rows": rows,
        "judge_rows": all_rows,
        "previous": previous,
        "indicators": indicators,
        "candidates": build_candidates(project_id, rows, editions),
        "judge_jobs": jobs,
        "calendar_cutoff": cutoff,
        "calendar_articles": with_calendar_snippets(calendar_articles(rows, cutoff)),
        "calendar_carried": carried_events(previous, cutoff),
        "calendar_check": check_back_events(previous, cutoff),
        # Articles about Lebanon or the focus nation: their events rank first.
        "calendar_focus": {int(r["id"]) for r in routed[S.LEBANON_KEY] + routed[S.NATION]},
        "input_fingerprint": input_fingerprint(week, editions, rows, previous),
        "settings_fingerprint": settings_fingerprint(),
    }


# --- validation ----------------------------------------------------------------------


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
    ids, dropped = N._ids(value, allowed)
    return ids[:MAX_EVIDENCE_IDS], dropped


def validate_summary(payload, allowed: set[int]) -> tuple[dict, dict]:
    try:
        section, validation = N.validate_section(payload, allowed, with_security=False)
    except N.NewspaperOutputError as exc:
        raise SundayReportOutputError(str(exc)) from None
    section.pop("security_situation", None)
    section["points"] = section["points"][:MAX_SUMMARY_POINTS]
    return section, validation


def validate_changes(payload, candidates: list[dict], allowed: set[int]) -> tuple[dict, dict]:
    if not isinstance(payload, dict):
        raise SundayReportOutputError("reply is not a JSON object")
    by_id = {c["id"]: c for c in candidates}
    validation = {"dropped_changes": 0, "dropped_ids": 0}
    changes = []
    for raw in payload.get("changes") if isinstance(payload.get("changes"), list) else []:
        if not isinstance(raw, dict):
            validation["dropped_changes"] += 1
            continue
        title, what = _text(raw.get("title"), "title"), _text(raw.get("what_changed"), "what_changed")
        candidate_ids = []
        for value in raw.get("candidate_ids") if isinstance(raw.get("candidate_ids"), list) else []:
            key = str(value).strip().upper()
            key = key if key.startswith("C") else f"C{key}"
            if key in by_id and key not in candidate_ids:
                candidate_ids.append(key)
        ids, dropped = _ids(raw.get("evidence_ids"), allowed)
        validation["dropped_ids"] += dropped
        if not ids:
            # Nothing it cited checks out: the candidates it came from still say it.
            for key in candidate_ids:
                for i in by_id[key]["ids"]:
                    if i not in ids:
                        ids.append(i)
            ids = ids[:3]
        if not title or not what or not candidate_ids or not ids:
            validation["dropped_changes"] += 1
            continue
        significance = str(raw.get("significance") or "").strip().lower()
        changes.append({
            "title": title,
            "what_changed": what,
            "why_it_matters": _text(raw.get("why_it_matters"), "why_it_matters"),
            "significance": significance if significance in SIGNIFICANCE else "medium",
            "candidate_ids": candidate_ids,
            "incident_keys": [by_id[k]["key"] for k in candidate_ids if by_id[k].get("key")],
            "evidence_ids": ids[:MAX_EVIDENCE_IDS],
        })
        if len(changes) >= MAX_CHANGES:
            break
    if not changes:
        raise SundayReportOutputError("reply has no supported change")
    return {"status": "written", "items": changes}, validation


def normalize_verdict(value) -> str:
    key = re.sub(r"[\s\-']+", "_", str(value or "").strip().lower())
    key = _VERDICT_ALIASES.get(key, key)
    return key if key in VERDICTS else ""


def validate_verdicts(payload, kinds: list[str], shown: set[int], closed: bool) -> tuple[dict[str, dict], dict]:
    """kind -> {verdict, explanation, evidence_ids}. A positive verdict
    without a shown citation becomes cannot_tell; not_yet past the window's
    end becomes did_not_happen, and an uncited did_not_happen while it is
    still open becomes not_yet. A kind the reply left out is cannot_tell."""
    if not isinstance(payload, dict):
        raise SundayReportOutputError("reply is not a JSON object")
    validation = {"unsupported": 0, "missing": 0, "dropped_ids": 0}
    out: dict[str, dict] = {}
    for raw in payload.get("verdicts") if isinstance(payload.get("verdicts"), list) else []:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind") or "").strip().lower().replace("-", "_").replace(" ", "_")
        verdict = normalize_verdict(raw.get("verdict"))
        if kind not in kinds or kind in out or not verdict:
            continue
        ids, dropped = _ids(raw.get("evidence_ids"), shown)
        validation["dropped_ids"] += dropped
        if verdict in ("happened", "partly") and not ids:
            verdict = "cannot_tell"
            validation["unsupported"] += 1
        if verdict == "not_yet" and closed:
            verdict = "did_not_happen"
        if verdict == "did_not_happen" and not closed and not ids:
            verdict = "not_yet"
        out[kind] = {"verdict": verdict, "explanation": _text(raw.get("explanation"), "explanation"),
                     "evidence_ids": ids}
    if not out:
        raise SundayReportOutputError("reply has no valid verdict")
    for kind in kinds:
        if kind not in out:
            validation["missing"] += 1
            out[kind] = {"verdict": "cannot_tell", "explanation": None, "evidence_ids": []}
    return out, validation


def _script(folded: str) -> str | None:
    """latin / arabic when one clearly dominates the text, else None."""
    latin, arabic = len(_LATIN.findall(folded)), len(_ARABIC.findall(folded))
    if latin and latin >= 2 * arabic:
        return "latin"
    if arabic and arabic >= 2 * latin:
        return "arabic"
    return None


def _supported_ids(ids: list[int], event_text: str, by_id: dict[int, dict]) -> tuple[list[int], int]:
    """The cited articles that share at least one distinctive word with the
    event (its title, actor and place). Only checkable when the event and the
    article are written in the same script - an English event cited to an
    Arabic article can't be compared word for word, so it is kept."""
    folded_event = fold(event_text)
    words = _words(folded_event) - _CALENDAR_GENERIC
    script = _script(folded_event)
    if not words or script is None:
        return ids, 0
    kept = []
    for article_id in ids:
        article = fold(_calendar_text(by_id[article_id]))
        if _script(article) != script or any(word in article for word in words):
            kept.append(article_id)
    return kept, len(ids) - len(kept)


def normalize_calendar_status(value) -> str:
    """One of CALENDAR_STATUSES; a missing or unknown one is `expected` (the
    less assertive reading)."""
    key = re.sub(r"[\s\-']+", "_", str(value or "").strip().lower())
    key = _CALENDAR_STATUS_ALIASES.get(key, key)
    return key if key in CALENDAR_STATUSES else "expected"


def _event_words(event: dict) -> set[str]:
    return _words(" ".join(filter(None, (event.get("title"), event.get("where"))))) - _CALENDAR_GENERIC


def _timing_key(event: dict) -> str | None:
    if event.get("date"):
        return event["date"]
    return f"text:{fold(event['date_text'])}" if event.get("date_text") else None


def _same_event(a: dict, b: dict) -> bool:
    """Two entries for one event: the same day (or the same timing phrase when
    neither has a day), compatible kinds, and titles that share distinctive
    words - two, or one when the actor is the same."""
    key = _timing_key(a)
    if key is None or key != _timing_key(b):
        return False
    if a.get("kind") != b.get("kind") and "other" not in (a.get("kind"), b.get("kind")):
        return False
    words_a, words_b = _event_words(a), _event_words(b)
    shared = words_a & words_b
    if len(shared) >= 2:
        return True
    actor_a = a.get("actor_key") or fold(a.get("actor") or "")
    actor_b = b.get("actor_key") or fold(b.get("actor") or "")
    return bool(shared) and bool(actor_a) and actor_a == actor_b


def _merge(kept: dict, other: dict, newest) -> dict:
    """One entry from two. What the most recent citing article says wins
    (a postponement moves the date and changes the status); the title stays
    the first entry's; blanks are filled from either; citations are joined,
    the newer entry's first."""
    newer, older = (other, kept) if newest(other) > newest(kept) else (kept, other)
    merged = dict(kept)
    for key in ("status", "condition", "date", "date_text"):
        merged[key] = newer.get(key) if newer.get(key) else older.get(key)
    for key in ("actor", "actor_key", "actor_ar", "actor_written", "where", "place_key", "where_ar",
                "where_written", "previous_id"):
        if not merged.get(key) and other.get(key):
            merged[key] = other[key]
    if merged.get("kind") == "other" and other.get("kind"):
        merged["kind"] = other["kind"]
    ids = []
    for i in (newer.get("evidence_ids") or []) + (older.get("evidence_ids") or []):
        if i not in ids:
            ids.append(i)
    merged["evidence_ids"] = ids[:MAX_EVIDENCE_IDS]
    merged["carried"] = bool(kept.get("carried")) and bool(other.get("carried"))
    merged["outlets"] = max(int(kept.get("outlets") or 0), int(other.get("outlets") or 0))
    merged["focus"] = bool(kept.get("focus")) or bool(other.get("focus"))
    return merged


def merge_events(events: list[dict], newest) -> tuple[list[dict], int]:
    """The same event listed more than once (local models often fail to merge
    reports from several articles) as one entry; how many were merged away."""
    out: list[dict] = []
    merged = 0
    for event in events:
        for index, kept in enumerate(out):
            if _same_event(kept, event):
                out[index] = _merge(kept, event, newest)
                merged += 1
                break
        else:
            out.append(event)
    return out, merged


def _rank(event: dict) -> tuple:
    """Most important first: independent outlets citing it, whether it
    concerns Lebanon or the focus nation, a known day; a cancelled event
    last."""
    score = 2 * int(event.get("outlets") or 1) + (3 if event.get("focus") else 0) + (1 if event.get("date") else 0)
    if event.get("status") == "cancelled":
        score -= 4
    return (-score, event.get("date") or "9999-12-31", event.get("title") or "")


def finalize_calendar(events: list[dict], carried: list[dict], by_id: dict[int, dict], focus_ids: set[int],
                      validation: dict) -> list[dict]:
    """The model's checked events plus last week's still to come: a carried
    event the model updated (`previous_id`) is replaced by the update, the
    rest kept as they were; duplicates merged; outlets (independent origins
    among this week's citing articles, certainty.origin_components) and focus
    counted; the MAX_CALENDAR_EVENTS most important kept, soonest first."""
    from services.articles.certainty import origin_components

    origins = origin_components([by_id[i] for i in sorted(by_id)])
    days = {i: _day_of(row) or date.min for i, row in by_id.items()}

    def newest(event):
        return max((days.get(i, date.min) for i in event.get("evidence_ids") or []), default=date.min)

    for event in events:
        event["carried"] = False
    updated = {event["previous_id"]: event for event in events if event.get("previous_id")}
    pool = list(events)
    validation.setdefault("carried_updated", 0)
    validation.setdefault("carried_kept", 0)
    for event in carried:
        target = updated.get(event["previous_id"])
        if target is not None:
            index = next(i for i, item in enumerate(pool) if item is target)
            pool[index] = {**_merge(target, event, newest), "carried": False}
            validation["carried_updated"] += 1
        else:
            pool.append(dict(event))
            validation["carried_kept"] += 1
    pool, merged = merge_events(pool, newest)
    validation["merged_events"] = validation.get("merged_events", 0) + merged
    for event in pool:
        # Counted after merging; a carried event keeps last week's count
        # when this week's articles add fewer.
        ids = [i for i in event["evidence_ids"] if i in by_id]
        event["outlets"] = max(len({origins.get(i, f"article:{i}") for i in ids}), int(event.get("outlets") or 0), 1)
        event["focus"] = bool(event.get("focus")) or any(i in focus_ids for i in ids)
    ranked = sorted(pool, key=_rank)
    validation["ranked_out"] = max(0, len(ranked) - MAX_CALENDAR_EVENTS)
    kept = ranked[:MAX_CALENDAR_EVENTS]
    kept.sort(key=lambda e: (e.get("date") or "9999-12-31", e.get("title") or ""))
    return kept


def validate_calendar(payload, rows: list[dict], cutoff: date, *, carried: list[dict] | tuple = (),
                      focus_ids: set[int] | frozenset = frozenset()) -> tuple[dict, dict]:
    """Keep the events that are still to come after `cutoff` and that the
    articles shown actually announce. A relative timing phrase is read in
    code against the citing articles' dates (sunday_calendar.resolve_timing):
    it fills a blank day, corrects the model's day for a plain count like
    "tomorrow" (never from after the cutoff to on or before it), and drops
    an event whose timing ran out by the cutoff. Then
    finalize_calendar(): last week's events still to come joined in, the
    same event merged, the most important MAX_CALENDAR_EVENTS kept."""
    if not isinstance(payload, dict):
        raise SundayReportOutputError("reply is not a JSON object")
    by_id = {int(row["id"]): row for row in rows}
    carried = list(carried)
    previous_ids = {event["previous_id"] for event in carried}
    validation = {"dropped_events": 0, "dropped_ids": 0, "unsupported_ids": 0, "expired_events": 0,
                  "dates_filled": 0, "dates_corrected": 0, "corrections_refused": 0}
    events = []
    raw_events = payload.get("events") if isinstance(payload.get("events"), list) else []
    for raw in raw_events[:MAX_CALENDAR_REPLY_EVENTS]:
        if not isinstance(raw, dict):
            validation["dropped_events"] += 1
            continue
        title = _text(raw.get("title"), "title")
        actor = _text(raw.get("actor"), "actor")
        where = _text(raw.get("where"), "where")
        day = _iso_day(raw.get("date"))
        date_text = _text(raw.get("date_text"), "date_text")
        ids, dropped = _ids(raw.get("evidence_ids"), set(by_id))
        validation["dropped_ids"] += dropped
        if title and ids:
            ids, unsupported = _supported_ids(ids, " ".join(filter(None, (title, actor, where))), by_id)
            validation["unsupported_ids"] += unsupported
        if not title or not ids:
            validation["dropped_events"] += 1
            continue
        timing = CAL.resolve_timing(date_text, [_day_of(by_id[i]) for i in ids], kind=raw.get("kind"))
        fixed = None
        if timing.exact is not None and (day is None or (timing.anchored and day != timing.exact)):
            if day is not None and timing.exact <= cutoff < day:
                # A phrase read in code can still be misread ("30 days starting
                # today"): it may correct the model's day, but never on its own
                # move a day still to come into the past and drop the event.
                validation["corrections_refused"] += 1
            else:
                fixed = "dates_filled" if day is None else "dates_corrected"
                day = timing.exact
        previous_id = str(raw.get("previous_id") or "").strip().upper()
        previous_id = previous_id if previous_id in previous_ids else None
        # Already past by the cutoff, or with no timing at all: not a calendar entry.
        expired = (day is not None and day <= cutoff) or (
            day is None and timing.latest is not None and timing.latest <= cutoff)
        if expired or (day is None and not date_text):
            validation["dropped_events"] += 1
            validation["expired_events"] += int(expired)
            if previous_id:
                # This week's articles moved it into the past: last week's
                # entry is no longer still to come either.
                previous_ids.discard(previous_id)
                carried = [event for event in carried if event["previous_id"] != previous_id]
            continue
        if fixed:
            validation[fixed] += 1
        kind = str(raw.get("kind") or "").strip().lower()
        status = normalize_calendar_status(raw.get("status"))
        event = {
            "date": day.isoformat() if day else None,
            "date_text": date_text,
            "title": title,
            "actor": actor,
            "where": where,
            "kind": kind if kind in CALENDAR_KINDS else "other",
            "status": status,
            "condition": _text(raw.get("condition"), "condition") if status in ("threatened", "conditional") else None,
            "evidence_ids": ids,
        }
        if previous_id:
            event["previous_id"] = previous_id
        events.append(event)
    kept = finalize_calendar(events, carried, by_id, set(focus_ids), validation)
    return {"status": "written", "after": cutoff.isoformat(), "events": kept}, validation


# --- continuity across weeks ---------------------------------------------------------


def _previous_calendar(previous: dict | None) -> dict:
    return ((previous or {}).get("output") or {}).get("calendar") or {}


def _previous_articles(previous: dict | None) -> dict[int, dict]:
    articles = ((previous or {}).get("output") or {}).get("articles") or {}
    return {int(key): value for key, value in articles.items() if str(key).isdigit() and isinstance(value, dict)}


def _event_last_day(event: dict, days_of: dict[int, date]) -> date | None:
    """The last day a saved event can fall on: its day, else what its timing
    phrase allows read against its citing articles' dates."""
    day = _iso_day(event.get("date"))
    if day is not None:
        return day
    anchors = [days_of.get(i) for i in event.get("evidence_ids") or [] if isinstance(i, int)]
    return CAL.resolve_timing(event.get("date_text"), anchors, kind=event.get("kind")).latest


def carried_events(previous: dict | None, cutoff: date) -> list[dict]:
    """Last week's calendar events still to come after this cutoff, numbered
    P1, P2... for the model to update. Not a cancelled one, and not an
    undated one whose timing gives no last day - nothing would ever say it is
    over, so it would be carried forever."""
    days_of = {i: day for i, article in _previous_articles(previous).items()
               if (day := _iso_day(article.get("published")))}
    out = []
    for event in _previous_calendar(previous).get("events") or []:
        if not isinstance(event, dict) or event.get("status") == "cancelled" or not event.get("title"):
            continue
        last = _event_last_day(event, days_of)
        if last is None or last <= cutoff:
            continue
        out.append({**event, "status": normalize_calendar_status(event.get("status")), "carried": True,
                    "evidence_ids": [i for i in event.get("evidence_ids") or [] if isinstance(i, int)]})
    for index, event in enumerate(out, start=1):
        event["previous_id"] = f"P{index}"
    return out


def check_back_events(previous: dict | None, cutoff: date) -> list[dict]:
    """Last week's dated calendar events whose day has come: after that
    report's own cutoff, on or before this one. Did they take place?"""
    calendar = _previous_calendar(previous)
    after = _iso_day(calendar.get("after"))
    out = []
    for event in calendar.get("events") or []:
        if not isinstance(event, dict) or event.get("status") == "cancelled" or not event.get("title"):
            continue
        day = _iso_day(event.get("date"))
        if day is not None and (after is None or day > after) and day <= cutoff:
            out.append(event)
    return out[:MAX_CHECK_BACK]


def render_previous(events: list[dict]) -> str:
    lines = []
    for event in events:
        when = " / ".join(filter(None, (event.get("date"), event.get("date_text")))) or "date unclear"
        parts = [f"{event['previous_id']} [{event.get('status') or 'expected'}, {event.get('kind') or 'other'}] "
                 f"{when}: {P._clean(event.get('title'), 200)}"]
        for key in ("actor", "where"):
            if event.get(key):
                parts.append(f"{key}: {P._clean(event[key], 160)}")
        lines.append(" | ".join(parts))
    return "<<<PREVIOUSLY_ANNOUNCED\n" + "\n".join(lines) + "\nPREVIOUSLY_ANNOUNCED>>>"


def _check_words(event: dict, announced: dict[int, dict]) -> set[str]:
    """What an article reporting on the event would share with it: the
    event's own words, its actor's canonical names in both languages, and
    the titles of the articles that announced it - those are in the corpus's
    own language, so this still finds Arabic coverage of an event the
    calendar wrote in English."""
    parts = [event.get("title"), event.get("where"), event.get("actor"), event.get("actor_ar"), event.get("where_ar")]
    parts += [(announced.get(i) or {}).get("title") for i in event.get("evidence_ids") or []]
    return _words(" ".join(str(part) for part in parts if part)) - _CALENDAR_GENERIC


def check_articles(event: dict, rows: list[dict], cutoff: date, announced: dict[int, dict]) -> list[dict]:
    """The articles from a week before the event's day up to the cutoff that
    share at least two words with it (a postponement is often reported ahead
    of the day), best match first; never the articles that announced it."""
    day = _iso_day(event.get("date"))
    if day is None:
        return []
    words = _check_words(event, announced)
    skip = {i for i in event.get("evidence_ids") or [] if isinstance(i, int)}
    scored = []
    for row in rows:
        row_day = _day_of(row)
        if row_day is None or not (day - timedelta(days=7) <= row_day <= cutoff) or int(row["id"]) in skip:
            continue
        score = len(words & _words(_row_text(row)))
        if score >= 2:
            scored.append((score, row_day.isoformat(), int(row["id"]), row))
    scored.sort(key=lambda item: item[:3], reverse=True)
    return [item[3] for item in scored[:CHECK_ARTICLES_PER_EVENT]]


def normalize_check_verdict(value) -> str:
    key = re.sub(r"[\s\-']+", "_", str(value or "").strip().lower())
    key = _CHECK_VERDICT_ALIASES.get(key, key)
    return key if key in CHECK_VERDICTS else ""


def validate_checks(payload, keys: list[str], shown: dict[str, set[int]]) -> tuple[dict[str, dict], dict]:
    """key -> {verdict, explanation, evidence_ids}. Every verdict other than
    cannot_tell must cite an article shown for that event - no news is not
    news that it didn't happen - else it is cannot_tell. A key the reply
    left out is cannot_tell."""
    if not isinstance(payload, dict):
        raise SundayReportOutputError("reply is not a JSON object")
    validation = {"unsupported": 0, "missing": 0, "dropped_ids": 0}
    out: dict[str, dict] = {}
    for raw in payload.get("checks") if isinstance(payload.get("checks"), list) else []:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("id") or "").strip().upper()
        verdict = normalize_check_verdict(raw.get("verdict"))
        if key not in keys or key in out or not verdict:
            continue
        ids, dropped = _ids(raw.get("evidence_ids"), shown.get(key, set()))
        validation["dropped_ids"] += dropped
        if verdict != "cannot_tell" and not ids:
            verdict = "cannot_tell"
            validation["unsupported"] += 1
        out[key] = {"verdict": verdict, "explanation": _text(raw.get("explanation"), "explanation"),
                    "evidence_ids": ids}
    if not out:
        raise SundayReportOutputError("reply has no valid check")
    for key in keys:
        if key not in out:
            validation["missing"] += 1
            out[key] = {"verdict": "cannot_tell", "explanation": None, "evidence_ids": []}
    return out, validation


# --- model calls ---------------------------------------------------------------------


def _call_model(system_prompt: str, user_prompt: str) -> object:
    raw = chat_completion(
        messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
        temperature=0.2,
        max_tokens=config.SUNDAY_REPORT_MAX_OUTPUT_TOKENS,
        timeout=max(config.LLM_REQUEST_TIMEOUT_SECONDS, config.SUNDAY_REPORT_LLM_TIMEOUT_SECONDS),
        json_mode=True,
    )
    return parse_json_response(raw)


def _ask(system_prompt: str, user_prompt: str, validate) -> tuple[object, dict]:
    """One model call with one retry on an unparseable or invalid reply.
    FATAL_LLM_ERRORS propagate; anything else after the retry is
    SundayReportOutputError."""
    last = None
    for attempt in (1, 2):
        try:
            result, validation = validate(_call_model(system_prompt, user_prompt))
            validation["attempts"] = attempt
            validation["model_called"] = True
            return result, validation
        except FATAL_LLM_ERRORS:
            raise
        except (JSONParseError, SundayReportOutputError, LLMError) as exc:
            last = exc
            logger.warning("Sunday Report reply rejected on attempt %s: %s", attempt, exc)
    raise SundayReportOutputError(str(last) or last.__class__.__name__)


def _week_line(week: Period) -> str:
    return (f"Week: {week.start.isoformat()} ({week.start.strftime('%A')}) to {week.end.isoformat()} "
            f"({week.end.strftime('%A')}).")


def write_summary(project: dict, plan: dict) -> tuple[dict, dict]:
    editions = plan["editions"]
    if not any(_edition_written(row.get("output") or {}) for row in editions.values()):
        return {"status": "no_coverage", "points": []}, {"model_called": False}
    allowed = _edition_ids(editions) | {int(r["id"]) for r in plan["rows"]}
    prompt = "\n\n".join(filter(None, [
        N._project_line(project), _week_line(plan["week"]),
        render_week(plan["week"], editions, config.SUNDAY_REPORT_INPUT_TOKEN_BUDGET),
        "Return the JSON object now.",
    ]))
    try:
        return _ask(SUMMARY_SYSTEM_PROMPT, prompt, lambda payload: validate_summary(payload, allowed))
    except SundayReportOutputError as exc:
        return {"status": "failed", "points": []}, {"model_called": True, "error": str(exc)}


def write_changes(project: dict, plan: dict) -> tuple[dict, dict]:
    candidates = plan["candidates"]
    if not candidates:
        return {"status": "no_coverage", "items": []}, {"model_called": False}
    allowed = _edition_ids(plan["editions"]) | {int(r["id"]) for r in plan["rows"]} \
        | {i for c in candidates for i in c["ids"]}
    # The candidates take part of the budget; the editions get the rest.
    week_budget = max(1000, config.SUNDAY_REPORT_INPUT_TOKEN_BUDGET - P._estimate_tokens(render_candidates(candidates)))
    prompt = "\n\n".join(filter(None, [
        N._project_line(project), _week_line(plan["week"]), render_candidates(candidates),
        render_week(plan["week"], plan["editions"], week_budget), "Return the JSON object now.",
    ]))
    try:
        return _ask(CHANGES_SYSTEM_PROMPT, prompt, lambda payload: validate_changes(payload, candidates, allowed))
    except SundayReportOutputError as exc:
        return {"status": "failed", "items": []}, {"model_called": True, "error": str(exc)}


def judge_cutoff(week: Period, today: date | None) -> date:
    """The last day a scenario can be judged up to: the week's end, or -
    while the week is still running - yesterday (the last day that has
    ended). A window ending after it is still open, never closed early."""
    if today is None:
        return week.end
    return min(week.end, today - timedelta(days=1))


def judge_scenarios(plan: dict, progress=None) -> tuple[dict, dict]:
    """Section 4: every job judged (one call each), plus the scorecard."""
    cutoff = judge_cutoff(plan["week"], plan.get("today"))
    jobs = plan["judge_jobs"]
    items, validation = [], {"jobs": {}}
    for done, job in enumerate(jobs):
        if progress:
            progress(done, len(jobs))
        start, last, closed = judge_window(job, cutoff)
        kinds = [s["kind"] for s in job["scenarios"]]
        item = {key: job[key] for key in ("edition_id", "edition_date", "window_start", "window_end", "carried")}
        item["window_closed"] = closed
        articles = judge_articles(job, plan["judge_rows"], cutoff)
        verdicts, job_validation = None, {"model_called": False, "articles": len(articles)}
        if start is None or last is None or start > last:
            # Nothing of the window has passed yet (Sunday's edition).
            item["status"] = "pending"
            verdicts = {k: {"verdict": "not_yet", "explanation": None, "evidence_ids": []} for k in kinds}
        elif not articles:
            item["status"] = "no_articles"
            verdict = "did_not_happen" if closed else "not_yet"
            verdicts = {k: {"verdict": verdict, "explanation": None, "evidence_ids": []} for k in kinds}
        else:
            shown = {int(row["id"]) for row in articles}
            try:
                verdicts, job_validation = _ask(
                    JUDGE_SYSTEM_PROMPT, judge_prompt(job, articles, cutoff, closed),
                    lambda payload: validate_verdicts(payload, kinds, shown, closed),
                )
                job_validation["articles"] = len(articles)
                item["status"] = "judged"
            except SundayReportOutputError as exc:
                item["status"] = "failed"
                job_validation = {"model_called": True, "error": str(exc), "articles": len(articles)}
                verdicts = {k: {"verdict": "cannot_tell", "explanation": None, "evidence_ids": []} for k in kinds}
        item["scenarios"] = [{**scenario, **verdicts[scenario["kind"]]} for scenario in job["scenarios"]]
        items.append(item)
        validation["jobs"][f"{job['edition_date']}{':carried' if job['carried'] else ''}"] = job_validation
    if progress and jobs:
        progress(len(jobs), len(jobs))
    status = "written" if items else "no_coverage"
    return {"status": status, "cutoff": cutoff.isoformat(), "items": items, "scorecard": scorecard(items)}, validation


def scorecard(items: list[dict]) -> dict:
    """Verdict counts per scenario kind and per stated support, and a
    score over the judged ones (happened 1, partly 0.5, did not 0)."""
    by_kind = {kind: {v: 0 for v in VERDICTS} for kind in SCENARIO_KINDS}
    by_support = {level: {v: 0 for v in VERDICTS} for level in N.LIKELIHOODS}
    for item in items:
        for scenario in item.get("scenarios") or []:
            verdict = scenario.get("verdict")
            if verdict not in VERDICTS:
                continue
            if scenario.get("kind") in by_kind:
                by_kind[scenario["kind"]][verdict] += 1
            if scenario.get("likelihood") in by_support:
                by_support[scenario["likelihood"]][verdict] += 1
    totals = {v: sum(counts[v] for counts in by_kind.values()) for v in VERDICTS}
    judged = totals["happened"] + totals["partly"] + totals["did_not_happen"]
    score = round((totals["happened"] + 0.5 * totals["partly"]) / judged, 2) if judged else None
    return {"by_kind": by_kind, "by_support": by_support, "totals": totals, "judged": judged, "score": score}


def misses(review: dict) -> dict:
    """Section 6: references into section 4 - every scenario that did not
    happen, and every strongly supported one that only partly happened."""
    refs = []
    for i, item in enumerate(review.get("items") or []):
        for j, scenario in enumerate(item.get("scenarios") or []):
            verdict = scenario.get("verdict")
            if verdict == "did_not_happen" or (verdict == "partly" and scenario.get("likelihood") == "strong"):
                refs.append({"item": i, "scenario": j, "reason": "did_not_happen" if verdict == "did_not_happen"
                             else "overstated"})
    status = "written" if review.get("items") else "no_coverage"
    return {"status": status, "items": refs, "scorecard": review.get("scorecard") or scorecard([])}


def _place_geocoder():
    """The shared gazetteer geocoder, or None without an imported gazetteer
    (or when it can't be read) - the calendar then keeps `where` as written."""
    try:
        from services.geo import article_locations
        from services.geo.geocoder import shared_geocoder
        return shared_geocoder() if article_locations.is_ready() else None
    except Exception:
        logger.warning("The gazetteer could not be read for the calendar's places", exc_info=True)
        return None


def _resolve_place(geocoder, where: str):
    """A gazetteer place for a calendar `where` ("Baabda, Lebanon"), or None
    when there is none or it is ambiguous / too unsure."""
    from services.geo.geocoder import country_code
    parts = [part.strip() for part in re.split(r"[,،]", where or "") if part.strip()]
    if not parts:
        return None
    country = parts[-1] if len(parts) > 1 and country_code(parts[-1]) else None
    parent = parts[1] if len(parts) > (2 if country else 1) else None
    resolution = geocoder.resolve(parts[0], parent_hint=parent, country_hint=country)
    if resolution.place is None or resolution.confidence < PLACE_MIN_CONFIDENCE:
        return None
    return resolution.place


def attach_canonical_names(events: list[dict]) -> dict:
    """Actor and place names the registries know, in place: an actor the
    actor registry resolves gets its canonical English name as `actor` (what
    the model wrote kept in `actor_written`) and its Arabic one as `actor_ar`;
    a place the gazetteer resolves gets its English/Arabic display labels.
    Those names are never sent to the model to translate. An entry already
    carrying keys (carried over) is left alone."""
    counts = {"actors_resolved": 0, "places_resolved": 0}
    try:
        from services.actors.resolver import shared_resolver
        resolver = shared_resolver()
    except Exception:
        logger.warning("The actor registry could not be read for the calendar", exc_info=True)
        resolver = None
    geocoder = _place_geocoder() if any(e.get("where") and not e.get("place_key") for e in events) else None
    for event in events:
        if resolver is not None and event.get("actor") and not event.get("actor_key"):
            resolution = resolver.resolve(event["actor"])
            if resolution is not None and resolution.in_registry and resolution.name_en:
                event.update(actor_key=resolution.actor_key, actor_written=event["actor"],
                             actor=resolution.name_en, actor_ar=resolution.name_ar)
                counts["actors_resolved"] += 1
        if geocoder is not None and event.get("where") and not event.get("place_key"):
            try:
                place = _resolve_place(geocoder, event["where"])
            except Exception:
                logger.debug("Resolving calendar place %r failed", event["where"], exc_info=True)
                place = None
            if place is not None:
                event.update(place_key=place.place_key, where_written=event["where"],
                             where=geocoder.display_label(place, "en"), where_ar=geocoder.display_label(place, "ar"))
                counts["places_resolved"] += 1
    return counts


def write_calendar(project: dict, plan: dict) -> tuple[dict, dict]:
    week = plan["week"]
    cutoff = plan["calendar_cutoff"]
    candidates = plan["calendar_articles"]
    carried = [dict(event) for event in plan.get("calendar_carried") or []]
    focus_ids = set(plan.get("calendar_focus") or ())
    if not candidates:
        if not carried:
            return {"status": "no_coverage", "events": []}, {"model_called": False}
        validation = {"model_called": False}
        events = finalize_calendar([], carried, {}, focus_ids, validation)
        return {"status": "written", "after": cutoff.isoformat(), "events": events}, validation
    # Best candidates first until the input budget is spent (always at least one).
    articles, blocks, used = [], [], 0
    previous_block = render_previous(carried) if carried else ""
    budget = config.SUNDAY_REPORT_INPUT_TOKEN_BUDGET - P._estimate_tokens(previous_block)
    for row in candidates:
        block = _render_calendar_article(row)
        cost = P._estimate_tokens(block)
        if articles and used + cost > budget:
            break
        articles.append(row)
        blocks.append(block)
        used += cost
    body = "\n\n".join(blocks)
    prompt = "\n\n".join(filter(None, [
        N._project_line(project), _week_line(week),
        f"Cutoff: {cutoff.isoformat()}. List only events on or after {(cutoff + timedelta(days=1)).isoformat()}.",
        previous_block, "<<<ARTICLES\n" + body + "\nARTICLES>>>", "Return the JSON object now.",
    ]))
    shown = {"articles_shown": len(articles), "articles_left_out": len(candidates) - len(articles),
             "carried_shown": len(carried)}
    try:
        section, validation = _ask(CALENDAR_SYSTEM_PROMPT, prompt, lambda payload: validate_calendar(
            payload, articles, cutoff, carried=carried, focus_ids=focus_ids))
        validation.update(attach_canonical_names(section["events"]))
        return section, {**validation, **shown}
    except SundayReportOutputError as exc:
        # Last week's events still to come stay listed (and carry on to next
        # week's report) even when this week's call failed.
        events = finalize_calendar([], carried, {}, focus_ids, {}) if carried else []
        return ({"status": "failed", "after": cutoff.isoformat(), "events": events},
                {"model_called": True, "error": str(exc), **shown})


def check_calendar(plan: dict) -> tuple[dict, dict]:
    """Last week's calendar events whose day has come (check_back_events),
    judged against the articles since in one call: happened / postponed /
    cancelled / did_not_happen / cannot_tell. An event no article bears on is
    cannot_tell without a call."""
    due = plan.get("calendar_check") or []
    if not due:
        return {"status": "no_coverage", "items": []}, {"model_called": False}
    cutoff = plan["calendar_cutoff"]
    announced = _previous_articles(plan.get("previous"))
    items, shown, blocks, seen = [], {}, [], {}
    for index, event in enumerate(due, start=1):
        key = f"K{index}"
        articles = check_articles(event, plan["judge_rows"], cutoff, announced)
        shown[key] = {int(row["id"]) for row in articles}
        for row in articles:
            seen.setdefault(int(row["id"]), row)
        item = {k: event.get(k) for k in ("date", "date_text", "title", "actor", "actor_key", "actor_ar", "where",
                                          "place_key", "where_ar", "kind", "status", "condition")}
        item["announced_ids"] = [i for i in event.get("evidence_ids") or [] if isinstance(i, int)]
        items.append((key, item))
        if articles:
            details = " | ".join(f"{k}: {P._clean(event[k], 160)}" for k in ("actor", "where") if event.get(k))
            blocks.append(f"{key} {event.get('date')} [{event.get('kind') or 'other'}, "
                          f"{event.get('status') or 'expected'}] {P._clean(event.get('title'), 200)}"
                          + (f" | {details}" if details else "")
                          + " | articles: " + ", ".join(f"E{i}" for i in sorted(shown[key])))
    validation = {"events": len(items), "articles": len(seen), "model_called": False}
    verdicts: dict[str, dict] = {}
    status = "written"
    if blocks:
        ordered = sorted(seen.values(), key=lambda r: ((_day_of(r) or date.min).isoformat(), int(r["id"])))
        prompt = "\n\n".join([
            f"Cutoff: {cutoff.isoformat()} - the articles below were published up to the cutoff.",
            "<<<EVENTS\n" + "\n".join(blocks) + "\nEVENTS>>>",
            "<<<ARTICLES\n" + "\n\n".join(_render_article(r, JUDGE_SUMMARY_CHARS) for r in ordered) + "\nARTICLES>>>",
            "Return the JSON object now.",
        ])
        keys = [key for key, _ in items if shown[key]]
        try:
            verdicts, ask_validation = _ask(CALENDAR_CHECK_SYSTEM_PROMPT, prompt,
                                            lambda payload: validate_checks(payload, keys, shown))
            validation.update(ask_validation)
        except SundayReportOutputError as exc:
            status = "failed"
            validation.update(model_called=True, error=str(exc))
    out = []
    for key, item in items:
        verdict = verdicts.get(key) or {"verdict": "cannot_tell", "explanation": None, "evidence_ids": []}
        out.append({**item, **verdict})
    tally = {verdict: sum(1 for item in out if item["verdict"] == verdict) for verdict in CHECK_VERDICTS}
    return {"status": status, "items": out, "tally": tally}, validation


# --- generation ----------------------------------------------------------------------


def planned_steps(fill: bool, locale: str | None) -> list[str]:
    steps = ["collecting"]
    if fill:
        steps.append("writing_editions")
    steps += ["writing_summary", "writing_changes", "judging_scenarios", "writing_calendar"]
    if locale and locale != config.DEFAULT_LOCALE:
        steps.append("translating")
    return steps


def _cited_ids(output: dict) -> set[int]:
    ids: set[int] = set()

    def walk(value):
        if isinstance(value, dict):
            for key, inner in value.items():
                if key in ("evidence_ids", "article_ids", "strike_article_ids", "announced_ids") \
                        and isinstance(inner, list):
                    ids.update(int(i) for i in inner if isinstance(i, int))
                elif key == "article_id" and isinstance(inner, int):
                    ids.add(inner)
                else:
                    walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    walk({k: v for k, v in output.items() if k != "articles"})
    return ids


def articles_index(plan: dict, output: dict) -> dict[str, dict]:
    """Every article the report cites or points to, keyed by id string."""
    pool: dict[int, dict] = {}
    # Last week's report's articles: what carried-over and checked calendar
    # events were announced in.
    for article_id, item in _previous_articles(plan.get("previous")).items():
        pool[article_id] = {k: item.get(k) for k in ("id", "title", "summary", "published", "source")}
    for row in plan["editions"].values():
        for key, item in ((row.get("output") or {}).get("articles") or {}).items():
            if str(key).isdigit() and item:
                pool[int(key)] = {k: item.get(k) for k in ("id", "title", "summary", "published", "source")}
    for row in plan["judge_rows"]:
        pool[int(row["id"])] = _article_entry(row)
    return {str(i): pool[i] for i in sorted(_cited_ids(output)) if i in pool}


def generate_output(project: dict, plan: dict, *, stage=None, progress=None) -> tuple[dict, dict]:
    def set_stage(name):
        if stage:
            stage(name)

    week = plan["week"]
    validation: dict = {"sections": {}}
    output = {"week_start": week.start.isoformat(), "week_end": week.end.isoformat(), "days": plan["days"],
              "missing_days": [d["date"] for d in plan["days"] if d["status"] == "missing"],
              "articles_in_week": len(plan["rows"])}
    set_stage("writing_summary")
    output["summary"], validation["sections"]["summary"] = write_summary(project, plan)
    set_stage("writing_changes")
    output["changes"], validation["sections"]["changes"] = write_changes(project, plan)
    output["indicators"] = plan["indicators"]
    set_stage("judging_scenarios")
    output["scenario_review"], validation["sections"]["scenario_review"] = judge_scenarios(plan, progress)
    output["misses"] = misses(output["scenario_review"])
    set_stage("writing_calendar")
    output["calendar"], validation["sections"]["calendar"] = write_calendar(project, plan)
    output["calendar"]["check_back"], validation["sections"]["calendar_check"] = check_calendar(plan)
    output["articles"] = articles_index(plan, output)
    return output, validation


def _provenance(plan: dict) -> dict:
    return {
        "days": plan["days"],
        "articles_in_week": len(plan["rows"]),
        "previous_report_id": int(plan["previous"]["id"]) if plan["previous"] else None,
        "candidates": [{k: c.get(k) for k in ("id", "kind", "ids", "key")} for c in plan["candidates"]],
        "judge_jobs": [{k: j.get(k) for k in ("edition_id", "edition_date", "carried")} for j in plan["judge_jobs"]],
        "calendar_articles": [int(r["id"]) for r in plan["calendar_articles"]],
        "calendar_carried": len(plan.get("calendar_carried") or []),
        "calendar_checked": len(plan.get("calendar_check") or []),
    }


# --- persistence ---------------------------------------------------------------------

_COLUMNS = """
    id, project_id, week_start, status, stage, progress, trigger, input_fingerprint, settings_fingerprint,
    input_provenance, output, validation, provider, model, prompt_version, requested_locale, requested_by,
    error_code, error, created_at, started_at, heartbeat_at, finished_at
"""
_JSON_COLUMNS = ("progress", "input_provenance", "output", "validation")


def _expire_abandoned(project_id: int, week: Period) -> None:
    db.execute(
        """
        update public.sunday_reports
           set status = 'failed', error_code = 'abandoned',
               error = 'The generation stopped responding and was abandoned.', finished_at = now()
         where project_id = %s and week_start = %s and status = 'running'
           and heartbeat_at < now() - make_interval(mins => %s)
        """,
        (int(project_id), week.start, int(config.SUNDAY_REPORT_STALE_MINUTES)),
    )


def _insert_running(project_id: int, week: Period, locale: str, user_id, trigger: str) -> dict | None:
    return db.fetch_one(
        f"""
        insert into public.sunday_reports
            (project_id, week_start, status, stage, trigger, provider, model, prompt_version, requested_locale,
             requested_by)
        values (%s, %s, 'running', 'queued', %s, %s, %s, %s, %s, %s)
        on conflict (project_id, week_start) where status = 'running' do nothing
        returning {_COLUMNS}
        """,
        (int(project_id), week.start, trigger, config.LLM_PROVIDER, config.LLM_CHAT_MODEL, PROMPT_VERSION, locale,
         user_id),
    )


def _update(report_id: int, **fields) -> bool:
    """Writes a running generation's progress or outcome; a row already
    expired as abandoned is never written (False)."""
    if not fields:
        return False
    assignments, values = [], []
    for key, value in fields.items():
        assignments.append(f"{key} = %s")
        values.append(Jsonb(value) if key in _JSON_COLUMNS and value is not None else value)
    row = db.execute(
        f"""update public.sunday_reports set {', '.join(assignments)}, heartbeat_at = now()
            where id = %s and status = 'running' returning id""",
        (*values, int(report_id)),
    )
    return bool(row)


def _load_translation(report_id: int, locale: str) -> dict | None:
    row = db.fetch_one("select content from public.sunday_report_translations where report_id = %s and locale = %s",
                       (int(report_id), locale))
    return (row or {}).get("content")


def _save_translation(report_id: int, locale: str, content: dict) -> None:
    db.execute(
        """
        insert into public.sunday_report_translations (report_id, locale, content, model)
        values (%s, %s, %s, %s)
        on conflict (report_id, locale) do update set content = excluded.content, model = excluded.model
        """,
        (int(report_id), locale, Jsonb(content), config.LLM_CHAT_MODEL),
    )


class _Progress:
    def __init__(self, report_id: int):
        self.report_id = report_id
        self.lock = threading.Lock()
        self.stage_name = "collecting"
        self.state = {"steps": ["collecting"], "done": None, "total": None}

    def _write(self, **fields) -> None:
        _update(self.report_id, stage=self.stage_name, progress=dict(self.state), **fields)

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


class _Ticker:
    """Heartbeats the running row every HEARTBEAT_SECONDS while a
    generation runs - writing the week's missing editions first can hold the
    model for a long time without a step of this report changing."""

    def __init__(self, beat):
        self.beat = beat
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="sunday-report-heartbeat", daemon=True)

    def _run(self):
        while not self.stop.wait(HEARTBEAT_SECONDS):
            try:
                self.beat()
            except Exception:
                logger.debug("Sunday Report heartbeat failed", exc_info=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()


_LLM_FAILURE_MESSAGES = {
    "llm_connection_error": "The model server couldn't be reached. Check that it is running, then try again.",
    "llm_timeout": "The model didn't answer in time. Try again, or raise SUNDAY_REPORT_LLM_TIMEOUT_SECONDS.",
}


def _fail(report_id: int, code: str, message: str) -> None:
    try:
        _update(report_id, status="failed", stage="done", error_code=code, error=message,
                finished_at=datetime.now(timezone.utc))
    except Exception:
        logger.exception("Could not record the failure of Sunday Report %s", report_id)


def _run_generation(report_id: int, project: dict, week: Period, locale: str, *, fill_missing: bool = True) -> None:
    token = set_job_id(f"sunday-report-{report_id}")
    tracker = _Progress(report_id)
    try:
        with _Ticker(tracker.heartbeat):
            today = N.today()
            tracker.stage("collecting")
            fill = fill_missing and bool(missing_days(int(project["id"]), week, today))
            tracker.plan(planned_steps(fill, locale))
            unwritten: list[str] = []
            if fill:
                tracker.stage("writing_editions")
                unwritten = fill_missing_editions(project, week, today=today, progress=tracker.advance)
            tracker.stage("collecting")
            plan = build_plan(int(project["id"]), week, today=today)
            tracker.plan(planned_steps(fill, locale), articles=len(plan["rows"]),
                         editions=sum(1 for d in plan["days"] if d["status"] == "present"))
            tracker.stage("collecting", input_fingerprint=plan["input_fingerprint"],
                          settings_fingerprint=plan["settings_fingerprint"], input_provenance=_provenance(plan))
            output, validation = generate_output(project, plan, stage=tracker.stage, progress=tracker.advance)
            validation["unwritten_editions"] = unwritten
            if locale and locale != config.DEFAULT_LOCALE and _text_paths(output, locale):
                tracker.stage("translating")
                try:
                    _save_translation(report_id, locale, translate_output(output, locale, heartbeat=tracker.heartbeat))
                except Exception:
                    logger.warning("Translating Sunday Report %s to %s failed; it can be retried.",
                                   report_id, locale, exc_info=True)
            if not _update(report_id, status="success", stage="done", output=output, validation=validation,
                           finished_at=datetime.now(timezone.utc)):
                logger.warning("Sunday Report %s finished after it was marked abandoned; output discarded", report_id)
                return
        logger.info("Sunday Report %s (project %s, week of %s) finished", report_id, project.get("id"), week.start)
        for other in config.SUPPORTED_LOCALES:
            if other != config.DEFAULT_LOCALE and other != locale:
                start_translation({"id": report_id, "output": output}, other)
    except LLMError as exc:
        logger.warning("Sunday Report %s failed (%s): %s", report_id, exc.code, exc.detail or exc)
        _fail(report_id, exc.code or "llm_provider_error", _LLM_FAILURE_MESSAGES.get(exc.code, exc.user_message))
    except Exception:
        logger.exception("Sunday Report %s failed unexpectedly", report_id)
        _fail(report_id, "unexpected", "Something went wrong while writing the report.")
    finally:
        reset_job_id(token)


def _spawn(target, name: str) -> None:
    threading.Thread(target=target, name=name, daemon=True).start()


def start_generation(project: dict, *, week: Period, locale: str, user_id, trigger: str = "manual",
                     fill_missing: bool = True) -> dict:
    """Starts writing the week's report in the background, or returns the
    generation already in flight (`deduplicated: True`)."""
    project_id = int(project["id"])
    _expire_abandoned(project_id, week)
    existing = _fetch_running(project_id, week)
    if existing:
        return {"generation": public_generation(existing), "deduplicated": True}
    row = _insert_running(project_id, week, locale, user_id, trigger)
    if not row:
        existing = _fetch_running(project_id, week)
        return {"generation": public_generation(existing) if existing else None, "deduplicated": True}
    _spawn(lambda: _run_generation(row["id"], project, week, locale, fill_missing=fill_missing),
           name=f"sunday-report-{row['id']}")
    return {"generation": public_generation(row), "deduplicated": False}


def ensure_report(project: dict, week: Period, locale: str, *, wait_seconds: float = 5.0) -> dict | None:
    """The week's current report, written now (in this thread, missing
    editions first) when there is none or the saved one is stale - for the
    scheduled report. Waits for a generation already in flight. None when it
    couldn't be written."""
    project_id = int(project["id"])

    def current():
        latest = _fetch_latest(project_id, week, "success")
        if latest and not freshness(latest, project_id, week)["stale"]:
            return latest
        return None

    _expire_abandoned(project_id, week)
    # Only a dead process leaves a row quiet that long (a live one heartbeats).
    deadline = time.monotonic() + max(config.SUNDAY_REPORT_STALE_MINUTES, 1) * 60 * 8
    while True:
        found = current()
        # A report written while days were missing is redone once they can be.
        if found and not missing_days(project_id, week, N.today()):
            return found
        if not _fetch_running(project_id, week):
            row = _insert_running(project_id, week, locale, None, "schedule")
            if row:
                break
        if time.monotonic() > deadline:
            logger.warning("Sunday Report for project %s (week of %s) still being written elsewhere; giving up",
                           project_id, week.start)
            return None
        time.sleep(wait_seconds)
        _expire_abandoned(project_id, week)
    _run_generation(row["id"], project, week, locale)
    written = _fetch_by_id(project_id, row["id"])
    return written if written and written["status"] == "success" else None


# --- translation ---------------------------------------------------------------------


def _text_paths(output: dict, locale: str | None = None) -> dict[str, str]:
    """Every free-text value of an output, keyed by a dotted path into it.
    Numbers, ids, dates, statuses and kinds are never included; an
    indicator's value as written stays as written."""
    from services.i18n.label_translation import needs_translation
    paths: dict[str, str] = {}

    def add(path: str, value) -> None:
        if isinstance(value, str) and value.strip():
            paths[path] = value

    summary = output.get("summary") or {}
    if summary.get("status") == "written":
        add("summary.headline", summary.get("headline"))
        add("summary.summary", summary.get("summary"))
        for i, point in enumerate(summary.get("points") or []):
            add(f"summary.points.{i}.text", point.get("text"))
    for i, change in enumerate((output.get("changes") or {}).get("items") or []):
        for key in ("title", "what_changed", "why_it_matters"):
            add(f"changes.items.{i}.{key}", change.get(key))
    for i, item in enumerate((output.get("scenario_review") or {}).get("items") or []):
        for j, scenario in enumerate(item.get("scenarios") or []):
            for key in ("title", "explanation"):
                add(f"scenario_review.items.{i}.scenarios.{j}.{key}", scenario.get(key))
    calendar = output.get("calendar") or {}
    for prefix, events in (("calendar.events", calendar.get("events")),
                           ("calendar.check_back.items", (calendar.get("check_back") or {}).get("items"))):
        for i, event in enumerate(events or []):
            for key in ("title", "date_text", "actor", "where", "condition", "explanation"):
                # A name the actor registry / gazetteer gave in the locale is
                # set directly (_apply_canonical_names), never translated.
                if key in ("actor", "where") and locale and event.get(f"{key}_{locale}"):
                    continue
                add(f"{prefix}.{i}.{key}", event.get(key))
    for key, article in (output.get("articles") or {}).items():
        for field in ("title", "summary"):
            text = (article or {}).get(field)
            if text and (locale is None or needs_translation(text, locale)):
                paths[f"articles.{key}.{field}"] = text
    return paths


def _apply_paths(output: dict, translated: dict[str, str]) -> dict:
    result = copy.deepcopy(output)
    for path, text in translated.items():
        node = result
        parts = path.split(".")
        for part in parts[:-1]:
            node = node[int(part)] if isinstance(node, list) else node[part]
        last = parts[-1]
        if isinstance(node, list):
            node[int(last)] = text
        else:
            node[last] = text
    return result


def _apply_canonical_names(output: dict, locale: str) -> dict:
    """The calendar's registry/gazetteer names in `locale` (actor_ar,
    where_ar), in place of the English ones."""
    calendar = output.get("calendar") or {}
    for events in (calendar.get("events"), (calendar.get("check_back") or {}).get("items")):
        for event in events or []:
            for key in ("actor", "where"):
                if event.get(f"{key}_{locale}"):
                    event[key] = event[f"{key}_{locale}"]
    return output


def translate_output(output: dict, locale: str, *, heartbeat=None) -> dict:
    # allow_partial: a field the model keeps leaving out stays in English
    # rather than the whole report falling back to English.
    translated = N.translate_texts(_text_paths(output, locale), locale, heartbeat=heartbeat,
                                   system_prompt=TRANSLATION_SYSTEM_PROMPT, allow_partial=True)
    return {**_apply_canonical_names(_apply_paths(output, translated), locale),
            "translation_version": TRANSLATION_VERSION}


_jobs_lock = threading.Lock()
_translation_jobs: dict[tuple[int, str], dict] = {}
_key_locks: dict[tuple[int, str], threading.Lock] = {}


def _key_lock(report_id: int, locale: str) -> threading.Lock:
    with _jobs_lock:
        return _key_locks.setdefault((int(report_id), locale), threading.Lock())


def translation_job_state(report_id: int, locale: str) -> str | None:
    with _jobs_lock:
        job = _translation_jobs.get((int(report_id), locale))
    return job["status"] if job else None


def localized_output(row: dict, locale: str, *, translate_missing: bool) -> tuple[dict | None, dict]:
    """The report's output in `locale` and the translation's status
    (canonical / not_needed / translated, or with the English shown:
    running / failed / missing; fallback when translating here failed)."""
    output = row.get("output")
    if not output or locale == config.DEFAULT_LOCALE:
        return output, {"locale": config.DEFAULT_LOCALE, "status": "canonical"}
    if not _text_paths(output, locale):
        return _apply_canonical_names(copy.deepcopy(output), locale), {"locale": locale, "status": "not_needed"}

    def current(cached):
        return cached and cached.get("translation_version") == TRANSLATION_VERSION

    cached = _load_translation(row["id"], locale)
    if current(cached):
        return cached, {"locale": locale, "status": "translated"}
    if not translate_missing:
        return output, {"locale": locale, "status": translation_job_state(row["id"], locale) or "missing"}
    with _key_lock(row["id"], locale):
        cached = _load_translation(row["id"], locale)
        if current(cached):
            return cached, {"locale": locale, "status": "translated"}
        try:
            content = translate_output(output, locale)
        except Exception:
            logger.warning("Translating Sunday Report %s to %s failed; showing English.", row["id"], locale,
                           exc_info=True)
            return output, {"locale": config.DEFAULT_LOCALE, "status": "fallback"}
        _save_translation(row["id"], locale, content)
    return content, {"locale": locale, "status": "translated"}


def _run_translation(row: dict, locale: str) -> None:
    key = (int(row["id"]), locale)
    token = set_job_id(f"sunday-report-{row['id']}-{locale}")
    ok = False
    try:
        _output, translation = localized_output(row, locale, translate_missing=True)
        ok = translation["status"] in ("translated", "not_needed", "canonical")
    except Exception:
        logger.warning("Sunday Report translation job %s/%s failed", row["id"], locale, exc_info=True)
    finally:
        with _jobs_lock:
            if ok:
                _translation_jobs.pop(key, None)
            else:
                _translation_jobs[key] = {"status": "failed", "finished_at": datetime.now(timezone.utc)}
        reset_job_id(token)


def start_translation(row: dict, locale: str) -> str:
    key = (int(row["id"]), locale)
    with _jobs_lock:
        job = _translation_jobs.get(key)
        if job and job["status"] == "running":
            return "running"
        _translation_jobs[key] = {"status": "running", "started_at": datetime.now(timezone.utc)}
    _spawn(lambda: _run_translation(row, locale), name=f"sunday-report-{row['id']}-{locale}")
    return "running"


def translate_report(project_id: int, report_id: int, locale: str, *, start: bool = True) -> dict | None:
    """A saved report's translation into `locale`: the output once cached,
    else its job's status, starting the job first when `start`."""
    row = _fetch_by_id(project_id, report_id)
    if not row or row["status"] != "success":
        return None
    output, translation = localized_output(row, locale, translate_missing=False)
    if start and translation["status"] in ("missing", "failed"):
        translation = {"locale": locale, "status": start_translation(row, locale)}
    if translation["status"] in ("running", "failed", "missing"):
        output = None
    return {"report_id": row["id"], "output": output, "translation": translation}


# --- read side -----------------------------------------------------------------------


def public_generation(row: dict | None) -> dict | None:
    if not row:
        return None
    return {
        "id": row["id"],
        "status": row["status"],
        "stage": row.get("stage"),
        "week_start": P._iso(row.get("week_start")),
        "trigger": row.get("trigger"),
        "started_at": P._iso(row.get("started_at")),
        "heartbeat_at": P._iso(row.get("heartbeat_at")),
        "finished_at": P._iso(row.get("finished_at")),
        "progress": row.get("progress") if row.get("status") == "running" else None,
        "error_code": row.get("error_code"),
        "error": row.get("error"),
    }


def _week_of(row: dict) -> Period:
    start = row.get("week_start")
    if isinstance(start, str):
        start = date.fromisoformat(start[:10])
    return Period("week", start)


def public_report(row: dict, output: dict | None, translation: dict) -> dict:
    output = output or row.get("output") or {}
    validation = row.get("validation") or {}
    week = _week_of(row)
    return {
        "id": row["id"],
        "week_start": week.start.isoformat(),
        "week_end": week.end.isoformat(),
        "generated_at": P._iso(row.get("finished_at")),
        "trigger": row.get("trigger"),
        "days": output.get("days") or [],
        "missing_days": output.get("missing_days") or [],
        "articles_in_week": output.get("articles_in_week"),
        "summary": output.get("summary") or {},
        "changes": output.get("changes") or {},
        "indicators": output.get("indicators") or {},
        "scenario_review": output.get("scenario_review") or {},
        "misses": output.get("misses") or {},
        "calendar": output.get("calendar") or {},
        # Each article's current certainty label (read at view time, like the
        # newspaper's), in the locale when translated.
        "articles": N._with_certainty(row.get("project_id"), output.get("articles") or {}),
        "validation": {key: {k: v for k, v in (value or {}).items() if k in ("model_called", "error")}
                       for key, value in (validation.get("sections") or {}).items()},
        "provider": row.get("provider"),
        "model": row.get("model"),
        "translation": translation,
    }


def freshness(row: dict, project_id: int, week: Period) -> dict:
    """Whether a saved report still matches its week: the same editions, the
    same articles, the same previous report, the same settings."""
    reasons = []
    editions = fetch_week_editions(project_id, week)
    rows = usable_rows_between(project_id, week.start, week.end)
    if input_fingerprint(week, editions, rows, previous_report(project_id, week)) != row.get("input_fingerprint"):
        reasons.append("evidence_changed")
    if settings_fingerprint() != row.get("settings_fingerprint"):
        reasons.append("settings_changed")
    if cutoff_advanced(row, week, N.today()):
        reasons.append("cutoff_advanced")
    return {"stale": bool(reasons), "reasons": reasons}


def cutoff_advanced(row: dict, week: Period, today: date) -> bool:
    """Whether a report written while its week was running left scenarios
    open that more ended days could now settle: its cutoff is behind the one
    a report written today would use, and some `not_yet` scenario's window
    ran past it."""
    review = (row.get("output") or {}).get("scenario_review") or {}
    saved = _iso_day(review.get("cutoff"))
    if saved is None or saved >= judge_cutoff(week, today):
        return False
    for item in review.get("items") or []:
        end = _iso_day(item.get("window_end"))
        if end is not None and end > saved and any(
                s.get("verdict") == "not_yet" for s in item.get("scenarios") or []):
            return True
    return False


def get_view(project: dict, *, week: Period, locale: str) -> dict:
    """The week's latest successful report (in `locale` when a translation
    is cached - never translating here), its freshness, the week's daily
    editions as they stand now, any generation in flight and a failure newer
    than the report."""
    project_id = int(project["id"])
    _expire_abandoned(project_id, week)
    latest = _fetch_latest(project_id, week, "success")
    running = _fetch_running(project_id, week)
    failed = _fetch_latest(project_id, week, "failed")
    if failed and latest and failed["id"] < latest["id"]:
        failed = None
    report, fresh = None, None
    if latest:
        output, translation = localized_output(latest, locale, translate_missing=False)
        report = public_report(latest, output, translation)
        fresh = freshness(latest, project_id, week)
    today = N.today()
    return {
        "week_start": week.start.isoformat(),
        "week_end": week.end.isoformat(),
        "default_week": default_week().start.isoformat(),
        "today": today.isoformat(),
        "locale": locale,
        "days": day_statuses(week, fetch_week_editions(project_id, week), today),
        "report": report,
        "freshness": fresh,
        "generation": public_generation(running),
        "last_failure": public_generation(failed),
    }


def get_generation(project_id: int, generation_id: int) -> dict | None:
    row = _fetch_by_id(project_id, generation_id)
    if row and row["status"] == "running":
        _expire_abandoned(project_id, _week_of(row))
        row = _fetch_by_id(project_id, generation_id)
    return public_generation(row)


def list_reports(project_id: int, limit: int = 52) -> list[dict]:
    """The weeks with a saved report, newest first."""
    rows = db.fetch_all(
        """
        select distinct on (week_start) id, week_start, finished_at
        from public.sunday_reports
        where project_id = %s and status = 'success'
        order by week_start desc, id desc
        limit %s
        """,
        (int(project_id), max(1, min(int(limit), 260))),
    ) or []
    return [{"id": r["id"], "week_start": P._iso(r["week_start"]), "generated_at": P._iso(r["finished_at"])}
            for r in rows]


def report_exists(project_id: int, report_id: int) -> bool:
    row = db.fetch_one("select 1 as found from public.sunday_reports where project_id = %s and id = %s "
                       "and status = 'success'", (int(project_id), int(report_id)))
    return bool(row)


def report_for_export(project: dict, report_id: int, locale: str) -> dict:
    """A saved report in `locale` for the PDF (translating it when needed)."""
    row = _fetch_by_id(int(project["id"]), int(report_id))
    if not row or row["status"] != "success":
        raise SundayReportError("Sunday Report not found for this project.")
    output, translation = localized_output(row, locale, translate_missing=True)
    return public_report(row, output, translation)
