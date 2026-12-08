"""Publish-date normalization.

`articles.published` is whatever string the feed or the page gave us. Sorting,
trending and any "since when" question need a real `timestamptz`, so this module
is the one place that turns those strings into `(datetime, precision)`.

Two rules that matter more than the parsing itself:

1. **Never guess.** An unparseable or implausible date returns precision
   `unknown` with no datetime. Callers must exclude those rows from trend math
   rather than substituting `created_at` — "when we scraped it" is not "when it
   was said", and silently conflating the two makes every time series wrong in a
   way nobody can see.
2. **Naive datetimes are treated as UTC**, and that assumption is recorded by
   returning precision `exact`/`day` all the same. Feeds are inconsistent about
   offsets; pretending we know the local zone would be a second guess.

Arabic dates (Arabic-Indic/Persian digits, Egyptian/Gulf, Levantine and Maghrebi
month names, Hijri dates) go through the same rules; the vocabulary lives in
`arabic_dates.py`, shared with claim extraction. Relative dates ("yesterday",
"منذ ساعتين") are deliberately not parsed: relative to the import, not to the
article, they would be a guess.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from arabic_dates import (
    GREGORIAN_MONTHS,
    HIJRI_MONTHS,
    gregorian_month,
    hijri_month,
    hijri_to_gregorian,
    month_pattern,
    normalize,
)

# Anything older than this is almost always a parse artefact (a "1970" epoch
# default, a template placeholder, a page-footer copyright year).
MIN_PLAUSIBLE = datetime(1995, 1, 1, tzinfo=timezone.utc)
# Feeds routinely run a few hours ahead through timezone sloppiness; a week of
# slack absorbs that without accepting obvious garbage.
MAX_FUTURE_SKEW = timedelta(days=7)

PRECISION_EXACT = "exact"
PRECISION_DAY = "day"
PRECISION_UNKNOWN = "unknown"

# Tried in order, after ISO and RFC 2822 both fail.
_DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%d/%m/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M:%S",
    "%d %B %Y %H:%M",
    "%B %d, %Y %H:%M",
)

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%d %B %Y",
    "%d %b %Y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%Y%m%d",
)

_AR_LETTER = "\u0621-\u064a"
_GREGORIAN_MONTH = month_pattern(GREGORIAN_MONTHS)
_TIME = (
    r"(?:\s*[,\-–|]?\s*(?:الساعة\s*)?(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?"
    rf"\s*(?P<meridiem>صباحا|مساء|ص|م|am|pm)?(?![{_AR_LETTER}a-z]))?"
)
# "3 نوفمبر 2026", "الثلاثاء, 3 تشرين الثاني/نوفمبر 2026 م 10:30 م". Searched, not
# matched whole, so a weekday, a "نشر في" label or a Hijri date beside it is
# ignored; the Levantine/Egyptian double-name style keeps only the first name.
_AR_GREGORIAN = re.compile(
    rf"(?<!\d)(?P<day>\d{{1,2}})\s*(?:من\s+)?(?P<month>{_GREGORIAN_MONTH})"
    rf"(?:\s*[/(]\s*{_GREGORIAN_MONTH}\s*\)?)?\s*,?\s*(?P<year>\d{{4}})(?!\d)"
    rf"(?:\s*م(?![{_AR_LETTER}]))?{_TIME}",
    re.IGNORECASE,
)
_AR_HIJRI = re.compile(
    rf"(?<!\d)(?P<day>\d{{1,2}})\s*(?:من\s+)?(?P<month>{month_pattern(HIJRI_MONTHS)})"
    rf"\s*,?\s*(?P<year>1[34]\d\d)(?!\d)"
)
# Numeric Hijri dates only count with an explicit era marker; without one
# "1448/05/15" is simply implausible and stays unknown.
_HIJRI_MARKER = rf"\s*(?:ه(?:جري[ةه]?)?(?![{_AR_LETTER}])|AH\b)"
_HIJRI_NUMERIC = (
    re.compile(rf"(?<!\d)(?P<year>1[34]\d\d)[/.\-](?P<month>\d{{1,2}})[/.\-](?P<day>\d{{1,2}})(?!\d){_HIJRI_MARKER}"),
    re.compile(rf"(?<!\d)(?P<day>\d{{1,2}})[/.\-](?P<month>\d{{1,2}})[/.\-](?P<year>1[34]\d\d)(?!\d){_HIJRI_MARKER}"),
)


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _plausible(value: datetime, *, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    return MIN_PLAUSIBLE <= value <= (now + MAX_FUTURE_SKEW)


def _try_iso(text: str) -> datetime | None:
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        return datetime.fromisoformat(candidate)
    except ValueError:
        return None


def _try_rfc2822(text: str) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, datetime) else None


def _try_formats(text: str, formats: tuple[str, ...]) -> datetime | None:
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _try_arabic(text: str) -> tuple[datetime, bool] | None:
    """`(naive datetime, carried a time)` for an Arabic-named or Hijri date.

    A Gregorian date wins over a Hijri one in the same string ("15 جمادى الأولى
    1448 هـ الموافق 6 نوفمبر 2026 م"): it is the exact civil date, while the
    Hijri one only converts arithmetically.
    """
    match = _AR_GREGORIAN.search(text)
    if match:
        try:
            parsed = datetime(int(match["year"]), gregorian_month(match["month"]), int(match["day"]))
            if match["hour"] is None:
                return parsed, False
            hour = int(match["hour"])
            meridiem = (match["meridiem"] or "").lower()
            if meridiem in ("م", "مساء", "pm") and hour < 12:
                hour += 12
            elif meridiem in ("ص", "صباحا", "am") and hour == 12:
                hour = 0
            return parsed.replace(hour=hour, minute=int(match["minute"]), second=int(match["second"] or 0)), True
        except (TypeError, ValueError):
            pass

    candidates = [(match, hijri_month(match["month"])) for match in [_AR_HIJRI.search(text)] if match]
    candidates += [(match, int(match["month"])) for match in (p.search(text) for p in _HIJRI_NUMERIC) if match]
    for match, month in candidates:
        try:
            converted = hijri_to_gregorian(int(match["year"]), month, int(match["day"]))
        except (TypeError, ValueError):
            continue
        return datetime(converted.year, converted.month, converted.day), False
    return None


def parse_published(value, *, now: datetime | None = None) -> tuple[datetime | None, str]:
    """Return `(utc_datetime | None, precision)` for a raw publish-date value.

    precision is `exact` when the source carried a time, `day` when it carried
    only a calendar date, and `unknown` when nothing usable could be recovered.
    """
    if value is None:
        return None, PRECISION_UNKNOWN

    if isinstance(value, datetime):
        parsed = _as_utc(value)
        return (parsed, PRECISION_EXACT) if _plausible(parsed, now=now) else (None, PRECISION_UNKNOWN)

    if isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
        return (parsed, PRECISION_DAY) if _plausible(parsed, now=now) else (None, PRECISION_UNKNOWN)

    text = normalize(value).strip()
    if not text:
        return None, PRECISION_UNKNOWN

    for parser in (_try_iso, _try_rfc2822):
        parsed = parser(text)
        if parsed is not None:
            parsed = _as_utc(parsed)
            if not _plausible(parsed, now=now):
                return None, PRECISION_UNKNOWN
            # A bare "2026-07-15" (or "20260715") round-trips through
            # fromisoformat as midnight; that is a date, not a timestamp, and
            # calling it `exact` would claim precision the source never gave.
            # The presence of a time separator is the tell — "2026-07-15T00:00:00Z"
            # really does assert midnight, so it stays exact.
            stated_a_time = ":" in text
            precision = (
                PRECISION_EXACT
                if stated_a_time or parsed.time() != datetime.min.time()
                else PRECISION_DAY
            )
            return parsed, precision

    parsed = _try_formats(text, _DATETIME_FORMATS)
    if parsed is not None:
        parsed = _as_utc(parsed)
        return (parsed, PRECISION_EXACT) if _plausible(parsed, now=now) else (None, PRECISION_UNKNOWN)

    parsed = _try_formats(text, _DATE_FORMATS)
    if parsed is not None:
        parsed = _as_utc(parsed)
        return (parsed, PRECISION_DAY) if _plausible(parsed, now=now) else (None, PRECISION_UNKNOWN)

    # A leading ISO date inside a longer string, e.g. a URL slug or
    # "2026-07-15 — updated later". Checked before the Arabic search, which
    # looks anywhere in the string: a leading civil date beats a Hijri date or
    # an "updated on" date further along.
    head = text[:10]
    if len(head) == 10 and head[4] == "-" and head[7] == "-":
        parsed = _try_formats(head, ("%Y-%m-%d",))
        if parsed is not None:
            parsed = _as_utc(parsed)
            if _plausible(parsed, now=now):
                return parsed, PRECISION_DAY

    # Last resort: an Arabic-named or Hijri date. Anything less structured is
    # left unknown.
    arabic = _try_arabic(text)
    if arabic is not None:
        parsed, stated_a_time = arabic
        parsed = _as_utc(parsed)
        if _plausible(parsed, now=now):
            return parsed, PRECISION_EXACT if stated_a_time else PRECISION_DAY

    return None, PRECISION_UNKNOWN


# Arabic letters and Arabic-Indic/Persian digits all sit in this block.
_ARABIC_SCRIPT = re.compile("[؀-ۿ]")


def english_published(value, *, now: datetime | None = None) -> str | None:
    """The English (ISO 8601) spelling of an Arabic publish date, else None.

    Only for a string written in Arabic script that `parse_published` can read:
    `2026-11-03` for a day, `2026-11-03T22:30:00+00:00` when it carried a time.
    Both parse back to the same `published_at`/`published_precision`. Anything
    already in Latin script, or Arabic that can't be read without guessing
    ("أمس"), returns None and is stored as written.
    """
    if not isinstance(value, str) or not _ARABIC_SCRIPT.search(value):
        return None
    parsed, precision = parse_published(value, now=now)
    if parsed is None:
        return None
    parsed = parsed.astimezone(timezone.utc)
    if precision == PRECISION_DAY:
        return parsed.date().isoformat()
    return parsed.isoformat(timespec="seconds")


def is_trendable(precision: str | None) -> bool:
    """True when a row's date is good enough to place on a time axis."""
    return str(precision or "") in (PRECISION_EXACT, PRECISION_DAY)
