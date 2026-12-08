"""Casualty-style counts out of a figure's free text.

structured_extraction's `figures` copy each number exactly as the article
states it ("11", "at least 30", "dozens", "بين ١٠ و١٥", "خمسة وعشرون"), which
reads well but can't be compared across sources. For the four counts that
matter for that comparison - killed, injured, displaced, arrested - this
turns the text into {kind, min, max, approximate}, keeping the original text
beside it:

- an exact number is min == max, approximate False;
- "about/around/nearly N" is min == max == N, approximate True;
- "at least / more than / over N", "N+" is min N with no max;
- "up to / fewer than N" is max N with no min;
- "N-M", "between N and M" is min N, max M;
- "dozens/hundreds/thousands" (عشرات/مئات/آلاف) is a lower bound only
  (24 / 200 / 2000 - "dozens" is at least two dozen), approximate True.

Western, Arabic-Indic and Persian digits, thousands separators, and English
and Arabic number words ("twenty-five", "two hundred", "1.2 million",
"ثلاثة آلاف", "خمسة وعشرون") are all read. Text with no number in it
("several", "عدة") has a kind but no min/max.

Pure, no model call - re-running it over stored figures is the free half
of bringing old articles up to date (see scripts/backfill_figure_counts.py).
"""
from __future__ import annotations

import re

from analysis.labels import FIGURE_COUNT_KINDS, VALID_FIGURE_KINDS

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_TASHKEEL = re.compile(r"[ً-ْٰـ]")


def fold(text) -> str:
    """Lowercased, digits made ASCII, Arabic diacritics/tatweel dropped and
    the letter variants that spelling varies on merged (أإآ→ا, ى→ي, ة→ه)."""
    text = str(text or "").translate(_DIGITS)
    text = _TASHKEEL.sub("", text)
    text = re.sub("[أإآ]", "ا", text).replace("ى", "ي").replace("ة", "ه")
    text = text.replace("٫", ".").replace("٬", ",").replace("،", ",")
    # 1,200 / 1 200 -> 1200, but leave "10, 12" (a list) alone.
    text = re.sub(r"(?<=\d)[,   ](?=\d{3}(?!\d))", "", text)
    return text.lower()


def _folded_map(mapping: dict) -> dict:
    return {fold(key): value for key, value in mapping.items()}


# Plain values - added to whatever number the phrase has built so far
# ("twenty" + "five", "خمسة" + "وعشرون").
_VALUES = _folded_map({
    **{word: i for i, word in enumerate((
        "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
    ))},
    # Explicit zero counts ("no one" is handled in parse_count).
    "none": 0, "nobody": 0, "nil": 0,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    "واحد": 1, "واحدة": 1, "أحد": 1, "إحدى": 1,
    "اثنان": 2, "اثنين": 2, "اثنتان": 2, "اثنتين": 2, "اثنا": 2, "اثنتا": 2,
    "ثلاث": 3, "ثلاثة": 3, "أربع": 4, "أربعة": 4, "خمس": 5, "خمسة": 5, "ست": 6, "ستة": 6,
    "سبع": 7, "سبعة": 7, "ثمان": 8, "ثماني": 8, "ثمانية": 8, "تسع": 9, "تسعة": 9, "عشر": 10, "عشرة": 10,
    "عشرون": 20, "عشرين": 20, "ثلاثون": 30, "ثلاثين": 30, "أربعون": 40, "أربعين": 40,
    "خمسون": 50, "خمسين": 50, "ستون": 60, "ستين": 60, "سبعون": 70, "سبعين": 70,
    "ثمانون": 80, "ثمانين": 80, "تسعون": 90, "تسعين": 90,
    "مئتان": 200, "مئتين": 200, "مائتان": 200, "مائتين": 200, "مئتا": 200, "مائتا": 200,
    "ألفان": 2000, "ألفين": 2000, "ألفا": 2000, "مليونان": 2_000_000, "مليونين": 2_000_000,
    **{f"{unit}{hundred}": value * 100
       for unit, value in (("ثلاث", 3), ("أربع", 4), ("خمس", 5), ("ست", 6), ("سبع", 7), ("ثمان", 8), ("تسع", 9))
       for hundred in ("مئة", "مائة")},
})
# "hundred"/"dozen" multiply the number built so far; thousand/million close it.
_HUNDRED = _folded_map({"hundred": 100, "dozen": 12, "مئة": 100, "مائة": 100})
_LARGE = _folded_map({"thousand": 1000, "million": 1_000_000, "ألف": 1000, "مليون": 1_000_000})
# Plurals: a multiplier after a number ("three thousands", "ثلاثة آلاف"), a
# lower bound on their own ("thousands", "آلاف", "عشرات الآلاف").
_PLURAL_SCALES = _folded_map({
    "hundreds": 100, "thousands": 1000, "millions": 1_000_000,
    "مئات": 100, "آلاف": 1000, "ألوف": 1000, "ملايين": 1_000_000,
})
# Lower bounds that are never multipliers.
_VAGUE = _folded_map({"dozens": 24, "scores": 40, "tens": 20, "عشرات": 20})
_CONTINUE = {fold(word) for word in ("and", "و")}

_RANGE_CONNECTORS = {"-", "–", "—", "to", "and", "or", fold("الى"), fold("إلى"), fold("حتى"), "و", fold("أو")}
_RANGE_PREFIX = {"between", "from", fold("بين"), fold("من")}

_LOWER = [fold(p) for p in (
    "at least", "more than", "over", "upwards of", "in excess of", "no fewer than", "no less than",
    "not less than", "أكثر من", "ما لا يقل عن", "لا يقل عن", "على الأقل", "أزيد من", "ما يزيد عن",
    "ما يزيد على", "يزيد عن", "يزيد على", "فوق",
)]
_UPPER = [fold(p) for p in (
    "up to", "fewer than", "less than", "under", "as many as", "أقل من", "ما يصل إلى", "يصل إلى", "حتى",
)]
_APPROX = [fold(p) for p in (
    "about", "around", "approximately", "roughly", "some", "an estimated", "estimated", "nearly", "almost",
    "close to", "nearly", "نحو", "حوالي", "حوالى", "زهاء", "تقريبا", "قرابة", "ما يقارب", "يقارب",
    "ما يناهز", "يناهز", "أكثر قليلا من",
)]


def _qualifier_re(phrases):
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(p) for p in sorted(set(phrases), key=len, reverse=True)) + r")(?!\w)")


_LOWER_RE, _UPPER_RE, _APPROX_RE = _qualifier_re(_LOWER), _qualifier_re(_UPPER), _qualifier_re(_APPROX)
# A lower bound stated after the number: "30 or more", "100-plus", "30 أو أكثر".
_LOWER_AFTER_RE = re.compile(r"(?:-\s*)?(?:" + "|".join(re.escape(fold(p)) for p in (
    "or more", "or over", "or above", "and more", "and above", "plus", "أو أكثر", "وأكثر", "فأكثر", "أو يزيد",
)) + r")(?!\w)")
# "no one" / "لا أحد" is zero: a negator anywhere before a lone "one".
_ONE_WORDS = {fold(word) for word in ("one", "واحد", "أحد")}
_NEGATORS = {fold(word) for word in ("no", "not", "never", "لا", "لم", "لن")}
_TOKEN = re.compile(r"\d+(?:\.\d+)?|[^\W\d_]+|[+~\-–—]")


def _word_value(word: str):
    """(kind, value, joined) for one number word. `joined` marks a leading
    conjunction و stripped off it ("وعشرون")."""
    stripped = word[1:] if word.startswith("و") and len(word) > 2 else None
    candidates = [(word, False), (stripped, True)]
    # The definite article: "الآلاف" in "عشرات الآلاف".
    candidates += [(c[2:], j) for c, j in list(candidates) if c and c.startswith("ال") and len(c) > 3]
    for candidate, joined in candidates:
        if not candidate:
            continue
        if candidate in _VALUES:
            return "value", _VALUES[candidate], joined
        if candidate in _HUNDRED:
            return "hundred", _HUNDRED[candidate], joined
        if candidate in _LARGE:
            return "large", _LARGE[candidate], joined
        if candidate in _PLURAL_SCALES:
            return "plural", _PLURAL_SCALES[candidate], joined
        if candidate in _VAGUE:
            return "vague", _VAGUE[candidate], joined
    return None, None, False


def _joins(last_kind, kind, value) -> bool:
    """Whether "and"/"و" between two number words continues one number
    rather than separating two: after a hundred/thousand ("two hundred and
    five", "ألف ومئتان"), or a unit before its tens ("خمسة وعشرون") - never
    "five and ten", which is a range."""
    if last_kind in ("hundred", "large", "plural"):
        return True
    return last_kind == "value" and kind == "value" and value >= 20 and value % 10 == 0 and value < 100


class _Phrase:
    def __init__(self, start):
        self.start = self.end = start
        self.total = 0.0
        self.current = 0.0
        self.has_number = False
        self.vague = False
        # The multiplier of a scale word the phrase ends on ("12 thousand",
        # "three hundred") - what the bare first half of a range shares
        # ("10 to 12 thousand"). None once a plain number follows it.
        self.scale = None

    @property
    def value(self) -> float:
        return self.total + self.current


def _phrases(text: str) -> list[_Phrase]:
    tokens = list(_TOKEN.finditer(text))
    phrases: list[_Phrase] = []
    phrase: _Phrase | None = None
    last_kind = None
    # The previous token was an "and"/"و" kept inside the current phrase.
    joined_by_conjunction = False

    def close():
        nonlocal phrase
        if phrase is not None and phrase.has_number:
            phrases.append(phrase)
        phrase = None

    for index, match in enumerate(tokens):
        token = match.group()
        continued, joined_by_conjunction = joined_by_conjunction, False
        if token[0].isdigit():
            number = float(token)
            if (continued and phrase is not None and last_kind in ("hundred", "large", "plural")
                    and phrase.scale and number < phrase.scale):
                # "ألف و500", "two thousand and 50" - one number, not a range.
                phrase.current += number
                phrase.scale = None
                phrase.end = match.end()
                last_kind = "digit"
                continue
            close()
            phrase = _Phrase(match.start())
            phrase.current = number
            phrase.has_number = True
            phrase.end = match.end()
            last_kind = "digit"
            continue
        kind, value, joined = _word_value(token)
        if kind is None:
            following = tokens[index + 1].group() if index + 1 < len(tokens) else ""
            following_kind, following_value, _ = (
                _word_value(following) if following and not following[0].isdigit() else (None, None, False)
            )
            if phrase is not None and token in _CONTINUE and _joins(last_kind, following_kind, following_value):
                joined_by_conjunction = True
                continue  # "two hundred and five", "خمسة و عشرون"
            if (phrase is not None and token in ("-", "–") and last_kind == "value" and following_kind == "value"
                    and following_value < 10 and phrase.current >= 20 and phrase.current % 10 == 0):
                continue  # "twenty-five"
            if phrase is not None and token == "of" and last_kind in ("vague", "plural") and following_kind:
                continue  # "tens of thousands"
            if token == "a" and following_kind:
                continue  # "a dozen", "a thousand"
            close()
            last_kind = None
            continue
        if joined and phrase is not None and not _joins(last_kind, kind, value):
            close()  # "خمسة وعشرة" - two numbers, not 15
            last_kind = None
        if phrase is None:
            # A number with و attached starts after it, so the و reads as
            # the range connector it is.
            phrase = _Phrase(match.start() + (1 if joined else 0))
        if kind == "value":
            phrase.current += value
            phrase.scale = None
        elif kind == "hundred":
            phrase.current = (phrase.current or 1) * value
            phrase.scale = value
        elif kind == "large":
            phrase.total += (phrase.current or 1) * value
            phrase.current = 0
            phrase.scale = value
        elif kind == "plural":
            if phrase.has_number:
                phrase.total += (phrase.current or 1) * value
                phrase.current = 0
                phrase.scale = value
            else:
                phrase.current = 2 * value
                phrase.vague = True
        elif kind == "vague":
            phrase.current += value
            phrase.vague = True
            phrase.scale = None
        phrase.has_number = True
        phrase.end = match.end()
        last_kind = kind
        if kind == "value" and value >= 100:
            # A word that is itself a scale ("ألفين", "مئتان", "ثلاثمئة")
            # continues like one: "ألفين و300", "مئتان وخمسون".
            phrase.scale = 10 ** (len(str(int(value))) - 1)
            last_kind = "large" if value >= 1000 else "hundred"
    close()
    return phrases


def _number(value: float):
    return int(value) if float(value).is_integer() else round(value, 2)


def parse_count(text) -> dict | None:
    """{min, max, approximate} for a count's free text, or None when it
    states no number. min or max is None for an open bound."""
    folded = fold(text)
    phrases = _phrases(folded)
    if not phrases:
        return None
    first = phrases[0]
    before = folded[:first.start]

    if len(phrases) > 1 and not first.vague:
        second = phrases[1]
        between = _TOKEN.findall(folded[first.end:second.start])
        if between and all(token in _RANGE_CONNECTORS for token in between):
            low_value = first.value
            # "10 to 12 thousand", "1-2 million": the bare first half shares
            # the second's scale word - unless that would overshoot the
            # second ("500 to 2 thousand" is 500-2000, not 500000-2000).
            if first.scale is None and second.scale and first.value * second.scale <= second.value:
                low_value = first.value * second.scale
            low, high = sorted((low_value, second.value))
            approximate = bool(_APPROX_RE.search(before) or _LOWER_RE.search(before) or _UPPER_RE.search(before))
            return {"min": _number(low), "max": _number(high), "approximate": approximate}

    value = _number(first.value)
    after = folded[first.end:].lstrip()
    bounded = _LOWER_RE.search(before) or _UPPER_RE.search(before)
    # "no one", "not one", "لا أحد": a count of zero, not of one.
    if (not bounded and folded[first.start:first.end] in _ONE_WORDS
            and _NEGATORS.intersection(token for token in _TOKEN.findall(before) if token[0].isalpha())):
        return {"min": 0, "max": 0, "approximate": False}
    if first.vague or _LOWER_RE.search(before) or after.startswith("+") or _LOWER_AFTER_RE.match(after):
        return {"min": value, "max": None, "approximate": True}
    if _UPPER_RE.search(before):
        return {"min": None, "max": value, "approximate": True}
    if _APPROX_RE.search(before) or "~" in before or _APPROX_RE.search(after):
        return {"min": value, "max": value, "approximate": True}
    return {"min": value, "max": value, "approximate": False}


_KIND_PATTERNS = {
    "killed": re.compile(
        r"\b(?:kill\w*|dead|deaths?|died|fatalit\w*|death toll|toll|lives lost|martyr\w*|bodies)\b"
        r"|قتل|قتيل|مقتل|شهيد|شهدا|وفاه|وفيات|توفي|جثث|جثه",
    ),
    "injured": re.compile(r"\b(?:injur\w*|wound\w*|hurt)\b|جريح|جرحي|اصاب|مصاب"),
    "displaced": re.compile(
        r"\b(?:displac\w*|refugees?|fled|homeless|evacuat\w*|uprooted)\b|نزوح|نازح|نزح|مهجر|تهجير|لاجئ|اجلا",
    ),
    "arrested": re.compile(
        r"\b(?:arrest\w*|detain\w*|detention\w*|detainees?|kidnap\w*|abduct\w*|prisoners?)\b"
        r"|اعتقال|اعتقل|معتقل|احتجاز|محتجز|توقيف|موقوف|اختطاف|مختطف|اسري|اسير",
    ),
}


_RELEASED = re.compile(
    r"\b(?:releas\w*|freed|free|liberat\w*|exchang\w*|swap\w*|handed over|pardon\w*)\b"
    r"|افراج|مفرج|اطلاق سراح|اطلق سراح|محرر|حرر|تبادل|صفقه|عفو",
)


def figure_kind(label, hint=None) -> str:
    """killed|injured|displaced|arrested|other. The model's own `kind` wins
    when it is one of those; otherwise the label decides, and a label that
    names two kinds at once ("killed or injured") is a combined count that
    can't be split - "other"."""
    hint = str(hint or "").strip().lower()
    if hint in VALID_FIGURE_KINDS:
        return hint
    folded = fold(label)
    matched = [kind for kind, pattern in _KIND_PATTERNS.items() if pattern.search(folded)]
    if "arrested" in matched and _RELEASED.search(folded):
        # "prisoners released", "أسرى محررين": people freed, the opposite
        # of an arrest count - not one of the four.
        return "other"
    return matched[0] if len(matched) == 1 else "other"


def figure_count(label, value, kind_hint=None) -> dict:
    """{kind, min, max, approximate} for one figure - min/max None (and
    approximate False) for an "other" figure or one stating no number."""
    kind = figure_kind(label, kind_hint)
    parsed = parse_count(value) if kind in FIGURE_COUNT_KINDS else None
    if parsed is None:
        return {"kind": kind, "min": None, "max": None, "approximate": False}
    return {"kind": kind, **parsed}
