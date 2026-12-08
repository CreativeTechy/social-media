"""Spelling-insensitive place-name keys, shared by the gazetteer import (to
index every name a place is known by) and the geocoder (to look a mention
up) - both sides must fold a name identically or nothing matches.

Middle Eastern place names reach us in Arabic and in several competing
romanizations ("Sana'a" / "Sanaa" / "Sana", "Haddah" / "Hadda",
"Al-Rawdah" / "Ar Rawda"). This doesn't try to be a transliteration
engine - GeoNames' alternate names and OSM's name:* tags already carry most
real variants - it only removes the differences that are noise: diacritics,
the definite article, apostrophes/hyphens, doubled letters, a trailing
"h", and generic words like "district" or "حي" that describe a place
rather than name it.
"""

from __future__ import annotations

import re
import unicodedata

from services.competitors.country_names_ar import normalize_arabic

# Romanized forms of the Arabic definite article, as a separate token after
# hyphens are split ("Al-Rawdah" -> "al rawdah", "Ash-Shihr" -> "ash shihr").
_LATIN_ARTICLES = frozenset({"al", "el", "ul", "ar", "as", "ad", "an", "at", "az", "ash", "adh", "ath", "the"})

# Words that say what kind of place it is, not which one. Dropped only when
# something else remains, so a place genuinely named "Al Madinah" still has
# a key. Arabic entries are in normalize_arabic()'s folded form (taa marbuta
# as haa) and without the article, since that is stripped first.
_GENERIC_WORDS = frozenset({
    "capital", "city", "town", "village", "district", "neighborhood", "neighbourhood",
    "quarter", "area", "governorate", "province", "of",
    "حي", "مدينه", "منطقه", "مديريه", "محافظه", "قريه", "عاصمه", "بلده",
})

_APOSTROPHES = re.compile("['`´ʻʼʽʾʿ‘’]")
_SEPARATORS = re.compile(r"[\s\-_/,.()\[\]\"]+")
_ARABIC_CHAR = re.compile("[؀-ۿ]")
_DOUBLED = re.compile(r"(.)\1+")


def _strip_marks(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    # Arabic diacritics are combining marks too, but normalize_arabic()
    # handles those (and must keep hamza-carrying letters intact), so only
    # Latin-range combining marks are dropped here.
    return "".join(
        ch for ch in decomposed
        if not (unicodedata.combining(ch) and not _ARABIC_CHAR.match(ch))
    )


def _strip_arabic_article(token: str) -> str:
    if _ARABIC_CHAR.search(token) and token.startswith("ال") and len(token) > 3:
        return token[2:]
    return token


def _fold_latin(token: str) -> str:
    if _ARABIC_CHAR.search(token):
        return token
    token = _DOUBLED.sub(lambda match: match.group(1), token)
    if len(token) > 3 and token.endswith("h") and token[-2] in "aeiou":
        token = token[:-1]
    return token


def name_key(text) -> str:
    """The matching key for a place name, or "" if nothing name-like is left."""
    text = normalize_arabic(unicodedata.normalize("NFKC", str(text or "")))
    text = _strip_marks(text).lower()
    text = _APOSTROPHES.sub("", text)
    tokens = [token for token in _SEPARATORS.split(text) if token]
    tokens = [_strip_arabic_article(token) for token in tokens if token not in _LATIN_ARTICLES]
    # Generic words are matched before folding: folding would turn
    # "neighbourhood" into "neighbourhod" and miss the list.
    meaningful = [token for token in tokens if token not in _GENERIC_WORDS]
    return " ".join(_fold_latin(token) for token in (meaningful or tokens))


def is_indexable_name(text) -> bool:
    """Whether an alternate name is worth indexing: Latin or Arabic script,
    and not a short all-caps code (GeoNames alternates include airport and
    postal codes like "SAH" that would otherwise collide with real words)."""
    text = str(text or "").strip()
    if len(text) < 2:
        return False
    if text.isascii() and text.isupper() and len(text) <= 4:
        return False
    # Half-romanized junk like "alhdydہ" - neither script would match it.
    if is_arabic(text) and any(ch.isascii() and ch.isalpha() for ch in text):
        return False
    for ch in text:
        if ch.isalpha() and not (ch.isascii() or _ARABIC_CHAR.match(ch) or unicodedata.name(ch, "").startswith("LATIN")):
            return False
    return True


def is_arabic(text) -> bool:
    """Any Arabic-script character - which also covers Persian, Urdu and
    Pashto. See is_arabic_language() for "written in Arabic"."""
    return bool(_ARABIC_CHAR.search(str(text or "")))


# The Arabic language's own letters and marks. Arabic *script* also carries
# Persian/Urdu/Pashto letters (ی ک گ پ چ ژ ہ ے ګ ...), and GeoNames'
# alternate names include those languages untagged - "استان حدیده" is the
# Persian for the Hodeidah governorate, not an Arabic label.
_ARABIC_LANGUAGE_CHARS = frozenset(
    [chr(code) for code in range(0x0621, 0x063B)]
    + [chr(code) for code in range(0x0640, 0x0653)]
    + ["ٰ", "ٱ"]
)


# Persian administrative words built only from letters Arabic shares, so the
# letter check alone lets "استان تعز" (Persian for Taiz province) through.
_PERSIAN_ADMIN_WORDS = ("استان", "شهرستان", "بخش", "دهستان")


def is_arabic_language(text) -> bool:
    """Written in Arabic: Arabic letters only (plus spaces and punctuation),
    no Latin letters, no letters specific to Persian/Urdu/Pashto, and not a
    Persian administrative name."""
    text = str(text or "").strip()
    if not text or not is_arabic(text):
        return False
    if text.split()[0] in _PERSIAN_ADMIN_WORDS:
        return False
    return all(ch in _ARABIC_LANGUAGE_CHARS or not ch.isalpha() for ch in text if not ch.isspace())


def arabic_label(candidates, *, prefer_prefix: str | None = None) -> str | None:
    """The Arabic name to show for a place, from its untagged alternate
    names: the first written in Arabic (is_arabic_language), preferring one
    that starts with `prefer_prefix` ("محافظة" for a governorate)."""
    arabic = [str(value).strip() for value in candidates if is_arabic_language(value)]
    if prefer_prefix:
        preferred = [value for value in arabic if value.startswith(prefer_prefix)]
        if preferred:
            return preferred[0]
    return arabic[0] if arabic else None


_VOWELS_AND_GLIDES = re.compile("[aeiouwy]")


def skeleton_key(text) -> str:
    """name_key() with Latin vowels and the glides w/y removed - the part
    romanizations of one Arabic name agree on ("Khor Maksar" / "Khawr
    Maksar", "Mansoura" / "Mansurah", "Sheikh Othman" / "Shaykh Uthman").
    Far more collision-prone than name_key, so the geocoder only consults
    it when the exact key finds nothing. Arabic tokens pass through as in
    name_key; "" when no consonant is left."""
    tokens = []
    for token in name_key(text).split():
        if not _ARABIC_CHAR.search(token):
            token = _DOUBLED.sub(lambda match: match.group(1), _VOWELS_AND_GLIDES.sub("", token))
        if token:
            tokens.append(token)
    key = " ".join(tokens)
    # Short skeletons collide with nearly everything: "Yemen" -> "mn", and
    # "Tahrir" -> "thr" also matches a village called Tuhar.
    return key if len(key.replace(" ", "")) >= 4 else ""
