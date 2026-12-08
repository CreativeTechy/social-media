"""The target day of a news collection run, as a UTC window.

The news collector's "day" is a calendar day in the project's timezone (Asia/Beirut
by default, UTC+2 or UTC+3 with daylight saving), so its UTC bounds move with
DST. Everything date-related - search filters, candidate filtering, verifying
a fetched page's publish date - goes through this one window.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import config


class InvalidNewsCollectorDate(ValueError):
    """The requested date is in the future or further back than allowed."""


def resolve_timezone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo((name or "").strip() or config.NEWS_COLLECTOR_DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Asia/Beirut")


@dataclass(frozen=True)
class DayWindow:
    target_date: date
    tz: ZoneInfo
    start_utc: datetime
    end_utc: datetime
    # Days before target_date that also count. 0 for news (the day only);
    # indicators accept the latest value from a short lookback, because an
    # official price is often set days before the news collector date.
    lookback_days: int = 0

    @property
    def first_date(self) -> date:
        return self.target_date - timedelta(days=self.lookback_days)

    def contains(self, value: datetime | None) -> bool:
        if value is None:
            return False
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return self.start_utc <= value < self.end_utc

    def contains_date(self, value: date | None) -> bool:
        return value is not None and self.first_date <= value <= self.target_date

    @property
    def is_today(self) -> bool:
        return self.target_date == datetime.now(self.tz).date()

    def search_after(self) -> str:
        """Lower bound for `after:` search operators.

        Search engines index by their own (usually UTC) dates, so the bound
        is widened by a day on each side; the exact window is enforced
        afterwards against each candidate's own timestamp.
        """
        return (self.first_date - timedelta(days=1)).isoformat()

    def search_before(self) -> str:
        return (self.target_date + timedelta(days=1)).isoformat()


def day_window(target_date: date, tz_name: str | None = None, *, lookback_days: int = 0) -> DayWindow:
    tz = resolve_timezone(tz_name)
    start_local = datetime.combine(target_date - timedelta(days=lookback_days), time.min, tzinfo=tz)
    end_local = datetime.combine(target_date + timedelta(days=1), time.min, tzinfo=tz)
    return DayWindow(
        target_date=target_date,
        tz=tz,
        start_utc=start_local.astimezone(timezone.utc),
        end_utc=end_local.astimezone(timezone.utc),
        lookback_days=lookback_days,
    )


def coerce_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError as exc:
        raise InvalidNewsCollectorDate(f"Invalid news collector date: {value!r}") from exc


def resolve_target_date(requested, tz_name: str | None = None, *, today: date | None = None) -> date:
    """The day to brief: `requested` if given, else today in `tz_name`.

    Rejects a future date and anything older than NEWS_COLLECTOR_MAX_DAYS_BACK -
    the free news indexes this relies on (Google News RSS in particular)
    thin out quickly beyond about a month.
    """
    tz = resolve_timezone(tz_name)
    today = today or datetime.now(tz).date()
    target = coerce_date(requested) or today
    if target > today:
        raise InvalidNewsCollectorDate("News collector date cannot be in the future.")
    if (today - target).days > config.NEWS_COLLECTOR_MAX_DAYS_BACK:
        raise InvalidNewsCollectorDate(
            f"News collector date cannot be more than {config.NEWS_COLLECTOR_MAX_DAYS_BACK} days in the past."
        )
    return target
