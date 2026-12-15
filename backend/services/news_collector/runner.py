"""One project's News Collector briefing for one day, end to end.

    indicators -> plan -> retrieve (+ discover) -> screen -> triage -> select
    -> fetch -> write -> save

`screen` is relevance screening of the search candidates against their topic
(local embeddings, no LLM call, screening.py), so off-topic results don't
reach - or pay for - the triage call.

Ported from strata-scraper's services/news_collector/runner.py. What changed:

* It runs as a step of a collection run (collection_step.py), not a
  pipeline_runs row; the briefing is recorded in news_collector_runs, with a
  row per step and per candidate (news_collector_store.py).
* Saved items go through the collection ingestion contract
  (services/collection/ingest.py) under the "news_collector" pseudo source,
  instead of store.save_articles - so each gets an observation, first-seen
  provenance and a project link exactly like a crawled article, and saving
  the same item twice in one run is a no-op.
* Cancellation is the worker's `should_cancel`, checked between every step.
  So is the model: once a call fails in a way every later one would (bad key,
  wrong endpoint, model server down - llm.FATAL_ERRORS) the briefing stops
  at the next step with a note saying so, and still saves what it wrote.

Never raises for an ordinary failure: the outcome says what happened.
"""

from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from itertools import count as counter
from typing import Callable
from urllib.parse import urlparse

import config
from services.collection.ingest import (
    NEWS_COLLECTOR_SOURCE_TYPE,
    OUTCOME_NEW,
    IngestionError,
    ingest_article,
)
from services.news_collector import discovery, news_collector_store as store
from services.news_collector.fetcher import fetch_event
from services.news_collector.indicators import build_indicator_items, indicator_limit
from services.news_collector.llm import BudgetExceeded, LLMUnusable, NewsCollectorLLM
from services.news_collector.models import Event, FetchedPage, NewsCollectorItem
from services.news_collector.retrieval import CandidatePool, SearchStats, retrieve_for_topic
from services.news_collector.screening import screen_news_collector_candidates, screening_mode
from services.news_collector.steps import dedupe_events, plan_queries, select_events, triage_topic, write_item
from services.news_collector.validate import source_url_problems, written_problems
from services.news_collector.window import day_window

logger = logging.getLogger(__name__)

NEWS_COLLECTOR_SOURCE_NAME = "AI News Collector"
# Steps in run order; `position` on news_collector_steps.
STEPS = ("indicators", "plan", "retrieve", "screen", "triage", "select", "fetch", "write", "save")


class NewsCollectorCancelled(Exception):
    pass


class RunNotActive(Exception):
    """Ingestion refused because the collection run is no longer active
    (cancelled or finished underneath the briefing)."""


@dataclass(frozen=True)
class NewsCollectorSettings:
    target_date: date
    language: str
    count: int
    timezone: str


@dataclass
class NewsCollectorOutcome:
    status: str = "running"
    reason: str = ""
    note: str = ""
    candidates: int = 0
    discovered: int = 0
    screened: int = 0
    excluded: int = 0
    dropped: int = 0
    # The rest of the news funnel, so an empty briefing can say where it emptied.
    events: int = 0
    events_selected: int = 0
    events_fetched: int = 0
    written: int = 0
    rejected: int = 0
    saved: int = 0
    articles_new: int = 0
    articles_existing: int = 0
    llm_calls: int = 0
    search_calls: int = 0
    errors: list[str] = field(default_factory=list)


def pseudo_source(project_id: int) -> dict:
    """The News Collector's source as ingestion sees it (no `sources` row)."""
    return {
        "id": None,
        "url": f"news-collector://project/{int(project_id)}",
        "name": NEWS_COLLECTOR_SOURCE_NAME,
        "source_type": NEWS_COLLECTOR_SOURCE_TYPE,
    }


def news_collector_url(source_url: str, day: date, language: str) -> str:
    """The article's identity url: the publisher page plus a fragment.

    `articles.url` is the article identity, so without the fragment a briefing
    summary and the raw article a crawl saved from the same page would be the
    same article (and ingestion would keep whichever came first). The fragment
    keeps the link clickable and names the day and language, so the same
    page can back an Arabic and an English item.
    """
    return f"{source_url}#strata-briefing-{day.strftime('%Y%m%d')}-{language}"


def _published(item: NewsCollectorItem, day: date, tz) -> str:
    # A day-only source must not gain a made-up time on the way out: the
    # store parses a bare date as day precision and a timestamp as exact.
    # Its own day, though, not the briefing's: an indicator observed on
    # Friday is still Friday's figure in a Monday briefing. Day-precision
    # times are noon in the briefing's timezone, so that timezone recovers
    # the calendar day.
    if item.published_at is None:
        return day.isoformat()
    if item.date_precision != "exact":
        return item.published_at.astimezone(tz).date().isoformat()
    return item.published_at.isoformat()


def article_for(item: NewsCollectorItem, settings: NewsCollectorSettings, tz, *, briefing_id: int | None) -> dict:
    """The normalized article ingestion receives for one written item."""
    day, lang = settings.target_date, settings.language
    publisher = item.publisher or (item.sources[0].publisher if item.sources else "") or urlparse(item.source_url).netloc
    return {
        "url": news_collector_url(item.source_url, day, lang),
        "title": item.title,
        "text": item.text,
        "published": _published(item, day, tz),
        "published_timezone": settings.timezone,
        "publisher": publisher,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "origin_metadata": {
            "news_collector": {
                "briefing_id": briefing_id,
                "target_date": day.isoformat(),
                "language": lang,
                "topic": item.topic,
                "kind": item.kind,
                "rank": item.rank,
                "origin": item.origin,
                "source_url": item.source_url,
                "source_urls": [page.url for page in item.sources] or [item.source_url],
            }
        },
    }


def llm_budget(requested_count: int) -> int:
    # 0 = automatic: one write per item, a repair for some, plus the fixed
    # plan/triage/dedupe/discovery calls and the indicator track.
    return config.NEWS_COLLECTOR_MAX_LLM_CALLS or (2 * requested_count + 45)


class BriefingRun:
    def __init__(self, *, project_id: int, collection_run_id: str, briefing_id: int, settings: NewsCollectorSettings,
                 topics, should_cancel: Callable[[], bool], llm: NewsCollectorLLM | None = None):
        self.project_id = int(project_id)
        self.collection_run_id = collection_run_id
        self.briefing_id = briefing_id
        self.settings = settings
        self.topics = topics
        self.window = day_window(settings.target_date, settings.timezone)
        self.should_cancel = should_cancel or (lambda: False)
        self.llm = llm or NewsCollectorLLM(max_calls=llm_budget(settings.count))
        self.stats = SearchStats()
        self.pool = CandidatePool()
        self.outcome = NewsCollectorOutcome()
        self.news_count = settings.count
        self._event_ids = counter(1)
        self._recorded: set[str] = set()

    # -- bookkeeping -----------------------------------------------------------

    def cancel_point(self, *, needs_llm: bool = True):
        if self.should_cancel():
            raise NewsCollectorCancelled()
        if needs_llm:
            self.llm.raise_if_unusable()

    @contextmanager
    def step(self, name: str):
        """Record one step: cancelled (or stopped by an unusable model) before
        it starts, then running -> success/failed/cancelled. `detail` (a dict
        the body fills in) is stored with it."""
        # Saving needs no model, and keeps whatever was written before a call
        # failed for good (an account running out of credit midway).
        self.cancel_point(needs_llm=name != "save")
        self._recorded.add(name)
        store.update_run(self.briefing_id, stage=name, llm_calls=self.llm.calls, search_calls=self.stats.calls)
        store.start_step(self.briefing_id, name, STEPS.index(name))
        detail: dict = {}
        try:
            yield detail
        except NewsCollectorCancelled:
            store.finish_step(self.briefing_id, name, "cancelled", detail)
            raise
        except BudgetExceeded as exc:
            detail["budget_exhausted"] = True
            store.finish_step(self.briefing_id, name, "failed", detail, str(exc))
            raise
        except LLMUnusable as exc:
            detail["llm_unusable"] = True
            store.finish_step(self.briefing_id, name, "failed", detail, str(exc))
            raise
        except Exception as exc:
            store.finish_step(self.briefing_id, name, "failed", detail, f"{type(exc).__name__}: {exc}")
            raise
        store.finish_step(self.briefing_id, name, "success", detail)

    def skip(self, name: str, why: str):
        self._recorded.add(name)
        store.skip_step(self.briefing_id, name, STEPS.index(name), {"reason": why})

    def next_event_id(self):
        return next(self._event_ids)

    # -- stages ----------------------------------------------------------------

    def gather(self, topics, detail: dict):
        plan = plan_queries(self.llm, topics, self.window)
        detail["queries"] = {key: sum(len(terms) for terms in langs.values()) for key, langs in plan.items()}
        return plan

    def retrieve(self, topics, plan, detail: dict):
        per_topic = {}
        for topic in topics:
            self.cancel_point()
            extra = discovery.discover_for_topic(self.llm, topic, self.window, self.settings.language, self.stats)
            self.outcome.discovered += sum(len(rows) for _, _, rows in extra)
            per_topic[topic.key] = retrieve_for_topic(
                self.pool, topic, plan.get(topic.key) or {}, self.window, self.stats, extra_batches=extra
            )
        self.outcome.candidates = sum(len(items) for items in per_topic.values())
        store.save_candidates(self.briefing_id, [c for items in per_topic.values() for c in items])
        detail.update(candidates=self.outcome.candidates, discovered=self.outcome.discovered,
                      per_topic={key: len(items) for key, items in per_topic.items()},
                      search_calls=self.stats.calls, search_errors=len(self.stats.errors))
        store.update_run(self.briefing_id, candidates_found=self.outcome.candidates,
                         candidates_discovered=self.outcome.discovered)
        return per_topic

    def screen(self, topics, per_topic, detail: dict):
        """Screen each topic's candidates before its triage call. Local
        embedding only. In enforce mode a clearly off-topic candidate never
        reaches triage; any failure sends that topic's candidates on."""
        mode = screening_mode()
        detail["mode"] = mode
        store.update_run(self.briefing_id, screening_mode=mode)
        if mode == "off":
            return per_topic
        kept_by_topic = {}
        for topic in topics:
            self.cancel_point()
            candidates = per_topic.get(topic.key) or []
            try:
                kept, summary = screen_news_collector_candidates(
                    self.project_id, topic, candidates, run_id=self.collection_run_id, mode=mode,
                )
            except Exception as exc:
                logger.warning("news collector: relevance screening failed for topic %s", topic.key, exc_info=True)
                self.outcome.errors.append(f"screen {topic.key}: {type(exc).__name__}")
                kept, summary = candidates, {}
            kept_by_topic[topic.key] = kept
            self.outcome.screened += summary.get("screened", 0)
            self.outcome.excluded += summary.get("excluded", 0)
            self.outcome.dropped += summary.get("dropped", 0)
            store.mark_screening(self.briefing_id, summary.get("decisions") or {})
        detail.update(screened=self.outcome.screened, excluded=self.outcome.excluded, dropped=self.outcome.dropped)
        store.update_run(self.briefing_id, candidates_screened=self.outcome.screened,
                         candidates_excluded=self.outcome.excluded, candidates_dropped=self.outcome.dropped)
        return kept_by_topic

    def triage(self, topics, per_topic, detail: dict) -> list[Event]:
        def run(topic):
            try:
                return triage_topic(self.llm, topic, per_topic.get(topic.key) or [], self.window, self.next_event_id)
            except BudgetExceeded:
                raise
            except Exception as exc:
                logger.warning("news collector: triage failed for topic %s: %s", topic.key, type(exc).__name__)
                self.outcome.errors.append(f"triage {topic.key}: {type(exc).__name__}")
                return []

        with ThreadPoolExecutor(max_workers=config.NEWS_COLLECTOR_LLM_CONCURRENCY) as executor:
            results = list(executor.map(run, topics))
        events = [event for topic_events in results for event in topic_events]
        # Ids were handed out in whatever order the threads finished. They are
        # the tie-breaker between equally important events, so renumber them
        # in topic order: the same day must select the same events every run.
        for new_id, event in enumerate(events, start=1):
            event.id = new_id
        detail["events"] = len(events)
        return events

    def fetch(self, events: list[Event], detail: dict) -> list[tuple[Event, list[FetchedPage]]]:
        with ThreadPoolExecutor(max_workers=config.NEWS_COLLECTOR_FETCH_CONCURRENCY) as executor:
            pages = list(executor.map(lambda e: fetch_event(e, self.pool.by_id, self.window), events))
        fetched = [(event, found) for event, found in zip(events, pages) if found]
        self.outcome.events_fetched = len(fetched)
        detail.update(events=len(events), events_with_pages=len(fetched),
                      pages=sum(len(found) for _event, found in fetched))
        return fetched

    def write_one(self, event: Event, pages: list[FetchedPage]) -> NewsCollectorItem | None:
        lang = self.settings.language
        fetched = {page.url for page in pages}
        problems = None
        for _attempt in range(2):
            written = write_item(self.llm, event, pages, self.window, lang, problems)
            problems = written_problems(written, lang) + source_url_problems(pages[0].url, fetched)
            if not problems:
                return NewsCollectorItem(
                    rank=0,
                    topic=event.topic,
                    title=written["title"],
                    text=written["text"],
                    source_url=pages[0].url,
                    published_at=pages[0].published_at,
                    date_precision=pages[0].date_precision,
                    origin=pages[0].origin,
                    publisher=pages[0].publisher,
                    sources=pages,
                )
        logger.info("news collector: dropped event %s: %s", event.id, "; ".join(problems or []))
        self.outcome.rejected += 1
        return None

    def write(self, fetched, detail: dict) -> list[NewsCollectorItem]:
        """Write in order until `news_count` items pass, a batch at a time."""
        items: list[NewsCollectorItem] = []
        batch_size = config.NEWS_COLLECTOR_LLM_CONCURRENCY
        queue = list(fetched)
        try:
            with ThreadPoolExecutor(max_workers=batch_size) as executor:
                while queue and len(items) < self.news_count:
                    self.cancel_point()
                    need = self.news_count - len(items)
                    batch, queue = queue[: min(batch_size, need)], queue[min(batch_size, need):]
                    futures = [executor.submit(self.write_one, event, pages) for event, pages in batch]
                    budget_hit = False
                    for future in futures:
                        try:
                            item = future.result()
                        except BudgetExceeded:
                            budget_hit = True
                            continue
                        except Exception as exc:
                            self.outcome.errors.append(f"write: {type(exc).__name__}")
                            continue
                        if item is not None:
                            items.append(item)
                    if budget_hit:
                        raise BudgetExceeded("LLM call budget reached while writing")
        finally:
            detail.update(written=len(items), rejected=self.outcome.rejected)
        return items

    def save(self, items: list[NewsCollectorItem], detail: dict) -> int:
        """Ingest the written items in rank order. Returns how many written
        items could not be stored. A run that stopped being active (cancelled
        underneath us) stops the save with RunNotActive."""
        seen, unique = set(), []
        for item in items:
            if item.source_url not in seen:
                seen.add(item.source_url)
                unique.append(item)
        source = pseudo_source(self.project_id)
        unstored = 0
        for rank, item in enumerate(unique, start=1):
            item.rank = rank
            article = article_for(item, self.settings, self.window.tz, briefing_id=self.briefing_id)
            try:
                result = ingest_article(self.project_id, self.collection_run_id, source, article)
            except IngestionError as exc:
                if exc.code in ("run_not_active", "run_not_found"):
                    raise RunNotActive(exc.code) from exc
                unstored += 1
                self.outcome.errors.append(f"save: {exc.code}")
                continue
            # A duplicate_in_run was saved by an earlier attempt of this same
            # run; add_item keeps that attempt's recorded outcome.
            store.add_item(self.briefing_id, article_id=result.article_id, rank=rank, topic=item.topic,
                           kind=item.kind, origin=item.origin, source_url=item.source_url,
                           outcome="new" if result.outcome == OUTCOME_NEW else "existing")
        counts = store.item_counts(self.briefing_id)
        self.outcome.saved = counts["saved"]
        self.outcome.articles_new = counts["articles_new"]
        self.outcome.articles_existing = counts["articles_existing"]
        detail.update(items=len(unique), saved=self.outcome.saved, articles_new=self.outcome.articles_new,
                      articles_existing=self.outcome.articles_existing, unstored=unstored)
        if unstored:
            self.outcome.errors.append(f"save: {unstored} of {len(unique)} written items were not stored")
        return unstored

    def indicators(self, topic) -> list[NewsCollectorItem]:
        return build_indicator_items(
            self.llm,
            topic,
            self.settings.target_date,
            self.settings.timezone,
            self.settings.language,
            self.stats,
            limit=min(self.settings.count, indicator_limit(self.settings.count, topic)),
        )

    # -- driver ----------------------------------------------------------------

    def execute(self) -> NewsCollectorOutcome:
        """Run every step. Raises NewsCollectorCancelled / RunNotActive;
        any other exception is the caller's to record as a failure."""
        news_topics = [topic for topic in self.topics if topic.kind == "news"]
        indicator_topic = next((topic for topic in self.topics if topic.kind == "indicators"), None)
        news_items: list[NewsCollectorItem] = []
        indicator_items: list[NewsCollectorItem] = []
        budget_reason = ""
        unusable_reason = ""
        try:
            # Indicators first: they count toward the requested total, so the
            # news track only needs to fill what they leave.
            if indicator_topic is not None:
                with self.step("indicators") as detail:
                    indicator_items = self.indicators(indicator_topic)
                    detail["items"] = len(indicator_items)
            else:
                self.skip("indicators", "no_indicator_topic")
            self.news_count = max(0, self.settings.count - len(indicator_items))
            if news_topics and self.news_count:
                with self.step("plan") as detail:
                    plan = self.gather(news_topics, detail)
                with self.step("retrieve") as detail:
                    per_topic = self.retrieve(news_topics, plan, detail)
                with self.step("screen") as detail:
                    per_topic = self.screen(news_topics, per_topic, detail)
                with self.step("triage") as detail:
                    events = self.triage(news_topics, per_topic, detail)
                with self.step("select") as detail:
                    events = dedupe_events(self.llm, events)
                    self.outcome.events = len(events)
                    slack = max(3, math.ceil(self.news_count * 0.5))
                    selected = select_events(events, news_topics, self.news_count + slack)
                    self.outcome.events_selected = len(selected)
                    store.mark_events(self.briefing_id, events, {event.id for event in selected})
                    detail.update(events=len(events), selected=len(selected))
                    store.update_run(self.briefing_id, events_selected=len(selected))
                with self.step("fetch") as detail:
                    fetched = self.fetch(selected, detail)
                with self.step("write") as detail:
                    news_items = self.write(fetched, detail)
            else:
                why = "no_news_topics" if not news_topics else "indicators_filled_count"
                for name in ("plan", "retrieve", "screen", "triage", "select", "fetch", "write"):
                    self.skip(name, why)
        except BudgetExceeded as exc:
            budget_reason = str(exc)
            logger.warning("news collector: %s - saving what was written", exc)
        except LLMUnusable as exc:
            unusable_reason = str(exc)
            # The steps it never reached show as skipped, not missing.
            for name in STEPS[:-1]:
                if name not in self._recorded:
                    self.skip(name, "llm_unusable")
        if not unusable_reason and self.llm.fatal_error is not None:
            # Went unusable during the last step run (write, or every topic of
            # triage...): no step starts after it to notice.
            try:
                self.llm.raise_if_unusable()
            except LLMUnusable as exc:
                unusable_reason = str(exc)
        if unusable_reason:
            logger.warning("news collector: %s - saving what was written", unusable_reason)
        self.outcome.written = len(news_items) + len(indicator_items)
        store.update_run(self.briefing_id, items_written=self.outcome.written, items_rejected=self.outcome.rejected)
        # News ranked by importance first, then the indicators in template order.
        to_save = news_items + indicator_items
        unstored = 0
        if to_save:
            with self.step("save") as detail:
                unstored = self.save(to_save, detail)
        else:
            self.skip("save", "nothing_written")
        self._conclude(to_save, budget_reason, unstored, unusable_reason)
        return self.outcome

    def empty_note(self) -> str:
        """Why a briefing saved nothing: the first error, else the step where
        the news funnel ran dry. Without it a triage that failed on every topic
        and a genuinely quiet day read the same."""
        o = self.outcome
        head = f"No verifiable items for {self.settings.target_date.isoformat()} ({o.candidates} candidates found)"
        if o.errors:
            more = f" (+{len(o.errors) - 1} more errors)" if len(o.errors) > 1 else ""
            return f"{head}: {o.errors[0][:300]}{more}."
        if not o.candidates:
            return f"{head}."
        if o.dropped >= o.candidates:
            reason = "relevance screening dropped every candidate as off-topic"
        elif not o.events:
            reason = "triage found no event from the target day among them"
        elif not o.events_fetched:
            reason = (f"none of the {o.events_selected} selected events had a page that could be "
                      f"fetched and dated to the target day")
        elif o.rejected:
            reason = f"all {o.rejected} written items failed validation"
        else:
            return f"{head}."
        return f"{head}: {reason}."

    def _conclude(self, to_save, budget_reason: str, unstored: int, unusable_reason: str = "") -> None:
        out = self.outcome
        day = self.settings.target_date.isoformat()
        if out.saved == 0:
            if unusable_reason:
                out.status, out.reason = "failed", "llm_unusable"
                out.note = unusable_reason
            elif budget_reason:
                out.status, out.reason = "failed", "budget_exhausted"
                out.note = f"The LLM call budget ran out before anything was written ({budget_reason})."
            elif unstored:
                out.status, out.reason = "failed", "save_failed"
                out.note = f"{unstored} written items could not be stored."
            elif not out.candidates and self.stats.errors:
                out.status, out.reason = "failed", "search_failed"
                out.note = f"Every search failed for {day}."
            elif out.errors:
                # Something broke along the way (triage on every topic, the
                # indicator track...): not a quiet day, and the note says what.
                out.status, out.reason = "failed", "step_errors"
                out.note = self.empty_note()
            else:
                # A quiet day rather than an error: nothing was written, nothing
                # failed, and the searches themselves worked.
                out.status, out.reason = "empty", "nothing_found"
                out.note = self.empty_note()
            return
        out.status = "success"
        if unusable_reason:
            out.reason = "llm_unusable"
            out.note = f"Saved {out.saved} of {self.settings.count} requested items, then stopped: {unusable_reason}"
        elif budget_reason:
            out.reason = "budget_exhausted"
            out.note = f"Saved {out.saved} of {self.settings.count} requested items (the LLM call budget ran out)."
        elif unstored:
            out.reason = "partially_saved"
            out.note = f"Saved {out.saved} items; {unstored} written items could not be stored."
        elif out.saved < self.settings.count:
            out.reason = "fewer_than_requested"
            out.note = f"Saved {out.saved} of {self.settings.count} requested items - fewer verifiable items than requested."
        else:
            out.reason = "completed"
            out.note = f"Saved {out.saved} items."
