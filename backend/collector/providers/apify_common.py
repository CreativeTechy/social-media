"""Shared Apify actor-run helper (ported from strata-scraper's
scraper/apify_common.py), used by every apify_* provider.

Apify's one-shot "run-sync-get-dataset-items" endpoint can answer 200 with a
placeholder dataset even when the actor never ran (an exhausted rental quota
reports SUCCEEDED with `{"noResults": true}` items, the reason only on the
run's `statusMessage`). So this starts the run, polls `actor-runs/{id}` until
it finishes, inspects `statusMessage`, and only then reads the dataset.

The token is sent only as an Authorization header to api.apify.com and is
never part of a returned failure reason (see common.redact). Only the
source's own URL or search term goes into an actor's input.
"""

from __future__ import annotations

import threading
import time

import requests

import config
from collector.providers.common import redact

_RUNS_URL = "https://api.apify.com/v2/acts/{actor}/runs"
_RUN_STATUS_URL = "https://api.apify.com/v2/actor-runs/{run_id}"
_DATASET_ITEMS_URL = "https://api.apify.com/v2/datasets/{dataset_id}/items"

_TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}
POLL_INTERVAL_SECONDS = 2.0

# Substrings Apify puts on a run's statusMessage when the block is a
# subscription/credit problem rather than an ordinary failure.
_BILLING_KEYWORDS = (
    "monthly run limit", "subscribe to a paid plan", "usage hard limit", "insufficient credit",
    "insufficient balance", "insufficient funds", "not enough credit", "out of credit",
    "payment required", "rental fee", "free tier", "upgrade your plan", "trial has ended",
)


class ApifyBillingError(Exception):
    """The configured Apify account can't run this actor for a
    subscription/credit reason - nothing on this app's side fixes it."""


class ApifyNotConfigured(Exception):
    """Raised instead of calling Apify without a token."""


def limit(max_items, default: int) -> int:
    """The item cap sent to an actor: the configured actor cap, lowered to
    what the source still has room for."""
    try:
        wanted = int(max_items or 0)
    except (TypeError, ValueError):
        wanted = 0
    return max(1, min(wanted, int(default))) if wanted > 0 else int(default)


def _actor_path(actor: str) -> str:
    # A store slug's "username/actor-name" must use "~" as one path segment.
    return actor.strip("/").replace("/", "~")


def _billing_message(status_message) -> str | None:
    lowered = (status_message or "").lower()
    if any(keyword in lowered for keyword in _BILLING_KEYWORDS):
        return status_message.strip()
    return None


# The latest failure reason, per thread (the spider calls providers from a
# thread pool).
_state = threading.local()


def _fail(reason: str) -> list:
    _state.last_failure = redact(reason)
    return []


def take_last_failure() -> str | None:
    """Why the most recent run_actor_sync() in this thread returned [] for a
    failure rather than a genuinely empty dataset; read-and-clear."""
    reason = getattr(_state, "last_failure", None)
    _state.last_failure = None
    return reason


def run_actor_sync(actor: str, payload: dict, actor_label: str | None = None, timeout: int | None = None) -> list:
    """Run an actor to completion and return its dataset items.

    Raises ApifyNotConfigured without a token (the caller must not have
    called), ApifyBillingError on a subscription/credit block; any other
    failure returns [] with the reason in take_last_failure()."""
    _state.last_failure = None
    if not config.apify_configured():
        raise ApifyNotConfigured("APIFY_API_TOKEN is not set.")
    if not actor:
        return _fail("No Apify actor is configured for this source type.")

    timeout = timeout if timeout is not None else config.APIFY_TIMEOUT_SECONDS
    headers = {"Authorization": f"Bearer {config.APIFY_API_TOKEN}"}
    try:
        start_response = requests.post(_RUNS_URL.format(actor=_actor_path(actor)), headers=headers,
                                       json=payload, timeout=timeout)
        start_response.raise_for_status()
        run = (start_response.json() or {}).get("data") or {}
        run_id = run.get("id")
        if not run_id:
            return _fail("Apify did not return a run id.")
    except Exception as exc:
        return _fail(f"Could not start the Apify run: {exc}")

    deadline = time.monotonic() + timeout
    status = run.get("status")
    status_message = run.get("statusMessage")
    while status not in _TERMINAL_STATUSES and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL_SECONDS)
        try:
            poll = requests.get(_RUN_STATUS_URL.format(run_id=run_id), headers=headers, timeout=timeout)
            poll.raise_for_status()
            run = (poll.json() or {}).get("data") or {}
        except Exception as exc:
            return _fail(f"Could not poll the Apify run: {exc}")
        status = run.get("status")
        status_message = run.get("statusMessage")

    billing = _billing_message(status_message)
    if billing:
        raise ApifyBillingError(redact(f"Apify actor {actor_label or actor!r} could not run: {billing}"))
    if status != "SUCCEEDED":
        return _fail(f"Apify run did not finish successfully (status {status or 'unknown'}).")
    dataset_id = run.get("defaultDatasetId")
    if not dataset_id:
        return _fail("Apify run has no dataset.")
    try:
        items_response = requests.get(_DATASET_ITEMS_URL.format(dataset_id=dataset_id), headers=headers,
                                      timeout=timeout)
        items_response.raise_for_status()
        items = items_response.json()
    except Exception as exc:
        return _fail(f"Could not read the Apify dataset: {exc}")
    if not isinstance(items, list):
        return _fail("Apify dataset was not a list.")
    # Placeholder items an actor writes when it found nothing.
    return [item for item in items if not (isinstance(item, dict) and item.get("noResults"))]
