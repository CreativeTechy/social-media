"""Backtesting AI Predictions (services/reports/predictions.py) against what
the project's own coverage later reported. Operator tooling, driven by
scripts/backtest_predictions.py - nothing in the running app calls it.

For each past analysis run: take the predictions made as of that run's date
(the saved run-scope version, or a fresh generation from the run's frozen
snapshot - never written to report_prediction_versions), wait until the
forecast window has fully passed, then show a judge call each prediction
next to the articles published inside its window and ask whether it
happened. The tally by evidence strength says whether "strong" actually
means more often right than "limited" - what a prompt, model or pipeline
change should move.

What it is not:
- Not leakage-free. A model asked for a historical outlook may still know
  what happened next, so hit rates read somewhat better than live ones.
- Not ground truth. The judge only sees what was uploaded later; "did not
  happen" means "this project's later coverage doesn't show it", and when
  that coverage doesn't touch the subject at all the verdict is
  cannot_tell, which is left out of the hit rate rather than counted wrong.

Outcome articles are the project's current rows with a real publication
date inside the window, excluding anything already in the run's snapshot -
the evidence a forecast was made from can't also be the proof it came true.
"""

from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from datetime import date, datetime

import config
from analysis.json_utils import JSONParseError, parse_json_response
from llm_client import LLMError, chat_completion
from prompt_loader import load_prompt

logger = logging.getLogger(__name__)

JUDGE_SYSTEM_PROMPT = load_prompt("report_prediction_backtest_judge_system_prompt.txt")

VERDICTS = ("happened", "partly", "did_not_happen", "cannot_tell")
# What a verdict is worth in the hit rate; cannot_tell is left out entirely.
VERDICT_SCORES = {"happened": 1.0, "partly": 0.5, "did_not_happen": 0.0}
EXPLANATION_MAX_CHARS = 600
MAX_OUTCOME_ITEMS = 30
_WORD = re.compile(r"\w{4,}", re.UNICODE)
# Words too common in forecast statements to say two texts are about the same thing.
_STOPWORDS = frozenset("""
    about after again also around before being between continue continues could during evidence expected from
    further have into likely more news report reported reports said says such than that their there these they
    this those under until week weeks will window with within would year years
""".split())


class JudgeError(ValueError):
    pass


def _predictions():
    from services.reports import predictions
    return predictions


# --- which predictions --------------------------------------------------------------


def list_runs(project_id: int) -> list[dict]:
    """The project's finished analysis runs that have a snapshot, oldest first."""
    from services.intelligence.intelligence import _fetch_pipeline_runs
    return _fetch_pipeline_runs(project_id) or []


def window_is_over(dates: dict, today: date) -> bool:
    return dates["end"] < today


def predictions_for_run(project: dict, run: dict, horizon_days: int, *, use_saved: bool, now=None) -> dict:
    """{"source", "dates", "output", "evidence_items", "snapshot_ids"} as of the
    run's date. A saved version is used when asked and one exists; otherwise
    the predictions are generated now, in memory."""
    P = _predictions()
    project_id = int(project["id"])
    snapshot_ids = {int(r["id"]) for r in P.fetch_run_article_rows(project_id, run["id"]) or []}
    dates = P.forecast_dates(run, horizon_days, now)
    if use_saved:
        saved = P._fetch_latest(project_id, P.scope_key(None, run), horizon_days, "success")
        if saved and saved.get("output"):
            provenance = saved.get("input_provenance") or {}
            return {"source": f"saved version {saved['id']}", "dates": dates, "output": saved["output"],
                    "evidence_items": {int(i["id"]): i for i in provenance.get("evidence") or []},
                    "snapshot_ids": snapshot_ids}
    evidence = P.build_evidence(project_id, None, run, horizon_days, now)
    output, _ = P.generate_output(project, evidence, horizon_days, historical=True)
    return {"source": "generated", "dates": dates, "output": output,
            "evidence_items": {item["id"]: item for item in evidence["items"]}, "snapshot_ids": snapshot_ids}


# --- what happened next ------------------------------------------------------------------


def outcome_items(project_id: int, dates: dict, exclude_ids: set[int]) -> list[dict]:
    """Evidence items (de-duplicated, with structure) for the articles published
    inside the window, minus the run's own snapshot."""
    from services.intelligence.intelligence import _fetch_project_rows
    from services.reports import prediction_signals
    P = _predictions()
    usable, _ = P.usable_rows(_fetch_project_rows(project_id) or [])
    rows = [
        row for row in usable
        if int(row["id"]) not in exclude_ids
        and (published := P._published_date(row)) and dates["start"] <= published <= dates["end"]
    ]
    groups = P.group_duplicates(rows)
    context = prediction_signals.fetch_article_context(project_id, [row["id"] for row in rows])
    return [P._evidence_item(group, context) for group in groups]


def _words(text: str) -> set[str]:
    return {w.casefold() for w in _WORD.findall(text or "")} - _STOPWORDS


def relevant_outcomes(prediction: dict, cited_items: list[dict], outcomes: list[dict], budget: int) -> list[dict]:
    """The window's articles that bear on this prediction: sharing places,
    themes or actors with what it cited (weighted heaviest) or content words
    with its statement, best match first, within the budget."""
    from services.reports.prediction_review import _markers
    P = _predictions()
    markers = set().union(*(_markers(item) for item in cited_items)) if cited_items else set()
    words = _words(f"{prediction.get('statement')} {prediction.get('reasoning')}")
    scored = []
    for item in outcomes:
        score = 3 * len(markers & _markers(item)) + len(words & _words(f"{item.get('title')} {item.get('summary')}"))
        if score >= 2:
            scored.append((score, item["latest_published"] or "", item["id"], item))
    scored.sort(key=lambda s: (s[0], s[1], s[2]), reverse=True)
    chosen, used = [], 0
    for *_, item in scored[:MAX_OUTCOME_ITEMS]:
        cost = P._estimate_tokens(P._render_item(item))
        if used + cost > budget:
            break
        chosen.append(item)
        used += cost
    return sorted(chosen, key=lambda i: (i["published"] or "9999", i["id"]))


# --- judging ------------------------------------------------------------------------------


def judge_prompt(prediction: dict, dates: dict, outcomes: list[dict]) -> str:
    P = _predictions()
    statement = {key: prediction.get(key) for key in ("statement", "timeframe_start", "timeframe_end")}
    body = "\n\n".join(P._render_item(item) for item in outcomes)
    return "\n\n".join([
        f"Forecast made as of {dates['anchor'].isoformat()} for {dates['start'].isoformat()} to "
        f"{dates['end'].isoformat()}. The articles below were all published inside that window.",
        "<<<EVIDENCE\nPREDICTION\n" + P._clean(_json(statement)) + "\n\nARTICLES PUBLISHED IN THE WINDOW\n\n"
        + body + "\nEVIDENCE>>>",
        "Return the JSON object now.",
    ])


def _json(value) -> str:
    import json
    return json.dumps(value, ensure_ascii=False)


def validate_judgement(reply, shown_ids: set[int]) -> dict:
    P = _predictions()
    if not isinstance(reply, dict):
        raise JudgeError("reply is not a JSON object")
    verdict = str(reply.get("verdict") or "").strip().lower()
    if verdict not in VERDICTS:
        raise JudgeError(f"unknown verdict {verdict!r}")
    ids = [i for i in P._citation_ids(reply.get("evidence_ids"))[0] if i in shown_ids]
    if verdict in ("happened", "partly") and not ids:
        raise JudgeError(f"{verdict} without citing an article from the window")
    return {"verdict": verdict, "evidence_ids": ids,
            "explanation": P._clean(reply.get("explanation"), EXPLANATION_MAX_CHARS)}


def _call_judge_model(prompt: str):
    raw = chat_completion(
        messages=[{"role": "system", "content": JUDGE_SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
        temperature=0.0,
        max_tokens=800,
        timeout=max(config.LLM_REQUEST_TIMEOUT_SECONDS, config.PREDICTION_LLM_TIMEOUT_SECONDS),
        json_mode=True,
    )
    return parse_json_response(raw)


def judge_prediction(prediction: dict, cited_items: list[dict], outcomes: list[dict], dates: dict) -> dict:
    """{"verdict", "evidence_ids", "explanation", "outcomes_shown", "error"}."""
    from services.reports.prediction_themes import FATAL_LLM_ERRORS
    shown = relevant_outcomes(prediction, cited_items, outcomes, config.PREDICTION_INPUT_TOKEN_BUDGET)
    if not shown:
        return {"verdict": "cannot_tell", "evidence_ids": [], "outcomes_shown": 0, "error": None,
                "explanation": "No article published in the window touches this prediction's subject."}
    prompt = judge_prompt(prediction, dates, shown)
    error = None
    for attempt in (1, 2):
        try:
            judgement = validate_judgement(_call_judge_model(prompt), {i["id"] for i in shown})
            return {**judgement, "outcomes_shown": len(shown), "error": None}
        except FATAL_LLM_ERRORS:
            raise
        except (JSONParseError, JudgeError, LLMError) as exc:
            error = str(exc) or exc.__class__.__name__
            logger.warning("Backtest judgement rejected on attempt %s: %s", attempt, error)
    return {"verdict": None, "evidence_ids": [], "explanation": "", "outcomes_shown": len(shown), "error": error}


# --- one run, and the tally ------------------------------------------------------------------


def backtest_run(project: dict, run: dict, horizon_days: int, *, use_saved: bool, today: date | None = None,
                 now: datetime | None = None) -> dict:
    """Everything about one run's backtest; `status` is "judged", "window_open"
    or "no_predictions"."""
    from services.reports.prediction_themes import _pool_map
    P = _predictions()
    today = today or P._today(now)
    dates = P.forecast_dates(run, horizon_days, now)
    result = {"run_id": run["id"], "sequence_number": run.get("sequence_number"), "horizon_days": horizon_days,
              "anchor": dates["anchor"].isoformat(), "window": [dates["start"].isoformat(), dates["end"].isoformat()],
              "predictions": []}
    if not window_is_over(dates, today):
        return {**result, "status": "window_open"}
    made = predictions_for_run(project, run, horizon_days, use_saved=use_saved, now=now)
    result["source"] = made["source"]
    predictions = (made["output"] or {}).get("predictions") or []
    if not predictions:
        return {**result, "status": "no_predictions",
                "insufficient_reason": (made["output"] or {}).get("insufficient_reason")}
    outcomes = outcome_items(int(project["id"]), dates, made["snapshot_ids"])
    result["outcome_articles"] = sum(i["group_size"] for i in outcomes)

    def judge(prediction):
        cited = [made["evidence_items"][i] for i in prediction["evidence_ids"] if i in made["evidence_items"]]
        return judge_prediction(prediction, cited, outcomes, dates)

    for prediction, judgement in zip(predictions, _pool_map(judge, predictions)):
        result["predictions"].append({
            "statement": prediction["statement"], "theme": prediction.get("theme"),
            "evidence_strength": prediction["evidence_strength"],
            "timeframe": [prediction["timeframe_start"], prediction["timeframe_end"]], **judgement,
        })
    return {**result, "status": "judged"}


def tally(run_results: list[dict]) -> dict:
    """{strength or "all": {verdict counts, judged, hit_rate}}. hit_rate =
    (happened + half of partly) / every verdict except cannot_tell; None
    when nothing was judgeable."""
    buckets: dict[str, Counter] = defaultdict(Counter)
    for run in run_results:
        for prediction in run.get("predictions") or []:
            verdict = prediction.get("verdict") or "failed"
            buckets[prediction["evidence_strength"]][verdict] += 1
            buckets["all"][verdict] += 1
    summary = {}
    P = _predictions()
    for key in [*P.STRENGTHS, "all"]:
        counts = buckets.get(key, Counter())
        judged = sum(counts[v] for v in VERDICT_SCORES)
        score = sum(VERDICT_SCORES[v] * counts[v] for v in VERDICT_SCORES)
        summary[key] = {**{v: counts[v] for v in (*VERDICTS, "failed")}, "judged": judged,
                        "hit_rate": round(score / judged, 3) if judged else None}
    return summary
