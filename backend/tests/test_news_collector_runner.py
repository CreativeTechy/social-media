"""News Collector runner: an unusable model stops the briefing, and an empty
briefing says why - without a database (the run store is stubbed)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from llm_client import LLMAuthError, LLMConnectionError, LLMTimeoutError
from services.news_collector import runner
from services.news_collector.llm import LLMUnusable, NewsCollectorLLM
from services.news_collector.topics import Topic


class FakeStore:
    """Records step transitions instead of writing news_collector_* rows."""

    def __init__(self):
        self.steps: dict[str, tuple[str, dict, str | None]] = {}

    def update_run(self, *args, **kwargs):
        return None

    def start_step(self, run_id, name, position):
        self.steps[name] = ("running", {}, None)

    def finish_step(self, run_id, name, status, detail=None, error=None):
        self.steps[name] = (status, dict(detail or {}), error)

    def skip_step(self, run_id, name, position, detail=None):
        self.steps[name] = ("skipped", dict(detail or {}), None)

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


@pytest.fixture
def store(monkeypatch):
    fake = FakeStore()
    monkeypatch.setattr(runner, "store", fake)
    return fake


def _topic():
    return Topic(key="port", label="Port of Beirut", description="The port.", max_share=1.0,
                 queries={"en": ["Beirut port"]}, kind="news")


def _briefing(llm, count=5):
    settings = runner.NewsCollectorSettings(target_date=date(2026, 11, 30), language="en", count=count,
                                            timezone="Asia/Beirut")
    return runner.BriefingRun(project_id=1, collection_run_id="run-1", briefing_id=7, settings=settings,
                              topics=[_topic()], should_cancel=lambda: False, llm=llm)


def _failing(exc):
    calls = []

    def completion(**kwargs):
        calls.append(kwargs)
        raise exc

    return completion, calls


class TestNewsCollectorLLM:
    def test_a_fatal_error_is_remembered_and_later_calls_skip_the_round_trip(self):
        completion, calls = _failing(LLMAuthError("401 from provider"))
        llm = NewsCollectorLLM(max_calls=10, completion=completion)

        with pytest.raises(LLMAuthError):
            llm.json_call("system", "user")
        with pytest.raises(LLMAuthError):
            llm.json_call("system", "user")

        assert len(calls) == 1
        assert isinstance(llm.fatal_error, LLMAuthError)
        with pytest.raises(LLMUnusable) as raised:
            llm.raise_if_unusable()
        message = str(raised.value)
        assert "llm_auth_error" in message and "LLM_PROVIDER" in message
        # The UI-safe message, never the raw provider text.
        assert "401 from provider" not in message

    def test_a_model_server_that_is_down_is_fatal(self):
        completion, _calls = _failing(LLMConnectionError("connection refused"))
        llm = NewsCollectorLLM(max_calls=10, completion=completion)
        with pytest.raises(LLMConnectionError):
            llm.json_call("system", "user")
        with pytest.raises(LLMUnusable):
            llm.raise_if_unusable()

    def test_a_dedicated_endpoint_names_its_own_settings(self, monkeypatch):
        import config

        monkeypatch.setattr(config, "NEWS_COLLECTOR_LLM_BASE_URL", "http://worker:8000/v1/chat/completions")
        completion, _calls = _failing(LLMAuthError("bad key"))
        llm = NewsCollectorLLM(max_calls=10, completion=completion)
        with pytest.raises(LLMAuthError):
            llm.json_call("system", "user")
        with pytest.raises(LLMUnusable, match="NEWS_COLLECTOR_LLM_API_KEY"):
            llm.raise_if_unusable()

    def test_a_one_off_failure_is_not_fatal(self):
        completion, calls = _failing(LLMTimeoutError("slow"))
        llm = NewsCollectorLLM(max_calls=10, completion=completion)
        for _ in range(2):
            with pytest.raises(LLMTimeoutError):
                llm.json_call("system", "user")
        assert len(calls) == 2 and llm.fatal_error is None
        llm.raise_if_unusable()


class TestUnusableModelStopsTheBriefing:
    def test_it_stops_before_searching_and_fails_with_a_note(self, store, monkeypatch):
        completion, calls = _failing(LLMAuthError("401"))
        searched = []
        monkeypatch.setattr(runner.BriefingRun, "retrieve",
                            lambda self, *a, **k: searched.append(True) or {})

        outcome = _briefing(NewsCollectorLLM(max_calls=50, completion=completion)).execute()

        assert not searched, "retrieve ran after the model was known to be unusable"
        assert len(calls) == 1  # the planner's call; nothing after it
        assert store.steps["plan"][0] == "success"  # the planner falls back to the template queries
        for name in ("retrieve", "screen", "triage", "select", "fetch", "write"):
            assert store.steps[name] == ("skipped", {"reason": "llm_unusable"}, None), name
        assert store.steps["save"][0] == "skipped"
        assert (outcome.status, outcome.reason) == ("failed", "llm_unusable")
        assert "llm_auth_error" in outcome.note

    def test_items_written_before_it_went_unusable_are_still_saved(self, store, monkeypatch):
        briefing = _briefing(NewsCollectorLLM(max_calls=50, completion=lambda **kw: "{}"), count=3)
        item = runner.NewsCollectorItem(rank=0, topic="port", title="t", text="x", source_url="https://a.example/1",
                                       published_at=None, origin="google_news")

        def write(self, fetched, detail):
            # The account runs out of credit after the first item.
            self.llm.fatal_error = LLMAuthError("402")
            return [item]

        def save(self, items, detail):
            self.outcome.saved = len(items)
            return 0

        for name, fn in (("gather", lambda self, topics, detail: {}),
                         ("retrieve", lambda self, topics, plan, detail: {"port": []}),
                         ("screen", lambda self, topics, per_topic, detail: per_topic),
                         ("triage", lambda self, topics, per_topic, detail: []),
                         ("fetch", lambda self, events, detail: []),
                         ("write", write), ("save", save)):
            monkeypatch.setattr(runner.BriefingRun, name, fn)
        monkeypatch.setattr(runner, "dedupe_events", lambda llm, events: events)

        outcome = briefing.execute()

        assert store.steps["save"][0] == "success"
        assert (outcome.status, outcome.reason, outcome.saved) == ("success", "llm_unusable", 1)
        assert outcome.note.startswith("Saved 1 of 3 requested items, then stopped")


def test_a_step_that_hits_it_midway_fails_and_says_so(store, monkeypatch):
    briefing = _briefing(NewsCollectorLLM(max_calls=50, completion=lambda **kw: "{}"))

    def retrieve(self, topics, plan, detail):
        self.llm.fatal_error = LLMAuthError("401")
        self.cancel_point()  # the per-topic check inside retrieve
        return {}

    monkeypatch.setattr(runner.BriefingRun, "retrieve", retrieve)
    outcome = briefing.execute()

    status, detail, error = store.steps["retrieve"]
    assert status == "failed" and detail.get("llm_unusable") and "llm_auth_error" in error
    assert store.steps["screen"] == ("skipped", {"reason": "llm_unusable"}, None)
    assert (outcome.status, outcome.reason) == ("failed", "llm_unusable")


class TestEmptyBriefing:
    def _conclude(self, store, **fields):
        briefing = _briefing(NewsCollectorLLM(max_calls=5, completion=lambda **kw: "{}"))
        for key, value in fields.items():
            setattr(briefing.outcome, key, value)
        briefing._conclude([], "", 0)
        return briefing.outcome

    def test_a_quiet_day_is_empty_and_says_where_the_funnel_ran_dry(self, store):
        outcome = self._conclude(store, candidates=12, events=0)
        assert (outcome.status, outcome.reason) == ("empty", "nothing_found")
        assert "triage found no event from the target day" in outcome.note

        outcome = self._conclude(store, candidates=6, dropped=6)
        assert "relevance screening dropped every candidate" in outcome.note

        outcome = self._conclude(store, candidates=6, events=3, events_selected=3, events_fetched=0)
        assert "none of the 3 selected events had a page" in outcome.note

        outcome = self._conclude(store, candidates=6, events=3, events_selected=3, events_fetched=2, rejected=2)
        assert "all 2 written items failed validation" in outcome.note

    def test_failed_steps_are_not_a_quiet_day(self, store):
        outcome = self._conclude(store, candidates=12, errors=["triage port: LLMTimeoutError", "triage x: Y"])
        assert (outcome.status, outcome.reason) == ("failed", "step_errors")
        assert "triage port: LLMTimeoutError (+1 more errors)" in outcome.note
