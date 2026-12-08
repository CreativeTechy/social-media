#!/usr/bin/env python3
"""Backtest AI Predictions against what a project's later coverage reported.

Operator-run tooling, never called by the running app - see
services/reports/prediction_backtest.py's module docstring for how it works
and what the numbers do and don't mean. It makes model calls (a generation
per run unless --use-saved finds a saved version, plus one judge call per
prediction) through the configured LLM provider, and writes nothing to the
database.

Usage (from backend/):
    python scripts/backtest_predictions.py --project 3
    python scripts/backtest_predictions.py --project 3 --horizon 7 --last 4
    python scripts/backtest_predictions.py --project 3 --run <run-id> --use-saved --json out.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402,F401 - loads backend/.env before database access
from core.logging import configure_logging  # noqa: E402
from services.projects.projects_store import get_project  # noqa: E402
from services.reports import prediction_backtest as B  # noqa: E402
from services.reports.predictions import HORIZONS  # noqa: E402

LABELS = {"happened": "happened", "partly": "partly", "did_not_happen": "didn't", "cannot_tell": "can't tell",
          "failed": "failed"}


def _print_run(result: dict) -> None:
    header = (f"Run #{result.get('sequence_number') or '?'} ({result['run_id']}) - as of {result['anchor']}, "
              f"window {result['window'][0]} to {result['window'][1]}")
    print(header)
    if result["status"] == "window_open":
        print("  skipped: the forecast window hasn't ended yet\n")
        return
    print(f"  predictions: {result.get('source')}")
    if result["status"] == "no_predictions":
        print(f"  no predictions ({result.get('insufficient_reason') or 'insufficient evidence'})\n")
        return
    print(f"  articles published in the window (outside the run's snapshot): {result.get('outcome_articles', 0)}")
    for prediction in result["predictions"]:
        verdict = LABELS.get(prediction.get("verdict") or "failed")
        theme = f" [{prediction['theme']}]" if prediction.get("theme") else ""
        print(f"  - {verdict:<10} {prediction['evidence_strength']:<8}{theme} {prediction['statement']}")
        detail = prediction.get("explanation") or prediction.get("error")
        if detail:
            cites = f" (articles {', '.join(map(str, prediction['evidence_ids']))})" if prediction["evidence_ids"] else ""
            print(f"      {detail}{cites}")
    print()


def _print_tally(summary: dict) -> None:
    print("By evidence strength (hit rate = happened + half of partly, over every verdict except can't tell):")
    print(f"  {'strength':<10}{'happened':>9}{'partly':>8}{'didnt':>7}{'cant':>6}{'failed':>8}{'hit rate':>10}")
    for key, row in summary.items():
        rate = f"{row['hit_rate']:.0%}" if row["hit_rate"] is not None else "-"
        print(f"  {key:<10}{row['happened']:>9}{row['partly']:>8}{row['did_not_happen']:>7}"
              f"{row['cannot_tell']:>6}{row['failed']:>8}{rate:>10}")
    print("\nNot leakage-free: the model may know what happened after a run's date, so these read somewhat "
          "better than live forecasts. Verdicts only reflect what this project's later coverage shows.")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Backtest AI Predictions against later coverage.")
    parser.add_argument("--project", type=int, required=True, help="project id")
    parser.add_argument("--horizon", type=int, default=30, choices=HORIZONS, help="forecast horizon in days")
    runs = parser.add_mutually_exclusive_group()
    runs.add_argument("--run", action="append", dest="run_ids", help="a run id to test (repeatable)")
    runs.add_argument("--last", type=int, help="only the most recent N finished runs")
    parser.add_argument("--use-saved", action="store_true",
                        help="use a run's saved predictions version when there is one instead of generating")
    parser.add_argument("--json", type=Path, help="also write every run's full result to this file")
    args = parser.parse_args(argv)

    configure_logging()
    project = get_project(args.project)
    if not project:
        print(f"Project {args.project} not found.", file=sys.stderr)
        return 1
    available = B.list_runs(args.project)
    if args.run_ids:
        by_id = {str(run["id"]): run for run in available}
        missing = [run_id for run_id in args.run_ids if run_id not in by_id]
        if missing:
            print(f"Not a finished analysis run of this project with a snapshot: {', '.join(missing)}",
                  file=sys.stderr)
            return 1
        selected = [by_id[run_id] for run_id in args.run_ids]
    else:
        selected = available[-args.last:] if args.last else available
    if not selected:
        print("This project has no finished analysis runs to backtest.", file=sys.stderr)
        return 1

    print(f"Backtesting {len(selected)} run(s) of project {args.project} ({project.get('name')}), "
          f"{args.horizon}-day horizon, provider {config.LLM_PROVIDER} / {config.LLM_CHAT_MODEL}\n")
    results = []
    for run in selected:
        result = B.backtest_run(project, run, args.horizon, use_saved=args.use_saved)
        results.append(result)
        _print_run(result)
    summary = B.tally(results)
    _print_tally(summary)
    if args.json:
        args.json.write_text(json.dumps({"project_id": args.project, "horizon_days": args.horizon,
                                         "summary": summary, "runs": results}, indent=2, default=str),
                             encoding="utf-8")
        print(f"\nFull results written to {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
