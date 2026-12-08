"""Article text (titles, summaries, full bodies) rendered into another locale
so a reader can follow an article in either language - the Articles page's
"Translate" option and the article page's full-text translation.

label_translation.py does the work: a text is cut into passages short enough
for its batching (whole paragraphs where they fit, else runs of sentences,
else runs of words), every passage goes through translate_labels() with this
module's own prompt (a faithful article translation, not a dashboard label),
and the translated passages are put back together with the original's own
line breaks and spacing. So the cache, the per-(project, locale) pause after
a provider failure, and the garbled-output guard are label_translation's, and
a body translated once is free the next time - per passage, so an article
that shares a paragraph with another one reuses it too.

Like the labels, nothing is translated that is already written in the
locale's script, and a passage that can't be translated keeps its wording;
the caller is told which texts came back incomplete.
"""

from __future__ import annotations

import re

from prompt_loader import load_prompt
from services.i18n.label_translation import MAX_LABEL_LENGTH, needs_translation, translate_labels

TEXT_TRANSLATION_SYSTEM_PROMPT = load_prompt("text_translation_system_prompt.txt")

# Bounds on one request: enough for a page of titles + summaries, or one long
# article body, without turning the endpoint into a bulk translation proxy.
MAX_TEXTS_PER_REQUEST = 60
MAX_TEXT_LENGTH = 30_000
MAX_REQUEST_CHARS = 60_000

# A passage must fit label_translation's MAX_LABEL_LENGTH (its cache and its
# batch sizing assume that) with a little room to spare.
MAX_PASSAGE_CHARS = min(450, MAX_LABEL_LENGTH)

_LINE_BREAKS = re.compile(r"(\s*\n\s*)")
# A sentence ends at . ! ? (or the Arabic question mark / full stop) followed
# by whitespace; the whitespace is kept as the separator.
_SENTENCE_BREAKS = re.compile(r"(?<=[.!?؟۔…])(\s+)")
_SPACES = re.compile(r"(\s+)")


def _pack(pieces: list[str], limit: int) -> list[str]:
    """Join consecutive `pieces` (alternating text, separator, text, ...) into
    runs no longer than `limit`, each run keeping its inner separators. A
    single text piece longer than `limit` is left as it is for the caller."""
    runs: list[str] = []
    current: str | None = None
    for index in range(0, len(pieces), 2):
        text = pieces[index]
        if current is None:
            current = text
            continue
        separator = pieces[index - 1]
        if len(current) + len(separator) + len(text) <= limit:
            current += separator + text
            continue
        runs.append(current)
        runs.append(separator)
        current = text
    runs.append(current or "")
    return runs


def _split_long(text: str, pattern: re.Pattern, limit: int) -> list[str]:
    return _pack(pattern.split(text), limit)


def split_passages(text: str, limit: int = MAX_PASSAGE_CHARS) -> list[str]:
    """`text` as alternating [passage, separator, passage, ...] such that
    "".join() gives `text` back exactly and every passage is at most `limit`
    characters: paragraphs, then sentences, then words, then a hard cut."""
    out: list[str] = []
    for index, paragraph in enumerate(_LINE_BREAKS.split(text)):
        if index % 2:  # a line-break separator
            out.append(paragraph)
            continue
        if len(paragraph) <= limit:
            out.append(paragraph)
            continue
        for s_index, sentence_run in enumerate(_split_long(paragraph, _SENTENCE_BREAKS, limit)):
            if s_index % 2 or len(sentence_run) <= limit:
                out.append(sentence_run)
                continue
            for w_index, word_run in enumerate(_split_long(sentence_run, _SPACES, limit)):
                if w_index % 2 or len(word_run) <= limit:
                    out.append(word_run)
                    continue
                # One "word" longer than the limit (a URL, unspaced script):
                # cut it, with empty separators between the cuts.
                cuts = [word_run[start:start + limit] for start in range(0, len(word_run), limit)]
                for c_index, cut in enumerate(cuts):
                    if c_index:
                        out.append("")
                    out.append(cut)
    return out


def clean_texts(values) -> list[str]:
    """Distinct, non-blank texts from a request body, in first-seen order and
    within the per-request bounds. Raises ValueError for a body that isn't a
    list of strings or asks for more than one request may carry."""
    if not isinstance(values, list):
        raise ValueError("texts must be a list of strings")
    seen: dict[str, None] = {}
    total = 0
    for value in values:
        if not isinstance(value, str):
            raise ValueError("texts must be a list of strings")
        text = value.strip()
        if not text or text in seen:
            continue
        if len(text) > MAX_TEXT_LENGTH:
            raise ValueError(f"a text may be at most {MAX_TEXT_LENGTH} characters")
        total += len(text)
        if total > MAX_REQUEST_CHARS or len(seen) >= MAX_TEXTS_PER_REQUEST:
            raise ValueError(
                f"at most {MAX_TEXTS_PER_REQUEST} texts and {MAX_REQUEST_CHARS} characters per request"
            )
        seen[text] = None
    return list(seen)


def translate_texts(project_id: int, texts: list[str], locale: str) -> tuple[dict[str, str], list[str]]:
    """(translations, incomplete): every text of `texts` rendered into
    `locale` for `project_id`, and the texts at least one passage of which
    kept its original wording (the model failed or the provider is paused).
    A text already entirely in `locale`'s script maps to itself."""
    layouts: dict[str, list[str]] = {}
    passages: dict[str, None] = {}
    for text in texts:
        pieces = split_passages(text)
        layouts[text] = pieces
        for passage in pieces[::2]:
            stripped = passage.strip()
            if stripped and needs_translation(stripped, locale):
                passages.setdefault(stripped, None)

    rendered = (
        translate_labels(project_id, list(passages), locale, system_prompt=TEXT_TRANSLATION_SYSTEM_PROMPT)
        if passages else {}
    )

    translations: dict[str, str] = {}
    incomplete: list[str] = []
    for text, pieces in layouts.items():
        out: list[str] = []
        missed = False
        for index, piece in enumerate(pieces):
            stripped = piece.strip()
            if index % 2 or stripped not in passages:
                out.append(piece)
                continue
            translated = rendered.get(stripped) or stripped
            if translated == stripped:
                missed = True
            # Keep the passage's own leading/trailing whitespace.
            lead = piece[: len(piece) - len(piece.lstrip())]
            trail = piece[len(piece.rstrip()):]
            out.append(f"{lead}{translated}{trail}")
        translations[text] = "".join(out)
        if missed:
            incomplete.append(text)
    return translations, incomplete
