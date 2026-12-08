"""The news collector's economic-indicator track (gold, oil, fuel prices, FX).

Two kinds of indicator, from storage/prompts/news_collector_indicators.default.json:

- "market": a daily close from Yahoo Finance's chart API (gold, Brent, WTI).
  No LLM touches the number; it only writes the sentence around it, and the
  written text must contain the number exactly. Opt-in:
  NEWS_COLLECTOR_YAHOO_FINANCE (off by default) - without it these are skipped.
- "search": an official or market price only published in news/government
  pages (Lebanese fuel, Syrian and Iranian prices, exchange rates). Our code
  searches and fetches; the LLM extracts figures, each with a passage quoted
  from the page. A figure is kept only if that passage really is in the page
  and really contains the number - never an estimate or a remembered value.

Prices are often set days before the news collector date, so indicators look back
up to NEWS_COLLECTOR_INDICATOR_LOOKBACK_DAYS and always state the date a value
applies to, as the original prompt requires.
"""

from __future__ import annotations

import json
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

import config
from prompt_loader import PROMPTS_DIR, load_prompt
from services.news_collector.fetcher import fetch_candidate
from services.news_collector.llm import NewsCollectorLLM, BudgetExceeded
from services.news_collector.models import NewsCollectorItem
from services.news_collector.retrieval import (
    USER_AGENT,
    CandidatePool,
    SearchStats,
    _enabled_backends,
    merge_results,
)
from services.news_collector.steps import language_name
from services.news_collector.topics import Topic
from services.news_collector.validate import written_problems
from services.news_collector.window import DayWindow, day_window

logger = logging.getLogger(__name__)

TEMPLATE_FILE = "news_collector_indicators.default.json"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
PAGE_TEXT_CHARS = 7000
MAX_PAGES_PER_INDICATOR = 3
MIN_QUOTE_CHARS = 8
PRICE_TYPES = ("official", "subsidized", "market", "unknown")
INDICATOR_MIN_WORDS = 25
INDICATOR_MAX_WORDS = 120

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_NON_DIGIT_RE = re.compile(r"\D+")
_SPACE_RE = re.compile(r"\s+")


@dataclass
class IndicatorTarget:
    key: str
    kind: str
    name: str
    unit: str = ""
    symbol: str = ""
    page_url: str = ""
    description: str = ""
    queries: dict[str, list[str]] = field(default_factory=dict)
    # [{"currency": "LBP", "min": ..., "max": ...}]: sanity bands for values in
    # that currency. Not data - a guard against a real-but-wrong figure, such
    # as a page quoting a years-old official rate. Values outside are dropped.
    plausible: list[dict] = field(default_factory=list)


@dataclass
class VerifiedIndicator:
    target: IndicatorTarget
    values: list[dict]
    source_url: str
    publisher: str
    observed_on: date
    origin: str


def load_targets(keys: list[str] | None = None) -> list[IndicatorTarget]:
    try:
        raw = json.loads((PROMPTS_DIR / TEMPLATE_FILE).read_text(encoding="utf-8"))
    except Exception:
        logger.exception("news collector: could not read %s", TEMPLATE_FILE)
        return []
    targets = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or item.get("kind") not in ("market", "search") or not item.get("key"):
            continue
        targets.append(
            IndicatorTarget(
                key=str(item["key"]),
                kind=item["kind"],
                name=str(item.get("name") or item["key"]),
                unit=str(item.get("unit") or ""),
                symbol=str(item.get("symbol") or ""),
                page_url=str(item.get("page_url") or ""),
                description=str(item.get("description") or item.get("name") or ""),
                queries={k: list(v) for k, v in (item.get("queries") or {}).items() if isinstance(v, list)},
                plausible=[r for r in item.get("plausible") or [] if isinstance(r, dict) and r.get("currency")],
            )
        )
    if keys is not None:
        wanted = set(keys)
        targets = [t for t in targets if t.key in wanted]
    return targets


# --- text helpers ---------------------------------------------------------------

def normalize_text(value: str) -> str:
    """Western digits, single spaces - so a quote matches the page whatever
    digit script or whitespace either one used."""
    return _SPACE_RE.sub(" ", str(value or "").translate(_DIGITS)).strip()


def digits_of(value) -> str:
    return _NON_DIGIT_RE.sub("", str(value or "").translate(_DIGITS))


_GROUPED_RE = re.compile(r"^\d{1,3}([,\u066c]\d{3})+(\.\d+)?$")
_DOT_GROUPED_RE = re.compile(r"^\d{1,3}(\.\d{3}){2,}$")


def parse_number(value) -> float | None:
    """'3,047,000' / '1.605.000' / Arabic-Indic digits / '134.50' -> float;
    None when the format is ambiguous rather than guessing."""
    text = str(value or "").translate(_DIGITS).strip().replace(" ", "").replace("\u066b", ".")
    if _GROUPED_RE.match(text):
        text = text.replace(",", "").replace("\u066c", "")
    elif _DOT_GROUPED_RE.match(text):
        text = text.replace(".", "")
    try:
        return float(text)
    except ValueError:
        return None


def is_plausible(value: dict, ranges: list[dict]) -> bool:
    for band in ranges:
        if str(band.get("currency") or "").upper() != value.get("currency"):
            continue
        number = parse_number(value.get("value"))
        if number is None:
            return False
        low, high = band.get("min"), band.get("max")
        if (low is not None and number < low) or (high is not None and number > high):
            return False
    return True


def _parse_day(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _noon(day: date, tz) -> datetime:
    return datetime.combine(day, time(12, 0), tzinfo=tz).astimezone(timezone.utc)


# --- market quotes ----------------------------------------------------------------

def _format_price(value: float) -> str:
    return f"{value:,.2f}"


def yahoo_daily_close(symbol: str, window: DayWindow) -> dict | None:
    """The last daily close on or before the target date, with the close
    before it, from Yahoo Finance's (unofficial, keyless) chart API."""
    start = datetime.combine(window.first_date - timedelta(days=7), time.min, tzinfo=timezone.utc)
    resp = requests.get(
        YAHOO_CHART_URL.format(symbol=requests.utils.quote(symbol, safe="")),
        params={"period1": int(start.timestamp()), "period2": int(window.end_utc.timestamp()), "interval": "1d"},
        headers={"User-Agent": USER_AGENT},
        timeout=20,
    )
    resp.raise_for_status()
    result = ((resp.json() or {}).get("chart") or {}).get("result") or []
    if not result:
        return None
    chart = result[0]
    meta = chart.get("meta") or {}
    try:
        exchange_tz = ZoneInfo(meta.get("exchangeTimezoneName") or "America/New_York")
    except Exception:
        exchange_tz = ZoneInfo("America/New_York")
    closes = (((chart.get("indicators") or {}).get("quote") or [{}])[0] or {}).get("close") or []
    bars = [
        (datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(exchange_tz).date(), close)
        for ts, close in zip(chart.get("timestamp") or [], closes)
        if close is not None
    ]
    bars = [bar for bar in bars if bar[0] <= window.target_date]
    if not bars or not window.contains_date(bars[-1][0]):
        return None
    day, close = bars[-1]
    previous = bars[-2][1] if len(bars) > 1 else None
    return {"date": day, "close": float(close), "previous": float(previous) if previous else None,
            "currency": meta.get("currency") or "USD"}


def market_indicator(target: IndicatorTarget, window: DayWindow) -> VerifiedIndicator | None:
    quote = yahoo_daily_close(target.symbol, window)
    if not quote:
        return None
    values = [{
        "label": f"{target.name} - daily close",
        "value": _format_price(quote["close"]),
        "unit": target.unit,
        "currency": quote["currency"],
        "price_type": "market",
        "effective_date": quote["date"].isoformat(),
    }]
    if quote["previous"]:
        change = (quote["close"] - quote["previous"]) / quote["previous"] * 100
        values.append({
            "label": "Change from the previous close",
            "value": f"{change:+.2f}%",
            "unit": "percent",
            "currency": "",
            "price_type": "market",
            "effective_date": quote["date"].isoformat(),
        })
    return VerifiedIndicator(target, values, target.page_url, "Yahoo Finance", quote["date"], "yahoo_finance")


# --- searched indicators -----------------------------------------------------------

def verify_values(raw_values, page_text: str, window: DayWindow, fallback_day: date | None,
                  plausible: list[dict] | None = None) -> list[dict]:
    """Keep only figures whose quoted passage is really in the page and
    really contains the figure, dated inside the lookback window, presented
    by the page as current, and inside the indicator's sanity bands."""
    page = normalize_text(page_text)
    kept = []
    for raw in raw_values if isinstance(raw_values, list) else []:
        if not isinstance(raw, dict):
            continue
        # A figure can be really on the page and still be the wrong figure -
        # observed live: an article citing the *old* 15,000 LBP official rate
        # was read as today's rate. Only figures the page presents as current
        # are kept; a missing flag counts as not current.
        if raw.get("is_current") is not True:
            continue
        value = str(raw.get("value") or "").strip()
        quote = normalize_text(raw.get("quote"))
        value_digits = digits_of(value)
        if not value_digits or len(quote) < MIN_QUOTE_CHARS or quote not in page:
            continue
        if value_digits not in digits_of(quote):
            continue
        day = _parse_day(raw.get("effective_date")) or fallback_day
        if day is None or not window.contains_date(day):
            continue
        price_type = str(raw.get("price_type") or "unknown").strip().lower()
        currency = str(raw.get("currency") or "").strip().upper()[:3]
        figure = {
            "label": str(raw.get("label") or "").strip()[:80],
            "value": value[:40],
            "unit": str(raw.get("unit") or "").strip()[:60],
            "currency": currency if currency.isalpha() else "",
            "price_type": price_type if price_type in PRICE_TYPES else "unknown",
            "effective_date": day.isoformat(),
        }
        if not is_plausible(figure, plausible or []):
            logger.info("news collector: dropped implausible %s %s (%s)", figure["value"], figure["currency"], figure["label"])
            continue
        kept.append(figure)
    return kept


def _extract(llm: NewsCollectorLLM, target: IndicatorTarget, page, window: DayWindow) -> list[dict]:
    user = "\n".join([
        f"Indicator: {target.name}",
        f"What to look for: {target.description}",
        f"Target date: {window.target_date.isoformat()}",
        f"Page title: {page.title}",
        "Page text:",
        page.text[:PAGE_TEXT_CHARS],
    ])
    reply = llm.json_call(load_prompt("news_collector_indicator_extract_system_prompt.txt"), user, max_tokens=1200)
    return (reply or {}).get("values") or []


def _candidates(target: IndicatorTarget, window: DayWindow, stats: SearchStats):
    pool = CandidatePool()
    batches = []
    for origin, backend in _enabled_backends():
        for lang, terms in target.queries.items():
            for query in terms:
                stats.calls += 1
                try:
                    batches.append((origin, query, backend(query, lang, window)))
                except Exception as exc:
                    stats.errors.append(f"{origin}: {exc}")
    topic = Topic(key=target.key, label=target.name, description=target.description, kind="indicators")
    candidates = merge_results(pool, topic, window, batches, limit=10)
    # Newest first: the latest published price is the one to report.
    candidates.sort(key=lambda c: c.published_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return candidates


def search_indicator(llm: NewsCollectorLLM, target: IndicatorTarget, window: DayWindow, stats: SearchStats):
    for candidate in _candidates(target, window, stats)[:MAX_PAGES_PER_INDICATOR * 2]:
        page = fetch_candidate(candidate, window)
        if page is None:
            continue
        page_day = page.published_at.astimezone(window.tz).date() if page.published_at else None
        values = verify_values(_extract(llm, target, page, window), page.text, window, page_day, target.plausible)
        if values:
            observed = max(_parse_day(v["effective_date"]) for v in values)
            return VerifiedIndicator(target, values, page.url, page.publisher, observed, candidate.origin)
    return None


# --- writing -----------------------------------------------------------------------

def missing_numbers(values: list[dict], text: str) -> list[str]:
    text_digits = digits_of(text)
    return [v["value"] for v in values if digits_of(v["value"]) not in text_digits]


def write_indicator(llm: NewsCollectorLLM, verified: VerifiedIndicator, window: DayWindow, language: str):
    system = (
        load_prompt("news_collector_indicator_writer_system_prompt.txt")
        .replace("{language_name}", language_name(language))
        .replace("{min_words}", str(INDICATOR_MIN_WORDS))
        .replace("{max_words}", str(INDICATOR_MAX_WORDS))
    )
    payload = {
        "indicator": verified.target.name,
        "target_date": window.target_date.isoformat(),
        "source": verified.publisher,
        "figures": verified.values,
    }
    problems: list[str] = []
    for _attempt in range(2):
        user = json.dumps(payload, ensure_ascii=False)
        if problems:
            user += "\nYour previous answer was rejected because: " + "; ".join(problems) + ". Fix these."
        reply = llm.json_call(system, user, max_tokens=900)
        written = {
            "title": " ".join(str((reply or {}).get("title") or "").split()),
            "text": " ".join(str((reply or {}).get("text") or "").split()),
        }
        problems = written_problems(
            written, language, min_words=INDICATOR_MIN_WORDS, max_words=INDICATOR_MAX_WORDS
        )
        missing = missing_numbers(verified.values, written["text"])
        if missing:
            problems.append("these figures are missing or altered: " + ", ".join(missing))
        if not problems:
            return written
    logger.info("news collector: dropped indicator %s: %s", verified.target.key, "; ".join(problems))
    return None


# --- driver ------------------------------------------------------------------------

def indicator_limit(requested_count: int, topic: Topic) -> int:
    return max(1, math.ceil(requested_count * topic.max_share))


def build_indicator_items(
    llm: NewsCollectorLLM,
    topic: Topic,
    target_date: date,
    tz_name: str,
    language: str,
    stats: SearchStats,
    *,
    limit: int,
) -> list[NewsCollectorItem]:
    """Indicator items in template order, at most `limit`."""
    window = day_window(target_date, tz_name, lookback_days=config.NEWS_COLLECTOR_INDICATOR_LOOKBACK_DAYS)
    targets = load_targets(topic.targets)
    if not config.NEWS_COLLECTOR_YAHOO_FINANCE:
        # Market closes come only from Yahoo Finance; without it they are
        # left out rather than guessed or searched for.
        targets = [target for target in targets if target.kind != "market"]
    targets = targets[:limit]

    def run(target: IndicatorTarget):
        try:
            if target.kind == "market":
                verified = market_indicator(target, window)
            else:
                verified = search_indicator(llm, target, window, stats)
            if verified is None:
                return None
            written = write_indicator(llm, verified, window, language)
            if not written:
                return None
            return NewsCollectorItem(
                rank=0,
                topic=topic.key,
                title=written["title"],
                text=written["text"],
                source_url=verified.source_url,
                published_at=_noon(verified.observed_on, window.tz),
                origin=verified.origin,
                kind="indicator",
                date_precision="day",
                publisher=verified.publisher,
            )
        except BudgetExceeded:
            raise
        except Exception as exc:
            stats.errors.append(f"indicator {target.key}: {exc}")
            logger.info("news collector: indicator %s failed: %s", target.key, exc)
            return None

    with ThreadPoolExecutor(max_workers=config.NEWS_COLLECTOR_LLM_CONCURRENCY) as executor:
        results = list(executor.map(run, targets))
    return [item for item in results if item is not None]
