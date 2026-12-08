"""Output-language checks for the News Collector's written items.

Ported from strata-scraper's app/core/language.py (only what the collector
uses): a briefing is written in Arabic or English, and every written field
must predominantly use that language's script.
"""

from __future__ import annotations

import unicodedata

SUPPORTED_OUTPUT_LANGUAGES = {"en": "English", "ar": "Arabic"}


def text_matches_output_language(value: object, language: str | None) -> bool:
    """Every non-empty string in `value` must be at least half letters of the
    requested script (embedded names such as "Reuters" stay allowed). A string
    with no letters at all is not prose and fails."""
    def prose_fields(item: object):
        if isinstance(item, dict):
            for nested in item.values():
                yield from prose_fields(nested)
        elif isinstance(item, (list, tuple, set)):
            for nested in item:
                yield from prose_fields(nested)
        elif item is not None:
            text = str(item).strip()
            if text:
                yield text

    target = language if language in SUPPORTED_OUTPUT_LANGUAGES else "en"
    script_name = "ARABIC" if target == "ar" else "LATIN"
    for text in prose_fields(value):
        alphabetic = sum(character.isalpha() for character in text)
        if not alphabetic:
            return False
        in_script = sum(
            character.isalpha() and script_name in unicodedata.name(character, "")
            for character in text
        )
        if in_script / alphabetic < 0.5:
            return False
    return True
