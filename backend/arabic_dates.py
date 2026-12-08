"""Arabic calendar vocabulary, shared by the publish-date parser (`timestamps.py`)
and claim date extraction (`services/evidence/workspace.py`).

One table per calendar, so the two can't drift: a month name added here is both
parsed into `published_at` and recognized as a date inside a claim.

Names are listed once per spelling tradition (Egyptian/Gulf transliterations,
Levantine/Iraqi Syriac names, Maghrebi French/Spanish-derived ones), in their
usual written form. Orthographic noise - hamza on alef, alef maqsura vs ya, ta
marbuta vs ha - is absorbed by `month_pattern()` and `fold()`, not by listing
every variant.

Hijri dates convert with the arithmetic (tabular, "Kuwaiti") calendar: fully
offline, but it can land a day or two off the Umm al-Qura or sighting-based date
a given country actually used. That is still a day-level date, and far closer
than dropping the article from every time-based view.
"""

from __future__ import annotations

import re
from datetime import date

ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

GREGORIAN_MONTHS: dict[int, tuple[str, ...]] = {
    1: ("يناير", "كانون الثاني", "جانفي"),
    2: ("فبراير", "شباط", "فيفري"),
    3: ("مارس", "آذار"),
    4: ("أبريل", "إبريل", "نيسان", "أفريل"),
    5: ("مايو", "أيار", "ماي"),
    6: ("يونيو", "يونيه", "حزيران", "جوان"),
    7: ("يوليو", "يوليه", "تموز", "يوليوز", "جويلية"),
    8: ("أغسطس", "آب", "غشت", "أوت"),
    9: ("سبتمبر", "أيلول", "شتنبر"),
    10: ("أكتوبر", "تشرين الأول"),
    11: ("نوفمبر", "تشرين الثاني", "نونبر"),
    12: ("ديسمبر", "كانون الأول", "دجنبر"),
}

HIJRI_MONTHS: dict[int, tuple[str, ...]] = {
    1: ("محرم", "المحرم"),
    2: ("صفر",),
    3: ("ربيع الأول", "ربيع أول"),
    4: ("ربيع الثاني", "ربيع الآخر", "ربيع ثاني", "ربيع آخر"),
    5: ("جمادى الأولى", "جمادى الأول", "جمادى أولى"),
    6: ("جمادى الثانية", "جمادى الآخرة", "جمادى الثاني", "جمادى الآخر", "جمادى ثانية", "جمادى آخرة"),
    7: ("رجب",),
    8: ("شعبان",),
    9: ("رمضان",),
    10: ("شوال",),
    11: ("ذو القعدة", "ذي القعدة"),
    12: ("ذو الحجة", "ذي الحجة"),
}

# Marks that ride along in copied Arabic dates and break every pattern without
# changing what the text says: bidi controls, tatweel, harakat.
_INVISIBLE = re.compile("[‎‏؜‪-‮⁦-⁩ـً-ْ]")
_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه"})
_VARIANT_CLASS = {
    "ا": "[اأإآٱ]", "أ": "[اأإآٱ]", "إ": "[اأإآٱ]", "آ": "[اأإآٱ]",
    "ي": "[يى]", "ى": "[يى]",
    "ة": "[ةه]", "ه": "[ةه]",
}


def normalize(value) -> str:
    """Latin digits, no invisible marks, Latin comma - text, not spelling, unchanged."""
    return _INVISIBLE.sub("", str(value or "").translate(ARABIC_DIGITS)).replace("،", ",")


def fold(value: str) -> str:
    """Spelling-insensitive key for a month name."""
    return " ".join(normalize(value).translate(_FOLD).split())


def month_pattern(months: dict[int, tuple[str, ...]]) -> str:
    """Non-capturing regex alternation of every name in `months`, variant-tolerant."""
    names = sorted({name for spellings in months.values() for name in spellings}, key=len, reverse=True)
    alternatives = (
        "".join(r"\s+" if char == " " else _VARIANT_CLASS.get(char, re.escape(char)) for char in name)
        for name in names
    )
    return "(?:" + "|".join(alternatives) + ")"


def _index(months: dict[int, tuple[str, ...]]) -> dict[str, int]:
    return {fold(name): number for number, spellings in months.items() for name in spellings}


_GREGORIAN_INDEX = _index(GREGORIAN_MONTHS)
_HIJRI_INDEX = _index(HIJRI_MONTHS)


def gregorian_month(name: str) -> int | None:
    return _GREGORIAN_INDEX.get(fold(name))


def hijri_month(name: str) -> int | None:
    return _HIJRI_INDEX.get(fold(name))


# Julian day number of 1 Muharram 1 AH in the civil (Friday-epoch) tabular calendar.
_HIJRI_EPOCH_JDN = 1948440
# date.toordinal() of the day whose Julian day number is 0.
_JDN_TO_ORDINAL = 1721425


def hijri_to_gregorian(year: int, month: int, day: int) -> date:
    """Gregorian date of a Hijri date, arithmetic calendar. ValueError when out of range."""
    if year < 1 or not 1 <= month <= 12 or not 1 <= day <= 30:
        raise ValueError(f"invalid Hijri date {year}-{month}-{day}")
    # Odd months have 30 days, even ones 29; 11 leap years in each 30-year cycle
    # add the 30th to Dhu al-Hijjah.
    month_days = 29 if month % 2 == 0 else 30
    if month == 12 and (14 + 11 * year) % 30 < 11:
        month_days = 30
    if day > month_days:
        raise ValueError(f"invalid Hijri date {year}-{month}-{day}")
    jdn = (
        day
        + (59 * (month - 1) + 1) // 2
        + (year - 1) * 354
        + (3 + 11 * year) // 30
        + _HIJRI_EPOCH_JDN
        - 1
    )
    return date.fromordinal(jdn - _JDN_TO_ORDINAL)
