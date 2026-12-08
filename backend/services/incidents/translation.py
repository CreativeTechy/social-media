"""Incidents in the reader's language, for the Incidents PDF export.

Incident titles (the first report's `event.what`, else its headline),
article headlines, actor names the registry doesn't know, and place names
the gazetteer only has in one script are written however the source wrote
them. The dashboard renders those through POST /api/i18n/labels
(useTranslatedLabels / useActorNames); this does the same server-side
through the same function and cache (label_translation.translate_labels,
per project and locale), so the PDF shows the wording the page showed.

Display-only: the incident rows themselves are never changed. A text the
model can't translate (or a provider that is down) keeps its original
wording, and the caller is told how many did, so the PDF can say so.
"""

from __future__ import annotations

import time

from services.i18n.label_translation import needs_translation, translate_labels

# Labels sent per translate_labels() call - small enough that the export's
# progress (done/total) moves while a local model works through them.
CHUNK = 20

# One export's share of the (usually local, shared) model. An unfiltered
# export can hold ~10,000 headlines; past either bound the rest keep their
# original wording and are counted as untranslated, which the PDF discloses.
# Incident titles, actors and places go first, article headlines after.
MAX_TEXTS = 1000
DEADLINE_SECONDS = 600


def _now() -> float:
    return time.monotonic()


def _actor_name(actor: dict, locale: str) -> str:
    """Mirrors dashboard/src/lib/actorLabels.js: a registry actor uses its
    own canonical name in the locale; any other is its raw name."""
    if actor.get("name_en"):
        if locale == "ar" and actor.get("name_ar"):
            return actor["name_ar"]
        return actor["name_en"]
    return str(actor.get("label") or actor.get("name") or "").strip()


def _place_name(place: dict | None, locale: str) -> str:
    if not place:
        return ""
    if locale == "ar":
        return place.get("label_ar") or place.get("label_en") or ""
    return place.get("label_en") or place.get("label_ar") or ""


def localize_incidents(project_id: int, incidents: list[dict], locale: str, progress=None) -> dict:
    """Rewrites, in place, every displayed text of `incidents`
    (incidents.incidents_for_export()'s shape) into `locale`: `title`,
    each article's `title`, and a `display_name` on every actor and
    `display_label` on the place and every site. Returns
    {"translated": n, "untranslated": n} over the texts that needed it.
    `progress(done, total)` is called as chunks finish."""
    for incident in incidents:
        for actor in incident.get("actors") or []:
            actor["display_name"] = _actor_name(actor, locale)
        for place in [incident.get("place"), *(incident.get("sites") or [])]:
            if place:
                place["display_label"] = _place_name(place, locale)

    primary: list[str] = []
    headlines: list[str] = []
    for incident in incidents:
        primary.append(incident.get("title") or "")
        headlines += [article.get("title") or "" for article in incident.get("articles") or []]
        primary += [actor["display_name"] for actor in incident.get("actors") or []]
        primary += [place["display_label"] for place in [incident.get("place"), *(incident.get("sites") or [])] if place]

    translations, foreign = translate_texts(project_id, primary, headlines, locale, progress=progress)
    if not foreign:
        return {"translated": 0, "untranslated": 0}

    def shown(text):
        key = str(text or "").strip()
        return translations.get(key, text) if key else text

    for incident in incidents:
        incident["title"] = shown(incident.get("title"))
        for article in incident.get("articles") or []:
            article["title"] = shown(article.get("title"))
        for actor in incident.get("actors") or []:
            actor["display_name"] = shown(actor["display_name"])
        for place in [incident.get("place"), *(incident.get("sites") or [])]:
            if place:
                place["display_label"] = shown(place["display_label"])

    untranslated = count_untranslated(translations, foreign)
    return {"translated": len(foreign) - untranslated, "untranslated": untranslated}


def translate_texts(project_id: int, first: list[str], then: list[str], locale: str,
                    progress=None) -> tuple[dict[str, str], list[str]]:
    """(translations, foreign): every distinct text of `first`, then of
    `then`, that is not already in `locale`'s script, translated through
    translate_labels() in chunks - bounded by MAX_TEXTS and DEADLINE_SECONDS,
    `first` taking the budget before `then`. `foreign` is every text that
    needed it, asked or not; a text missing from `translations` keeps its
    wording. `progress(done, total)` is called as chunks finish. Shared with
    the Events PDF export (services/events/events_export.py)."""
    def foreign_of(texts):
        return sorted({text.strip() for text in texts if text and text.strip() and needs_translation(text, locale)})

    head = foreign_of(first)
    head_set = set(head)
    foreign = head + [text for text in foreign_of(then) if text not in head_set]
    if not foreign:
        return {}, []

    # Bounded: at most MAX_TEXTS, and no new chunk once DEADLINE_SECONDS
    # have passed - see MAX_TEXTS.
    budget = foreign[:MAX_TEXTS]
    deadline = _now() + DEADLINE_SECONDS
    translations: dict[str, str] = {}
    for start in range(0, len(budget), CHUNK):
        if _now() > deadline:
            break
        if progress:
            progress(start, len(budget))
        translations.update(translate_labels(project_id, budget[start:start + CHUNK], locale))
    if progress:
        progress(len(budget), len(budget))
    return translations, foreign


def count_untranslated(translations: dict[str, str], foreign: list[str]) -> int:
    """How many of `foreign` kept their original wording: no translation
    came back (translate_labels returns the original for a miss), or never
    asked for past the budget. A translation that keeps a Latin acronym
    ("CNN: غارة على رفح") is still a translation."""
    return sum(1 for text in foreign if (translations.get(text) or text).strip() == text)
