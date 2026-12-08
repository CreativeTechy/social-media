"""Text rules for the Sunday Report's calendar (section 5), kept apart from
sunday_report.py's job and validation code because they are pure functions
of text and dates: no database, no model.

- cue_score(): how strongly an article's wording points to something still
  to come. Cues are weighted (a "scheduled for" or "من المقرر" outweighs a
  bare "will" or "session", which nearly every political article contains),
  so the articles the calendar call is shown are the ones that actually
  announce something, not just the newest ones.
- cue_sentences(): the body sentences that carry those cues, shown to the
  calendar call beside the summary - which tells what happened, while the
  day a hearing resumes is usually further down.
- resolve_timing(): reads a relative timing phrase ("tomorrow", "within 48
  hours", "next week", "الثلاثاء المقبل", "early December", "كانون الأول")
  against the citing article's own date, so an event whose timing ran out
  before the report's cutoff can be
  dropped, and a day the model left blank (or got wrong for an unambiguous
  phrase like "tomorrow") can be filled in code.

All matching is on analysis.figure_counts.fold()ed text: lowercased, Arabic
letter variants merged (ة→ه, أ→ا), tatweel and diacritics dropped.
"""

from __future__ import annotations

import calendar as _calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

from analysis.figure_counts import fold
from arabic_dates import GREGORIAN_MONTHS

# --- forward-looking cues --------------------------------------------------------------

_EN_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# Folded Arabic weekday names (الإثنين→الاثنين, الأربعاء→الاربعاء, الجمعة→الجمعه, الأحد→الاحد).
_AR_WEEKDAYS = ("الاثنين", "الثلاثاء", "الاربعاء", "الخميس", "الجمعه", "السبت", "الاحد")
_WEEKDAY_INDEX = {**{name: i for i, name in enumerate(_EN_WEEKDAYS)},
                  **{name: i for i, name in enumerate(_AR_WEEKDAYS)}}

# An Arabic word on its own: not inside a longer word ("غدا" in "بغداد"), an
# optional و/ف conjunction allowed in front.
_AR_START = r"(?<!\w)[وف]?"
_AR_END = r"(?!\w)"


def _en(pattern: str) -> re.Pattern:
    return re.compile(rf"\b(?:{pattern})\b")


def _ar(pattern: str, *, whole: bool = True) -> re.Pattern:
    return re.compile(_AR_START + f"(?:{pattern})" + (_AR_END if whole else ""))


_EN_DAYS = "|".join(_EN_WEEKDAYS)
_AR_DAYS = "|".join(_AR_WEEKDAYS)

# Each entry is one cue, counted once however often it appears.
STRONG_CUES = (
    _en(r"scheduled"),
    _en(r"slated"),
    _en(r"(?:is|are|was|were) set to"),
    _en(r"(?:will|to) (?:be )?held|(?:will|to) hold"),
    _en(r"due to (?:be|hold|meet|visit|arrive|vote|travel|start|begin|resume|deliver|announce|convene|take place)"),
    _en(r"deadline|ultimatum"),
    _en(rf"next (?:week|month|year|{_EN_DAYS})"),
    _en(r"tomorrow"),
    _en(r"within (?:the next )?\d+ (?:hours|days)"),
    _ar(r"من المقرر|المقرر ان|المزمع", whole=False),
    _ar(r"المرتقب|المرتقبه"),
    _ar(r"سيعقد|ستعقد|سينعقد|ستنعقد|سيلقي|ستلقي|سيزور|ستزور", whole=False),
    _ar(r"الاسبوع (?:المقبل|القادم)|الشهر (?:المقبل|القادم)"),
    _ar(rf"(?:{_AR_DAYS}) (?:المقبل|القادم)"),
    _ar(r"غدا|يوم غد|بعد غد"),
    _ar(r"مهله|المهله"),
    _ar(r"خلال (?:ال)?\s*\d+ (?:ساعه|ايام|يوما)", whole=False),
)
MEDIUM_CUES = (
    _en(r"expected to|plans? to|planned|upcoming|intends? to"),
    _en(r"to (?:visit|meet|vote|travel|attend|convene)"),
    _en(r"will (?:visit|meet|travel|vote|attend|deliver|address|arrive|announce|resume|start|begin|convene|sign"
        r"|host|testify|rule)"),
    _ar(r"يعتزم|تعتزم|يعتزمون", whole=False),
    _ar(r"سيصل|ستصل|سيتوجه|ستتوجه|سيلتقي|ستلتقي|سيجتمع|ستجتمع", whole=False),
    _ar(r"ستجري|سيجري|ستجرى|سيجرى", whole=False),
    _ar(r"من المتوقع|يتوقع ان", whole=False),
    _ar(r"موعد|موعدا"),
)
WEAK_CUES = (
    _en(r"will"),
    _en(r"sessions?|hearings?|summits?|elections?"),
    _en(_EN_DAYS),
    _ar(r"جلسه|قمه|انتخابات|الانتخابات"),
    _ar(_AR_DAYS),
)

STRONG_WEIGHT = 3
MEDIUM_WEIGHT = 2
MAX_WEAK = 2  # weak cues are almost everywhere: they only ever add up to this much
# An article qualifies with one medium or strong cue, or two weak ones; a lone
# "will" or "session" no longer does.
MIN_CUE_SCORE = 2
# Structured extraction says the article is about something still to come (an
# `upcoming` item not yet past, or its event dated after the cutoff), whatever
# its wording.
EXTRACTED_BONUS = 6


def _cue_counts(folded: str) -> tuple[int, int, int]:
    return (sum(1 for cue in STRONG_CUES if cue.search(folded)),
            sum(1 for cue in MEDIUM_CUES if cue.search(folded)),
            sum(1 for cue in WEAK_CUES if cue.search(folded)))


def _score(counts: tuple[int, int, int]) -> int:
    strong, medium, weak = counts
    return STRONG_WEIGHT * strong + MEDIUM_WEIGHT * medium + min(weak, MAX_WEAK)


def cue_score(text: str) -> int:
    return _score(_cue_counts(fold(text)))


# --- sentences from the body -----------------------------------------------------------

# A sentence ends at . ! ? ؟ or a line break; "U.S." and decimals stay whole
# because the split needs whitespace after the mark.
_SENTENCE_END = re.compile(r"(?<=[.!?؟])\s+|\n+")
SNIPPET_MAX_CHARS = 280


def cue_sentences(body: str | None, *, already_shown: str = "", limit: int = 2,
                  max_chars: int = SNIPPET_MAX_CHARS) -> list[str]:
    """The body's sentences that announce something to come - a strong or
    medium cue, not just a "will" - best first, at most `limit`, returned in
    the article's own order. Summaries tell what happened; the day a hearing
    resumes or a visit is due is usually further down the body. A sentence
    already in `already_shown` (the title/summary the model sees anyway) is
    skipped."""
    shown = re.sub(r"\s+", " ", fold(already_shown))
    picked = []
    for index, sentence in enumerate(_SENTENCE_END.split(body or "")):
        sentence = re.sub(r"\s+", " ", sentence).strip()
        if len(sentence) < 20:
            continue
        folded = fold(sentence)
        counts = _cue_counts(folded)
        if not (counts[0] or counts[1]) or folded.rstrip(" .!?؟") in shown:
            continue
        if len(sentence) > max_chars:
            sentence = sentence[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:،") + "..."
        picked.append((-_score(counts), index, sentence))
    best = sorted(picked)[:limit]
    return [sentence for _, _, sentence in sorted(best, key=lambda item: item[1])]


# --- relative timing -------------------------------------------------------------------


@dataclass(frozen=True)
class Timing:
    """What a timing phrase says about the event's day, read from one anchor
    (the citing article's date). exact: the day itself, when the phrase names
    one. latest: the last day it can be. anchored: the phrase is a plain count
    from the anchor ("tomorrow", "in 3 days") - unambiguous enough to correct
    a day the model worked out differently; a weekday is not (the article may
    have given the full date beside it)."""
    exact: date | None = None
    latest: date | None = None
    anchored: bool = False


_EN_NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fourteen": 14, "fifteen": 15,
                    "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45, "sixty": 60, "ninety": 90}
# Folded Arabic number words (ثلاثة→ثلاثه), both genders: Arabic outlets
# usually spell small counts out ("بعد ثلاثة أيام").
_AR_NUMBER_WORDS = {"اثنين": 2, "اثنان": 2, "ثلاث": 3, "ثلاثه": 3, "اربع": 4, "اربعه": 4, "خمس": 5, "خمسه": 5,
                    "ست": 6, "سته": 6, "سبع": 7, "سبعه": 7, "ثمان": 8, "ثماني": 8, "ثمانيه": 8, "تسع": 9,
                    "تسعه": 9, "عشر": 10, "عشره": 10, "عشرين": 20, "عشرون": 20, "ثلاثين": 30, "ثلاثون": 30,
                    "اربعين": 40, "اربعون": 40, "خمسين": 50, "خمسون": 50, "ستين": 60, "ستون": 60, "تسعين": 90,
                    "تسعون": 90}
# An Arabic unit word that is its own count ("يومين" = two days, "شهر" = a month).
_AR_SELF_COUNTS = {"يومين": (2, "day"), "ساعتين": (2, "hour"), "اسبوع": (1, "week"), "اسبوعين": (2, "week"),
                   "شهر": (1, "month"), "شهرين": (2, "month")}
_UNITS = {"hour": "hour", "hours": "hour", "ساعه": "hour", "ساعات": "hour",
          "day": "day", "days": "day", "يوم": "day", "يوما": "day", "ايام": "day",
          "week": "week", "weeks": "week", "اسبوعا": "week", "اسابيع": "week",
          "month": "month", "months": "month", "شهرا": "month", "اشهر": "month", "شهور": "month"}


def _alternation(words) -> str:
    return "|".join(sorted((re.escape(word) for word in words), key=len, reverse=True))


_NUM = rf"(\d+|{_alternation(_EN_NUMBER_WORDS)})"
_AR_NUM = rf"(\d+|{_alternation(_AR_NUMBER_WORDS)})"
_AR_DAY_UNITS = "ايام|يوما|يوم"
_AR_LONG_UNITS = "ايام|يوما|يوم|اسابيع|اسبوعا|اشهر|شهور|شهرا"


def _number(token: str) -> int | None:
    token = token.strip()
    if token.isdigit():
        return int(token)
    return _EN_NUMBER_WORDS.get(token, _AR_NUMBER_WORDS.get(token))


def _week_end(day: date) -> date:
    return day + timedelta(days=6 - day.weekday())


def _month_end(year: int, month: int) -> date:
    return date(year, month, _calendar.monthrange(year, month)[1])


def _exact(day: date, *, anchored: bool) -> Timing:
    return Timing(exact=day, latest=day, anchored=anchored)


_DAY_AFTER_TOMORROW = re.compile(r"\bday after tomorrow\b|" + _AR_START + r"بعد غد" + _AR_END)
_TOMORROW = re.compile(r"\btomorrow\b|" + _AR_START + r"(?:غدا|يوم غد|غد)" + _AR_END)
_TODAY = re.compile(r"\b(?:today|tonight|this (?:morning|afternoon|evening))\b|"
                    + _AR_START + r"(?:اليوم|الليله|مساء اليوم)" + _AR_END)
_IN_DAYS = re.compile(rf"\b(?:in|after) {_NUM} (days?)\b|"
                      + _AR_START + rf"بعد (?:{_AR_NUM} ({_AR_DAY_UNITS})|(يومين))" + _AR_END)
# Today/tomorrow as the starting point of a count ("30 days from today",
# "within 30 days of today", "a week from tomorrow", "بعد أسبوع من اليوم",
# "خلال 30 يوما من تاريخ اليوم"): the count runs from that day - the phrase
# never means that day itself.
_COUNT_REFERENCE = re.compile(r"\s+(?:from|of|after) (now|today|tonight|tomorrow)\b|"
                              r"\s+من (?:تاريخ )?(?:(الان|اليوم|الليله)|(الغد|غد))" + _AR_END)
# A bare count, read only once a reference above has been taken off it -
# "a 30-day deadline from today" too, once _DURATION has left it in.
_COUNT = re.compile(rf"\b{_NUM}[- ](days?|weeks?|months?)\b|"
                    + _AR_START + rf"(?:{_AR_NUM} ({_AR_LONG_UNITS})|(يومين|اسبوعين|اسبوع|شهرين|شهر))" + _AR_END)
# Anything that still looks like a count once the readable ones are ruled
# out ("a few days", "eighteen days", "a year", "72 hrs", "خمسة عشر يوما"):
# beside a today/tomorrow reference it means the phrase can't be read, not
# that the event is today. A bare number isn't one - "from tomorrow at 6 am"
# is still tomorrow.
_ANY_COUNT = re.compile(r"\b(?!(?:the|this|that|next|coming|following|same|each|every|per)\b)"
                        r"[a-z\d]+(?:-[a-z]+)? (?:hours?|hrs?|days?|nights?|weeks?|months?|years?)\b|"
                        + _AR_START + r"(?:ساعه|ساعات|ساعتين|يوم|يوما|ايام|يومين|اسبوع|اسبوعا|اسبوعين|اسابيع|"
                        r"شهر|شهرا|شهرين|اشهر|شهور|سنه|سنتين|سنوات|عامين|اعوام)" + _AR_END + "|"
                        # Not a bare "عام": "إضراب عام" is a general strike, not a year.
                        # Only "عام" used as a count: "بعد عام", "مهلة عام", "عشرين عاما", "عام واحد".
                        + _AR_START + rf"(?:(?:بعد|خلال|غضون|لمده|مده|مهله|طوال|طيله)\s+(?:ال)?|{_AR_NUM}\s+)"
                        r"(?:عام|عاما)" + _AR_END + "|" + _AR_START + r"(?:عام|عاما)\s+واحد(?:ا|ه)?" + _AR_END)
# A count that says how long the event lasts, not when it is: "for three
# days", "lasting a week", "a three day strike", "week-long", "لمدة ثلاثة
# أيام", "على مدى يومين", "طوال الأسبوع". Taken out before a count is read
# from a today/tomorrow reference, so "a strike for three days from
# tomorrow" starts tomorrow. Not "for" after a word that moves the event
# ("set for", "postponed for 30 days from today" is when it is), nor a
# count that measures a deadline ("a deadline for 10 days from today", "a
# 30-day ultimatum", "مهلة لمدة 30 يوما"): a deadline's day is the end of
# that count. Only number words between "for"/"lasting" and the unit -
# "calls for elections 30 days from today" is a count from today.
_EN_DURATION_UNITS = r"(?:hours?|hrs?|days?|nights?|weeks?|months?|years?)"
_AR_DURATION_UNITS = (r"(?:ال)?(?:ساعه|ساعات|ساعتين|يوم|يوما|ايام|يومين|اسبوع|اسبوعا|اسبوعين|اسابيع|شهر|شهرا|"
                      r"شهرين|اشهر|شهور|سنه|سنتين|سنوات|عام|عاما|عامين|اعوام)")
_EN_DEADLINE_NOUNS = ("deadline", "deadlines", "ultimatum", "period", "window", "notice", "extension")
_NOT_A_DURATION_FOR = "".join(rf"(?<!\b{word} )" for word in (
    "set", "scheduled", "rescheduled", "planned", "slated", "due", "called", "expected", "timed", "fixed",
    "postponed", "delayed", "deferred", "adjourned", "suspended", "back", "off", "moved", "extended",
    *_EN_DEADLINE_NOUNS))
_NOT_A_DURATION_AR = "".join(rf"(?<!{word} )" for word in (
    "مهله", "المهله", "انذار", "الانذار", "تمديد", "التمديد"))
_DURATION_NUMBER = rf"(?:{_alternation(_EN_NUMBER_WORDS)}|\d+|another|additional|further|few|several|more)"
# "for three consecutive days", "for a full week", "for two whole weeks".
_DURATION_INTENSIFIER = r"(?: (?:consecutive|straight|successive|full|whole|entire))?"
# The compound modifier "a one-day strike", "a 1-week truce", "a three day
# strike": the count is how long, so "one"/"1" too - only a bare "a"/"an"
# isn't a number here ("a day", not "a one-day").
_DURATION = re.compile(
    rf"\b(?:{_NOT_A_DURATION_FOR}for|lasting)(?: the (?:next|coming|following))?"
    rf"(?: {_DURATION_NUMBER}(?:-{_DURATION_NUMBER})?){{0,2}}{_DURATION_INTENSIFIER} {_EN_DURATION_UNITS}\b|"
    rf"\b(?:[\w]+[- ])?{_EN_DURATION_UNITS}[- ]long\b|"
    rf"\b(?!(?:a|an)\b)(?:\d+|{_alternation(_EN_NUMBER_WORDS)})[- ](?:hour|day|night|week|month|year)\b"
    rf"(?! (?:from|of|after|grace|{'|'.join(_EN_DEADLINE_NOUNS)})\b)(?= [a-z])|"
    + _AR_START + _NOT_A_DURATION_AR + r"(?:لمده|(?<!بعد )(?<!خلال )مده|طوال|طيله|علي مدي)(?:\s+\S+){0,2}?\s+"
    + _AR_DURATION_UNITS + rf"(?:\s+{_AR_NUM})?" + _AR_END)
# "The next day" / "اليوم التالي" count from something the story describes,
# not from the article's date: no reading, the model's day stands.
_RELATIVE_TO_STORY = re.compile(r"\b(?:the )?(?:next|following) (?:day|morning|evening|night)\b|"
                                + _AR_START + r"(?:اليوم|الليله) (?:التالي|التاليه)" + _AR_END)
_WITHIN_HOURS = re.compile(rf"\bwithin (?:the next )?{_NUM} (hours?)\b|\bin the next {_NUM} (hours?)\b|"
                           + _AR_START + rf"خلال (?:ال)?\s*(?:{_AR_NUM} (ساعه|ساعات)|(ساعتين))" + _AR_END)
_WITHIN_DAYS = re.compile(rf"\bwithin (?:the next )?{_NUM} (days?|weeks?|months?)\b|"
                          rf"\bin the next {_NUM} (days?|weeks?|months?)\b|"
                          + _AR_START + rf"خلال (?:ال)?\s*(?:{_AR_NUM} ({_AR_LONG_UNITS})|"
                          r"(يومين|اسبوعين|اسبوع|شهرين|شهر))" + _AR_END)
_THIS_WEEK = re.compile(r"\b(?:(?:later|by the end of|end of) )?this week\b|\b(?:the )?end of the week\b|"
                        r"\b(?:this|the) weekend\b|"
                        + _AR_START + r"(?:هذا الاسبوع|الاسبوع الجاري|الاسبوع الحالي|نهايه الاسبوع)" + _AR_END)
_NEXT_WEEK = re.compile(r"\bnext week\b|\bthe (?:coming|following) week\b|"
                        + _AR_START + r"الاسبوع (?:المقبل|القادم)" + _AR_END)
_THIS_MONTH = re.compile(r"\b(?:(?:later|by the end of|end of) )?this month\b|\b(?:the )?end of the month\b|"
                         + _AR_START + r"(?:هذا الشهر|الشهر الجاري|الشهر الحالي|نهايه الشهر)" + _AR_END)
_NEXT_MONTH = re.compile(r"\bnext month\b|\bthe (?:coming|following) month\b|"
                         + _AR_START + r"الشهر (?:المقبل|القادم)" + _AR_END)
_WEEKDAY = re.compile(rf"\b({_EN_DAYS})\b|" + _AR_START + rf"(?:يوم )?({_AR_DAYS})" + _AR_END)

_EN_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
              "november", "december")
_EN_MONTH_ABBREVIATIONS = {"jan": 1, "feb": 2, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9,
                           "oct": 10, "nov": 11, "dec": 12}
_MONTH_INDEX = {**{name: i for i, name in enumerate(_EN_MONTHS, start=1)}, **_EN_MONTH_ABBREVIATIONS,
                **{fold(name): number for number, spellings in GREGORIAN_MONTHS.items() for name in spellings}}
# "may" and "march" are also an ordinary verb and noun: only a month after a
# timing word or before a number ("in May", "late March", "May 3").
_EN_PLAIN_MONTHS = "|".join(sorted([m for m in _MONTH_INDEX if m.isascii() and m not in ("may", "march")],
                                   key=len, reverse=True))
_AR_MONTHS = "|".join(sorted((m for m in _MONTH_INDEX if not m.isascii()), key=len, reverse=True))
_MONTH = re.compile(
    rf"\b({_EN_PLAIN_MONTHS})\b\.?(?:\s+\d{{1,2}}(?:st|nd|rd|th)?)?(?:,?\s+(\d{{4}}))?|"
    rf"\b(?:in|early|mid|late|by|until|before|end of|(?:the )?(?:beginning|middle|end) of) (may|march)\b"
    rf"(?:,?\s+(\d{{4}}))?|"
    rf"\b(may|march) \d{{1,2}}(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?|"
    + _AR_START + rf"(?:شهر )?({_AR_MONTHS})" + _AR_END + r"(?:\s+(\d{4}))?"
)


def _first(match: re.Match) -> str | None:
    return next((group for group in match.groups() if group), None)


# Words that open a compound number whose last word alone would read as the
# count: "أحد عشر"/"إحدى عشرة" (11), "اثنا عشر" (12), "واحد وعشرين" (21).
_COMPOUND_OPENERS = {"احد", "احدي", "اثنا", "اثني", "واحد", "واحده"}


def _part_of_larger_number(text: str, start: int) -> bool:
    """Whether the number starting at `start` is only the last part of a
    bigger one - "twenty-one", "twenty one", "خمسة عشر", "واحد وعشرين" -
    which a count pattern would otherwise read as just that last part."""
    before = text[:start]
    if before.endswith("-"):
        return True
    if before.endswith(("و", "ف")):  # the conjunction on "وعشرين"
        before = before[:-1]
    words = before.split()
    if not words:
        return False
    word = words[-1].strip(",.;:،")
    if word in ("a", "an"):
        return False
    return (word.isdigit() or word in _EN_NUMBER_WORDS or word in _AR_NUMBER_WORDS
            or word in _COMPOUND_OPENERS)


def _count_of(match: re.Match) -> tuple[int, str] | None:
    """(number, unit) of a "<number> <unit>" match; an Arabic word like
    "اسبوعين" is its own count. None when the number is only the end of a
    bigger one ("خمسة عشر يوما" is 15 days, not 10): no reading beats a
    wrong day."""
    first = next((index for index, group in enumerate(match.groups(), start=1) if group), None)
    if first is None or _part_of_larger_number(match.string, match.start(first)):
        return None
    groups = [group for group in match.groups() if group]
    if len(groups) >= 2:
        number, unit = _number(groups[0]), _UNITS.get(groups[1])
        return (number, unit) if number is not None and unit else None
    return _AR_SELF_COUNTS.get(groups[0]) if groups else None


def _counted(base: date, count: tuple[int, str]) -> date:
    """`base` moved on by a count: months by the calendar ("a month from
    November 12" is December 12), hours rounded up to whole days."""
    number, unit = count
    if unit == "month":
        index = base.month - 1 + number
        year, month = base.year + index // 12, index % 12 + 1
        return date(year, month, min(base.day, _calendar.monthrange(year, month)[1]))
    if unit == "hour":
        return base + timedelta(days=-(-number // 24))
    return base + timedelta(days=number * 7 if unit == "week" else number)


def _count_timing(text: str, base: date, *, bare: bool = False) -> Timing | None:
    """A count read from `base`: "in N days" is that day, "within N
    hours/days/weeks/months" a last possible day. `bare` also reads a count
    with no "in" ("30 days"), for what is left of "30 days from today"."""
    patterns = [(_IN_DAYS, True), (_WITHIN_HOURS, False), (_WITHIN_DAYS, False)]
    if bare:
        patterns.append((_COUNT, True))
    for pattern, exact in patterns:
        if (match := pattern.search(text)) and (count := _count_of(match)):
            day = _counted(base, count)
            return _exact(day, anchored=True) if exact else Timing(latest=day)
    return None


def _timing_from(text: str, anchor: date, *, deadline: bool = False) -> Timing | None:
    if _RELATIVE_TO_STORY.search(text):
        return None
    # Before the count reference below, which would read "after tomorrow" in it.
    if _DAY_AFTER_TOMORROW.search(text):
        return _exact(anchor + timedelta(days=2), anchored=True)
    if match := _COUNT_REFERENCE.search(text):
        # "a week from tomorrow" counts from the day after the article.
        shift = 1 if match.group(1) == "tomorrow" or match.group(3) else 0
        # Only what comes before it counts from it: "30 days from today",
        # "بعد ثلاثة أيام من اليوم". A count after it is how long the event
        # lasts ("a strike from tomorrow for three days", "لمدة ثلاثة أيام"),
        # not when it is - and so is one before it that says so ("a strike
        # for three days from tomorrow", "إضراب لمدة ثلاثة أيام اعتبارا من الغد").
        # Not for a deadline: the end of the count is the event ("the deal
        # runs for 30 days from today").
        before = text[:match.start()]
        if not deadline:
            before = _DURATION.sub(" ", before)
        reading = _count_timing(before, anchor + timedelta(days=shift), bare=True)
        if reading is not None:
            return reading
        if _ANY_COUNT.search(before):
            # A count it can't read ("a few days from today"): no reading, so
            # the model's own day stands - never today/tomorrow itself.
            return None
        # No count before it ("starting from today", "اعتبارا من الغد الساعة
        # 6", "from tomorrow for 48 hours"): the day it names is the day.
        # "from now" names none.
        if match.group(1) not in (None, "now") or match.group(2) not in (None, "الان") or match.group(3):
            return _exact(anchor + timedelta(days=shift), anchored=True)
    if _TOMORROW.search(text):
        return _exact(anchor + timedelta(days=1), anchored=True)
    if _TODAY.search(text):
        return _exact(anchor, anchored=True)
    if (reading := _count_timing(text, anchor)) is not None:
        return reading
    if _NEXT_WEEK.search(text):
        return Timing(latest=_week_end(anchor) + timedelta(days=7))
    if _THIS_WEEK.search(text):
        return Timing(latest=_week_end(anchor))
    if _NEXT_MONTH.search(text):
        year, month = (anchor.year + 1, 1) if anchor.month == 12 else (anchor.year, anchor.month + 1)
        return Timing(latest=_month_end(year, month))
    if _THIS_MONTH.search(text):
        return Timing(latest=_month_end(anchor.year, anchor.month))
    if match := _MONTH.search(text):
        # A named month ("early December", "كانون الأول"): by its end at the
        # latest - in the stated year, else the next time it comes round.
        groups = [group for group in match.groups() if group]
        month = _MONTH_INDEX.get(groups[0]) if groups else None
        if month is not None:
            year = int(groups[1]) if len(groups) > 1 else (anchor.year if month >= anchor.month else anchor.year + 1)
            return Timing(latest=_month_end(year, month))
    # A weekday alone: its next occurrence after the article. Not when the
    # phrase holds any number - "Tuesday, December 8" or "Tuesday 8th" is a
    # full date the model reads, and could be weeks away.
    if not re.search(r"\d", text) and (match := _WEEKDAY.search(text)):
        target = _WEEKDAY_INDEX[_first(match)]
        ahead = (target - anchor.weekday()) % 7 or 7
        return _exact(anchor + timedelta(days=ahead), anchored=False)
    return None


def resolve_timing(date_text: str | None, anchors: list[date], *, kind: str | None = None) -> Timing:
    """The timing phrase read against every citing article's date. A day is
    exact only when every anchor puts it on the same day; the latest bound is
    the most lenient one (an event is dropped as expired only when it ran out
    even counted from the most recent article citing it). For a `kind`
    "deadline" event a count is never read as how long it lasts: the
    deadline is when the count runs out."""
    text = fold(date_text or "").strip()
    anchors = sorted({anchor for anchor in anchors if anchor is not None})
    if not text or not anchors:
        return Timing()
    deadline = str(kind or "").strip().lower() == "deadline"
    readings = [_timing_from(text, anchor, deadline=deadline) for anchor in anchors]
    if any(reading is None for reading in readings):
        return Timing()
    exact_days = {reading.exact for reading in readings}
    exact = exact_days.pop() if len(exact_days) == 1 else None
    latest = None if any(reading.latest is None for reading in readings) else max(r.latest for r in readings)
    return Timing(exact=exact, latest=latest, anchored=exact is not None and readings[0].anchored)
