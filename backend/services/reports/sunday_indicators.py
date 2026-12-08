"""The Sunday Report's indicators (services/reports/sunday_report.py,
section 3): numbers counted in code from the week's analyzed articles, never
written by the model.

Market indicators come from the articles' own `insight_json.figures`
(structured extraction copies every number an article reports, with what it
counts and its value exactly as written). A figure is read as one of
MARKET_KEYS - Lebanon's prices (the US dollar in Lebanese pounds, gasoline
95/98, diesel, a cooking gas cylinder), energy (Brent, natural gas), metals
(gold, silver, copper, iron ore, steel), grains (wheat, corn, soybeans),
currencies (the dollar index, EUR/USD), markets (S&P 500, Dow Jones, Nasdaq,
Tadawul, the US 10-year yield, the VIX, bitcoin) and shipping (the Baltic
Dry Index, container freight) - by the name in its label, with its `kind`
(exchange_rate / gold_price / fuel_price / commodity_price / market_index /
bond_yield / crypto_price / freight_rate) as the hint, and its value is
parsed into a number (figure_counts.parse_count: Arabic-Indic digits,
separators, "1.2 million") in the indicator's own unit (copper per pound and
grains per bushel or in cents are converted to USD per tonne). A value
outside the indicator's plausible range, a percentage (except the yield), a
move rather than a level ("up 50 points", "+2%"), another currency's rate
or a per-gram gold or silver price is left out rather than guessed at. Each
indicator shows its most recent dated mention, the week's low/high when
sources differ, and how many articles reported it; with no mention it is
`not_reported` - never last week's value carried over.

Conflict indicators are per geography (Lebanon, Iran, Saudi Arabia, Yemen,
Bab el-Mandeb, Hormuz): how many of the week's articles are about it
(newspaper_sections' routing rules), how many report a strike or a violent
event located there (event type + resolved event site or canonical region),
and - when incidents exist (services/incidents/, which needs a gazetteer) -
how many distinct incidents and the killed/injured they add up to, each
incident counted once: its outlets' highest lower bound when they agree or
the toll was updated over time, the lowest when they disagree. The highest
single figure any article gave is shown beside it, labelled as such, since
it may be a cumulative toll.
"""

from __future__ import annotations

import logging
import re
from datetime import date

import db
from analysis.figure_counts import fold, parse_count
from analysis.labels import FIGURE_COUNT_KINDS, MARKET_FIGURE_KINDS
from services.reports import newspaper_sections as S

logger = logging.getLogger(__name__)

# --- market indicators -------------------------------------------------------------

# Display order. `group` is the tile group the page and the PDF put it under;
# `ranges` are the values (per currency) a real quote can take - anything
# outside is a misread, not a price; `unit` is what one value is quoted per,
# per currency where the currency means a different benchmark (Henry Hub in
# USD/MMBtu, TTF in EUR/MWh); `decimals` how precisely it is kept. Currency
# "" is index points, "%" a yield.
_PUMP = {"LBP": (50_000, 20_000_000), "USD": (5, 100)}
_POINTS = ""
_YIELD_PCT = "%"
MARKET_INDICATORS = (
    {"key": "usd_lbp", "group": "lebanon", "ranges": {"LBP": (1_000, 1_000_000)}, "unit": "per_usd"},
    {"key": "gasoline_95", "group": "lebanon", "ranges": _PUMP, "unit": "per_20l"},
    {"key": "gasoline_98", "group": "lebanon", "ranges": _PUMP, "unit": "per_20l"},
    {"key": "diesel", "group": "lebanon", "ranges": _PUMP, "unit": "per_20l"},
    {"key": "gas_cylinder", "group": "lebanon", "ranges": _PUMP, "unit": "per_cylinder"},
    {"key": "brent", "group": "energy", "ranges": {"USD": (10, 300)}, "unit": "per_barrel"},
    {"key": "natural_gas", "group": "energy", "ranges": {"USD": (1, 50), "EUR": (5, 400)},
     "unit": {"USD": "per_mmbtu", "EUR": "per_mwh"}},
    {"key": "gold", "group": "metals", "ranges": {"USD": (500, 20_000)}, "unit": "per_ounce"},
    {"key": "silver", "group": "metals", "ranges": {"USD": (5, 300)}, "unit": "per_ounce"},
    {"key": "copper", "group": "metals", "ranges": {"USD": (2_000, 40_000)}, "unit": "per_tonne"},
    {"key": "iron_ore", "group": "metals", "ranges": {"USD": (30, 500)}, "unit": "per_tonne"},
    {"key": "steel", "group": "metals", "ranges": {"USD": (200, 3_000)}, "unit": "per_tonne"},
    {"key": "wheat", "group": "agriculture", "ranges": {"USD": (80, 1_500)}, "unit": "per_tonne"},
    {"key": "corn", "group": "agriculture", "ranges": {"USD": (80, 1_500)}, "unit": "per_tonne"},
    {"key": "soybeans", "group": "agriculture", "ranges": {"USD": (150, 2_000)}, "unit": "per_tonne"},
    {"key": "dxy", "group": "currencies", "ranges": {_POINTS: (50, 200)}, "unit": "index_points"},
    {"key": "eur_usd", "group": "currencies", "ranges": {"USD": (0.7, 1.8)}, "unit": "usd_per_eur", "decimals": 4},
    {"key": "sp500", "group": "markets", "ranges": {_POINTS: (1_500, 20_000)}, "unit": "index_points"},
    {"key": "dow_jones", "group": "markets", "ranges": {_POINTS: (10_000, 100_000)}, "unit": "index_points"},
    {"key": "nasdaq", "group": "markets", "ranges": {_POINTS: (4_000, 60_000)}, "unit": "index_points"},
    {"key": "tasi", "group": "markets", "ranges": {_POINTS: (4_000, 25_000)}, "unit": "index_points"},
    {"key": "us_10y", "group": "markets", "ranges": {_YIELD_PCT: (0, 15)}, "unit": "percent_yield"},
    {"key": "vix", "group": "markets", "ranges": {_POINTS: (5, 150)}, "unit": "index_points"},
    {"key": "bitcoin", "group": "markets", "ranges": {"USD": (1_000, 1_000_000)}, "unit": "per_bitcoin"},
    {"key": "baltic_dry", "group": "shipping", "ranges": {_POINTS: (200, 15_000)}, "unit": "index_points"},
    {"key": "container_freight", "group": "shipping", "ranges": {"USD": (300, 30_000)}, "unit": "per_feu"},
)
SPECS = {item["key"]: item for item in MARKET_INDICATORS}
MARKET_KEYS = tuple(SPECS)
MARKET_GROUPS = tuple(dict.fromkeys(item["group"] for item in MARKET_INDICATORS))
# Values outside these (per currency) are a misread, not a price.
PLAUSIBLE = {key: spec["ranges"] for key, spec in SPECS.items()}
# The first indicators, read the way they always were: Lebanon's prices,
# gold and Brent.
LEGACY_KEYS = ("usd_lbp", "gasoline_95", "gasoline_98", "diesel", "gas_cylinder", "gold", "brent")
# Mentions this far apart (relative to their median) are shown as a range.
AGREE_TOLERANCE = 0.01
MAX_MENTION_IDS = 6


def _unit(key: str, currency: str | None = None) -> str:
    unit = SPECS[key]["unit"]
    if isinstance(unit, str):
        return unit
    return unit.get(currency) or next(iter(unit.values()))


def _decimals(key: str) -> int:
    return int(SPECS.get(key, {}).get("decimals", 2))


_PERCENT = re.compile(r"%|٪|\bpercent\w*\b|\bper ?cent\b|بالمئه|بالمائه|في المئه|في المائه")
_OTHER_CURRENCY = re.compile(
    r"\b(?:rials?|tomans?|riyals?|euros?|dinars?|dirhams?|shekels?|yuan|syrian|egyptian|turkish|iranian|yemeni)\b"
    r"|ريال|تومان|يورو|دينار|درهم|شيكل|سوري|مصري|تركي|ايراني|يمني"
)
_LBP = re.compile(r"\blbp\b|\bl\.?l\.?\b|ل\.?ل|ليره|\blira\b|\blebanese pounds?\b|\bpounds?\b")
_USD = re.compile(r"\$|\busd\b|\bdollars?\b|دولار")
_GRAM = re.compile(r"\bgrams?\b|\bgr\b|غرام|جرام|\bkarat\b|\bcarat\b|عيار")
_OCTANE = re.compile(r"\(?\b9[58]\)?\s*(?:octane|ron|اوكتان)|(?:octane|اوكتان)\s*\(?9[58]\b\)?|\(9[58]\)")

_BRENT = re.compile(r"\bbrent\b|\bcrude\b|\bwti\b|\bbarrels?\b|\boil price|برنت|الخام|برميل|سعر النفط|اسعار النفط")
_GASOLINE = re.compile(r"\bgasoline\b|\bpetrol\b|\bbenzine?\b|بنزين|البنزين")
_DIESEL = re.compile(r"\bdiesel\b|\bmazout\b|\bgas ?oil\b|مازوت|ديزل|غاز اويل")
_COOKING_GAS = re.compile(r"\bcooking gas\b|\bgas cylinders?\b|\blpg\b|\bgas canister|قاروره|جره الغاز|الغاز المنزلي|غاز الطهي|قارورة")
_GOLD = re.compile(r"\bgold\b|ذهب|الذهب|اونصه")
_EXCHANGE = re.compile(r"\bexchange rate\b|\bdollar rate\b|\busd/lbp\b|\bparallel market\b|\bblack market\b"
                       r"|سعر الصرف|سعر صرف|صرف الدولار|سعر الدولار|السوق السوداء|السوق الموازيه")

# The newer indicators, by name in the figure's label, first match winning
# ("S&P 500 volatility index" is the VIX, "dollar index" isn't a rate).
_YIELD = re.compile(r"\byields?\b|عائد|عوائد")
_TEN_YEAR = re.compile(r"\b(?:10|ten)[- ]?(?:years?|yr)\b|عشر سنوات|10 سنوات")
_US = re.compile(r"\btreasur\w*|\bu\.?s\b|\bamerican\b|امريك|الخزانه")
_NAMED = (
    ("vix", re.compile(r"\bvix\b|volatility index|fear (?:index|gauge)|مؤشر الخوف|مؤشر التقلب")),
    ("dxy", re.compile(r"dollar index|\bdxy\b|مؤشر الدولار")),
    ("us_10y", None),
    ("eur_usd", None),
    ("sp500", re.compile(r"\bs ?& ?p\b|\bs and p\b|standard (?:&|and) poor|ستاندرد|اس اند بي")),
    ("dow_jones", re.compile(r"\bdow\b|داو جونز|مؤشر داو")),
    ("nasdaq", re.compile(r"\bnasdaq\b|ناسداك|نازداك")),
    ("tasi", re.compile(r"\btadawul\b|\btasi\b|\bsaudi (?:stock|share|index|exchange|market|bourse)|تاسي|مؤشر تداول"
                        r"|السوق السعوديه|البورصه السعوديه|السوق الماليه السعوديه|مؤشر السوق السعودي")),
    ("bitcoin", re.compile(r"\bbitcoins?\b|\bbtc\b|بيتكوين|بتكوين")),
    ("baltic_dry", re.compile(r"\bbaltic\b|\bbdi\b|البلطيق")),
    ("container_freight", re.compile(r"\bcontainers?\b|\bfeu\b|\bteu\b|\bfreight\b|\bshipping (?:rate|cost|price)s?\b"
                                     r"|حاويه|الحاويات|اسعار الشحن|سعر الشحن|تكلفه الشحن|تكاليف الشحن|اجور الشحن")),
    ("natural_gas", re.compile(r"\bnatural gas\b|\bhenry hub\b|\bttf\b|الغاز الطبيعي")),
    ("silver", re.compile(r"\bsilver\b|فضه")),
    ("copper", re.compile(r"\bcopper\b|نحاس")),
    ("iron_ore", re.compile(r"\biron ore\b|خام الحديد")),
    ("steel", re.compile(r"\bsteel\b|\brebar\b|الصلب|الفولاذ|حديد التسليح|حديد البناء")),
    ("wheat", re.compile(r"\bwheat\b|قمح")),
    ("corn", re.compile(r"\bcorn\b|\bmaize\b|الذره|\bذره\b")),
    ("soybeans", re.compile(r"\bsoy\w*|\bsoya\b|صويا")),
)
# A label naming two of these ("gold and silver prices") is a combined
# figure, read as neither.
_COMMODITIES = (
    ("gold", re.compile(r"\bgold\b|ذهب")),
    ("brent", re.compile(r"\bbrent\b|\bcrude\b|\bwti\b|برنت|النفط الخام")),
    *((key, pattern) for key, pattern in _NAMED
      if key in ("natural_gas", "silver", "copper", "iron_ore", "steel", "wheat", "corn", "soybeans")),
)
# Never a level: a label about a move, a signed value, a basis-point change.
_CHANGE = re.compile(
    r"\b(?:chang\w*|rise|rises|rose|risen|rising|fall|falls|fell|fallen|falling|drop\w*|gain\w*|loss\w*|lost"
    r"|increas\w*|decreas\w*|jump\w*|surg\w*|plung\w*|declin\w*|climb\w*|slid|slump\w*|up|down)\b"
    r"|ارتفاع|انخفاض|تراجع|تغير|زياده|هبوط|صعود|ارتفع|انخفض|خساره|خسائر|مكاسب"
)
_SIGNED = re.compile(r"^\s*(?:[+\-−]\s*\d|(?:up|down)\b)")
_BASIS = re.compile(r"\bbasis points?\b|\bbps\b|\bpercentage points?\b|نقطه اساس|نقاط اساس|نقطه مئويه")
_EUR = re.compile(r"€|\beur\b|\beuros?\b|يورو")
_LBP_STRICT = re.compile(r"\blbp\b|\bl\.l\b|ل\.ل|ليره|\blira\b|\blebanese pounds?\b")
_OTHER_NOT_EURO = re.compile(
    r"\b(?:rials?|tomans?|riyals?|dinars?|dirhams?|shekels?|yuan|yen|sterling|syrian|egyptian|turkish|iranian|yemeni)\b"
    r"|ريال|تومان|دينار|درهم|شيكل|يوان|استرليني|سوري|مصري|تركي|ايراني|يمني"
)
_PER_POUND = re.compile(r"\bpounds?\b|\blbs?\b|رطل")
_CENTS = re.compile(r"\bcents?\b|سنت")
_BUSHEL = re.compile(r"\bbushels?\b|\bbu\b|بوشل")
_TONNES_PER_POUND = 2204.62
_BUSHELS_PER_TONNE = {"wheat": 36.744, "corn": 39.368, "soybeans": 36.744}
# Numbers that are part of a name, not the value ("S&P 500 at 5,900").
_NAME_NUMBERS = re.compile(
    r"\bs ?& ?p ?500\b|\bs and p 500\b|\bnasdaq ?100\b|\b(?:10|ten)[- ]?(?:years?|yr)\b|10 سنوات"
    r"|\b(?:20|40|45)[- ]?(?:foot|feet|ft)\b|\b(?:20|40)[- ]?قدما?\b"
)


# EUR/USD only when the label is about the euro's exchange rate: a label
# that merely quotes something in euros ("TTF gas price (euros per MWh)") is
# that thing, priced in EUR.
_EUR_PAIR = re.compile(r"\beur ?/ ?usd\b|\busd ?/ ?eur\b")
_EURO = re.compile(r"\beuros?\b|يورو")
_FX_CONTEXT = re.compile(r"\bexchange\b|\beuros? rate\b|\b(?:against|versus|vs\.?) (?:the )?(?:us )?dollar\b"
                         r"|صرف|مقابل الدولار")
# What makes a figure a quoted level rather than a count of the thing
# ("aid containers entered: 500", "wheat delivered: 1,200 tonnes"): a price
# or level word in its label, or a currency, points or percent in its value.
_LEVEL_WORD = re.compile(
    r"\bprices?\b|\bpriced\b|\bcosts?\b|\brates?\b|\bindex\b|\bindices\b|\blevel\b|\bfutures\b|\bquot\w*"
    r"|\bclos(?:e|ed|ing)\b|\btrad(?:ed|ing) at\b|\byields?\b|\bbenchmark\b"
    r"|سعر|اسعار|كلفه|تكلفه|مؤشر|عائد|عقود|اغلق|اغلاق|تداول"
)
_VALUE_MARKER = re.compile(r"\$|€|\busd\b|\bdollars?\b|دولار|\beur\b|\beuros?\b|يورو|\bcents?\b|سنت"
                           r"|\bpoints?\b|نقطه|نقاط|%|٪")
# The first indicators' matches that are only a hint (a kind, "ounce", a
# generic "exchange rate") and give way to a newer indicator the label names.
_GOLD_WORD = re.compile(r"\bgold\b|ذهب")
# The market kinds each first indicator can carry. A figure extraction gave
# another market kind ("سعر صرف البيتكوين" as crypto_price, a black-market
# wheat price as commodity_price) is not that indicator, whatever its label
# says. Crude oil and gold are commodities too.
_FUEL_KINDS = frozenset({"fuel_price", "commodity_price"})
_LEGACY_KINDS = {
    "usd_lbp": frozenset({"exchange_rate"}),
    "gold": frozenset({"gold_price", "commodity_price"}),
    "brent": _FUEL_KINDS, "gasoline_95": _FUEL_KINDS, "gasoline_98": _FUEL_KINDS,
    "diesel": _FUEL_KINDS, "gas_cylinder": _FUEL_KINDS,
}


def _clean_value(text: str) -> str:
    return _NAME_NUMBERS.sub(" ", _OCTANE.sub(" ", text))


def _named_indicator(label_f: str, kind: str = "") -> tuple[str | None, bool]:
    """(the newer indicator a label names, whether it names two commodities)."""
    if len({key for key, pattern in _COMMODITIES if pattern.search(label_f)}) > 1:
        return None, True
    for key, pattern in _NAMED:
        if key == "us_10y":
            if _YIELD.search(label_f) and _TEN_YEAR.search(label_f) and _US.search(label_f):
                return key, False
        elif key == "eur_usd":
            if _EUR_PAIR.search(label_f) or (_EURO.search(label_f)
                                             and (kind == "exchange_rate" or _FX_CONTEXT.search(label_f))):
                return key, False
        elif pattern.search(label_f):
            return key, False
    return None, False


def _quoted_level(label_f: str, value_f: str) -> bool:
    return bool(_LEVEL_WORD.search(label_f) or _VALUE_MARKER.search(value_f))


def _legacy_indicator(label_f: str, value_f: str, kind: str) -> str | None:
    """The first seven indicators' matching, unchanged."""
    both = f"{label_f} {value_f}"
    if _PERCENT.search(both):
        return None
    fuel_hint = kind == "fuel_price"
    if fuel_hint or _BRENT.search(label_f) or _GASOLINE.search(label_f) or _DIESEL.search(label_f) \
            or _COOKING_GAS.search(label_f):
        if _GASOLINE.search(label_f):
            return "gasoline_98" if re.search(r"\b98\b", both) else "gasoline_95"
        if _DIESEL.search(label_f):
            return "diesel"
        if _COOKING_GAS.search(label_f):
            return "gas_cylinder"
        if _BRENT.search(both):
            return "brent"
        return None
    if kind == "gold_price" or _GOLD.search(label_f):
        if _GRAM.search(both):
            return None
        return "gold"
    if kind == "exchange_rate" or _EXCHANGE.search(label_f):
        if _OTHER_CURRENCY.search(both):
            return None
        return "usd_lbp"
    return None


def market_indicator(label, value, kind=None) -> str | None:
    """Which MARKET_KEYS indicator a figure is, or None.

    A label naming two commodities is neither. A newer indicator named in a
    figure extraction didn't mark as a market value (kind "other", or none)
    counts only when it reads as a quoted level, so "aid containers: 500" is
    not a freight rate. When both matchers answer, the first indicators win
    ("gasoline 95 price (20-litre container)" stays gasoline), except where
    their match was only a hint the newer name is more specific than: EUR/USD
    or the dollar index over a generic exchange rate, silver per ounce over
    "ounce", and the USD/LBP rate whenever its exchange-rate figure isn't
    both marked as one and worded as one ("bitcoin exchange rate", a "TASI"
    level marked exchange_rate). A first indicator whose kinds don't include
    the figure's market kind isn't matched at all."""
    kind = str(kind or "").strip().lower()
    if kind in FIGURE_COUNT_KINDS:
        return None
    label_f, value_f = fold(label), fold(value)
    named, ambiguous = _named_indicator(label_f, kind)
    if ambiguous:
        return None
    if named and kind not in MARKET_FIGURE_KINDS and not _quoted_level(label_f, value_f):
        named = None
    legacy = _legacy_indicator(label_f, value_f, kind)
    if legacy and kind in MARKET_FIGURE_KINDS and kind not in _LEGACY_KINDS[legacy]:
        legacy = None
    if legacy and named:
        if legacy == "usd_lbp" and (named in ("eur_usd", "dxy") or kind != "exchange_rate"
                                    or not _EXCHANGE.search(label_f)):
            return named
        if legacy == "gold" and not _GOLD_WORD.search(label_f):
            return named
        return legacy
    return legacy or named


def _currency(key: str, label_f: str, value_f: str) -> str | None:
    if key == "usd_lbp":
        return "LBP"
    for text in (value_f, label_f):
        if _LBP.search(text):
            return "LBP"
        if _USD.search(text):
            return "USD"
    return None


_REJECT = object()


def _named_admissible(key: str, label_f: str, value_f: str) -> bool:
    """A newer indicator's figure is a level, not a move: no change word in
    its label, no signed value, a percentage only for the yield (and never
    basis points), gold-style per-gram silver left out."""
    both = f"{label_f} {value_f}"
    if _CHANGE.search(label_f) or _SIGNED.search(value_f):
        return False
    if key == "us_10y":
        return not _BASIS.search(both)
    if _PERCENT.search(both):
        return False
    return not (key == "silver" and _GRAM.search(both))


def _named_currency(key: str, label_f: str, value_f: str):
    """The currency a newer indicator's value is in, None for a bare number,
    or _REJECT when it is quoted in one the indicator doesn't take."""
    ranges = PLAUSIBLE[key]
    if _POINTS in ranges:
        return _POINTS
    if _YIELD_PCT in ranges:
        return _YIELD_PCT
    both = f"{label_f} {value_f}"
    if _LBP_STRICT.search(both) or _OTHER_NOT_EURO.search(both):
        return _REJECT
    if key == "eur_usd":
        return "USD"
    if _EUR.search(both):
        return "EUR" if "EUR" in ranges else _REJECT
    if _USD.search(both):
        return "USD"
    return None


def _precise(key: str, cleaned: str, low: float, high: float) -> tuple[float, float]:
    """parse_count keeps two decimals; EUR/USD needs four."""
    if _decimals(key) <= 2 or low != high:
        return low, high
    numbers = re.findall(r"\d+\.\d+|\d+", cleaned)
    if len(numbers) == 1 and round(float(numbers[0]), 2) == low:
        value = float(numbers[0])
        return value, value
    return low, high


def _convert(key: str, label_f: str, value_f: str, low: float, high: float) -> tuple[float, float]:
    """Into the indicator's unit: copper per pound into per tonne, grains in
    cents and/or per bushel into USD per tonne."""
    both = f"{label_f} {value_f}"
    factor = 1.0
    if key == "copper" and _PER_POUND.search(both):
        factor = _TONNES_PER_POUND
    elif key in _BUSHELS_PER_TONNE:
        if _CENTS.search(both):
            factor /= 100
        if _BUSHEL.search(both):
            factor *= _BUSHELS_PER_TONNE[key]
    if factor == 1.0:
        return low, high
    return round(low * factor, 2), round(high * factor, 2)


def read_market_figure(figure: dict) -> dict | None:
    """{key, number, low, high, currency, unit, approximate} for one figure,
    or None when it isn't a readable market value."""
    if not isinstance(figure, dict):
        return None
    label, value = str(figure.get("label") or ""), str(figure.get("value") or "")
    key = market_indicator(label, value, figure.get("kind"))
    if not key:
        return None
    label_f, value_f = fold(label), fold(value)
    legacy = key in LEGACY_KEYS
    if not legacy and not _named_admissible(key, label_f, value_f):
        return None
    cleaned = _clean_value(value_f)
    parsed = parse_count(cleaned)
    if not parsed:
        return None
    low, high = parsed.get("min"), parsed.get("max")
    if low is None and high is None:
        return None
    low = high if low is None else low
    high = low if high is None else high
    if legacy:
        # None of the first seven is quoted in euros; _currency doesn't
        # know the euro and would read a bare "€2,400" gold price as USD.
        if _EUR.search(f"{label_f} {value_f}"):
            return None
        currency = _currency(key, label_f, value_f)
    else:
        currency = _named_currency(key, label_f, value_f)
        if currency is _REJECT:
            return None
        low, high = _precise(key, cleaned, low, high)
        low, high = _convert(key, label_f, value_f, low, high)
    number = (low + high) / 2
    if currency is None:
        # A bare number: the currency the indicator's range admits, if only one.
        fits = [c for c, (lo, hi) in PLAUSIBLE[key].items() if lo <= number <= hi]
        if len(fits) != 1:
            return None
        currency = fits[0]
    bounds = PLAUSIBLE[key].get(currency)
    if not bounds or not (bounds[0] <= number <= bounds[1]):
        return None
    digits = _decimals(key)
    return {"key": key, "number": _round(number, digits), "low": _round(low, digits),
            "high": _round(high, digits), "currency": currency, "unit": _unit(key, currency),
            "approximate": bool(parsed.get("approximate")) or low != high}


def _round(value: float, digits: int = 2):
    return int(value) if float(value).is_integer() else round(float(value), digits)


def _figures(row: dict) -> list:
    insight = row.get("insight_json")
    figures = insight.get("figures") if isinstance(insight, dict) else None
    return figures if isinstance(figures, list) else []


def market_indicators(rows: list[dict], day_of) -> list[dict]:
    """One entry per MARKET_INDICATORS, in order. `day_of(row)` is the date
    an article counts on (the week's own rule)."""
    mentions: dict[str, list[dict]] = {key: [] for key in MARKET_KEYS}
    for row in rows:
        seen = set()
        for figure in _figures(row):
            read = read_market_figure(figure)
            if not read or read["key"] in seen:
                continue
            seen.add(read["key"])
            day = day_of(row)
            mentions[read["key"]].append({
                **read,
                "article_id": int(row["id"]),
                "as_of": day.isoformat() if day else None,
                "text": str(figure.get("value") or "")[:60],
                "attributed_to": str(figure.get("attributed_to") or "")[:120] or None,
            })
    out = []
    for item in MARKET_INDICATORS:
        key = item["key"]
        base = {"key": key, "group": item["group"], "unit": _unit(key), "decimals": _decimals(key)}
        found = mentions[key]
        if not found:
            out.append({**base, "status": "not_reported", "mentions": 0, "article_ids": []})
            continue
        # The most-reported currency, LBP first on a tie (Lebanon's prices).
        counts = {}
        for mention in found:
            counts[mention["currency"]] = counts.get(mention["currency"], 0) + 1
        currency = max(counts, key=lambda c: (counts[c], c == "LBP"))
        same = [m for m in found if m["currency"] == currency]
        same.sort(key=lambda m: (m["as_of"] or "", m["article_id"]))
        latest = same[-1]
        numbers = sorted(m["number"] for m in same)
        median = numbers[len(numbers) // 2]
        low, high = min(m["low"] for m in same), max(m["high"] for m in same)
        agree = median > 0 and (high - low) / median <= AGREE_TOLERANCE
        out.append({
            **base,
            "unit": _unit(key, currency),
            "status": "reported",
            "value": latest["number"],
            "currency": currency,
            "as_of": latest["as_of"],
            "article_id": latest["article_id"],
            "text": latest["text"],
            "attributed_to": latest["attributed_to"],
            "low": low,
            "high": high,
            "agree": agree,
            "mentions": len(same),
            "article_ids": sorted({m["article_id"] for m in same}, reverse=True)[:MAX_MENTION_IDS],
        })
    return out


def attach_previous(current: list[dict], previous: list[dict] | None) -> list[dict]:
    """Each reported indicator with last week's value (same currency) and
    the change, from the previous Sunday Report's saved indicators."""
    before = {item.get("key"): item for item in previous or [] if isinstance(item, dict)}
    out = []
    for item in current:
        prior = before.get(item["key"])
        if (item.get("status") == "reported" and prior and prior.get("status") == "reported"
                and prior.get("currency") == item.get("currency") and prior.get("value")):
            change = item["value"] - prior["value"]
            item = {**item, "previous": {"value": prior["value"], "as_of": prior.get("as_of")},
                    "change": _round(change, _decimals(item["key"])),
                    "change_pct": round(change / prior["value"] * 100, 1)}
        out.append(item)
    return out


# --- conflict indicators -----------------------------------------------------------

IRAN = {
    "countries": ("IR",),
    "signals": ("sites", "region", "actors"),
    "keywords": ("iran", "iranian", "tehran", "irgc", "revolutionary guard", "ايران", "الايراني", "الايرانيه",
                 "طهران", "الحرس الثوري"),
}
_SUB = {sub["key"]: sub for sub in S.SUBSECTIONS}
GEOGRAPHIES = (
    {"key": "lebanon", "country": "LB", "rule": S.LEBANON},
    {"key": "iran", "country": "IR", "rule": IRAN},
    {"key": "saudi", "country": "SA", "rule": _SUB["saudi"]},
    {"key": "yemen", "country": "YE", "rule": _SUB["yemen"]},
    {"key": "bab_el_mandeb", "country": None, "rule": _SUB["bab_el_mandeb"]},
    {"key": "hormuz", "country": None, "rule": _SUB["hormuz"]},
)
GEOGRAPHY_KEYS = tuple(g["key"] for g in GEOGRAPHIES)
STRIKE_TYPES = ("airstrike_shelling",)
VIOLENT_TYPES = ("airstrike_shelling", "armed_clash", "explosion_ied")
CASUALTY_KINDS = ("killed", "injured")


def _event_type(row: dict) -> str:
    insight = row.get("insight_json")
    event = insight.get("event") if isinstance(insight, dict) else None
    if not isinstance(event, dict):
        return ""
    try:
        from services.intelligence.intelligence import event_type_of
        return event_type_of(row) or ""
    except Exception:
        logger.debug("event type lookup failed for article %s", row.get("id"), exc_info=True)
        return str(event.get("type") or "").strip().lower()


def _located_in(geo: dict, signals: dict) -> bool:
    """Where it happened, not who did it: a resolved event site or the
    canonical region (a Lebanese actor's strike abroad isn't a strike on
    Lebanon). The straits, which have no gazetteer place, by keyword."""
    if geo["country"]:
        return geo["country"] in (signals["sites"] | signals["region"])
    return bool(S.matches(geo["rule"], signals))


def fetch_week_incidents(project_id: int, start: date, end: date) -> list[dict]:
    """The project's incidents whose event days (else first report) fall in
    the week: key, type, country and its per-kind figures."""
    from services.incidents import incidents as I
    try:
        if not I._has_tables():
            return []
        rows = db.fetch_all(
            """
            select incident_key, title, event_type, country_code, event_date_start, event_date_end,
                   first_published_at, article_count, independent_sources, detail -> 'figures' as figures
            from public.incidents
            where project_id = %s
              and ((event_date_start is not null and event_date_start <= %s and coalesce(event_date_end, event_date_start) >= %s)
                   or (event_date_start is null and first_published_at::date between %s and %s))
            """,
            (int(project_id), end, start, start, end),
        ) or []
    except Exception:
        logger.warning("Reading the week's incidents for the Sunday Report failed", exc_info=True)
        return []
    return [dict(row) for row in rows]


def incident_casualties(incident: dict) -> dict[str, int]:
    """{killed, injured} one incident adds, each counted once."""
    out = {}
    for figure in incident.get("figures") if isinstance(incident.get("figures"), list) else []:
        kind = (figure or {}).get("kind")
        if kind not in CASUALTY_KINDS or kind in out:
            continue
        lows = [v.get("low") for v in figure.get("values") or [] if isinstance(v, dict) and v.get("low") is not None]
        if not lows:
            continue
        lows = [float(v) for v in lows]
        out[kind] = int(min(lows) if figure.get("status") == "disagree" else max(lows))
    return out


def _highest_reported(rows: list[dict], kind: str) -> dict | None:
    best = None
    for row in rows:
        for figure in _figures(row):
            if not isinstance(figure, dict) or figure.get("kind") != kind:
                continue
            low = figure.get("min") if figure.get("min") is not None else figure.get("max")
            if low is None:
                continue
            if best is None or low > best["value"]:
                best = {"value": _round(float(low)), "article_id": int(row["id"]),
                        "text": str(figure.get("value") or "")[:60]}
    return best


def conflict_indicators(rows: list[dict], site_countries: dict[int, set[str]], incidents: list[dict]) -> list[dict]:
    signals = {int(row["id"]): S.article_signals(row, site_countries.get(int(row["id"]))) for row in rows}
    have_incidents = bool(incidents)
    out = []
    for geo in GEOGRAPHIES:
        about = [row for row in rows if S.matches(geo["rule"], signals[int(row["id"])])]
        located = [row for row in rows if _located_in(geo, signals[int(row["id"])])]
        types = {int(row["id"]): _event_type(row) for row in located}
        strikes = [row for row in located if types[int(row["id"])] in STRIKE_TYPES]
        violent = [row for row in located if types[int(row["id"])] in VIOLENT_TYPES]
        entry = {
            "key": geo["key"],
            "country": geo["country"],
            "articles": len(about),
            "strike_reports": len(strikes),
            "violent_reports": len(violent),
            "strike_article_ids": sorted((int(r["id"]) for r in strikes), reverse=True)[:MAX_MENTION_IDS],
            "highest_killed": _highest_reported(located, "killed"),
        }
        if geo["country"]:
            mine = [i for i in incidents if str(i.get("country_code") or "").upper() == geo["country"]]
            killed = injured = counted = 0
            for incident in mine:
                casualties = incident_casualties(incident)
                if casualties:
                    counted += 1
                killed += casualties.get("killed", 0)
                injured += casualties.get("injured", 0)
            entry.update({
                "incidents_available": have_incidents,
                "incidents": len(mine),
                "strike_incidents": sum(1 for i in mine if i.get("event_type") in STRIKE_TYPES),
                "violent_incidents": sum(1 for i in mine if i.get("event_type") in VIOLENT_TYPES),
                "killed": killed if have_incidents else None,
                "injured": injured if have_incidents else None,
                "casualty_incidents": counted,
            })
        out.append(entry)
    return out


def compute(project_id: int, rows: list[dict], day_of, start: date, end: date, *,
            previous_market: list[dict] | None = None) -> dict:
    """Section 3: {market: [...], conflict: [...], incidents_available}."""
    site_countries = S.fetch_event_site_countries([row["id"] for row in rows])
    incidents = fetch_week_incidents(project_id, start, end)
    return {
        "market": attach_previous(market_indicators(rows, day_of), previous_market),
        "conflict": conflict_indicators(rows, site_countries, incidents),
        "incidents_available": bool(incidents),
        "articles": len(rows),
    }

