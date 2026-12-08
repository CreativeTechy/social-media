"""AI Predictions for the Reports page: a few plausible, checkable future
developments drawn from the summaries of the articles in the report's scope,
each with its reasoning, cited articles, evidence strength, assumptions, an
alternative outcome and the signals that would support or weaken it.

Never generated on page load. A generation is an explicit POST that runs in a
daemon thread (the same single-process shape as summary_export_jobs.py), but
its state lives in `report_prediction_versions` rather than process memory:
that row is the job (status/stage/heartbeat) and, once it succeeds, an
immutable version holding the canonical (English) output plus the input
provenance needed to say what it was built on. A failed regeneration is its
own failed row, so the scope's last successful version survives it. A row
whose heartbeat goes quiet for PREDICTION_STALE_MINUTES (a backend restart
mid-generation) is marked abandoned the next time anyone looks, so nothing
stays blocked.

Evidence
--------
The report's own scope: a run's frozen `article_analyses` snapshot for a
run-scoped report, the project's current rows filtered to the period
otherwise - and of those only successfully analyzed articles with a usable
summary. Near-identical coverage is collapsed into one evidence group (a
repeated report is not independent corroboration), and when the groups don't
fit the token budget a disclosed selection - round-robin across sentiment,
most recent first - keeps contradicting minority evidence in. Each item also
carries the structured-extraction news fields (event, actors, claims,
figures, stance) plus its corroboration level, event sites and idea-cluster
themes, and the prompt opens with coverage signals counted in code over
every usable article, not only the supplied ones (prediction_signals.py).
Article text is untrusted data: it is fenced in the prompt and never treated
as instructions.
A scope too large for one call goes through the per-theme pipeline in
prediction_themes.py (themes and batches in code, cached batch digests, one
forecast per theme, combined in code).

Dates
-----
Only a real `published` value is a date here; an upload time never stands in
for an unknown publication date. The forecast anchor is "today" in
REPORT_TIMEZONE for a period scope, and the run's own finish date for a run
scope - a historical outlook from that snapshot, not a current forecast (and
not a leakage-free backtest: the model may know what happened later). The
window is anchor+1 .. anchor+horizon. Evidence cutoff, anchor, window and
generation time are stored separately.

Validation
----------
The model's JSON is checked field by field: allowed values, length limits,
dates inside the window, and every cited id against the evidence actually
supplied. A prediction that fails is dropped and disclosed; output with no
valid prediction fails the generation rather than becoming an empty success.
Evidence strength is capped by how many independent groups a prediction cites,
and no numeric probabilities are accepted.

Freshness
---------
`input_fingerprint` hashes every usable in-scope row's id, summary/title text,
publication date, sentiment and extracted news fields, so a changed summary
makes a version stale even when the article count is unchanged. Certainty,
event sites and themes are not in it: they are recomputed project-wide after
every run, and a version is not stale just because one of those labels moved. `settings_fingerprint` covers the
model, provider, prompt/schema versions and selection limits.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import threading
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from psycopg.types.json import Jsonb

import config
import db
from analysis.json_utils import JSONParseError, parse_json_response
from core.logging import reset_job_id, set_job_id
from llm_client import LLMError, chat_completion
from prompt_loader import load_prompt
from services.i18n.locales import language_instruction
from services.intelligence.intelligence import _fetch_project_rows, filter_rows_for_period, normalize_period
from services.articles.article_analyses import fetch_run_article_rows
from services.reports import prediction_review, prediction_signals, prediction_themes

logger = logging.getLogger(__name__)

PREDICTION_SYSTEM_PROMPT = load_prompt("report_prediction_system_prompt.txt")
TRANSLATION_SYSTEM_PROMPT = load_prompt("report_prediction_translation_system_prompt.txt")

# Bump when the prompt's instructions change meaningfully, or the output
# shape changes - either makes saved versions stale.
PROMPT_VERSION = "report-predictions-v3"
SCHEMA_VERSION = 2

HORIZONS = (7, 30, 90)
DEFAULT_HORIZON = 30
# The period the Reports page opens on (dashboard App.jsx's defaultPeriod for
# /reports) - what start_after_analysis() keeps ready after each run.
AUTO_PERIOD = "all"
STRENGTHS = ("limited", "moderate", "strong")
MAX_PREDICTIONS = 5
# Near-identical summaries above this word-shingle Jaccard similarity are one
# evidence group.
DUPLICATE_SIMILARITY = 0.8
# Evidence older than this many days before the anchor is called out as old.
OLD_EVIDENCE_DAYS = 90

# (min chars, max chars) for each free-text field.
TEXT_LIMITS = {
    "statement": (10, 400),
    "reasoning": (20, 1500),
    "strength_explanation": (10, 600),
    "alternative_outcome": (10, 800),
}
# (max items, max chars per item) for each list-of-text field. They support
# a prediction rather than make it, so a missing list is recorded as an
# adjustment and an over-long one is trimmed - neither discards the forecast.
LIST_LIMITS = {
    "assumptions": (5, 300),
    "supporting_signals": (5, 300),
    "weakening_signals": (5, 300),
}
MAX_CITATIONS = 8
INSUFFICIENT_REASON_MAX = 600

# "70% chance", "probability of 0.7", "odds of 3 to 1", "confidence: 80" - an
# invented number for how likely something is. A percentage that is part of
# the development itself ("inflation above 10%") is not matched.
_PROBABILITY_PATTERN = re.compile(
    r"\b\d{1,3}(?:[.,]\d+)?\s*(?:%|percent|per cent)\s*(?:chance|probability|likelihood|likely|confidence|odds|certain)"
    r"|\b(?:probability|chance|likelihood|odds|confidence)\s*(?:of|is|at|:|=)?\s*(?:about|around|roughly|approximately|~)?\s*\d",
    re.IGNORECASE,
)
_EVIDENCE_FENCE = re.compile(r"<<<\s*EVIDENCE|EVIDENCE\s*>>>", re.IGNORECASE)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WORD = re.compile(r"\w+", re.UNICODE)


class PredictionOutputError(ValueError):
    """The model's reply could not become a valid result."""

    def __init__(self, detail: str, *, validation: dict | None = None):
        super().__init__(detail)
        self.validation = validation or {}


class PredictionScopeError(ValueError):
    pass


# --- scope ---------------------------------------------------------------------


def normalize_horizon(value) -> int:
    try:
        horizon = int(value)
    except (TypeError, ValueError):
        raise PredictionScopeError(f"horizon_days must be one of {HORIZONS}")
    if horizon not in HORIZONS:
        raise PredictionScopeError(f"horizon_days must be one of {HORIZONS}")
    return horizon


def scope_key(period: str | None, run: dict | None) -> str:
    return f"run:{run['id']}" if run else f"period:{normalize_period(period)}"


def _report_tz():
    from services.reports.report_data import report_timezone
    return report_timezone()


def _today(now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(_report_tz()).date()


def _as_datetime(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def forecast_dates(run: dict | None, horizon_days: int, now: datetime | None = None) -> dict:
    """The anchor policy: today in REPORT_TIMEZONE for a period scope; the
    run's finish (or creation) date for a run scope."""
    if run:
        when = _as_datetime(run.get("finished_at")) or _as_datetime(run.get("created_at"))
        anchor = when.astimezone(_report_tz()).date() if when else _today(now)
        basis = "run_snapshot"
    else:
        anchor = _today(now)
        basis = "generation_date"
    return {
        "anchor": anchor,
        "start": anchor + timedelta(days=1),
        "end": anchor + timedelta(days=horizon_days),
        "basis": basis,
    }


# --- evidence ------------------------------------------------------------------


def _scope_rows(project_id: int, period: str | None, run: dict | None) -> list[dict]:
    if run:
        return fetch_run_article_rows(project_id, run["id"]) or []
    return filter_rows_for_period(_fetch_project_rows(project_id) or [], normalize_period(period))


def _summary_text(row: dict) -> str:
    return str(row.get("summary") or (row.get("insight_json") or {}).get("summary") or "").strip()


def _clean(text, limit: int | None = None) -> str:
    """Untrusted document text made safe to fence inside the prompt: control
    characters and anything resembling the evidence fence are removed."""
    value = _CONTROL_CHARS.sub(" ", str(text or ""))
    value = _EVIDENCE_FENCE.sub(" ", value)
    value = re.sub(r"\s+", " ", value).strip()
    if limit and len(value) > limit:
        value = value[:limit].rsplit(" ", 1)[0] + "..."
    return value


def _published_date(row: dict) -> date | None:
    """The real publication date only - never created_at (the upload time)."""
    parsed = _as_datetime(row.get("published"))
    return parsed.date() if parsed else None


def _document_ref(row: dict) -> dict:
    source_url = str(row.get("source_url") or "")
    document_id = None
    match = re.match(r"^document://project-document/(\d+)$", source_url)
    if match:
        document_id = int(match.group(1))
    from services.reports.report_data import _source_label
    return {"label": _source_label(row), "document_id": document_id, "source_url": source_url or None}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def usable_rows(rows: list[dict]) -> tuple[list[dict], dict]:
    """Successfully analyzed rows with a summary, plus why the rest were left out."""
    usable, not_analyzed, no_summary = [], 0, 0
    for row in rows:
        if row.get("id") is None:
            continue
        if str(row.get("analysis_status") or "").lower() != "success":
            not_analyzed += 1
            continue
        if not _summary_text(row):
            no_summary += 1
            continue
        usable.append(row)
    return usable, {"not_analyzed": not_analyzed, "no_summary": no_summary}


def input_fingerprint(scope: str, rows: list[dict]) -> str:
    """Over everything a forecast could depend on in every usable row, in id
    order - not just how many there are."""
    parts = []
    for row in sorted(rows, key=lambda r: int(r["id"])):
        published = _published_date(row)
        parts.append([
            int(row["id"]),
            _sha(f"{row.get('title') or ''}\n{_summary_text(row)}"),
            published.isoformat() if published else None,
            str(row.get("sentiment") or "").lower(),
            str(row.get("source_url") or ""),
            _sha(json.dumps(_structured_fields(row), sort_keys=True, default=str)),
        ])
    return _sha(json.dumps({"scope": scope, "rows": parts}, separators=(",", ":")))


def _structured_fields(row: dict) -> dict:
    """The extracted news fields the prompt shows beside a summary."""
    insight = row.get("insight_json") if isinstance(row.get("insight_json"), dict) else {}
    return {key: insight.get(key) for key in ("event", "actors", "claims", "figures", "stance")}


def settings_fingerprint(horizon_days: int) -> str:
    return _sha(json.dumps({
        "provider": config.LLM_PROVIDER,
        "model": config.LLM_CHAT_MODEL,
        "prompt_version": PROMPT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "horizon_days": horizon_days,
        "max_evidence": config.PREDICTION_MAX_EVIDENCE,
        "token_budget": config.PREDICTION_INPUT_TOKEN_BUDGET,
        "summary_chars": config.PREDICTION_SUMMARY_MAX_CHARS,
        "min_evidence": config.PREDICTION_MIN_EVIDENCE,
        "pipeline": config.PREDICTION_PIPELINE,
        "max_themes": config.PREDICTION_MAX_THEMES,
        "max_chunks_per_theme": config.PREDICTION_MAX_CHUNKS_PER_THEME,
        "theme_max_predictions": config.PREDICTION_THEME_MAX_PREDICTIONS,
        "digest_prompt_version": prediction_themes.DIGEST_PROMPT_VERSION,
        "review": config.PREDICTION_REVIEW_ENABLED and prediction_review.REVIEW_PROMPT_VERSION,
    }, sort_keys=True))


def _shingles(text: str) -> frozenset:
    tokens = [t.lower() for t in _WORD.findall(text)]
    if len(tokens) < 3:
        return frozenset(tokens)
    return frozenset(" ".join(tokens[i:i + 3]) for i in range(len(tokens) - 2))


def group_duplicates(rows: list[dict], threshold: float = DUPLICATE_SIMILARITY) -> list[dict]:
    """Collapses near-identical coverage (same story repeated across
    documents, or pasted twice) into one evidence group. The representative
    is the earliest-dated report; candidates are found through a shingle
    index so a large scope isn't compared pairwise."""
    ordered = sorted(rows, key=lambda r: (_published_date(r) or date.max, int(r["id"])))
    groups: list[dict] = []
    index: dict[str, list[int]] = {}
    for row in ordered:
        # Summary only: titles of split-out articles vary even when the
        # reported content is the same.
        shingles = _shingles(_summary_text(row))
        match = None
        if shingles:
            shared = Counter(g for s in shingles for g in index.get(s, ()))
            for group_index, overlap in shared.most_common(25):
                rep = groups[group_index]["_shingles"]
                if overlap / len(shingles | rep) >= threshold:
                    match = group_index
                    break
        if match is None:
            groups.append({"rep": row, "members": [row], "_shingles": shingles})
            for s in shingles:
                index.setdefault(s, []).append(len(groups) - 1)
        else:
            groups[match]["members"].append(row)
    return groups


def _group_dates(group: dict) -> tuple[date | None, date | None]:
    dates = [d for d in (_published_date(m) for m in group["members"]) if d]
    return (min(dates), max(dates)) if dates else (None, None)


def _evidence_item(group: dict, context: dict | None = None) -> dict:
    rep = group["rep"]
    first, last = _group_dates(group)
    published = _published_date(rep)
    documents = []
    for member in group["members"]:
        label = _document_ref(member)["label"]
        if label not in documents:
            documents.append(label)
    return {
        "id": int(rep["id"]),
        "title": _clean(rep.get("title"), 300) or None,
        "summary": _clean(_summary_text(rep), config.PREDICTION_SUMMARY_MAX_CHARS),
        "summary_sha256": _sha(_summary_text(rep)),
        "published": published.isoformat() if published else None,
        "latest_published": last.isoformat() if last else None,
        "earliest_published": first.isoformat() if first else None,
        "sentiment": str(rep.get("sentiment") or "neutral").lower(),
        "document": _document_ref(rep),
        "group_size": len(group["members"]),
        "member_ids": sorted(int(m["id"]) for m in group["members"]),
        "documents": documents,
        "structure": prediction_signals.item_structure(group, context or {}),
    }


def _render_item(item: dict) -> str:
    meta = [
        f"published {item['published']}" if item["published"] else "publication date unknown",
        f"sentiment {item['sentiment']}",
        f"document: {_clean(item['document']['label'], 120)}",
    ]
    incident = item.get("incident")
    if incident:
        # One real event reported by many articles (services/incidents/), as
        # the Newspaper groups its evidence; this summary is its first report.
        meta.append(
            f"incident reported by {item['group_size']} article(s) here, {incident['article_count']} in all from "
            f"{incident['independent_sources']} independent outlet(s), latest {item['latest_published'] or 'undated'}"
        )
    elif item["group_size"] > 1:
        meta.append(
            f"coverage group of {item['group_size']} near-identical reports across "
            f"{len(item['documents'])} document(s), latest {item['latest_published'] or 'undated'}"
        )
    structure = item.get("structure") or {}
    certainty = (incident or {}).get("certainty") or structure.get("certainty")
    if certainty:
        meta.append(f"corroboration {certainty}")
    lines = [f"[E{item['id']}] " + " | ".join(meta)]
    if item["title"]:
        lines.append(f"Title: {item['title']}")
    lines.append(f"Summary: {item['summary']}")
    lines += _render_structure(structure)
    if incident:
        lines += _render_incident(incident)
    return "\n".join(lines)


def _render_incident(incident: dict) -> list[str]:
    parts = [_clean(incident.get("title"), 300)]
    if incident.get("place"):
        parts.append(f"at {_clean(incident['place'], 120)}")
    start, end = incident.get("event_date_start"), incident.get("event_date_end")
    if start:
        parts.append(f"event date {start}" + (f" to {end}" if end and end != start else ""))
    lines = ["Incident: " + ", ".join(p for p in parts if p)]
    figures = []
    for figure in incident.get("figures") or []:
        values = "; ".join(_clean(v, 60) for v in figure.get("values") or [])
        status = {"disagree": " (outlets disagree)", "changed_over_time": " (changed over time)"}.get(
            figure.get("status"), "")
        if values:
            figures.append(f"{_clean(figure.get('label'), 80)}: {values}{status}")
    if figures:
        lines.append("Figures across outlets: " + " | ".join(figures))
    return lines


def _render_structure(structure: dict) -> list[str]:
    lines = []
    event = structure.get("event")
    if event:
        when = f" (event date {_clean(event['event_date'], 10)})" if event.get("event_date") else ""
        lines.append(f"Event: {_clean(event['what'], 300)}{when}")
    actors = []
    for actor in structure.get("actors") or []:
        detail = ", ".join(_clean(v, 80) for v in (actor.get("type"), actor.get("role")) if _clean(v))
        actors.append(_clean(actor["name"], 120) + (f" ({detail})" if detail else ""))
    if actors:
        lines.append("Actors: " + "; ".join(actors))
    for claim in structure.get("claims") or []:
        lines.append(f"Claim by {_clean(claim['attributed_to'], 120)}: \"{_clean(claim['claim'], 300)}\"")
    figures = [f"{_clean(f['label'], 80)}: {_clean(f['value'], 60)}" for f in structure.get("figures") or []]
    if figures:
        lines.append("Figures: " + "; ".join(figures))
    stance = structure.get("stance")
    if stance:
        target = _clean(stance.get("target"), 120)
        lines.append(f"Stance: {stance['position']}" + (f" toward {target}" if target else ""))
    if structure.get("places"):
        lines.append("Event sites: " + "; ".join(_clean(p, 120) for p in structure["places"]))
    if structure.get("themes"):
        lines.append("Themes: " + "; ".join(_clean(t, 120) for t in structure["themes"]))
    return lines


def _render_signal_entries(entries: list[dict]) -> list[str]:
    lines = []
    for entry in entries:
        cite = f" [{', '.join(f'E{i}' for i in entry['evidence_ids'])}]" if entry["evidence_ids"] else ""
        lines.append(f"- {_clean(entry['label'], 120)}: recent {entry['recent']}, before {entry['prior']}, "
                     f"{entry['trend']}{cite}")
    return lines


def _render_signals(signals: dict, usable_articles: int, scope: str = "scope") -> str:
    recent, prior, volume = signals["recent"], signals["prior"], signals["volume"]
    lines = [
        f"COVERAGE SIGNALS - counted by code over all {usable_articles} usable article(s) in {scope}, not only the "
        "evidence items below. Counts are independent reports (near-identical coverage counted once). They "
        "measure how much was reported, not how often something actually happened.",
        f"Comparison: recent = {recent['start']} to {recent['end']}; before = {prior['start']} to {prior['end']} "
        f"({signals['window_days']} days each).",
        f"Volume: recent {volume['recent_groups']} report(s) ({volume['recent_articles']} article(s)), before "
        f"{volume['prior_groups']} ({volume['prior_articles']} article(s)) - {volume['trend']}. "
        f"{volume['undated_groups']} report(s) have no publication date and are not counted.",
        "Reports per week, oldest first: "
        + ", ".join(f"{w['week_start']}: {w['groups']}" for w in signals["weekly"]),
    ]
    sentiment = signals["sentiment"]
    if sentiment["recent"] or sentiment["prior"]:
        def mix(counts):
            return ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))) or "none"
        lines.append(f"Sentiment of reports: recent {mix(sentiment['recent'])}; before {mix(sentiment['prior'])}.")
    for key, title in (("themes", "Themes"), ("actors", "Actors"), ("places", "Event sites")):
        if signals[key]:
            lines.append(f"{title} (reports recent / before, trend, example evidence):")
            lines += _render_signal_entries(signals[key])
    if signals.get("supplied_certainty"):
        lines.append("Corroboration of the evidence items below: " + ", ".join(
            f"{k} {v}" for k, v in sorted(signals["supplied_certainty"].items(), key=lambda kv: (-kv[1], kv[0]))
        ) + ".")
    return "\n".join(lines)


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def select_evidence(items: list[dict], max_items: int, token_budget: int) -> tuple[list[dict], dict]:
    """All of it when it fits. Otherwise round-robin across sentiment buckets,
    most recent first within each, until the item cap or token budget - so a
    minority sentiment (often the contradicting evidence) keeps a seat even
    when one sentiment dominates the scope."""
    costs = {item["id"]: _estimate_tokens(_render_item(item)) for item in items}
    if len(items) <= max_items and sum(costs.values()) <= token_budget:
        selected = items
        strategy = "all"
    else:
        buckets: dict[str, list[dict]] = {}
        for item in items:
            buckets.setdefault(item["sentiment"], []).append(item)
        for bucket in buckets.values():
            bucket.sort(key=lambda i: (i["latest_published"] or "", i["id"]), reverse=True)
        order = sorted(buckets, key=lambda k: (-len(buckets[k]), k))
        selected, used = [], 0
        while len(selected) < max_items and any(buckets.values()):
            progressed = False
            for key in order:
                bucket = buckets[key]
                while bucket:
                    candidate = bucket.pop(0)
                    if used + costs[candidate["id"]] <= token_budget:
                        selected.append(candidate)
                        used += costs[candidate["id"]]
                        progressed = True
                        break
                if len(selected) >= max_items:
                    break
            if not progressed:
                break
        strategy = "sentiment_round_robin_recent"
    selected = sorted(selected, key=lambda i: (i["published"] or "9999", i["id"]))
    return selected, {
        "strategy": strategy,
        "max_items": max_items,
        "token_budget": token_budget,
        "estimated_tokens": sum(costs[i["id"]] for i in selected),
        "omitted_groups": len(items) - len(selected),
    }


def build_evidence(project_id: int, period: str | None, run: dict | None, horizon_days: int,
                   now: datetime | None = None) -> dict:
    """Everything a generation needs, and what its provenance records."""
    key = scope_key(period, run)
    rows = _scope_rows(project_id, period, run)
    usable, excluded = usable_rows(rows)
    groups = group_duplicates(usable)
    context = prediction_signals.fetch_article_context(project_id, [row["id"] for row in usable])
    items = [_evidence_item(group, context) for group in groups]
    selected, selection = select_evidence(
        items, config.PREDICTION_MAX_EVIDENCE, config.PREDICTION_INPUT_TOKEN_BUDGET,
    )
    dates = forecast_dates(run, horizon_days, now)
    themes = None
    if _use_theme_pipeline(selection):
        themes = prediction_themes.build_theme_plans(
            groups, items, context, anchor=dates["anchor"], horizon_days=horizon_days,
        )
        selected = sorted((i for plan in themes for chunk in plan["chunks"] for i in chunk),
                          key=lambda i: (i["published"] or "9999", i["id"]))
        selection = {
            "strategy": "themes",
            "themes": len(themes),
            "token_budget": config.PREDICTION_INPUT_TOKEN_BUDGET,
            "omitted_groups": len(items) - len(selected),
        }
    signals = prediction_signals.compute_signals(
        groups, context, anchor=dates["anchor"], horizon_days=horizon_days,
        supplied_ids={item["id"] for item in selected},
    )
    supplied_dates = sorted(d for d in (i["latest_published"] for i in selected) if d)
    earliest_dates = sorted(d for d in (i["earliest_published"] for i in selected) if d)
    old_cutoff = (dates["anchor"] - timedelta(days=OLD_EVIDENCE_DAYS)).isoformat()
    coverage = {
        "scope_articles": len(rows),
        "usable_articles": len(usable),
        "excluded_not_analyzed": excluded["not_analyzed"],
        "excluded_no_summary": excluded["no_summary"],
        "evidence_groups": len(items),
        "duplicates_collapsed": len(usable) - len(items),
        "supplied_groups": len(selected),
        "supplied_articles": sum(i["group_size"] for i in selected),
        "undated_supplied": sum(1 for i in selected if not i["latest_published"]),
        "old_supplied": sum(1 for i in selected if i["latest_published"] and i["latest_published"] < old_cutoff),
        "after_anchor_supplied": sum(
            1 for i in selected if i["latest_published"] and i["latest_published"] > dates["anchor"].isoformat()
        ),
        "selection": selection,
    }
    return {
        "scope_key": key,
        "items": selected,
        "coverage": coverage,
        "signals": signals,
        "themes": themes,
        "dates": dates,
        "evidence_start": earliest_dates[0] if earliest_dates else None,
        "evidence_cutoff": supplied_dates[-1] if supplied_dates else None,
        "input_fingerprint": input_fingerprint(key, usable),
        "settings_fingerprint": settings_fingerprint(horizon_days),
    }


def _use_theme_pipeline(selection: dict) -> bool:
    if config.PREDICTION_PIPELINE == "themes":
        return True
    return config.PREDICTION_PIPELINE == "auto" and selection["omitted_groups"] > 0


def _project_context(project: dict) -> str:
    name = _clean(project.get("name"), 200)
    keywords = [_clean(k, 80) for k in (project.get("keywords") or []) if str(k or "").strip()]
    parts = [f"Project: {name}"] if name else []
    if keywords:
        parts.append(f"Topics of interest: {', '.join(keywords[:20])}")
    return " | ".join(parts)


def build_user_prompt(project: dict, evidence: dict, horizon_days: int, historical: bool) -> str:
    dates = evidence["dates"]
    coverage = evidence["coverage"]
    lines = [_project_context(project)] if _project_context(project) else []
    if historical:
        lines.append(
            f"This is a historical outlook as of {dates['anchor'].isoformat()} (the date of the analysis run "
            "snapshot). Reason only from the evidence below as it stood then; do not use anything you may know "
            "about later events."
        )
    lines.append(
        f"Forecast window: {dates['start'].isoformat()} to {dates['end'].isoformat()} "
        f"(the {horizon_days} days after the anchor date {dates['anchor'].isoformat()})."
    )
    lines.append(
        f"Evidence: {coverage['supplied_groups']} evidence item(s) standing for {coverage['supplied_articles']} "
        f"article(s); latest known publication date {evidence['evidence_cutoff'] or 'unknown'}; "
        f"{coverage['undated_supplied']} item(s) have no known publication date."
    )
    if coverage["selection"]["omitted_groups"]:
        lines.append(
            f"{coverage['selection']['omitted_groups']} further evidence item(s) were left out to fit the input "
            "budget; do not assume anything about them."
        )
    # Signals sit inside the fence: their theme/actor/place labels are
    # document text too.
    body = "\n\n".join(_render_item(item) for item in evidence["items"])
    if evidence.get("signals"):
        body = _render_signals(evidence["signals"], coverage["usable_articles"]) + "\n\nEVIDENCE ITEMS\n\n" + body
    lines.append(f"<<<EVIDENCE\n{body}\nEVIDENCE>>>")
    lines.append("Return the JSON object now.")
    return "\n\n".join(lines)


# --- output validation -----------------------------------------------------------


_CITATION = re.compile(r"\s*\[?E?(\d+)\]?\s*", re.IGNORECASE)


def _citation_ids(value) -> tuple[list[int], list]:
    """(ids, unreadable entries). Small local models write citations in
    whatever shape comes to mind - "E12", "12, 14", {"id": 12} - so each
    readable entry is kept and only the unreadable ones are set aside."""
    if value is None or value == "":
        return [], []
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        value = str(value).split(",")
    if not isinstance(value, list):
        return [], [value]
    ids, unreadable = [], []
    for raw in value:
        if isinstance(raw, dict):
            raw = raw.get("id", raw.get("evidence_id"))
        parsed = None
        if isinstance(raw, int) and not isinstance(raw, bool):
            parsed = raw
        elif isinstance(raw, str) and _CITATION.fullmatch(raw):
            parsed = int(_CITATION.fullmatch(raw).group(1))
        if parsed is None:
            unreadable.append(raw)
        elif parsed not in ids:
            ids.append(parsed)
    return ids, unreadable


def _text_field(prediction: dict, key: str, reasons: list[str]) -> str | None:
    value = prediction.get(key)
    low, high = TEXT_LIMITS[key]
    if not isinstance(value, str) or not value.strip():
        reasons.append(f"{key}: missing")
        return None
    value = value.strip()
    if len(value) < low or len(value) > high:
        reasons.append(f"{key}: length {len(value)} outside {low}-{high}")
        return None
    return value


def _list_field(prediction: dict, key: str, reasons: list[str], adjustments: list[dict]) -> list[str] | None:
    value = prediction.get(key)
    high, item_max = LIST_LIMITS[key]
    if value is None or value == "" or value == []:
        adjustments.append({"field": key, "reason": "not provided"})
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        reasons.append(f"{key}: expected a list of strings")
        return None
    items = [v.strip() for v in value if v.strip()]
    if any(len(v) > item_max for v in items):
        reasons.append(f"{key}: an item is longer than {item_max} characters")
        return None
    if len(items) > high:
        adjustments.append({"field": key, "reason": f"kept the first {high} of {len(items)}"})
        items = items[:high]
    if not items:
        adjustments.append({"field": key, "reason": "not provided"})
    return items


def _iso_date(value) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _validate_prediction(raw, *, supplied: dict[int, dict], window: tuple[date, date]) -> tuple[dict | None, list[str], list[dict]]:
    reasons: list[str] = []
    adjustments: list[dict] = []
    if not isinstance(raw, dict):
        return None, ["not an object"], adjustments

    texts = {key: _text_field(raw, key, reasons) for key in TEXT_LIMITS}
    lists = {key: _list_field(raw, key, reasons, adjustments) for key in LIST_LIMITS}

    strength = str(raw.get("evidence_strength") or "").strip().lower()
    if strength not in STRENGTHS:
        reasons.append("evidence_strength: not one of limited/moderate/strong")

    start, end = _iso_date(raw.get("timeframe_start")), _iso_date(raw.get("timeframe_end"))
    if not start or not end:
        reasons.append("timeframe: missing or not an ISO date")
    elif start > end:
        reasons.append("timeframe: start is after end")
    elif start < window[0] or end > window[1]:
        reasons.append(f"timeframe: {start}..{end} is outside the forecast window {window[0]}..{window[1]}")

    # Only supplied ids are ever shown as citations. A miscited id (a small
    # model writing 6078 between the real 6077 and 6079) is dropped and
    # disclosed rather than discarding the whole forecast; with no supplied
    # id left the prediction has no evidence behind it and is rejected.
    cited, unreadable = _citation_ids(raw.get("evidence_ids"))
    unknown = [i for i in cited if i not in supplied]
    cited = [i for i in cited if i in supplied]
    if not cited:
        reasons.append(
            f"evidence_ids: {unknown} were not in the supplied evidence" if unknown
            else "evidence_ids: missing or malformed"
        )
    else:
        if unknown or unreadable:
            adjustments.append({"field": "evidence_ids", "reason": "dropped ids not in the supplied evidence",
                                "ids": unknown + [str(u) for u in unreadable]})
        if len(cited) > MAX_CITATIONS:
            # A widely reported pattern just gets its first MAX_CITATIONS
            # references shown.
            adjustments.append({"field": "evidence_ids", "reason": f"kept the first {MAX_CITATIONS} of {len(cited)}",
                                "ids": cited[MAX_CITATIONS:]})
            cited = cited[:MAX_CITATIONS]

    contradicting, unreadable_contra = _citation_ids(raw.get("contradicting_evidence_ids"))
    unknown_contra = [i for i in contradicting if i not in supplied]
    if unknown_contra or unreadable_contra:
        contradicting = [i for i in contradicting if i in supplied]
        adjustments.append({"field": "contradicting_evidence_ids", "reason": "dropped ids not in the supplied evidence",
                            "ids": unknown_contra + [str(u) for u in unreadable_contra]})
    overlap = [i for i in contradicting if i in cited]
    if overlap:
        contradicting = [i for i in contradicting if i not in cited]
        adjustments.append({"field": "contradicting_evidence_ids", "reason": "removed ids also cited as support",
                            "ids": overlap})

    for key, value in list(texts.items()) + [(k, " ".join(v)) for k, v in lists.items() if v]:
        if value and _PROBABILITY_PATTERN.search(value):
            reasons.append(f"{key}: contains a numeric probability")

    if reasons:
        return None, reasons, adjustments

    capped, reason = cap_strength(strength, cited, supplied)
    if capped != strength:
        adjustments.append({"field": "evidence_strength", "from": strength, "to": capped, "reason": reason})
        strength = capped

    return {
        "statement": texts["statement"],
        "timeframe_start": start.isoformat(),
        "timeframe_end": end.isoformat(),
        "reasoning": texts["reasoning"],
        "evidence_ids": cited,
        "evidence_strength": strength,
        "strength_explanation": texts["strength_explanation"],
        "assumptions": lists["assumptions"],
        "alternative_outcome": texts["alternative_outcome"],
        "contradicting_evidence_ids": contradicting,
        "supporting_signals": lists["supporting_signals"],
        "weakening_signals": lists["weakening_signals"],
    }, [], adjustments


def cap_strength(strength: str, cited: list[int], supplied: dict[int, dict]) -> tuple[str, str]:
    """(strength, reason) - the strength the citations can actually carry:
    each cited id is a whole de-duplicated group, but strong still needs
    three of them, moderate two, and evidence with no known date can't carry
    more than limited. Never raises a strength."""
    dated = [i for i in cited if supplied[i].get("latest_published")]
    allowed = "strong" if len(cited) >= 3 else "moderate" if len(cited) == 2 else "limited"
    if not dated:
        allowed = "limited"
    if STRENGTHS.index(strength) > STRENGTHS.index(allowed):
        return allowed, f"{len(cited)} independent evidence group(s) cited, {len(dated)} dated"
    return strength, ""


def validate_output(payload, *, supplied: dict[int, dict], window: tuple[date, date],
                    max_predictions: int = MAX_PREDICTIONS) -> tuple[dict, dict]:
    """(output, validation). Raises PredictionOutputError when nothing valid
    is left - an all-invalid reply must never read as a successful empty
    forecast."""
    if not isinstance(payload, dict):
        raise PredictionOutputError("reply is not a JSON object")
    status = str(payload.get("status") or "").strip().lower()
    raw_predictions = payload.get("predictions")
    if raw_predictions is None:
        raw_predictions = []
    if not isinstance(raw_predictions, list):
        raise PredictionOutputError("predictions is not a list")

    if status == "insufficient_evidence":
        reason = payload.get("insufficient_reason")
        if not isinstance(reason, str) or not reason.strip():
            raise PredictionOutputError("insufficient_evidence without a reason")
        reason = reason.strip()[:INSUFFICIENT_REASON_MAX]
        if raw_predictions:
            # Contradictory reply: says insufficient but forecasts anyway.
            # Believe the cautious half and disclose what was dropped.
            return (
                {"status": "insufficient_evidence", "insufficient_reason": reason, "predictions": []},
                {"rejected": [{"index": i, "reasons": ["status was insufficient_evidence"]}
                              for i in range(len(raw_predictions))], "adjustments": []},
            )
        return ({"status": "insufficient_evidence", "insufficient_reason": reason, "predictions": []},
                {"rejected": [], "adjustments": []})

    if status != "predictions":
        raise PredictionOutputError(f"unknown status {status!r}")
    if not raw_predictions:
        raise PredictionOutputError("status is predictions but no predictions were given")

    valid, rejected, adjustments = [], [], []
    for index, raw in enumerate(raw_predictions):
        if len(valid) >= max_predictions:
            rejected.append({"index": index, "reasons": [f"more than {max_predictions} predictions"]})
            continue
        prediction, reasons, adjusted = _validate_prediction(raw, supplied=supplied, window=window)
        if prediction is None:
            rejected.append({"index": index, "reasons": reasons})
        else:
            valid.append(prediction)
            adjustments += [{"index": index, **a} for a in adjusted]
    validation = {"rejected": rejected, "adjustments": adjustments}
    if not valid:
        raise PredictionOutputError("no prediction passed validation", validation=validation)
    return {"status": "predictions", "insufficient_reason": None, "predictions": valid}, validation


# --- persistence -----------------------------------------------------------------

_COLUMNS = """
    id, project_id, scope_key, period, run_id, horizon_days, status, stage, outcome,
    forecast_anchor, forecast_start, forecast_end, evidence_start, evidence_cutoff, is_run_snapshot,
    input_fingerprint, settings_fingerprint, input_provenance, output, validation,
    provider, model, prompt_version, schema_version, requested_locale, requested_by,
    error_code, error, created_at, started_at, heartbeat_at, finished_at, progress
"""


def _expire_abandoned(project_id: int, key: str, horizon_days: int) -> None:
    db.execute(
        """
        update public.report_prediction_versions
           set status = 'failed', error_code = 'abandoned',
               error = 'The generation stopped responding and was abandoned.', finished_at = now()
         where project_id = %s and scope_key = %s and horizon_days = %s and status = 'running'
           and heartbeat_at < now() - make_interval(mins => %s)
        """,
        (int(project_id), key, int(horizon_days), int(config.PREDICTION_STALE_MINUTES)),
    )


def _insert_running(project_id: int, key: str, period: str | None, run_id: str | None, horizon_days: int,
                    locale: str, user_id) -> dict | None:
    return db.fetch_one(
        f"""
        insert into public.report_prediction_versions
            (project_id, scope_key, period, run_id, horizon_days, status, stage,
             provider, model, prompt_version, schema_version, requested_locale, requested_by)
        values (%s, %s, %s, %s, %s, 'running', 'queued', %s, %s, %s, %s, %s, %s)
        on conflict (project_id, scope_key, horizon_days) where status = 'running' do nothing
        returning {_COLUMNS}
        """,
        (int(project_id), key, period, run_id, int(horizon_days), config.LLM_PROVIDER, config.LLM_CHAT_MODEL,
         PROMPT_VERSION, SCHEMA_VERSION, locale, user_id),
    )


def _update(version_id: int, **fields) -> None:
    if not fields:
        return
    assignments, values = [], []
    for key, value in fields.items():
        assignments.append(f"{key} = %s")
        values.append(Jsonb(value) if key in ("input_provenance", "output", "validation", "progress") and value is not None else value)
    db.execute(
        f"update public.report_prediction_versions set {', '.join(assignments)}, heartbeat_at = now() where id = %s",
        (*values, int(version_id)),
    )


def _fetch_running(project_id: int, key: str, horizon_days: int) -> dict | None:
    return db.fetch_one(
        f"""select {_COLUMNS} from public.report_prediction_versions
            where project_id = %s and scope_key = %s and horizon_days = %s and status = 'running'
            order by id desc limit 1""",
        (int(project_id), key, int(horizon_days)),
    )


def _fetch_latest(project_id: int, key: str, horizon_days: int, status: str) -> dict | None:
    return db.fetch_one(
        f"""select {_COLUMNS} from public.report_prediction_versions
            where project_id = %s and scope_key = %s and horizon_days = %s and status = %s
            order by id desc limit 1""",
        (int(project_id), key, int(horizon_days), status),
    )


def _fetch_version(project_id: int, version_id: int) -> dict | None:
    return db.fetch_one(
        f"select {_COLUMNS} from public.report_prediction_versions where project_id = %s and id = %s",
        (int(project_id), int(version_id)),
    )


def _load_translation(version_id: int, locale: str) -> dict | None:
    row = db.fetch_one(
        "select content from public.report_prediction_translations where version_id = %s and locale = %s",
        (int(version_id), locale),
    )
    return (row or {}).get("content")


def _save_translation(version_id: int, locale: str, content: dict) -> None:
    db.execute(
        """
        insert into public.report_prediction_translations (version_id, locale, content, model)
        values (%s, %s, %s, %s)
        on conflict (version_id, locale) do update
           set content = excluded.content, model = excluded.model
        """,
        (int(version_id), locale, Jsonb(content), config.LLM_CHAT_MODEL),
    )


def _spawn(target, name: str) -> None:
    threading.Thread(target=target, name=name, daemon=True).start()


# --- generation --------------------------------------------------------------------


def _call_model(user_prompt: str) -> object:
    raw = chat_completion(
        messages=[
            {"role": "system", "content": PREDICTION_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.2,
        max_tokens=config.PREDICTION_MAX_OUTPUT_TOKENS,
        timeout=max(config.LLM_REQUEST_TIMEOUT_SECONDS, config.PREDICTION_LLM_TIMEOUT_SECONDS),
        json_mode=True,
    )
    return parse_json_response(raw)


def generate_output(project: dict, evidence: dict, horizon_days: int, historical: bool,
                    heartbeat=None, stage=None, progress=None) -> tuple[dict, dict]:
    """(output, validation) for already-built evidence. Below the minimum
    number of independent evidence groups the model is not asked at all. A
    malformed or all-invalid reply gets one more attempt before failing.
    `heartbeat()` is called before each attempt, so a slow model doesn't
    make a live generation look abandoned; `stage(name)` and
    `progress(done, total)` report which step is running and how far it is."""
    if len(evidence["items"]) < config.PREDICTION_MIN_EVIDENCE:
        return (
            {"status": "insufficient_evidence", "predictions": [],
             "insufficient_reason": None, "insufficient_code": "too_few_evidence_groups"},
            {"rejected": [], "adjustments": [], "model_called": False},
        )
    if evidence.get("themes"):
        return prediction_themes.generate_themed(
            project, evidence, horizon_days, historical, heartbeat=heartbeat, stage=stage, progress=progress,
        )
    supplied = {item["id"]: item for item in evidence["items"]}
    window = (evidence["dates"]["start"], evidence["dates"]["end"])
    prompt = build_user_prompt(project, evidence, horizon_days, historical)
    last_error: PredictionOutputError | None = None
    for attempt in (1, 2):
        if heartbeat:
            heartbeat()
        try:
            payload = _call_model(prompt)
            output, validation = validate_output(payload, supplied=supplied, window=window)
            validation["attempts"] = attempt
            validation["model_called"] = True
            break
        except (JSONParseError, PredictionOutputError) as exc:
            last_error = exc if isinstance(exc, PredictionOutputError) else PredictionOutputError(str(exc))
            logger.warning("Prediction output rejected on attempt %s: %s", attempt, exc)
    else:
        raise last_error
    return prediction_review.review_output(
        output, validation, [supplied] * len(output["predictions"]), window, heartbeat=heartbeat, stage=stage,
        progress=progress,
    )


def start_generation(project: dict, *, period: str | None, run: dict | None, horizon_days: int,
                     locale: str, user_id) -> dict:
    """Starts a generation for this scope and horizon, or returns the one
    already in flight (`deduplicated: True`)."""
    project_id = int(project["id"])
    key = scope_key(period, run)
    _expire_abandoned(project_id, key, horizon_days)
    existing = _fetch_running(project_id, key, horizon_days)
    if existing:
        return {"generation": public_generation(existing), "deduplicated": True}
    row = _insert_running(
        project_id, key, None if run else normalize_period(period), run["id"] if run else None,
        horizon_days, locale, user_id,
    )
    if not row:
        # Lost the race to a concurrent request - the unique index let only one in.
        existing = _fetch_running(project_id, key, horizon_days)
        return {"generation": public_generation(existing) if existing else None, "deduplicated": True}
    _spawn(
        lambda: _run_generation(row["id"], project, period, run, horizon_days, locale),
        name=f"report-predictions-{row['id']}",
    )
    return {"generation": public_generation(row), "deduplicated": False}


def planned_steps(evidence: dict, locale: str | None) -> list[str]:
    """The stages this generation will go through, in order - what the
    dashboard draws as its stepper. Review and translation can still be
    skipped at run time (nothing to review, insufficient evidence)."""
    steps = ["collecting"]
    if any(len(plan["chunks"]) > 1 for plan in evidence.get("themes") or []):
        steps.append("digesting")
    steps.append("forecasting")
    if config.PREDICTION_REVIEW_ENABLED and len(evidence["items"]) >= config.PREDICTION_MIN_EVIDENCE:
        steps.append("reviewing")
    if locale and locale != config.DEFAULT_LOCALE:
        steps.append("translating")
    return steps


class _GenerationProgress:
    """The running row's `stage` plus its `progress` column: the planned
    steps and the current step's done/total. Ticks arrive from pool worker
    threads, so the state is guarded by a lock."""

    def __init__(self, version_id: int):
        self.version_id = version_id
        self.lock = threading.Lock()
        self.stage_name = "collecting"
        self.state = {"steps": ["collecting", "forecasting"], "done": None, "total": None}

    def _write(self, **fields) -> None:
        _update(self.version_id, stage=self.stage_name, progress=dict(self.state), **fields)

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


def _run_generation(version_id: int, project: dict, period: str | None, run: dict | None,
                    horizon_days: int, locale: str, now: datetime | None = None) -> None:
    token = set_job_id(f"prediction-{version_id}")
    try:
        tracker = _GenerationProgress(version_id)
        tracker.stage("collecting")
        evidence = build_evidence(int(project["id"]), period, run, horizon_days, now)
        dates = evidence["dates"]
        historical = bool(run) and dates["anchor"] < _today(now)
        provenance = {
            "coverage": evidence["coverage"],
            "evidence": _provenance_items(evidence),
            "signals": evidence.get("signals"),
            "anchor_basis": dates["basis"],
            "run": ({"id": run["id"], "sequence_number": run.get("sequence_number"),
                     "finished_at": str(run.get("finished_at") or run.get("created_at") or "") or None}
                    if run else None),
        }
        tracker.plan(
            planned_steps(evidence, locale), items=len(evidence["items"]),
            themes=len(evidence.get("themes") or []), usable=evidence["coverage"].get("usable_articles"),
        )
        tracker.stage(
            "forecasting",
            forecast_anchor=dates["anchor"], forecast_start=dates["start"], forecast_end=dates["end"],
            evidence_start=evidence["evidence_start"], evidence_cutoff=evidence["evidence_cutoff"],
            is_run_snapshot=bool(run), input_fingerprint=evidence["input_fingerprint"],
            settings_fingerprint=evidence["settings_fingerprint"], input_provenance=provenance,
        )
        output, validation = generate_output(
            project, evidence, horizon_days, historical,
            heartbeat=tracker.heartbeat, stage=tracker.stage, progress=tracker.advance,
        )
        if evidence.get("themes"):
            provenance["evidence"] = _provenance_items(evidence, output)
            _update(version_id, input_provenance=provenance)
        if locale and locale != config.DEFAULT_LOCALE and output["status"] == "predictions":
            tracker.stage("translating")
            try:
                _save_translation(version_id, locale, translate_output(output, locale))
            except Exception:
                logger.warning("Translating predictions version %s to %s failed; it can be retried.",
                               version_id, locale, exc_info=True)
        _update(
            version_id, status="success", stage="done", outcome=output["status"], output=output,
            validation=validation, finished_at=datetime.now(timezone.utc),
        )
        logger.info("Predictions version %s finished: %s, %s prediction(s)",
                    version_id, output["status"], len(output["predictions"]))
    except LLMError as exc:
        logger.warning("Predictions version %s failed (%s): %s", version_id, exc.code, exc.detail or exc)
        _fail(version_id, exc.code or "llm_provider_error", _LLM_FAILURE_MESSAGES.get(exc.code, exc.user_message))
    except PredictionOutputError as exc:
        _fail(version_id, "invalid_output",
              "The model's reply did not pass validation, so no predictions were saved.", exc.validation)
    except Exception:
        logger.exception("Predictions version %s failed unexpectedly", version_id)
        _fail(version_id, "unexpected", "Something went wrong while generating predictions.")
    finally:
        reset_job_id(token)


# llm_client's user_message is written for the Copilot chat ("try rephrasing
# your question"), which means nothing on a button-started generation.
_LLM_FAILURE_MESSAGES = {
    "llm_invalid_response": (
        "The model's reply was empty or cut off before it finished. A reasoning model can use up its whole "
        "output budget thinking - raise PREDICTION_MAX_OUTPUT_TOKENS and try again."
    ),
    "llm_timeout": (
        "The model didn't answer in time. A busy or cold-starting model server can be slow - try again, "
        "or raise PREDICTION_LLM_TIMEOUT_SECONDS."
    ),
}


_SLIM_ITEM_KEYS = ("id", "title", "published", "latest_published", "earliest_published", "sentiment",
                   "summary_sha256", "document", "group_size", "member_ids", "documents")


def _provenance_items(evidence: dict, output: dict | None = None) -> list[dict]:
    """The supplied evidence as provenance. A themed generation can supply
    thousands of items: those its predictions cite keep their full text, the
    rest are recorded by id, date and summary hash."""
    if not evidence.get("themes"):
        return evidence["items"]
    cited = {i for p in (output or {}).get("predictions") or []
             for i in p["evidence_ids"] + p["contradicting_evidence_ids"]}
    return [item if item["id"] in cited else {key: item.get(key) for key in _SLIM_ITEM_KEYS}
            for item in evidence["items"]]


def _fail(version_id: int, code: str, message: str, validation: dict | None = None) -> None:
    try:
        _update(version_id, status="failed", stage="done", error_code=code, error=message,
                validation=validation, finished_at=datetime.now(timezone.utc))
    except Exception:
        logger.exception("Could not record the failure of predictions version %s", version_id)


# --- translation -------------------------------------------------------------------


def _text_paths(output: dict) -> dict[str, str]:
    """Every free-text value of an output, keyed by a stable path. Ids, dates
    and enum values are never included, so they can't change in translation."""
    paths = {}
    if output.get("insufficient_reason"):
        paths["insufficient_reason"] = output["insufficient_reason"]
    for i, prediction in enumerate(output.get("predictions") or []):
        for key in TEXT_LIMITS:
            paths[f"p{i}.{key}"] = prediction[key]
        for key in LIST_LIMITS:
            for j, value in enumerate(prediction[key]):
                paths[f"p{i}.{key}.{j}"] = value
        if prediction.get("theme"):
            paths[f"p{i}.theme"] = prediction["theme"]
    return paths


def translate_output(output: dict, locale: str) -> dict:
    """The same output with only its text rendered into `locale`. Raises when
    the model's reply doesn't carry every key back as a non-empty string."""
    paths = _text_paths(output)
    if not paths:
        return copy.deepcopy(output)
    raw = chat_completion(
        messages=[
            {"role": "system", "content": f"{TRANSLATION_SYSTEM_PROMPT}\n\n{language_instruction(locale)}"},
            {"role": "user", "content": json.dumps(paths, ensure_ascii=False)},
        ],
        temperature=0.0,
        max_tokens=config.PREDICTION_MAX_OUTPUT_TOKENS,
        timeout=max(config.LLM_REQUEST_TIMEOUT_SECONDS, config.PREDICTION_LLM_TIMEOUT_SECONDS),
        json_mode=True,
    )
    translated = parse_json_response(raw)
    if not isinstance(translated, dict) or set(translated) != set(paths) \
            or not all(isinstance(v, str) and v.strip() for v in translated.values()):
        raise PredictionOutputError("translation did not return every field")
    result = copy.deepcopy(output)
    if "insufficient_reason" in translated:
        result["insufficient_reason"] = translated["insufficient_reason"].strip()
    for i, prediction in enumerate(result.get("predictions") or []):
        for key in TEXT_LIMITS:
            prediction[key] = translated[f"p{i}.{key}"].strip()
        for key in LIST_LIMITS:
            prediction[key] = [translated[f"p{i}.{key}.{j}"].strip() for j in range(len(prediction[key]))]
        if prediction.get("theme"):
            prediction["theme"] = translated[f"p{i}.theme"].strip()
    return result


def localized_output(version: dict, locale: str, *, translate_missing: bool) -> tuple[dict | None, dict]:
    """(output, translation status) for a saved version in `locale`."""
    output = version.get("output")
    if not output or locale == config.DEFAULT_LOCALE:
        return output, {"locale": config.DEFAULT_LOCALE, "status": "canonical"}
    if not _text_paths(output):
        return output, {"locale": locale, "status": "not_needed"}
    cached = _load_translation(version["id"], locale)
    if cached:
        return cached, {"locale": locale, "status": "translated"}
    if not translate_missing:
        return output, {"locale": locale, "status": "missing"}
    try:
        content = translate_output(output, locale)
    except Exception:
        logger.warning("Translating predictions version %s to %s failed; showing English.",
                       version["id"], locale, exc_info=True)
        return output, {"locale": config.DEFAULT_LOCALE, "status": "fallback"}
    _save_translation(version["id"], locale, content)
    return content, {"locale": locale, "status": "translated"}


def translate_version(project_id: int, version_id: int, locale: str) -> dict | None:
    version = _fetch_version(project_id, version_id)
    if not version or version["status"] != "success":
        return None
    output, translation = localized_output(version, locale, translate_missing=True)
    return {"version_id": version["id"], "output": output, "translation": translation}


# --- read side ---------------------------------------------------------------------


def _iso(value):
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def public_generation(row: dict | None) -> dict | None:
    if not row:
        return None
    return {
        "id": row["id"],
        "status": row["status"],
        "stage": row.get("stage"),
        "horizon_days": row.get("horizon_days"),
        "scope_key": row.get("scope_key"),
        "started_at": _iso(row.get("started_at")),
        "heartbeat_at": _iso(row.get("heartbeat_at")),
        "finished_at": _iso(row.get("finished_at")),
        "progress": row.get("progress") if row.get("status") == "running" else None,
        "error_code": row.get("error_code"),
        "error": row.get("error"),
    }


def public_version(row: dict, output: dict | None, translation: dict, now: datetime | None = None) -> dict:
    provenance = row.get("input_provenance") or {}
    evidence = [
        {key: item.get(key) for key in (
            "id", "title", "published", "latest_published", "sentiment", "group_size", "member_ids", "documents",
        )} | {"document": item.get("document")}
        for item in provenance.get("evidence") or []
    ]
    anchor = row.get("forecast_anchor")
    anchor_date = anchor if isinstance(anchor, date) else _iso_date(str(anchor or ""))
    validation = row.get("validation") or {}
    return {
        "id": row["id"],
        "scope_key": row["scope_key"],
        "period": row.get("period"),
        "run_id": row.get("run_id"),
        "horizon_days": row["horizon_days"],
        "outcome": row.get("outcome"),
        "generated_at": _iso(row.get("finished_at")),
        "requested_at": _iso(row.get("created_at")),
        "forecast_anchor": _iso(anchor),
        "forecast_start": _iso(row.get("forecast_start")),
        "forecast_end": _iso(row.get("forecast_end")),
        "evidence_start": _iso(row.get("evidence_start")),
        "evidence_cutoff": _iso(row.get("evidence_cutoff")),
        "anchor_basis": provenance.get("anchor_basis"),
        "is_run_snapshot": bool(row.get("is_run_snapshot")),
        "is_historical": bool(row.get("is_run_snapshot")) and bool(anchor_date) and anchor_date < _today(now),
        "run": provenance.get("run"),
        "coverage": provenance.get("coverage"),
        "evidence": evidence,
        "predictions": (output or {}).get("predictions") or [],
        "insufficient_reason": (output or {}).get("insufficient_reason"),
        "insufficient_code": (output or {}).get("insufficient_code"),
        "validation": {
            "rejected_count": len(validation.get("rejected") or []),
            "adjustments": validation.get("adjustments") or [],
            "model_called": validation.get("model_called", True),
            "pipeline": validation.get("pipeline", "single"),
            "review": validation.get("review"),
            "themes": [
                {key: theme.get(key) for key in ("label", "kind", "items", "omitted_items", "outcome", "kept")}
                for theme in validation.get("themes") or []
            ],
        },
        "provider": row.get("provider"),
        "model": row.get("model"),
        "prompt_version": row.get("prompt_version"),
        "schema_version": row.get("schema_version"),
        "input_fingerprint": row.get("input_fingerprint"),
        "translation": translation,
    }


def freshness(row: dict, project_id: int, period: str | None, run: dict | None, now: datetime | None = None) -> dict:
    """Whether a saved version still matches its scope: the same evidence
    content, the same settings, and (for a period scope, whose anchor is
    "today") the same anchor date."""
    reasons = []
    rows = _scope_rows(project_id, period, run)
    usable, _ = usable_rows(rows)
    if input_fingerprint(row["scope_key"], usable) != row.get("input_fingerprint"):
        reasons.append("evidence_changed")
    if settings_fingerprint(int(row["horizon_days"])) != row.get("settings_fingerprint"):
        reasons.append("settings_changed")
    if not run:
        anchor = row.get("forecast_anchor")
        anchor_date = anchor if isinstance(anchor, date) else _iso_date(str(anchor or ""))
        if anchor_date and anchor_date != _today(now):
            reasons.append("anchor_moved")
    return {"stale": bool(reasons), "reasons": reasons}


def get_predictions_view(project: dict, *, period: str | None, run: dict | None, horizon_days: int,
                         locale: str, now: datetime | None = None) -> dict:
    """The scope's latest successful version (in `locale` when a translation
    is cached - never translating here), its freshness, any generation in
    flight, and a failure newer than that version."""
    project_id = int(project["id"])
    key = scope_key(period, run)
    _expire_abandoned(project_id, key, horizon_days)
    latest = _fetch_latest(project_id, key, horizon_days, "success")
    running = _fetch_running(project_id, key, horizon_days)
    failed = _fetch_latest(project_id, key, horizon_days, "failed")
    if failed and latest and failed["id"] < latest["id"]:
        failed = None

    version, fresh = None, None
    if latest:
        output, translation = localized_output(latest, locale, translate_missing=False)
        version = public_version(latest, output, translation, now)
        fresh = freshness(latest, project_id, period, run, now)
    return {
        "scope_key": key,
        "horizon_days": horizon_days,
        "locale": locale,
        "version": version,
        "freshness": fresh,
        "generation": public_generation(running),
        "last_failure": public_generation(failed),
    }


def start_after_analysis(project: dict, *, period: str = AUTO_PERIOD, horizon_days: int = DEFAULT_HORIZON,
                         now: datetime | None = None) -> dict | None:
    """Refresh the Reports page's default view (`AUTO_PERIOD`, default
    horizon) once an analysis run has changed what it covers - the same
    "ready when the report is opened" behavior as the executive summary.
    Skipped while a generation is in flight or the saved version is still
    current, so a run that changed nothing in scope costs no model call."""
    project_id = int(project["id"])
    key = scope_key(period, None)
    _expire_abandoned(project_id, key, horizon_days)
    if _fetch_running(project_id, key, horizon_days):
        return None
    latest = _fetch_latest(project_id, key, horizon_days, "success")
    if latest and not freshness(latest, project_id, period, None, now)["stale"]:
        return None
    return start_generation(
        project, period=period, run=None, horizon_days=horizon_days,
        locale=config.DEFAULT_LOCALE, user_id=None,
    )


def get_generation(project_id: int, generation_id: int) -> dict | None:
    row = _fetch_version(project_id, generation_id)
    if row and row["status"] == "running":
        _expire_abandoned(project_id, row["scope_key"], row["horizon_days"])
        row = _fetch_version(project_id, generation_id)
    return public_generation(row)


def check_version_scope(project_id: int, version_id: int, *, period: str | None, run: dict | None) -> dict:
    """The saved version, or PredictionScopeError when it isn't a successful
    version of this project's report scope."""
    row = _fetch_version(int(project_id), int(version_id))
    if not row or row["status"] != "success":
        raise PredictionScopeError("Prediction version not found for this project.")
    if row["scope_key"] != scope_key(period, run):
        raise PredictionScopeError("Prediction version belongs to a different report scope.")
    return row


def version_for_export(project: dict, version_id: int, *, period: str | None, run: dict | None,
                       locale: str) -> dict:
    """The exact version the page showed, for the PDF. Never generates: a
    missing translation is rendered from that same version (or falls back to
    English). Raises PredictionScopeError for a version from another scope."""
    project_id = int(project["id"])
    row = check_version_scope(project_id, version_id, period=period, run=run)
    output, translation = localized_output(row, locale, translate_missing=True)
    return {
        "version": public_version(row, output, translation),
        "freshness": freshness(row, project_id, period, run),
    }


def latest_for_export(project: dict, *, period: str | None, run: dict | None, locale: str,
                      horizon_days: int = DEFAULT_HORIZON) -> dict:
    """For an export that named no version (the page was still generating,
    or showed nothing): the scope's newest saved version, `horizon_days`
    first, else any horizon. Never generates. {"version", "freshness"}, or
    {"version": None, "generating": bool} when the scope has none saved."""
    project_id = int(project["id"])
    key = scope_key(period, run)
    row = db.fetch_one(
        f"""select {_COLUMNS} from public.report_prediction_versions
            where project_id = %s and scope_key = %s and status = 'success'
            order by (horizon_days = %s) desc, id desc limit 1""",
        (project_id, key, int(horizon_days)),
    )
    if not row:
        _expire_abandoned_scope(project_id, key)
        running = db.fetch_one(
            """select id from public.report_prediction_versions
                where project_id = %s and scope_key = %s and status = 'running' limit 1""",
            (project_id, key),
        )
        return {"version": None, "generating": bool(running)}
    output, translation = localized_output(row, locale, translate_missing=True)
    return {
        "version": public_version(row, output, translation),
        "freshness": freshness(row, project_id, period, run),
    }


def _expire_abandoned_scope(project_id: int, key: str) -> None:
    for horizon in HORIZONS:
        _expire_abandoned(project_id, key, horizon)
