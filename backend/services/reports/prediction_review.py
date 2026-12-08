"""The review pass of AI Predictions (services/reports/predictions.py): after
a draft passes validation, one focused model call per prediction checks it
against the evidence it cites, plus related evidence it doesn't.

Code-side validation can only check that cited ids exist. The reviewer
reads what they say, and can:

- drop the prediction (the evidence doesn't support it);
- remove citations that don't support the statement (none left = dropped);
- add contradicting evidence the draft missed, from the items it was shown;
- lower the evidence strength - never raise it.

It never rewrites text, so a reviewed prediction needs no re-validation and
nothing the reviewer says reaches the output as new prose. Every change is
recorded in `validation` (adjustments with `"stage": "review"`, drops in
`rejected`); afterwards the strength is capped again by what the remaining
citations can carry, and a strong prediction that gained contradicting
evidence becomes moderate.

A review that fails (invalid reply twice, a timeout) keeps the draft as it
was and is counted, the same way a failed digest is: the review sharpens a
forecast, it isn't allowed to lose one. Only a provider failure every call
would hit stops the generation. All drafts dropped is an insufficient-
evidence result rather than a failure: the reviewer said, in effect, that
the evidence doesn't carry a forecast.
"""

from __future__ import annotations

import logging

import config
from analysis.json_utils import JSONParseError, parse_json_response
from llm_client import LLMError, chat_completion
from prompt_loader import load_prompt

logger = logging.getLogger(__name__)

REVIEW_SYSTEM_PROMPT = load_prompt("report_prediction_review_system_prompt.txt")
REVIEW_PROMPT_VERSION = "report-prediction-review-v1"

VERDICTS = ("keep", "revise", "drop")
MAX_ISSUES = 4
ISSUE_MAX_CHARS = 300
# Uncited items shown to the reviewer as candidate contradicting evidence.
MAX_RELATED_ITEMS = 20


class ReviewError(ValueError):
    pass


def _predictions():
    from services.reports import predictions
    return predictions


def _themes():
    from services.reports import prediction_themes
    return prediction_themes


# --- what the reviewer sees ----------------------------------------------------------


def _markers(item: dict) -> set[str]:
    structure = item.get("structure") or {}
    markers = {f"place:{p.casefold()}" for p in structure.get("places") or []}
    markers |= {f"theme:{t.casefold()}" for t in structure.get("themes") or []}
    # `key` is the registry's actor_key; a version saved before the actor
    # registry existed has only the name.
    markers |= {f"actor:{a.get('key') or str(a.get('name') or '').casefold()}" for a in structure.get("actors") or []}
    return markers


def related_items(prediction: dict, supplied: dict[int, dict], budget: int) -> list[dict]:
    """Uncited items most likely to bear on the prediction: those sharing a
    place, theme or actor with what it cites, a different sentiment first
    (where contradictions live), then the most recent. With no structure to
    match on at all, items of a different sentiment stand in."""
    P = _predictions()
    cited_ids = set(prediction["evidence_ids"]) | set(prediction["contradicting_evidence_ids"])
    cited = [supplied[i] for i in cited_ids if i in supplied]
    markers = set().union(*(_markers(item) for item in cited)) if cited else set()
    sentiments = {item["sentiment"] for item in cited}
    candidates = []
    for item in supplied.values():
        if item["id"] in cited_ids:
            continue
        overlap = len(markers & _markers(item)) if markers else 0
        different = item["sentiment"] not in sentiments
        if markers and not overlap:
            continue
        if not markers and not different:
            continue
        candidates.append((overlap, different, item))
    # Most recent first, then (stable) most shared markers and a different
    # sentiment first.
    candidates.sort(key=lambda c: (c[2]["latest_published"] or "", c[2]["id"]), reverse=True)
    candidates.sort(key=lambda c: (-c[0], not c[1]))
    chosen, used = [], 0
    for _, _, item in candidates:
        cost = P._estimate_tokens(P._render_item(item))
        if used + cost > budget or len(chosen) >= MAX_RELATED_ITEMS:
            break
        chosen.append(item)
        used += cost
    return chosen


def review_prompt(prediction: dict, supplied: dict[int, dict], window) -> tuple[str, set[int]]:
    """(prompt, ids shown) for one prediction."""
    P = _predictions()
    cited = [supplied[i] for i in prediction["evidence_ids"] if i in supplied]
    contradicting = [supplied[i] for i in prediction["contradicting_evidence_ids"] if i in supplied]
    used = sum(P._estimate_tokens(P._render_item(i)) for i in cited + contradicting)
    related = related_items(prediction, supplied, max(0, config.PREDICTION_INPUT_TOKEN_BUDGET - used))
    draft = {
        key: prediction[key] for key in (
            "statement", "timeframe_start", "timeframe_end", "reasoning", "evidence_ids", "evidence_strength",
            "strength_explanation", "contradicting_evidence_ids",
        )
    }
    parts = ["CITED AS SUPPORT\n\n" + "\n\n".join(P._render_item(i) for i in cited)]
    if contradicting:
        parts.append("CITED AS CONTRADICTING\n\n" + "\n\n".join(P._render_item(i) for i in contradicting))
    if related:
        parts.append("OTHER RELATED EVIDENCE (not cited)\n\n" + "\n\n".join(P._render_item(i) for i in related))
    prompt = "\n\n".join([
        f"Forecast window: {window[0].isoformat()} to {window[1].isoformat()}.",
        # The draft is model output derived from untrusted text: it stays
        # data, inside the fence with the evidence it cites.
        "<<<EVIDENCE\nDRAFT PREDICTION\n" + P._clean(_json(draft)) + "\n\n" + "\n\n".join(parts) + "\nEVIDENCE>>>",
        "Return the JSON object now.",
    ])
    return prompt, {item["id"] for item in cited + contradicting + related}


def _json(value) -> str:
    import json
    return json.dumps(value, ensure_ascii=False)


# --- applying a review ----------------------------------------------------------------


def apply_review(prediction: dict, reply, *, shown_ids: set[int], supplied: dict[int, dict]) -> tuple[dict | None, dict]:
    """(reviewed prediction or None when dropped, note). Raises ReviewError on
    a reply that isn't a usable review."""
    P = _predictions()
    if not isinstance(reply, dict):
        raise ReviewError("reply is not a JSON object")
    verdict = str(reply.get("verdict") or "").strip().lower()
    if verdict not in VERDICTS:
        raise ReviewError(f"unknown verdict {verdict!r}")
    issues = [P._clean(i, ISSUE_MAX_CHARS) for i in reply.get("issues") or [] if isinstance(i, str) and i.strip()]
    issues = issues[:MAX_ISSUES]
    note = {"verdict": verdict, "issues": issues, "changes": []}
    if verdict == "drop":
        return None, note

    unsupported = set(P._citation_ids(reply.get("unsupported_evidence_ids"))[0])
    missed = P._citation_ids(reply.get("missed_contradicting_ids"))[0]
    cited = [i for i in prediction["evidence_ids"] if i not in unsupported]
    if len(cited) < len(prediction["evidence_ids"]):
        note["changes"].append({"field": "evidence_ids", "removed": [i for i in prediction["evidence_ids"] if i in unsupported]})
    if not cited:
        note["verdict"] = "drop"
        note["issues"] = issues or ["none of the cited evidence supports the statement"]
        return None, note

    contradicting = list(prediction["contradicting_evidence_ids"])
    added = [i for i in missed if i in shown_ids and i in supplied and i not in cited and i not in contradicting]
    if added:
        contradicting = (contradicting + added)[:P.MAX_CITATIONS]
        note["changes"].append({"field": "contradicting_evidence_ids", "added": added})

    strength = prediction["evidence_strength"]
    proposed = str(reply.get("evidence_strength") or "").strip().lower()
    if proposed in P.STRENGTHS and P.STRENGTHS.index(proposed) < P.STRENGTHS.index(strength):
        note["changes"].append({"field": "evidence_strength", "from": strength, "to": proposed, "by": "reviewer"})
        strength = proposed
    if added and strength == "strong":
        note["changes"].append({"field": "evidence_strength", "from": "strong", "to": "moderate",
                                "by": "contradicting evidence added"})
        strength = "moderate"
    capped, reason = P.cap_strength(strength, cited, supplied)
    if capped != strength:
        note["changes"].append({"field": "evidence_strength", "from": strength, "to": capped, "by": reason})
        strength = capped

    if note["changes"] and note["verdict"] == "keep":
        note["verdict"] = "revise"
    return ({**prediction, "evidence_ids": cited, "contradicting_evidence_ids": contradicting,
             "evidence_strength": strength}, note)


def _call_review_model(prompt: str):
    raw = chat_completion(
        messages=[{"role": "system", "content": REVIEW_SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
        temperature=0.0,
        max_tokens=1200,
        timeout=max(config.LLM_REQUEST_TIMEOUT_SECONDS, config.PREDICTION_LLM_TIMEOUT_SECONDS),
        json_mode=True,
    )
    return parse_json_response(raw)


def review_one(prediction: dict, supplied: dict[int, dict], window, heartbeat=None) -> dict:
    """{"prediction": reviewed | None, "note": {...} | None, "error": str | None}."""
    prompt, shown = review_prompt(prediction, supplied, window)
    error = None
    for attempt in (1, 2):
        if heartbeat:
            heartbeat()
        try:
            reviewed, note = apply_review(prediction, _call_review_model(prompt), shown_ids=shown, supplied=supplied)
            return {"prediction": reviewed, "note": note, "error": None}
        except _themes().FATAL_LLM_ERRORS:
            raise
        except (JSONParseError, ReviewError, LLMError) as exc:
            error = str(exc) or exc.__class__.__name__
            logger.warning("Review of prediction %r rejected on attempt %s: %s",
                           prediction["statement"][:60], attempt, error)
    return {"prediction": prediction, "note": None, "error": error}


def review_output(output: dict, validation: dict, supplied_by_prediction: list[dict[int, dict]], window, *,
                  heartbeat=None, stage=None, progress=None) -> tuple[dict, dict]:
    """Reviews every prediction of a validated output; see the module docstring."""
    if not config.PREDICTION_REVIEW_ENABLED or output.get("status") != "predictions" or not output["predictions"]:
        return output, validation
    if stage:
        stage("reviewing")
    jobs = list(zip(output["predictions"], supplied_by_prediction))
    results = _themes()._pool_map(lambda job: review_one(job[0], job[1], window, heartbeat=heartbeat), jobs,
                                     progress=progress)

    kept, stats = [], {"reviewed": len(results), "kept": 0, "revised": 0, "dropped": 0, "failed": 0}
    rejected = list(validation.get("rejected") or [])
    adjustments = list(validation.get("adjustments") or [])
    for index, ((draft, _), result) in enumerate(zip(jobs, results)):
        tag = {"stage": "review", "index": index}
        if draft.get("theme"):
            tag["theme"] = draft["theme"]
        if result["error"]:
            stats["failed"] += 1
            adjustments.append({**tag, "reason": f"review failed, kept unreviewed: {result['error']}"})
            kept.append(result["prediction"])
            continue
        note = result["note"]
        if result["prediction"] is None:
            stats["dropped"] += 1
            rejected.append({**tag, "reasons": ["review: " + ("; ".join(note["issues"]) or "not supported by its evidence")]})
            continue
        stats["revised" if note["verdict"] == "revise" else "kept"] += 1
        adjustments += [{**tag, **change} for change in note["changes"]]
        if note["issues"]:
            adjustments.append({**tag, "reason": "review notes", "issues": note["issues"]})
        kept.append(result["prediction"])

    validation = {**validation, "rejected": rejected, "adjustments": adjustments, "review": stats}
    if not kept:
        return ({"status": "insufficient_evidence", "predictions": [], "insufficient_code": "review_rejected_all",
                 "insufficient_reason": "Every draft prediction was dropped when checked against the evidence it "
                                        "cited."}, validation)
    return {**output, "predictions": kept}, validation
