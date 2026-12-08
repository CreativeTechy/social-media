"""Numeric figures in an incident's reports, and where outlets disagree.

Structured extraction stores figures as free text ({"label": "killed",
"value": "at least 12"}); this reads a kind and a number range out of that,
in English and Arabic, so "12 killed" from one outlet and "قتل 15" from
another can be compared. A figure item that already carries a structured
`kind` and `number` (or `low`/`high`) is taken as is - that is the shape the
numeric-figures change is expected to add, and it wins over parsing.

Nothing here guesses: "dozens" or "عشرات" has no number, so it is shown
but never compared.
"""
from __future__ import annotations

import re
from datetime import datetime

# Casualty-style kinds the dashboard names in both languages. A label that
# matches none is compared only with labels that normalize the same way.
_KIND_PATTERNS = (
    ("killed", re.compile(
        r"\b(kill(?:ed|s)?|dead|deaths?|died|fatalit(?:y|ies)|death toll|martyrs?|bodies)\b|"
        r"(?:قتل|قتيل|قتلى|مقتل|شهيد|شهداء|استشهاد|وفاة|وفيات|حصيلة|جثث|جثة)",
        re.I,
    )),
    ("injured", re.compile(
        r"\b(injur(?:ed|ies|y)|wounded|hurt|casualties)\b|(?:جرحى|جريح|إصابة|إصابات|اصابة|اصابات|مصاب|مصابين|مصابون)",
        re.I,
    )),
    ("missing", re.compile(r"\b(missing|unaccounted)\b|(?:مفقود|مفقودين|مفقودون)", re.I)),
    ("displaced", re.compile(
        r"\b(displaced|refugees?|fled|evacuated|homeless)\b|(?:نازح|نازحين|نازحون|نزوح|لاجئ|لاجئين|مشرد|مشردين)",
        re.I,
    )),
    ("detained", re.compile(
        r"\b(arrest(?:ed|s)?|detain(?:ed|ees?)|captured|prisoners?|abducted|kidnapped)\b|"
        r"(?:معتقل|معتقلين|اعتقال|احتجاز|محتجز|محتجزين|أسير|أسرى|مختطف|مختطفين)",
        re.I,
    )),
)
KINDS = tuple(kind for kind, _ in _KIND_PATTERNS)

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_NUMBER = r"\d+(?:[.,٫]\d+)?"
_SCALE = (
    (re.compile(r"^\s*(?:million|m\b|مليون|ملايين)", re.I), 1_000_000),
    (re.compile(r"^\s*(?:thousand|k\b|ألف|الف|آلاف|الاف)", re.I), 1_000),
    (re.compile(r"^\s*(?:hundred|مئة|مائة)", re.I), 100),
)
_RANGE = re.compile(rf"({_NUMBER})\s*(?:-|–|—|to|and|و|إلى|الى)\s*({_NUMBER})", re.I)
_LOWER = re.compile(
    r"\b(at least|more than|over|no fewer than|upwards of|in excess of)\b|"
    r"(?:على الأقل|ما لا يقل عن|لا يقل عن|أكثر من|اكثر من|ما يزيد عن|ما يزيد على|يزيد عن|يزيد على)",
    re.I,
)
_UPPER = re.compile(r"\b(up to|as many as|fewer than|less than|under)\b|(?:حتى|أقل من|اقل من|ما يصل إلى)", re.I)
_APPROX = re.compile(r"\b(about|around|nearly|almost|approximately|roughly|some|estimated)\b|(?:نحو|حوالي|حوالى|قرابة|زهاء|تقريبا|تقريباً)", re.I)
# Relative tolerance for an approximate figure ("about 30" overlaps 32).
APPROX_TOLERANCE = 0.1
# Reports this close in time that still disagree are disagreeing, not a toll
# that was updated as more became known.
SAME_TIME_HOURS = 24


def kind_of(label: str) -> str | None:
    text = str(label or "")
    for kind, pattern in _KIND_PATTERNS:
        if pattern.search(text):
            return kind
    return None


def _label_key(label: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", str(label or "").casefold())).strip()


def _to_number(text: str) -> float | None:
    text = text.replace("٫", ".")
    # "1,200" is thousands, "2,5" (decimal comma) is rare in news counts -
    # a comma followed by exactly three digits is a separator.
    text = re.sub(r",(?=\d{3}\b)", "", text).replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _scaled(value: float, rest: str) -> float:
    for pattern, factor in _SCALE:
        if pattern.match(rest):
            return value * factor
    return value


def parse_amount(value) -> dict | None:
    """"at least 1,200" -> {"low": 1200, "high": None, "approx": False}.
    None when the text holds no number."""
    text = str(value or "").translate(_DIGITS).replace("٬", ",")
    text = re.sub(r"(?<=\d)\s+(?=\d{3}\b)", "", text)  # "1 200"
    match = _RANGE.search(text)
    if match:
        low, high = _to_number(match.group(1)), _to_number(match.group(2))
        if low is not None and high is not None:
            rest = text[match.end():]
            low, high = _scaled(low, rest), _scaled(high, rest)
            return {"low": min(low, high), "high": max(low, high), "approx": False}
    match = re.search(_NUMBER, text)
    if not match:
        return None
    number = _to_number(match.group(0))
    if number is None:
        return None
    number = _scaled(number, text[match.end():])
    before = text[:match.start()]
    if _LOWER.search(before):
        return {"low": number, "high": None, "approx": False}
    if _UPPER.search(before):
        return {"low": 0.0, "high": number, "approx": False}
    return {"low": number, "high": number, "approx": bool(_APPROX.search(before))}


# analysis/figure_counts.py's kind names that differ from the ones here.
_STRUCTURED_KINDS = {"arrested": "detained"}


def _structured(item: dict) -> dict | None:
    """The numeric-figures shape, when an item already has one: structured
    extraction's {min, max, approximate} (analysis/figure_counts.py - min
    alone is "at least", max alone "up to"), or a plain number/low/high."""
    def number(key):
        value = item.get(key)
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    low, high = number("min"), number("max")
    if low is not None or high is not None:
        return {"low": low if low is not None else 0.0, "high": high, "approx": bool(item.get("approximate"))}
    exact = number("number")
    if exact is None:
        exact = number("count")
    if exact is not None:
        return {"low": exact, "high": exact, "approx": bool(item.get("approximate"))}
    low, high = number("low"), number("high")
    if low is not None or high is not None:
        return {"low": low if low is not None else 0.0, "high": high, "approx": bool(item.get("approximate"))}
    return None


def read_figure(item) -> dict | None:
    """One article's figure as {kind, key, label, text, low, high, approx};
    None when it has no comparable number."""
    if not isinstance(item, dict):
        return None
    label = str(item.get("label") or "").strip()
    text = str(item.get("value") or "").strip()
    amount = _structured(item) or parse_amount(text)
    if amount is None:
        return None
    structured_kind = str(item.get("kind") or "").strip().lower()
    structured_kind = _STRUCTURED_KINDS.get(structured_kind, structured_kind)
    kind = structured_kind if structured_kind in KINDS else (kind_of(label) or kind_of(text))
    key = kind or f"label:{_label_key(label)}"
    if key == "label:":
        return None
    return {"kind": kind, "key": key, "label": label, "text": text or label, **amount}


def _bounds(value: dict) -> tuple[float, float]:
    low = value["low"] if value["low"] is not None else 0.0
    high = value["high"] if value["high"] is not None else float("inf")
    if value.get("approx"):
        low, high = low * (1 - APPROX_TOLERANCE), high * (1 + APPROX_TOLERANCE)
    return low, high


def overlaps(left: dict, right: dict) -> bool:
    left_low, left_high = _bounds(left)
    right_low, right_high = _bounds(right)
    return left_low <= right_high and right_low <= left_high


def _hours_apart(left, right) -> float | None:
    if not isinstance(left, datetime) or not isinstance(right, datetime):
        return None
    if (left.tzinfo is None) != (right.tzinfo is None):
        left, right = left.replace(tzinfo=None), right.replace(tzinfo=None)
    return abs((left - right).total_seconds()) / 3600


def compare(reports: list[dict]) -> list[dict]:
    """Group every report's figures by kind and say whether they agree.

    `reports`: [{article_id, origin, source, published_at (datetime|None),
    figures: [read_figure() results]}]. Returns one entry per kind reported
    by anyone: {key, kind, label, status, values}, status being
    `consistent`, `disagree` (two independent origins, within
    SAME_TIME_HOURS, with values that cannot both be right) or
    `changed_over_time` (they differ, but only between reports far enough
    apart that a toll being updated explains it)."""
    by_key: dict[str, list[dict]] = {}
    for report in reports:
        seen = set()
        for figure in report.get("figures") or []:
            # One value per kind per article: the first, as the model listed it.
            if figure["key"] in seen:
                continue
            seen.add(figure["key"])
            by_key.setdefault(figure["key"], []).append({
                **figure,
                "article_id": report["article_id"],
                "origin": report["origin"],
                "source": report.get("source"),
                "published_at": report.get("published_at"),
            })

    results = []
    for key, values in by_key.items():
        status = "consistent"
        for index, left in enumerate(values):
            for right in values[index + 1:]:
                if overlaps(left, right):
                    continue
                hours = _hours_apart(left["published_at"], right["published_at"])
                if left["origin"] != right["origin"] and (hours is None or hours <= SAME_TIME_HOURS):
                    status = "disagree"
                elif status == "consistent":
                    status = "changed_over_time"
        values.sort(key=lambda v: (v["published_at"] is None, _sort_time(v["published_at"])))
        kinds = [v["kind"] for v in values if v["kind"]]
        results.append({
            "key": key,
            "kind": kinds[0] if kinds else None,
            "label": values[0]["label"],
            "status": status,
            "reports": len({v["origin"] for v in values}),
            "values": [
                {
                    "article_id": v["article_id"],
                    "source": v["source"],
                    "text": v["text"],
                    "low": v["low"],
                    "high": v["high"],
                    "approx": v["approx"],
                    "published": v["published_at"].isoformat() if isinstance(v["published_at"], datetime) else None,
                }
                for v in values
            ],
        })
    order = {kind: index for index, kind in enumerate(KINDS)}
    results.sort(key=lambda r: (r["status"] == "consistent", order.get(r["kind"], len(order)), r["key"]))
    return results


def _sort_time(value) -> float:
    if not isinstance(value, datetime):
        return 0.0
    try:
        return value.timestamp()
    except (OverflowError, OSError, ValueError):
        return 0.0
