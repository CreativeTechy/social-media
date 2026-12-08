"""The offline actor registry: the governments, armies, armed groups,
parties and agencies a news article's `actors` (structured_extraction.py)
most often name, each under one stable `actor_key` with its canonical
English/Arabic names and the aliases it is written as.

Structured extraction keeps an actor's name exactly as the article wrote
it, so "Hezbollah", "Hizbullah" and "حزب الله" arrive as three names. This
is the gazetteer's design (services/geo/) applied to actors: a shipped seed
list (data/actor_registry.json - refreshed by editing that file, nothing is
fetched), spelling-insensitive keys built on geo/names.py's folding, and
operator corrections kept in their own table (resolver.py's
actor_overrides) so a registry refresh never undoes a hand-made merge.

Keys are stable identifiers: everything outside this file (overrides,
prediction signals, the Actors page) refers to an actor by `actor_key`,
never by its display name. An actor the registry doesn't know is keyed
`raw:<actor_name_key>` - its own spelling-insensitive name - until an
operator merges it into another.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re

from services.geo import names

REGISTRY_PATH = Path(__file__).resolve().parent / "data" / "actor_registry.json"
RAW_PREFIX = "raw:"

_VOWELS_AND_GLIDES = re.compile("[aeiouwy]")
_DOUBLED = re.compile(r"(.)\1+")
# A demonym ending after a consonant: "Israel-i", "Jordan-ian", "Leban-ese".
_DEMONYM_SUFFIX = re.compile(r"(?<=[^aeiou])(?:ian|ese|i)$")

# Words that say what kind of actor it is, not which one: "Houthi rebels",
# "the Islamic State group", "ميليشيا الحوثي". Dropped only when something
# else remains, like geo/names.py's generic place words. "movement" and
# "حركة" deliberately stay: Hamas is "Islamic Resistance Movement" in full,
# and without its "movement" it would swallow any "Islamic Resistance".
# Arabic entries are in normalize_arabic()'s folded form.
_GENERIC_WORDS = frozenset({
    "group", "rebel", "militia", "militant", "fighter",
    "جماعه", "ميليشيا", "مليشيا", "ميليشيات", "مليشيات",
})


def _singular(token: str) -> str:
    """"Houthis" -> "houthi", "Brigades" -> "brigade". Short words keep
    their s ("Hamas", "Kurds"), so a name never loses a real letter to
    this unless it is long enough that both spellings are still distinct."""
    if len(token) > 5 and token.endswith("s") and not token.endswith("ss") and not names.is_arabic(token):
        return token[:-1]
    return token


def actor_name_key(text) -> str:
    """The spelling-insensitive key for an actor name: geo/names.py's
    name_key (Arabic folding, romanization noise, the definite article),
    plural "s" folded, generic words like "group"/"rebels" dropped."""
    tokens = [_singular(token) for token in names.name_key(text).split()]
    meaningful = [token for token in tokens if token not in _GENERIC_WORDS]
    return " ".join(meaningful or tokens)


def actor_skeleton_key(text) -> str:
    """The consonant skeleton of actor_name_key - "Hezbollah"/"Hizbullah"/
    "Hizballah" agree on it. Collision-prone, so only consulted when the
    exact key finds nothing (see resolver.py).

    Unlike geo/names.py's place skeleton, every Latin word keeps its first
    letter, vowel or not. Otherwise an all-vowel word vanishes ("UAE
    government" -> "gvrnmnt", matching any bare "government"), and a
    leading vowel is all that tells "Ansarallah" (the Houthis) from
    "Nasrallah"; both would be "nsrl". A one-word name keeps its demonym
    ending as written too: a bare "Israelis" is the people, not the alias
    "Israel" (the government) that "isrl" would otherwise match. Inside a
    longer name the two stay interchangeable ("Israeli Defence Forces" /
    "Israel Defence Forces"). "" when the skeleton is too short to mean
    anything."""
    words = actor_name_key(text).split()
    tokens = []
    for token in words:
        if not names.is_arabic(token):
            suffix = _DEMONYM_SUFFIX.search(token) if len(words) == 1 else None
            stem, ending = (token[:suffix.start()], suffix.group()) if suffix and suffix.start() >= 3 else (token, "")
            token = _DOUBLED.sub(r"\1", stem[0] + _VOWELS_AND_GLIDES.sub("", stem[1:])) + ending
        tokens.append(token)
    key = " ".join(tokens)
    return key if len(key.replace(" ", "")) >= 4 else ""


def raw_key(name) -> str:
    """The actor_key of an actor the registry doesn't know: its own name's
    key, so every spelling that folds the same counts as one actor."""
    key = actor_name_key(name)
    return RAW_PREFIX + (key or str(name or "").strip().casefold())


def is_raw_key(actor_key) -> bool:
    return str(actor_key or "").startswith(RAW_PREFIX)


@dataclass(frozen=True)
class Actor:
    actor_key: str
    type: str
    name_en: str
    name_ar: str
    country: str | None
    aliases: tuple[str, ...]

    def all_names(self) -> tuple[str, ...]:
        return (self.name_en, self.name_ar, *self.aliases)

    def to_dict(self) -> dict:
        return {"actor_key": self.actor_key, "type": self.type, "name_en": self.name_en,
                "name_ar": self.name_ar, "country": self.country}


def _parse(payload: dict) -> tuple[str, tuple[Actor, ...]]:
    actors = []
    seen = set()
    for item in payload.get("actors") or []:
        key = str(item["key"]).strip()
        if not key or key in seen or is_raw_key(key):
            raise ValueError(f"Invalid or duplicate actor key in the registry: {key!r}")
        seen.add(key)
        actors.append(Actor(
            actor_key=key,
            type=str(item.get("type") or "other"),
            name_en=str(item["name_en"]).strip(),
            name_ar=str(item.get("name_ar") or "").strip(),
            country=(str(item["country"]).upper() if item.get("country") else None),
            aliases=tuple(str(alias).strip() for alias in item.get("aliases") or [] if str(alias).strip()),
        ))
    return str(payload.get("version") or ""), tuple(actors)


@lru_cache(maxsize=1)
def load_registry() -> tuple[str, tuple[Actor, ...]]:
    """(version, actors) from the shipped seed file."""
    with REGISTRY_PATH.open(encoding="utf-8") as handle:
        return _parse(json.load(handle))
