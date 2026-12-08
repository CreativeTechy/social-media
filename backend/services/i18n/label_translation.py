"""Locale-rendered display labels for open-ended analysis values.

Most of what the dashboard shows either has a fixed vocabulary (sentiment,
tone, category, gender, age range - translated by the dashboard's own
catalogs) or is a canonical country (named by the browser's Intl data). What
is left is free text the model or a source document produced: life-situation
segments, regions that aren't a country ("Middle East", a city), and survey
metadata (question, population, cohort, answer). Those have no catalog to
look up, so they go through the configured LLM here, the same way
idea_translation.py renders "Top Ideas".

Cached per (project, locale, label text) - see
migrations/0054_display_label_translations.sql. The text comes out of a
project's own documents, so it is never shared across projects. A label that
fails to translate comes back unchanged rather than failing the page.
"""

from __future__ import annotations

import json
import logging
import time
import unicodedata

import config
import db
from analysis.json_utils import JSONParseError, parse_json_response
from llm_client import chat_completion
from prompt_loader import load_prompt
from services.articles.analysis_defaults import FATAL_ANALYSIS_ERRORS
from services.i18n.locales import language_instruction

logger = logging.getLogger(__name__)

TRANSLATION_SYSTEM_PROMPT = load_prompt("label_translation_system_prompt.txt")

# Bounds on what one request may ask for, so this endpoint stays a label
# translator for what a dashboard view actually shows rather than a
# general-purpose text translation proxy onto the LLM.
MAX_LABELS_PER_REQUEST = 200
MAX_LABEL_LENGTH = 500
# A batch is capped by label count and by total characters, so the response
# (sized from the batch, see _output_budget) always fits the model's output
# and is short enough for a small local model to return in order.
BATCH_SIZE = 40
MAX_BATCH_CHARS = 2000

# Same rationale as idea_translation.py's _failure_cache: an unreachable
# provider must not cost a fresh LLM_REQUEST_TIMEOUT_SECONDS wait on every
# page load. Keyed per (project, locale) and only armed by a provider-level
# failure (FATAL_ANALYSIS_ERRORS), never by one batch the model mangled.
FAILURE_CACHE_SECONDS = 300
_failure_cache: dict[tuple[int, str], float] = {}

# A label whose rendering was rejected as garbled (see is_garbled) is not
# cached, so without this every request - and the dashboard's own retries -
# would pay for it again. The model runs at temperature 0, so asking again
# right away almost always returns the same output: the label keeps its
# source text without a model call until this expires. Per process, like
# _failure_cache, and bounded by _GARBLED_CACHE_MAX.
GARBLED_RETRY_SECONDS = 3600
_GARBLED_CACHE_MAX = 10_000
_garbled_cache: dict[tuple[int, str, str], float] = {}


# The script each interface locale is written in. A label whose letters are
# all already in it needs no translation (an Arabic segment in the Arabic UI,
# an English one in the English UI); one with letters from another script
# does - in either direction, so Arabic model output still reads as English
# in the English UI.
LOCALE_SCRIPTS = {"en": "LATIN", "ar": "ARABIC"}


def needs_translation(label: str, locale: str) -> bool:
    script = LOCALE_SCRIPTS.get(locale)
    if script is None:
        return locale != config.DEFAULT_LOCALE
    return any(
        char.isalpha() and not unicodedata.name(char, "").startswith(script)
        for char in str(label or "")
    )


ARABIC_TATWEEL = "ـ"
# Letters that belong to no script of their own: ordinal indicators and the
# micro sign (their Unicode names don't start with a script).
_SCRIPTLESS_LETTERS = frozenset("ªºµ")


def _script(char: str) -> str | None:
    """The script a letter belongs to (first word of its Unicode name), or
    None for a letter that doesn't decide one: modifier letters (category Lm,
    e.g. the transliteration marks in "Maʾrib"/"Ṣanʿāʾ") and
    _SCRIPTLESS_LETTERS."""
    if not char.isalpha() or unicodedata.category(char) == "Lm" or char in _SCRIPTLESS_LETTERS:
        return None
    return unicodedata.name(char, "").split(" ", 1)[0] or None


def _scripts(text: str) -> set[str]:
    return {script for script in map(_script, text) if script}


def is_garbled(source: str, translated: str, locale: str) -> bool:
    """True for model output that is neither the source nor a usable
    rendering: a word mixing scripts ("ياير لapid") or letters from a script
    neither the source nor the target locale uses ("جادي إس肯وت"). A whole
    word kept in another script ("CNN" in Arabic text) is fine, and so is an
    Arabic prefix joined to one with a tatweel ("لـCNN", "الـF-35") - the
    tatweel marks the join as deliberate, so each side is checked alone."""
    allowed = _scripts(str(source or ""))
    if locale in LOCALE_SCRIPTS:
        allowed.add(LOCALE_SCRIPTS[locale])
    for word in str(translated or "").split():
        for part in word.split(ARABIC_TATWEEL):
            scripts = _scripts(part)
            if len(scripts) > 1 or (LOCALE_SCRIPTS.get(locale) and scripts - allowed):
                return True
    return False


def _recent_failure(project_id: int, locale: str) -> bool:
    failed_at = _failure_cache.get((project_id, locale))
    if failed_at is None:
        return False
    return (time.monotonic() - failed_at) < FAILURE_CACHE_SECONDS


def _recently_garbled(project_id: int, locale: str, label: str) -> bool:
    rejected_at = _garbled_cache.get((project_id, locale, label))
    if rejected_at is None:
        return False
    if (time.monotonic() - rejected_at) < GARBLED_RETRY_SECONDS:
        return True
    _garbled_cache.pop((project_id, locale, label), None)
    return False


def _remember_garbled(project_id: int, locale: str, labels) -> None:
    now = time.monotonic()
    if len(_garbled_cache) >= _GARBLED_CACHE_MAX:
        for key in [key for key, at in _garbled_cache.items() if now - at >= GARBLED_RETRY_SECONDS]:
            del _garbled_cache[key]
        while len(_garbled_cache) >= _GARBLED_CACHE_MAX:
            del _garbled_cache[next(iter(_garbled_cache))]  # oldest first
    for label in labels:
        _garbled_cache[(project_id, locale, label)] = now


def _database_ready() -> bool:
    return bool(config.DATABASE_URL)


def _load_cached(project_id: int, locale: str, labels: list[str]) -> dict[str, str]:
    if not _database_ready() or not labels:
        return {}
    rows = db.fetch_all(
        """
        select source_text, translated_text
        from public.display_label_translations
        where project_id = %s and locale = %s and source_text = any(%s)
        """,
        (project_id, locale, labels),
    )
    # A garbled translation cached before is_garbled() existed counts as
    # missing, so it is re-translated (and overwritten) instead of shown.
    return {
        row["source_text"]: row["translated_text"]
        for row in rows
        if not is_garbled(row["source_text"], row["translated_text"], locale)
    }


def _save_cached(project_id: int, locale: str, translations: dict[str, str]) -> None:
    if not _database_ready() or not translations:
        return
    for source_text, translated_text in translations.items():
        db.execute(
            """
            insert into public.display_label_translations
                (project_id, locale, source_text, translated_text, model)
            values (%s, %s, %s, %s, %s)
            on conflict (project_id, locale, source_text) do update
               set translated_text = excluded.translated_text,
                   model = excluded.model,
                   updated_at = now()
            """,
            (project_id, locale, source_text, translated_text, config.LLM_CHAT_MODEL),
        )


def _output_budget(labels: list[str]) -> int:
    # Worst case is roughly a token per source character once translated
    # (Arabic tokenizes poorly), plus the JSON scaffolding around each item.
    return 256 + sum(2 * len(label) + 16 for label in labels)


def _translate_batch(labels: list[str], locale: str, system_prompt: str | None = None) -> list[str]:
    """`system_prompt` replaces the label prompt (text_translation.py's
    article passages); the language instruction is appended either way."""
    prompt = system_prompt or TRANSLATION_SYSTEM_PROMPT
    raw = chat_completion(
        messages=[
            {"role": "system", "content": f"{prompt}\n\n{language_instruction(locale)}"},
            {"role": "user", "content": json.dumps({"labels": labels}, ensure_ascii=False)},
        ],
        temperature=0.0,
        max_tokens=_output_budget(labels),
        json_mode=True,
    )
    if raw is None:
        raise RuntimeError("translation model unavailable")
    try:
        parsed = parse_json_response(raw)
    except JSONParseError as exc:
        raise RuntimeError(f"invalid translation JSON: {exc}") from exc
    translated = (parsed or {}).get("labels") if isinstance(parsed, dict) else None
    if not isinstance(translated, list) or len(translated) != len(labels):
        raise RuntimeError("translation response has the wrong shape")
    return [str(value).strip() or source for value, source in zip(translated, labels)]


def _translate_resilient(labels: list[str], locale: str, rejected: set[str] | None = None,
                         system_prompt: str | None = None) -> dict[str, str]:
    """Translate what can be translated: a batch the model mangled (cut off,
    wrong-length array) is split in half and retried, down to a single label,
    so one bad label costs only itself. A label whose rendering came back
    garbled (see is_garbled) is retried on its own, and dropped - kept as
    written, never cached, and added to `rejected` - if it is still garbled.
    Provider-level failures propagate."""
    try:
        translated = dict(zip(labels, _translate_batch(labels, locale, system_prompt)))
        garbled = [label for label in labels if is_garbled(label, translated[label], locale)]
        if not garbled:
            return translated
        good = {label: value for label, value in translated.items() if label not in garbled}
        if len(labels) == 1:
            logger.info("Label translation garbled for locale=%s, keeping source text", locale)
            if rejected is not None:
                rejected.update(garbled)
            return good
        for label in garbled:
            good.update(_translate_resilient([label], locale, rejected, system_prompt))
        return good
    except FATAL_ANALYSIS_ERRORS:
        raise
    except Exception:
        if len(labels) == 1:
            logger.warning("Label translation failed for locale=%s, keeping source text", locale, exc_info=True)
            return {}
        logger.info("Label batch of %d failed for locale=%s, retrying in halves", len(labels), locale)
        mid = len(labels) // 2
        return {
            **_translate_resilient(labels[:mid], locale, rejected, system_prompt),
            **_translate_resilient(labels[mid:], locale, rejected, system_prompt),
        }


def _batches(labels: list[str]):
    batch: list[str] = []
    chars = 0
    for label in labels:
        if batch and (len(batch) >= BATCH_SIZE or chars + len(label) > MAX_BATCH_CHARS):
            yield batch
            batch, chars = [], 0
        batch.append(label)
        chars += len(label)
    if batch:
        yield batch


def clean_labels(values) -> list[str]:
    """Distinct, non-blank, length-bounded labels from a request body, in
    first-seen order, capped at MAX_LABELS_PER_REQUEST. Raises ValueError
    for a body that isn't a list of strings."""
    if not isinstance(values, list):
        raise ValueError("values must be a list of strings")
    seen: dict[str, None] = {}
    for value in values:
        if not isinstance(value, str):
            raise ValueError("values must be a list of strings")
        text = value.strip()
        if text and len(text) <= MAX_LABEL_LENGTH:
            seen.setdefault(text, None)
    return list(seen)[:MAX_LABELS_PER_REQUEST]


def translate_labels(project_id: int, labels: list[str], locale: str,
                     system_prompt: str | None = None) -> dict[str, str]:
    """{label: translated label} for every label in `labels`, rendered for
    `project_id` (whose documents the labels came from).

    A label already written in `locale`'s script comes back unchanged without
    an LLM call (see needs_translation) - whichever locale that is, so the
    default locale still translates labels written in another script.
    Otherwise cached labels are reused and the rest translated in batches; a label the model can't translate keeps
    its original text; one whose rendering was rejected as garbled keeps it
    without another model call for GARBLED_RETRY_SECONDS. Only a
    provider-level failure (unreachable, auth, quota) stops the remaining
    batches and pauses further LLM attempts for this project and locale for
    FAILURE_CACHE_SECONDS.

    `system_prompt` replaces the label prompt for callers translating
    something other than short labels (text_translation.py's article
    passages); the cache is still keyed on the source text alone.
    """
    locale = locale or config.DEFAULT_LOCALE
    foreign = [label for label in labels if needs_translation(label, locale)]
    if not foreign:
        return {label: label for label in labels}

    translations = _load_cached(project_id, locale, foreign)
    missing = [
        label for label in foreign
        if label not in translations and not _recently_garbled(project_id, locale, label)
    ]
    for batch in _batches(missing):
        if _recent_failure(project_id, locale):
            break
        rejected: set[str] = set()
        try:
            new_translations = _translate_resilient(batch, locale, rejected, system_prompt)
        except FATAL_ANALYSIS_ERRORS:
            logger.exception("Label translation provider failed for project=%s locale=%s", project_id, locale)
            _failure_cache[(project_id, locale)] = time.monotonic()
            break
        finally:
            if rejected:
                _remember_garbled(project_id, locale, rejected)
        _failure_cache.pop((project_id, locale), None)
        if new_translations:
            _save_cached(project_id, locale, new_translations)
        translations.update(new_translations)

    return {label: translations.get(label, label) for label in labels}
