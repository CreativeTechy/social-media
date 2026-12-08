"""Independent per-article region-detection stage.

Region used to be entirely a byproduct of aggregation.compute_dominant_demographics
majority-voting the `region` tags structured_extraction's LLM call put on each
quoted person in people_opinions - so an article with no quotes, or quotes with
no stated location, stayed "unknown" even when the body text plainly named a
place. This module pulls region detection out into its own stage that scans
the article itself (dateline, title, body, in English and Arabic) and the
already-extracted entities, adds the quoted people's stated regions, and
derives a confidence score from where the evidence came from and how much of
it agrees, rather than trusting a model's self-reported number.

Deliberately not another LLM call by default: with a single local Ollama
server backing the whole pipeline (see config.ANALYSIS_CONCURRENCY's
comment), a second per-article round trip just for region would double that
server's load for one field. Every signal here is either data the pipeline
already produced (people_opinions, entities, organizations) or a cheap local
scan.

This is the first answer, not the last: once a gazetteer is imported, the
location stage resolves the article's event sites and region_from_event_sites()
below replaces this answer with theirs (services/geo/article_locations.py).

config.REGION_DETECTION_LLM_FALLBACK (off by default; env var or the Settings
page) switches an article over to a single direct LLM call instead - see
_llm_only_region(). It's an either/or toggle, not a hybrid: "on" bypasses the
rule-based scan entirely rather than only consulting the LLM when the scan's
own confidence is low, since a low rule-based confidence usually means the
rule-based signals themselves disagree or came up empty, not that a second
opinion on top of them would help.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache

import config
from analysis import labels, normalize
from analysis.llm_fallback import llm_fallback_guess
from analysis.region_places import (
    ARABIC_AMBIGUOUS_PLACES,
    ARABIC_DEMONYM_SUFFIXES,
    ARABIC_DEMONYMS,
    ARABIC_PLACES,
    ENGLISH_AMBIGUOUS_PLACES,
    ENGLISH_PLACES,
)
from prompt_loader import load_prompt
from services.competitors.countries import (
    CITY_ALIASES,
    COUNTRIES,
    COUNTRY_NAME_ALIASES,
    DEMONYM_ALIASES,
)
from services.competitors.country_names_ar import (
    ARABIC_COUNTRY_ALIASES,
    ARABIC_COUNTRY_NAMES,
    normalize_arabic,
)
from services.geo.names import name_key

# How much one mention counts, by where it appears. A dateline ("BEIRUT -")
# states where the story is reported from; a headline names what it's about;
# a body mention may be incidental. Entities are names the pipeline already
# pulled out of this same text, so they add a little weight but are not an
# independent witness (see _confidence()).
_ZONE_WEIGHTS = {"dateline": 3.0, "title": 1.2, "body": 0.6, "entities": 0.5}
# A nationality word names who acted ("Israeli strikes"), not where.
_DEMONYM_FACTOR = 0.5
# A quoted person's stated region is where the speaker is from, not where
# the story happened.
_WEIGHT_OPINION_VOTE = 0.5

# Confidence by the strongest evidence for the winning region.
_CONFIDENCE_DATELINE = 0.85
_CONFIDENCE_TITLE = 0.75
_CONFIDENCE_TEXT = 0.55
_CONFIDENCE_OPINIONS_ONLY = 0.45
# The quoted people's regions are the one signal independent of the text
# scan, so their agreement is worth something on top.
_OPINION_AGREEMENT_BONUS = 0.1
# Below this share of the total score the winner is contested.
_CONTESTED_SHARE = 0.6
_CONTESTED_FACTOR = 0.65
_CONFIDENCE_CAP = 0.95

# Confidence for config.REGION_DETECTION_LLM_FALLBACK == "on" (see
# _llm_only_region()). Fixed rather than derived from signal agreement -
# there's only ever the one opinion in this mode, not several signals to
# compare - and deliberately below a corroborated dateline: a single LLM
# call, however well-read on context, isn't corroborated by anything.
_CONFIDENCE_LLM_ONLY = 0.7

# region_from_event_sites(): the gazetteer-resolved places where the
# reported events happened.
_CONFIDENCE_LOCATIONS_STRONG = 0.9
_CONFIDENCE_LOCATIONS = 0.75
_CONFIDENCE_LOCATIONS_CONTESTED = 0.45


@dataclass(frozen=True)
class _Form:
    """What a surface form means: one country, or (ambiguous) several
    candidates the article has to corroborate."""
    codes: tuple[str, ...]
    kind: str = "place"  # or "demonym"
    ambiguous: bool = False

    @classmethod
    def ambiguous_of(cls, codes: tuple[str, ...]) -> "_Form":
        return cls(tuple(codes), ambiguous=True)


@lru_cache(maxsize=1)
def _english_lookup() -> dict[str, _Form]:
    """Every English surface form, lowercased: COUNTRIES names, name aliases,
    capitals (CITY_ALIASES), the region's other cities (ENGLISH_PLACES) and
    nationality words - with the ambiguous names overriding all of those."""
    forms: dict[str, _Form] = {}
    for code, name in COUNTRIES.items():
        forms[name.lower()] = _Form((code,))
    for table in (COUNTRY_NAME_ALIASES, CITY_ALIASES, ENGLISH_PLACES):
        for alias, code in table.items():
            forms.setdefault(alias, _Form((code,)))
    for alias, code in DEMONYM_ALIASES.items():
        forms.setdefault(alias, _Form((code,), "demonym"))
    for alias, codes in ENGLISH_AMBIGUOUS_PLACES.items():
        forms[alias] = _Form.ambiguous_of(codes)
    return forms


@lru_cache(maxsize=1)
def _arabic_lookup() -> dict[str, _Form]:
    """Arabic forms keyed by name_key() - the same spelling-insensitive key
    the gazetteer uses, so alef/taa marbuta variants and the definite
    article ("اليمن" / "يمن") all land on one entry."""
    forms: dict[str, _Form] = {}

    def add(name: str, form: _Form, *, override: bool = False) -> None:
        key = name_key(name)
        if key and (override or key not in forms):
            forms[key] = form

    for code, name in ARABIC_COUNTRY_NAMES.items():
        add(name, _Form((code,)))
    for table in (ARABIC_COUNTRY_ALIASES, ARABIC_PLACES):
        for name, code in table.items():
            add(name, _Form((code,)))
    for name, codes in ARABIC_AMBIGUOUS_PLACES.items():
        add(name, _Form.ambiguous_of(codes), override=True)
    for stem, code in ARABIC_DEMONYMS.items():
        for suffix in ARABIC_DEMONYM_SUFFIXES:
            add(stem + suffix, _Form((code,), "demonym"))
    return forms


@lru_cache(maxsize=1)
def _arabic_max_tokens() -> int:
    return max(len(key.split()) for key in _arabic_lookup())


# A demonym/country-name match immediately followed by one of these is almost
# always part of an institution's proper name ("American University of
# Beirut", "British Council") rather than a claim about the story's own
# location - so it's suppressed from every scan (title/body/entities alike)
# the same way _name_fragment_tokens suppresses a country word that's really
# part of a person's name.
_INSTITUTION_SUFFIX = re.compile(
    r"\s+(?:of\s+|in\s+)?(university|college|school|institute|academy|hospital|embassy|consulate|council)\b",
    re.IGNORECASE,
)


@lru_cache(maxsize=1)
def _scan_pattern() -> re.Pattern:
    # Longest-first so "united states" matches whole rather than a shorter
    # form pre-empting it inside the alternation. Boundaries are lookarounds
    # rather than \b: several aliases ("u.s.", "u.s.a.", "u.k.") end in a
    # literal period, and \b never matches between two non-word characters -
    # so "U.S." followed by a space or another period would never satisfy a
    # trailing \b even though it's a clean standalone mention. (?!\w) only
    # asserts the next character isn't a word character, which is what
    # "standalone" actually means here. Case is checked per match instead
    # (_is_proper_mention), not by the pattern.
    forms = sorted(_english_lookup().keys(), key=len, reverse=True)
    return re.compile(r"(?<!\w)(" + "|".join(re.escape(form) for form in forms) + r")(?!\w)", re.IGNORECASE)


def _is_proper_mention(matched: str, *, shouting: bool) -> bool:
    """English place names and nationalities are capitalized, so a lowercase
    match is an ordinary word ("told us", "roast turkey", "a chad"). A short
    abbreviation must be all capitals - "US" is the country, "Us" at the
    start of a sentence is the pronoun - and isn't trusted at all in text
    written entirely in capitals ("TOLD US")."""
    if not matched[0].isupper():
        return False
    letters = [ch for ch in matched if ch.isalpha()]
    if len(letters) <= 3:
        return matched.isupper() and not shouting
    return True


def _is_shouting(text: str) -> bool:
    letters = [ch for ch in text if ch.isascii() and ch.isalpha()]
    return len(letters) >= 12 and all(ch.isupper() for ch in letters)


def _name_fragment_tokens(entities) -> set:
    """Lowercased individual words pulled out of any *multi-word* entity
    (e.g. {"jordan", "peterson"} from "Jordan Peterson").

    A handful of country names/aliases (Jordan, Chad, Georgia, Turkey,
    Niger, ...) are also common personal names, so a bare word-level scan
    can't tell "Jordan said the ride felt cramped" (a person) from an actual
    reference to the country. The pipeline's own entity extraction already
    tagged "Jordan Peterson" as one distinct name rather than two words -
    that's a real signal the word isn't standing alone as a place, so any
    scan match on a fragment of a *multi-word* extracted entity is
    suppressed rather than counted as a region vote. A genuinely standalone
    single-word entity (e.g. entities=["Turkey"]) is unaffected.

    Deliberately only `entities`, not `organizations`: per
    structured_extraction's prompt, `organizations` names businesses,
    products, and models, where "X of <Country>" (Bank of America,
    University of Georgia, Ford of Canada, ...) is the normal, expected
    shape - treating every word in a multi-word org name as a suppressed
    "person fragment" would silently drop a genuine, unrelated country
    mention elsewhere in the same article just because an org happens to be
    named after a place. `entities` is where a person's name actually shows
    up, whether from the LLM's own output or from entity_extraction.py's
    dedicated NER stage (which routes anything ORG-tagged into
    `organizations`, never `entities`)."""
    tokens = set()
    for value in entities or []:
        words = re.findall(r"[A-Za-z']+", str(value or ""))
        if len(words) >= 2:
            tokens.update(word.lower() for word in words)
    return tokens


def _scan_english(text: str, *, exclude: frozenset = frozenset()) -> list[_Form]:
    lookup = _english_lookup()
    shouting = _is_shouting(text)
    hits = []
    for match in _scan_pattern().finditer(text):
        matched = match.group(0)
        form = matched.lower()
        if form in exclude or not _is_proper_mention(matched, shouting=shouting):
            continue
        if _INSTITUTION_SUFFIX.match(text, match.end()):
            continue
        if form in lookup:
            hits.append(lookup[form])
    return hits


_ARABIC_WORD = re.compile("[ء-ي]+")
# Conjunctions and prepositions written joined to the next word: "واليمن",
# "باليمن", "لليمن" (ل + ال contracted), "وبغزة".
_ARABIC_PROCLITICS = ("وب", "ول", "وك", "فب", "فل", "لل", "و", "ف", "ب", "ل", "ك")


def _proclitic_variants(token: str) -> list[str]:
    variants = [token]
    for prefix in _ARABIC_PROCLITICS:
        rest = token[len(prefix):]
        if token.startswith(prefix) and len(rest) >= 3:
            variants.append(rest)
    return variants


def _arabic_matches(text: str) -> tuple[list[tuple[int, _Form]], int]:
    """([(words matched, form), ...], word count). Arabic has no capitals and
    joins prepositions to the next word, so instead of a regex this walks
    the words, trying the longest known name first at each position (up to
    the longest name in the table), with a joined preposition stripped from
    its first word."""
    tokens = _ARABIC_WORD.findall(normalize_arabic(text))
    if not tokens:
        return [], 0
    lookup = _arabic_lookup()
    longest = _arabic_max_tokens()
    matches = []
    i = 0
    while i < len(tokens):
        matched = 0
        for size in range(min(longest, len(tokens) - i), 0, -1):
            rest = tokens[i + 1:i + size]
            for first in _proclitic_variants(tokens[i]):
                form = lookup.get(name_key(" ".join([first, *rest])))
                if form:
                    matches.append((size, form))
                    matched = size
                    break
            if matched:
                break
        i += matched or 1
    return matches, len(tokens)


def _scan_arabic(text: str) -> list[_Form]:
    return [form for _, form in _arabic_matches(text)[0]]


def _scan(text: str, *, exclude: frozenset = frozenset()) -> list[_Form]:
    text = (text or "").strip()
    if not text:
        return []
    return _scan_english(text, exclude=exclude) + _scan_arabic(text)


# "BEIRUT -", "BEIRUT (Reuters) -", "Sanaa, Yemen —", "صنعاء - ",
# "بيروت (رويترز) -": a short place name opening the article, then a dash
# or colon. Only a capture made up entirely of place names counts
# (_is_place_span).
_DATELINE = re.compile(
    r"^\s*((?:[A-Z][A-Za-z.'’ -]{1,30}?(?:,\s*[A-Z][A-Za-z.'’ -]{1,30}?)?)|(?:[ء-ي][ء-ي ]{1,30}?))"
    r"\s*(?:\([^)]{1,40}\)\s*)?[-–—:]\s"
)


_DATELINE_FILLER = re.compile(r"[\s,.'’-]*")


def _is_place_span(span: str) -> bool:
    """True when the span is nothing but place names - "BEIRUT", "Sanaa,
    Yemen", "خان يونس". _DATELINE alone also accepts any short lead-in
    before a colon ("U.S. envoy Tom Barrack said:", "قال مسؤول إيراني:"),
    which names who spoke, not where the story was filed."""
    if _ARABIC_WORD.search(span):
        matches, words = _arabic_matches(span)
        return bool(matches) and sum(size for size, _ in matches) == words and all(
            form.kind == "place" for _, form in matches
        )
    lookup = _english_lookup()
    shouting = _is_shouting(span)
    rest, end, found = [], 0, False
    for match in _scan_pattern().finditer(span):
        form = lookup.get(match.group(0).lower())
        if not form or form.kind != "place" or not _is_proper_mention(match.group(0), shouting=shouting):
            continue
        rest.append(span[end:match.start()])
        end = match.end()
        found = True
    rest.append(span[end:])
    return found and _DATELINE_FILLER.fullmatch("".join(rest)) is not None


def _split_dateline(text: str) -> tuple[str, str]:
    """(dateline, rest of the text). The dateline is scanned on its own and
    left out of the body, so it isn't counted twice. A lead-in that isn't a
    place stays in the body as ordinary text."""
    match = _DATELINE.match(text or "")
    if not match or not _is_place_span(match.group(1)):
        return "", text or ""
    return match.group(1), text[match.end():]


def _opinion_votes(people_opinions) -> Counter:
    votes = Counter()
    for item in people_opinions or []:
        if not isinstance(item, dict):
            continue
        region = normalize.normalize_region(item.get("region"))
        if region and region.lower() != labels.DEFAULT_REGION:
            votes[region] += 1
    return votes


@lru_cache(maxsize=1)
def _code_by_name() -> dict[str, str]:
    return {name: code for code, name in COUNTRIES.items()}


def _scores(zone_hits: dict[str, list[_Form]], opinion_votes: Counter) -> tuple[dict, dict]:
    """(score per country code, zones each code was named in by place)."""
    counts: Counter = Counter()  # (code, zone, kind) -> mentions
    for zone, hits in zone_hits.items():
        for form in hits:
            if not form.ambiguous:
                counts[(form.codes[0], zone, form.kind)] += 1

    def total() -> defaultdict:
        scores: defaultdict = defaultdict(float)
        for (code, zone, kind), count in counts.items():
            weight = _ZONE_WEIGHTS[zone] * (_DEMONYM_FACTOR if kind == "demonym" else 1.0)
            scores[code] += weight * (1.0 if zone == "dateline" else math.sqrt(count))
        return scores

    # An ambiguous name votes for whichever of its candidates the rest of
    # the article already names - and for nothing when none of them is.
    corroboration = total()
    for zone, hits in zone_hits.items():
        for form in hits:
            if form.ambiguous:
                named = [code for code in form.codes if corroboration.get(code, 0.0) > 0]
                if named:
                    counts[(max(named, key=lambda code: corroboration[code]), zone, form.kind)] += 1

    scores = total()
    place_zones: defaultdict = defaultdict(set)
    for (code, zone, kind) in counts:
        if kind == "place":
            place_zones[code].add(zone)
        else:
            place_zones[code].add("demonym")
    codes = _code_by_name()
    for region, votes in opinion_votes.items():
        # A free-text region that isn't a country ("Middle East") still
        # counts, keyed by its own text.
        key = codes.get(region, region)
        scores[key] += _WEIGHT_OPINION_VOTE * math.sqrt(votes)
    return scores, place_zones


def _confidence(winner: str, scores: dict, place_zones: dict, opinion_codes: set) -> float:
    zones = place_zones.get(winner, set())
    if "dateline" in zones:
        confidence = _CONFIDENCE_DATELINE
    elif "title" in zones:
        confidence = _CONFIDENCE_TITLE
    elif zones:
        confidence = _CONFIDENCE_TEXT
    else:
        confidence = _CONFIDENCE_OPINIONS_ONLY
    if zones and winner in opinion_codes:
        confidence += _OPINION_AGREEMENT_BONUS
    if scores[winner] / sum(scores.values()) < _CONTESTED_SHARE:
        confidence *= _CONTESTED_FACTOR
    return round(min(confidence, _CONFIDENCE_CAP), 3)


_LLM_FALLBACK_SYSTEM_PROMPT = load_prompt(
    "region_detection_llm_fallback_system_prompt.txt",
    fallback=(
        "You identify which single country a news article is primarily about, based on its "
        "dateline, named places, and subject matter - not on where any organization mentioned "
        "happens to be headquartered elsewhere. "
        "Reply with ONLY a JSON object of the shape {\"country\": \"<country name>\"}, using the "
        "country's common English name (e.g. \"Lebanon\", \"United States\"). "
        "If no country is clearly identifiable, reply {\"country\": \"unknown\"}."
    ),
)


def _llm_region_guess(title: str, text: str) -> str | None:
    """One extra LLM call asking directly which country the article is about.

    Only ever invoked by _llm_only_region() below, when
    config.REGION_DETECTION_LLM_FALLBACK is "on" - so the default
    (rule-based only, see module docstring) never pays for a second
    per-article round trip. Returns a canonical COUNTRIES name, or None if
    the response was unusable or the model didn't name a recognized
    country.

    Delegates the actual call/parse/error-handling to
    analysis.llm_fallback.llm_fallback_guess() - see that function's
    docstring for why a provider failure propagates rather than being
    swallowed here. Only the response's own shape (a parsed object that
    isn't the expected shape, or a country name that isn't recognized) is
    this function's problem to handle.
    """
    data = llm_fallback_guess(
        system_prompt=_LLM_FALLBACK_SYSTEM_PROMPT,
        title=title,
        text=text,
        log_label="Region detection",
    )
    if data is None:
        return None
    region = normalize.normalize_region(data.get("country"))
    return region if region in _code_by_name() else None


def _llm_only_region(title: str, text: str) -> dict:
    """config.REGION_DETECTION_LLM_FALLBACK == "on": skip the rule-based scan
    entirely and answer from a single direct LLM call instead (see module
    docstring). A failed/unrecognized call still returns a real result
    ("unknown", 0.0) rather than silently falling back to the rule-based
    scan this mode was told to bypass."""
    llm_region = _llm_region_guess(title, text)
    if not llm_region:
        return _unknown()
    return _result(llm_region, _CONFIDENCE_LLM_ONLY)


def _unknown() -> dict:
    return {"region": labels.DEFAULT_REGION, "region_confidence": 0.0, "region_low_confidence": True}


def _result(region: str, confidence: float) -> dict:
    return {
        "region": region,
        "region_confidence": confidence,
        "region_low_confidence": confidence < config.REGION_DETECTION_CONFIDENCE_THRESHOLD,
    }


def detect_region(
    *, title: str = "", text: str = "", people_opinions=None, entities=None, organizations=None,
) -> dict:
    """Deterministic per-article region guess with a confidence score.

    Scans the dateline, title and body (English and Arabic) and the
    already-extracted entities/organizations for country names, cities and
    nationality words, adds the quoted people's stated regions, and reports
    the highest-scoring region. Repeated mentions count with diminishing
    returns, so a country named ten times in passing doesn't outvote the
    dateline.

    Confidence comes from the strongest evidence for the winner - a
    dateline, else the title, else anywhere in the text, else only quoted
    people's regions - plus a bonus when the quoted people agree (the one
    signal independent of the text), and is cut when the winner holds less
    than _CONTESTED_SHARE of the total score. Nothing found -> "unknown",
    0.0. The entity scan never raises confidence on its own: entities are
    names taken from this same text, so they always "agree" with it.

    Runs even when structured extraction failed outright (people_opinions/
    entities/organizations empty) - the text scan alone still gives a real
    answer.

    Bypassed entirely when config.REGION_DETECTION_LLM_FALLBACK == "on" - see
    _llm_only_region().
    """
    if config.REGION_DETECTION_LLM_FALLBACK == "on":
        return _llm_only_region(title, text)

    name_fragments = frozenset(_name_fragment_tokens(entities))
    dateline, body = _split_dateline(text)
    entity_blob = ", ".join(str(v) for v in (list(entities or []) + list(organizations or [])) if v)
    zone_hits = {
        "dateline": _scan(dateline, exclude=name_fragments),
        "title": _scan(title, exclude=name_fragments),
        "body": _scan(body, exclude=name_fragments),
        "entities": _scan(entity_blob, exclude=name_fragments),
    }
    opinion_votes = _opinion_votes(people_opinions)
    scores, place_zones = _scores(zone_hits, opinion_votes)
    if not scores:
        return _unknown()

    winner = max(scores, key=lambda key: (scores[key], key))
    codes = _code_by_name()
    opinion_codes = {codes.get(region, region) for region in opinion_votes}
    confidence = _confidence(winner, scores, place_zones, opinion_codes)
    return _result(COUNTRIES.get(winner, winner), confidence)


def region_from_event_sites(sites, *, current_region: str | None = None) -> dict | None:
    """The article's region from the location stage's resolved event sites -
    the places the reported events happened, matched against the gazetteer -
    which outrank anything detect_region()'s scan can tell from the text.

    `sites` is (country_code, resolution confidence) per resolved
    event-site mention. Each site counts by its resolution confidence; the
    country with the most weight wins, ties going to `current_region` (the
    answer being replaced) and then alphabetically, so a re-run gives the
    same answer. None when no site resolved to a known country - the
    caller keeps whatever region the article already had.
    """
    weights: defaultdict = defaultdict(float)
    counts: Counter = Counter()
    best: defaultdict = defaultdict(float)
    for code, resolution_confidence in sites or []:
        if code not in COUNTRIES:
            continue
        weight = max(float(resolution_confidence or 0.0), 0.05)
        weights[code] += weight
        counts[code] += 1
        best[code] = max(best[code], weight)
    if not weights:
        return None

    current_code = _code_by_name().get(str(current_region or ""))
    winner = max(weights, key=lambda code: (weights[code], counts[code], code == current_code, code))
    share = weights[winner] / sum(weights.values())
    if share >= 0.75 and (counts[winner] >= 2 or best[winner] >= 0.75):
        confidence = _CONFIDENCE_LOCATIONS_STRONG
    elif share >= 0.5:
        confidence = _CONFIDENCE_LOCATIONS
    else:
        confidence = _CONFIDENCE_LOCATIONS_CONTESTED
    return _result(COUNTRIES[winner], confidence)
