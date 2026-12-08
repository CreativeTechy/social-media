"""The per-theme pipeline behind AI Predictions (services/reports/predictions.py),
used when a scope's evidence doesn't fit one model call.

One call over the 60 groups that fit is what predictions.py does for a small
scope. For a large one that call never sees most of the coverage, and a
local model asked to find patterns across unrelated snippets does it badly.
So instead:

1. Themes, in code. Every evidence group is assigned to exactly one theme:
   the busiest idea cluster or event site it belongs to (among the
   PREDICTION_MAX_THEMES busiest that have at least PREDICTION_MIN_EVIDENCE
   groups). Groups with neither go to an "other coverage" theme. A partition,
   so no group is paid for twice.
2. Chunks. A theme's items, oldest first, are split into batches that each
   fit the input budget. A theme that fits in one batch skips step 3. Past
   PREDICTION_MAX_CHUNKS_PER_THEME the oldest batches are left out and
   disclosed.
3. Digests. Each batch of a multi-batch theme is condensed by the model into
   a cited timeline / open threads / contradictions digest. Digests are
   cached by their exact input (report_prediction_digests), and batches are
   cut oldest first, so new coverage usually changes only the last batch of
   a theme and a regeneration re-digests just that.
4. Per-theme forecast. The ordinary prediction prompt, scoped to one theme:
   that theme's coverage signals, its digests, and as many of its most
   recent items as still fit. Citations are checked against every item in
   the theme's batches - a digest's ids are as citable as an item's.
5. Combine, in code. The valid predictions of every theme, best supported
   first, at most PREDICTION_THEME_MAX_PICK per theme until MAX_PREDICTIONS
   - so one loud theme can't crowd out the rest.

Digest and theme failures are contained: a batch whose digest fails is
dropped from that theme (disclosed), a theme whose forecast fails yields
nothing. Only a provider failure that would fail every call alike (the
model server unreachable, bad credentials) stops the generation.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from psycopg.types.json import Jsonb

import config
import db
from analysis.json_utils import JSONParseError, parse_json_response
from core.logging import job_id_var, reset_job_id, set_job_id
from llm_client import (
    LLMAuthError, LLMConfigError, LLMConnectionError, LLMEndpointNotFoundError, LLMError, LLMQuotaError,
    chat_completion,
)
from prompt_loader import load_prompt
from services.articles.store import _table_exists

logger = logging.getLogger(__name__)

DIGEST_SYSTEM_PROMPT = load_prompt("report_prediction_digest_system_prompt.txt")
# Bump when the digest prompt or shape changes: it is part of every cache key.
DIGEST_PROMPT_VERSION = "report-prediction-digest-v1"

# Provider failures every other call would hit too - stop instead of
# recording forty identical theme failures.
FATAL_LLM_ERRORS = (LLMConfigError, LLMAuthError, LLMQuotaError, LLMConnectionError, LLMEndpointNotFoundError)

DIGEST_LIMITS = {"timeline": (12, 300), "open_threads": (6, 300), "contradictions": (4, 300)}
DIGEST_SUMMARY_MAX = 800
DIGEST_CACHE_DAYS = 90
# Per theme in the combined list, before the cap is relaxed to fill it.
PREDICTION_THEME_MAX_PICK = 2


class DigestError(ValueError):
    pass


def _predictions():
    # predictions.py imports this module; the reverse is resolved at call time.
    from services.reports import predictions
    return predictions


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --- 1. themes ------------------------------------------------------------------


def _group_candidates(group: dict, context: dict) -> dict[str, tuple[str, str]]:
    """key -> (label, kind) of every idea cluster and event site any member
    of the group was tied to."""
    candidates = {}
    for kind, context_key in (("idea", "themes"), ("event_site", "places")):
        for member in group["members"]:
            for entry in context.get(context_key, {}).get(int(member["id"]), []):
                candidates.setdefault(entry["key"], (entry["label"], kind))
    return candidates


def assign_themes(groups: list[dict], context: dict, *, max_themes: int, min_groups: int) -> list[dict]:
    """[{key, label, kind, groups}], busiest first, every group in exactly one.

    A theme whose groups mostly went to bigger themes can end up below
    min_groups; it is dropped and its groups reassigned, until stable."""
    candidates = [_group_candidates(group, context) for group in groups]
    counts: Counter = Counter(key for c in candidates for key in c)
    viable = [key for key, count in counts.most_common() if count >= min_groups][:max_themes]
    while True:
        rank = {key: index for index, key in enumerate(viable)}
        assigned: dict[str | None, list[int]] = defaultdict(list)
        for index, cand in enumerate(candidates):
            options = [key for key in cand if key in rank]
            assigned[min(options, key=rank.get) if options else None].append(index)
        too_small = [key for key in viable if len(assigned.get(key, ())) < min_groups]
        if not too_small:
            break
        viable = [key for key in viable if key not in too_small]

    labels: dict[str, tuple[str, str]] = {}
    for cand in candidates:
        for key, value in cand.items():
            labels.setdefault(key, value)
    themes = [
        {"key": key, "label": labels[key][0], "kind": labels[key][1], "groups": [groups[i] for i in assigned[key]]}
        for key in viable
    ]
    leftover = [groups[i] for i in assigned.get(None, [])]
    if leftover:
        themes.append({
            "key": "other", "label": "All coverage" if not themes else "Other coverage", "kind": "other",
            "groups": leftover,
        })
    themes.sort(key=lambda t: (t["kind"] == "other", -len(t["groups"])))
    return themes


# --- 2. chunks -------------------------------------------------------------------


def _order_key(item: dict) -> tuple:
    # Undated first, then oldest first: new coverage lands in the last chunk.
    return (item["latest_published"] or "", item["id"])


def chunk_items(items: list[dict], token_budget: int, max_chunks: int) -> tuple[list[list[dict]], int]:
    """(chunks, omitted item count). Each chunk's rendered items fit the
    budget (a single over-budget item still gets a chunk of its own)."""
    P = _predictions()
    chunks: list[list[dict]] = []
    current, used = [], 0
    for item in sorted(items, key=_order_key):
        cost = P._estimate_tokens(P._render_item(item))
        if current and used + cost > token_budget:
            chunks.append(current)
            current, used = [], 0
        current.append(item)
        used += cost
    if current:
        chunks.append(current)
    if len(chunks) > max_chunks:
        dropped = chunks[:-max_chunks]
        return chunks[-max_chunks:], sum(len(c) for c in dropped)
    return chunks, 0


def build_theme_plans(groups: list[dict], items: list[dict], context: dict, *, anchor, horizon_days: int) -> list[dict]:
    """Steps 1-2, plus each theme's own coverage signals. No model call."""
    from services.reports import prediction_signals
    by_id = {item["id"]: item for item in items}
    plans = []
    themes = assign_themes(groups, context, max_themes=config.PREDICTION_MAX_THEMES,
                           min_groups=config.PREDICTION_MIN_EVIDENCE)
    for theme in themes:
        theme_items = [by_id[int(g["rep"]["id"])] for g in theme["groups"]]
        chunks, omitted = chunk_items(theme_items, config.PREDICTION_INPUT_TOKEN_BUDGET,
                                      config.PREDICTION_MAX_CHUNKS_PER_THEME)
        included = {item["id"] for chunk in chunks for item in chunk}
        plans.append({
            "key": theme["key"], "label": theme["label"], "kind": theme["kind"],
            "chunks": chunks,
            "omitted_items": omitted,
            "signals": prediction_signals.compute_signals(
                theme["groups"], context, anchor=anchor, horizon_days=horizon_days, supplied_ids=included,
            ),
            "usable_articles": sum(len(g["members"]) for g in theme["groups"]),
        })
    return plans


# --- 3. digests ------------------------------------------------------------------


def _chunk_dates(chunk: list[dict]) -> tuple[str | None, str | None]:
    dates = sorted(d for d in (i["latest_published"] for i in chunk) if d)
    return (dates[0], dates[-1]) if dates else (None, None)


def _digest_prompt(plan: dict, index: int, chunk: list[dict]) -> str:
    P = _predictions()
    first, last = _chunk_dates(chunk)
    body = "\n\n".join(P._render_item(item) for item in chunk)
    return "\n\n".join([
        f"Theme ({plan['kind'].replace('_', ' ')}): {P._clean(plan['label'], 200)}",
        f"Batch {index + 1} of {len(plan['chunks'])}, {len(chunk)} evidence item(s), "
        f"published {first or 'unknown'} to {last or 'unknown'}.",
        f"<<<EVIDENCE\n{body}\nEVIDENCE>>>",
        "Return the JSON object now.",
    ])


def _digest_entries(raw, key: str, chunk_ids: set[int]) -> list[dict]:
    P = _predictions()
    limit, max_chars = DIGEST_LIMITS[key]
    entries = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        text = P._clean(entry.get("development") if key == "timeline" else entry.get("what"), max_chars)
        ids = [i for i in P._citation_ids(entry.get("evidence_ids"))[0] if i in chunk_ids]
        if not text or not ids:
            continue
        shaped = {"text": text, "evidence_ids": ids}
        if key == "timeline":
            parsed = P._iso_date(entry.get("date"))
            shaped["date"] = parsed.isoformat() if parsed else None
        entries.append(shaped)
    if key == "timeline":
        entries.sort(key=lambda e: e["date"] or "")
    return entries[:limit]


def validate_digest(payload, chunk_ids: set[int]) -> dict:
    """Uncited or wrongly cited entries are dropped; a digest with neither a
    summary nor a single cited development is no digest."""
    P = _predictions()
    if not isinstance(payload, dict):
        raise DigestError("reply is not a JSON object")
    digest = {key: _digest_entries(payload.get(key), key, chunk_ids) for key in DIGEST_LIMITS}
    digest["summary"] = P._clean(payload.get("summary"), DIGEST_SUMMARY_MAX)
    if not digest["summary"] and not digest["timeline"]:
        raise DigestError("digest has no summary and no cited timeline")
    return digest


def _cache_key(plan: dict, prompt: str) -> str:
    return _sha(json.dumps({
        "prompt_version": DIGEST_PROMPT_VERSION, "provider": config.LLM_PROVIDER, "model": config.LLM_CHAT_MODEL,
        "prompt": prompt,
    }, sort_keys=True))


def _cache_ready() -> bool:
    try:
        return bool(config.DATABASE_URL) and _table_exists("report_prediction_digests")
    except Exception:
        return False


def _cache_get(key: str) -> dict | None:
    try:
        row = db.fetch_one(
            "update public.report_prediction_digests set last_used_at = now() "
            "where cache_key = %s returning content",
            (key,),
        )
    except Exception:
        logger.warning("Reading a cached prediction digest failed; digesting again", exc_info=True)
        return None
    return (row or {}).get("content")


def _cache_put(key: str, digest: dict) -> None:
    try:
        db.execute(
            """
            insert into public.report_prediction_digests (cache_key, content, model, prompt_version)
            values (%s, %s, %s, %s)
            on conflict (cache_key) do update set content = excluded.content, last_used_at = now()
            """,
            (key, Jsonb(digest), config.LLM_CHAT_MODEL, DIGEST_PROMPT_VERSION),
        )
    except Exception:
        logger.warning("Caching a prediction digest failed", exc_info=True)


def prune_digest_cache() -> None:
    if not _cache_ready():
        return
    try:
        db.execute(
            "delete from public.report_prediction_digests where last_used_at < now() - make_interval(days => %s)",
            (DIGEST_CACHE_DAYS,),
        )
    except Exception:
        logger.warning("Pruning the prediction digest cache failed", exc_info=True)


def _call_digest_model(prompt: str):
    raw = chat_completion(
        messages=[{"role": "system", "content": DIGEST_SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=config.PREDICTION_MAX_OUTPUT_TOKENS,
        timeout=max(config.LLM_REQUEST_TIMEOUT_SECONDS, config.PREDICTION_LLM_TIMEOUT_SECONDS),
        json_mode=True,
    )
    return parse_json_response(raw)


def digest_chunk(plan: dict, index: int, chunk: list[dict], *, use_cache: bool, heartbeat=None) -> dict:
    """{"digest": {...} | None, "cached": bool, "error": str | None} for one batch."""
    prompt = _digest_prompt(plan, index, chunk)
    key = _cache_key(plan, prompt)
    if use_cache:
        cached = _cache_get(key)
        if cached:
            return {"digest": cached, "cached": True, "error": None}
    chunk_ids = {item["id"] for item in chunk}
    error = None
    for attempt in (1, 2):
        if heartbeat:
            heartbeat()
        try:
            digest = validate_digest(_call_digest_model(prompt), chunk_ids)
            first, last = _chunk_dates(chunk)
            digest.update({"batch": index + 1, "items": len(chunk), "first_published": first,
                           "last_published": last})
            if use_cache:
                _cache_put(key, digest)
            return {"digest": digest, "cached": False, "error": None}
        except FATAL_LLM_ERRORS:
            raise
        except (JSONParseError, DigestError, LLMError) as exc:
            error = str(exc) or exc.__class__.__name__
            logger.warning("Digest of theme %r batch %s rejected on attempt %s: %s",
                           plan["label"], index + 1, attempt, error)
    return {"digest": None, "cached": False, "error": error}


# --- 4. per-theme forecast ----------------------------------------------------------


def _render_digest(digest: dict) -> str:
    P = _predictions()

    def cite(ids):
        return f" [{', '.join(f'E{i}' for i in ids)}]"

    lines = [f"[Digest of batch {digest.get('batch')}: {digest.get('items')} item(s), published "
             f"{digest.get('first_published') or 'unknown'} to {digest.get('last_published') or 'unknown'}]"]
    if digest.get("summary"):
        lines.append(f"Summary: {P._clean(digest['summary'], DIGEST_SUMMARY_MAX)}")
    for key, title in (("timeline", "Timeline"), ("open_threads", "Open threads"),
                       ("contradictions", "Contradictions")):
        if digest.get(key):
            lines.append(f"{title}:")
            for entry in digest[key]:
                when = f"{entry['date']}: " if entry.get("date") else ""
                lines.append(f"- {when}{P._clean(entry['text'], 300)}{cite(entry['evidence_ids'])}")
    return "\n".join(lines)


def _forecast_items(plan: dict, digests: list[dict], budget: int) -> list[dict]:
    """A single-batch theme: all of it. Otherwise the most recent items of
    the batches that still fit beside the digests."""
    if len(plan["chunks"]) == 1:
        return list(plan["chunks"][0])
    P = _predictions()
    remaining = budget - sum(P._estimate_tokens(_render_digest(d)) for d in digests)
    chosen = []
    for item in sorted((i for chunk in plan["chunks"] for i in chunk), key=_order_key, reverse=True):
        cost = P._estimate_tokens(P._render_item(item))
        if cost > remaining:
            break
        chosen.append(item)
        remaining -= cost
    return sorted(chosen, key=_order_key)


def theme_prompt(project: dict, evidence: dict, plan: dict, digests: list[dict], items: list[dict],
                 horizon_days: int, historical: bool, theme_count: int) -> str:
    P = _predictions()
    dates = evidence["dates"]
    max_predictions = config.PREDICTION_THEME_MAX_PREDICTIONS
    lines = [P._project_context(project)] if P._project_context(project) else []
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
        f"Theme ({plan['kind'].replace('_', ' ')}): {P._clean(plan['label'], 200)} - one of {theme_count} theme(s) "
        f"this project's coverage was split into. Forecast only developments within this theme, and give at most "
        f"{max_predictions} prediction(s)."
    )
    total = sum(len(chunk) for chunk in plan["chunks"])
    lines.append(
        f"Evidence: {total} evidence item(s) in this theme, shown as {len(digests)} digest(s) of earlier batches "
        f"and {len(items)} item(s) in full."
    )
    if plan["omitted_items"]:
        lines.append(f"{plan['omitted_items']} older item(s) of this theme were left out to fit the input budget; "
                     "do not assume anything about them.")
    parts = [P._render_signals(plan["signals"], plan["usable_articles"], scope="this theme")]
    if digests:
        parts.append("DIGESTS OF EARLIER BATCHES\n\n" + "\n\n".join(_render_digest(d) for d in digests))
    if items:
        parts.append("EVIDENCE ITEMS\n\n" + "\n\n".join(P._render_item(item) for item in items))
    lines.append("<<<EVIDENCE\n" + "\n\n".join(parts) + "\nEVIDENCE>>>")
    lines.append("Return the JSON object now.")
    return "\n\n".join(lines)


def forecast_theme(project: dict, evidence: dict, plan: dict, digests: list[dict], *, horizon_days: int,
                   historical: bool, theme_count: int, heartbeat=None) -> dict:
    """{"output": {...} | None, "validation": {...}, "error": str | None}."""
    P = _predictions()
    items = _forecast_items(plan, digests, config.PREDICTION_INPUT_TOKEN_BUDGET)
    if not items and not digests:
        return {"output": {"status": "insufficient_evidence", "predictions": [],
                           "insufficient_reason": "Too little of this theme survived digesting."},
                "validation": {"rejected": [], "adjustments": []}, "error": None}
    supplied = {item["id"]: item for chunk in plan["chunks"] for item in chunk}
    window = (evidence["dates"]["start"], evidence["dates"]["end"])
    prompt = theme_prompt(project, evidence, plan, digests, items, horizon_days, historical, theme_count)
    error, last_validation = None, {"rejected": [], "adjustments": []}
    for attempt in (1, 2):
        if heartbeat:
            heartbeat()
        try:
            output, validation = P.validate_output(
                P._call_model(prompt), supplied=supplied, window=window,
                max_predictions=config.PREDICTION_THEME_MAX_PREDICTIONS,
            )
            validation["attempts"] = attempt
            return {"output": output, "validation": validation, "error": None}
        except FATAL_LLM_ERRORS:
            raise
        except (JSONParseError, P.PredictionOutputError, LLMError) as exc:
            error = str(exc) or exc.__class__.__name__
            last_validation = getattr(exc, "validation", None) or last_validation
            logger.warning("Forecast for theme %r rejected on attempt %s: %s", plan["label"], attempt, error)
    return {"output": None, "validation": last_validation, "error": error}


# --- 5. combine ---------------------------------------------------------------------


def combine(theme_results: list[dict], max_predictions: int) -> list[dict]:
    """Best supported first (strength, then independent groups cited, then
    theme size), at most PREDICTION_THEME_MAX_PICK per theme until the
    list would otherwise stay short."""
    return [prediction for prediction, _ in combine_with_plans(theme_results, max_predictions)]


def combine_with_plans(theme_results: list[dict], max_predictions: int) -> list[tuple[dict, dict]]:
    """combine(), keeping each picked prediction's theme plan beside it."""
    P = _predictions()
    candidates = []
    for rank, result in enumerate(theme_results):
        for prediction in ((result.get("output") or {}).get("predictions") or []):
            candidates.append((
                -P.STRENGTHS.index(prediction["evidence_strength"]), -len(prediction["evidence_ids"]), rank,
                len(candidates), prediction, result["plan"],
            ))
    candidates.sort(key=lambda c: c[:4])
    picked, per_theme = [], Counter()
    for cap in (PREDICTION_THEME_MAX_PICK, max_predictions):
        for candidate in candidates:
            if len(picked) >= max_predictions:
                break
            prediction, plan = candidate[4], candidate[5]
            if any(p is prediction for p, _ in picked) or per_theme[plan["key"]] >= cap:
                continue
            picked.append((prediction, plan))
            per_theme[plan["key"]] += 1
    return [({**prediction, "theme": plan["label"], "theme_kind": plan["kind"]}, plan) for prediction, plan in picked]


# --- orchestration --------------------------------------------------------------------


def _pool_map(fn, jobs: list, progress=None) -> list:
    """fn over jobs on PREDICTION_CONCURRENCY workers, results in job order.
    Each worker carries the generation's job id (contextvars don't cross
    threads). A fatal provider error from any job is re-raised after the
    jobs not yet started are cancelled. `progress(done, total)` is called
    once up front and after each job finishes, in whatever order they do."""
    job_id = job_id_var.get()
    lock = threading.Lock()
    finished = [0]

    def run(job):
        token = set_job_id(job_id)
        try:
            return fn(job)
        finally:
            reset_job_id(token)
            if progress:
                with lock:
                    finished[0] += 1
                    progress(finished[0], len(jobs))

    if progress and jobs:
        progress(0, len(jobs))
    with ThreadPoolExecutor(max_workers=max(1, config.PREDICTION_CONCURRENCY)) as pool:
        futures = [pool.submit(run, job) for job in jobs]
        try:
            return [future.result() for future in futures]
        except BaseException:
            for future in futures:
                future.cancel()
            raise


def generate_themed(project: dict, evidence: dict, horizon_days: int, historical: bool, *,
                    heartbeat=None, stage=None, progress=None) -> tuple[dict, dict]:
    """(output, validation) through the per-theme pipeline. Raises
    PredictionOutputError when no theme produced a valid prediction and none
    reported insufficient evidence either."""
    P = _predictions()
    plans = evidence["themes"]
    use_cache = _cache_ready()
    if use_cache:
        prune_digest_cache()

    digest_jobs = [(plan, index, chunk) for plan in plans if len(plan["chunks"]) > 1
                   for index, chunk in enumerate(plan["chunks"])]
    if digest_jobs and stage:
        stage("digesting")
    digest_results = _pool_map(
        lambda job: digest_chunk(job[0], job[1], job[2], use_cache=use_cache, heartbeat=heartbeat), digest_jobs,
        progress=progress,
    )
    digests_by_theme: dict[str, list[dict]] = defaultdict(list)
    digest_stats: dict[str, Counter] = defaultdict(Counter)
    for (plan, _, _), result in zip(digest_jobs, digest_results):
        stats = digest_stats[plan["key"]]
        if result["digest"]:
            digests_by_theme[plan["key"]].append(result["digest"])
            stats["cached" if result["cached"] else "generated"] += 1
        else:
            stats["failed"] += 1

    if stage:
        stage("forecasting")
    theme_results = _pool_map(
        lambda plan: {"plan": plan, **forecast_theme(
            project, evidence, plan, digests_by_theme.get(plan["key"], []), horizon_days=horizon_days,
            historical=historical, theme_count=len(plans), heartbeat=heartbeat,
        )},
        plans,
        progress=progress,
    )

    picked = combine_with_plans(theme_results, P.MAX_PREDICTIONS)
    predictions = [prediction for prediction, _ in picked]
    review = None
    if predictions:
        from services.reports import prediction_review
        window = (evidence["dates"]["start"], evidence["dates"]["end"])
        reviewed, review = prediction_review.review_output(
            {"status": "predictions", "insufficient_reason": None, "predictions": predictions},
            {"rejected": [], "adjustments": []},
            [{item["id"]: item for chunk in plan["chunks"] for item in chunk} for _, plan in picked],
            window, heartbeat=heartbeat, stage=stage, progress=progress,
        )
        predictions = reviewed["predictions"]
    kept_by_theme = Counter(p["theme"] for p in predictions)
    themes_report, rejected, adjustments = [], [], []
    for result in theme_results:
        plan, output, validation = result["plan"], result.get("output"), result.get("validation") or {}
        stats = digest_stats.get(plan["key"], Counter())
        themes_report.append({
            "key": plan["key"], "label": plan["label"], "kind": plan["kind"],
            "items": sum(len(c) for c in plan["chunks"]), "omitted_items": plan["omitted_items"],
            "batches": len(plan["chunks"]),
            "digests_generated": stats["generated"], "digests_cached": stats["cached"],
            "digests_failed": stats["failed"],
            "outcome": (output or {}).get("status") or "failed",
            "insufficient_reason": (output or {}).get("insufficient_reason"),
            "predictions": len((output or {}).get("predictions") or []),
            "kept": kept_by_theme.get(plan["label"], 0),
            "error": result.get("error"),
        })
        rejected += [{"theme": plan["label"], **r} for r in validation.get("rejected") or []]
        adjustments += [{"theme": plan["label"], **a} for a in validation.get("adjustments") or []]

    validation = {"pipeline": "themes", "themes": themes_report, "rejected": rejected, "adjustments": adjustments,
                  "model_called": True}
    if review:
        validation["rejected"] += review["rejected"]
        validation["adjustments"] += review["adjustments"]
        validation["review"] = review.get("review")
        if not predictions:
            return ({"status": "insufficient_evidence", "predictions": [], "insufficient_code": "review_rejected_all",
                     "insufficient_reason": reviewed["insufficient_reason"]}, validation)
    if predictions:
        return {"status": "predictions", "insufficient_reason": None, "predictions": predictions}, validation
    reasons = [t["insufficient_reason"] for t in themes_report if t["outcome"] == "insufficient_evidence"]
    if reasons:
        reason = "No theme had enough evidence for a forecast. " + " ".join(
            f"{t['label']}: {t['insufficient_reason']}" for t in themes_report if t["insufficient_reason"]
        )
        return ({"status": "insufficient_evidence", "insufficient_reason": reason[:P.INSUFFICIENT_REASON_MAX],
                 "predictions": []}, validation)
    raise P.PredictionOutputError("no theme produced a valid prediction", validation=validation)
