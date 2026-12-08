"""How outlets of each alignment described the same thing.

Structured extraction records, per article, the key words it chose for the
event, the people harmed and each actor (`insight_json.wording`: `term`
exactly as written plus a plain English `neutral` equivalent, see
structured_extraction.normalize_wording_item). This groups those words by
*concept*, meaning what they describe plus the neutral word: "victims ·
killed" holds "killed", "martyred" and "استشهد". Each concept is then split
by the alignment of the article's source (services/articles/source_profile.py),
so the dashboard can show that one group of outlets says "martyred" where
another says "killed".

Rules only, no model call. Display-only like source trust: nothing here
feeds sentiment aggregates.

Rows come from evidence_links.matching_rows(), the same population and
scope the dashboard counts. The `alignment` / `wording` / `wording_term`
evidence buckets use the helpers below, so every cell opens on exactly the
articles it counted. An actor concept is keyed by the actor registry's
resolved actor_key, so "Hezbollah" and "حزب الله" are one actor's wording.

Per incident: there is no incident grouping yet. compare_wording() takes any
row set, so once incidents exist, an incident view is compare_wording(that
incident's rows).
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter, defaultdict

from services.articles import source_profile

# Concepts per call when the caller doesn't page (`limit`), and the most one
# page may ask for. `summary.concepts_total` says how many there are in all.
MAX_CONCEPTS = 25
MAX_CONCEPTS_PER_PAGE = 100
MAX_TERMS_PER_CELL = 5
REFERS_TO = ("event", "victims", "actor")

_ARABIC_MARKS = re.compile(r"[ً-ٰٟـ]")
_ALEF = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا"})


def fold_term(text) -> str:
    """The key two spellings of one word share: NFKC, case-folded, Arabic
    diacritics/tatweel stripped, alef forms unified, surrounding punctuation
    and repeated spaces dropped. Grouping only; the term keeps its written
    form for display."""
    value = unicodedata.normalize("NFKC", str(text or ""))
    value = "".join(char for char in value if unicodedata.category(char) != "Cf")
    value = _ARABIC_MARKS.sub("", value).translate(_ALEF).casefold()
    value = re.sub(r"\s+", " ", value).strip(" .,;:!?\"'“”«»()[]-")
    return value


def _insight(row: dict) -> dict:
    insight = row.get("insight_json")
    if isinstance(insight, str):
        try:
            insight = json.loads(insight)
        except ValueError:
            return {}
    return insight if isinstance(insight, dict) else {}


def _concept_key(refers_to: str, actor_key: str, neutral: str) -> str:
    return f"{refers_to}|{actor_key}|{fold_term(neutral)}"


def article_wording(row: dict, resolver=None) -> dict[str, dict]:
    """{concept_key: {"refers_to", "neutral", "actor_key", "actor_label",
    "terms": {term_key: written term}}} for one article row. What the
    comparison counts and what the `wording` evidence bucket matches on."""
    items = _insight(row).get("wording")
    if not isinstance(items, list) or not items:
        return {}
    if resolver is None:
        from services.actors.resolver import shared_resolver
        resolver = shared_resolver()
    concepts: dict[str, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        refers_to = str(item.get("refers_to") or "")
        term, neutral = str(item.get("term") or "").strip(), str(item.get("neutral") or "").strip()
        if refers_to not in REFERS_TO or not fold_term(term) or not fold_term(neutral):
            continue
        actor_key, actor_label = "", None
        if refers_to == "actor":
            resolution = resolver.resolve(item.get("actor"))
            if resolution is None:
                continue
            actor_key, actor_label = resolution.actor_key, resolution.label
        key = _concept_key(refers_to, actor_key, neutral)
        concept = concepts.setdefault(key, {
            "refers_to": refers_to, "neutral": neutral.lower(), "actor_key": actor_key or None,
            "actor_label": actor_label, "terms": {},
        })
        concept["terms"].setdefault(fold_term(term), term)
    return concepts


def alignment_by_article(rows: list[dict], project_id=None) -> dict[int, tuple[str, str | None]]:
    """{article_id: (alignment_key, label)} via each row's source profile.
    UNASSIGNED (label None) when its source has no alignment set."""
    from services.articles.articles_query import source_group_identity

    profiles = source_profile.profile_by_source_key(rows, project_id=project_id)
    result = {}
    for row in rows:
        key = source_group_identity(
            row.get("url"), row.get("source"), row.get("source_url"), row.get("source_provenance"),
        )[0]
        profile = profiles.get(key) or {}
        alignment = profile.get("alignment_key") or ""
        result[row.get("id")] = (alignment, profile.get("alignment")) if alignment else (source_profile.UNASSIGNED, None)
    return result


def compare_wording(rows: list[dict], project_id=None, *, limit: int = MAX_CONCEPTS, offset: int = 0) -> dict:
    """The comparison over `rows` (dashboard-shaped article rows).

    Returns {"alignments": [...], "concepts": [...], "summary": {...}}.
    Concepts are ordered so the interesting ones come first: those described
    by two or more alignments, then those where alignments' most-used words
    differ (`divergent`), then by article count. Within a concept, each
    alignment's terms are counted in distinct articles."""
    from services.actors.resolver import shared_resolver

    resolver = shared_resolver()
    alignments = alignment_by_article(rows, project_id) if rows else {}
    alignment_meta: dict[str, dict] = {}
    alignment_labels: dict[str, Counter] = defaultdict(Counter)
    concepts: dict[str, dict] = {}
    with_wording = 0

    for row in rows:
        article_id = row.get("id")
        alignment, label = alignments.get(article_id, (source_profile.UNASSIGNED, None))
        meta = alignment_meta.setdefault(alignment, {"key": alignment, "articles": 0, "articles_with_wording": 0})
        meta["articles"] += 1
        if label:
            alignment_labels[alignment][label] += 1
        wording = article_wording(row, resolver)
        if not wording:
            continue
        with_wording += 1
        meta["articles_with_wording"] += 1
        for key, found in wording.items():
            concept = concepts.setdefault(key, {
                "key": key, "refers_to": found["refers_to"], "neutral": found["neutral"],
                "actor_key": found["actor_key"], "actor_label": found["actor_label"],
                "articles": set(), "cells": defaultdict(lambda: {"articles": set(), "terms": defaultdict(set), "spellings": defaultdict(Counter)}),
            })
            concept["articles"].add(article_id)
            cell = concept["cells"][alignment]
            cell["articles"].add(article_id)
            for term_key, term in found["terms"].items():
                cell["terms"][term_key].add(article_id)
                cell["spellings"][term_key][term] += 1

    for key, meta in alignment_meta.items():
        meta["label"] = alignment_labels[key].most_common(1)[0][0] if alignment_labels[key] else None

    shaped = []
    for concept in concepts.values():
        cells = []
        dominant = set()
        for alignment, cell in concept["cells"].items():
            terms = sorted(
                ({"key": term_key, "term": cell["spellings"][term_key].most_common(1)[0][0], "articles": len(ids)}
                 for term_key, ids in cell["terms"].items()),
                key=lambda item: (-item["articles"], item["key"]),
            )
            if alignment != source_profile.UNASSIGNED and terms:
                dominant.add(terms[0]["key"])
            cells.append({
                "alignment": alignment, "articles": len(cell["articles"]),
                "terms": terms[:MAX_TERMS_PER_CELL], "more_terms": max(0, len(terms) - MAX_TERMS_PER_CELL),
            })
        assigned = [cell for cell in cells if cell["alignment"] != source_profile.UNASSIGNED]
        cells.sort(key=lambda cell: (cell["alignment"] == source_profile.UNASSIGNED, -cell["articles"], cell["alignment"]))
        shaped.append({
            "key": concept["key"], "refers_to": concept["refers_to"], "neutral": concept["neutral"],
            "actor_key": concept["actor_key"], "actor_label": concept["actor_label"],
            "articles": len(concept["articles"]),
            "alignment_count": len(assigned),
            "divergent": len(dominant) > 1,
            "by_alignment": cells,
        })
    shaped.sort(key=lambda item: (
        -(item["alignment_count"] >= 2), -item["divergent"], -item["articles"], item["key"],
    ))

    start = max(0, int(offset or 0))
    size = max(1, min(int(limit or MAX_CONCEPTS), MAX_CONCEPTS_PER_PAGE))
    ordered_alignments = sorted(
        alignment_meta.values(),
        key=lambda meta: (meta["key"] == source_profile.UNASSIGNED, -meta["articles"], meta["key"]),
    )
    return {
        "alignments": ordered_alignments,
        # One page of concepts, most comparable first; the order is fixed by
        # the sort above, so pages never overlap or skip.
        "concepts": shaped[start:start + size],
        "summary": {
            "articles": len(rows),
            "articles_with_wording": with_wording,
            "articles_with_alignment": sum(
                meta["articles"] for meta in alignment_meta.values() if meta["key"] != source_profile.UNASSIGNED
            ),
            "alignments_assessed": sum(1 for meta in alignment_meta.values() if meta["key"] != source_profile.UNASSIGNED),
            "concepts_total": len(shaped),
        },
    }


def get_wording_comparison(project_id: int, period: str | None = None, run_id: str | None = None,
                           filters: dict | None = None, *, limit: int = MAX_CONCEPTS, offset: int = 0) -> dict:
    """The comparison for one dashboard scope + chart buckets (e.g.
    `event_type=airstrike_shelling` for "how was each strike described"),
    one page of concepts (`limit` from `offset`) at a time."""
    from services.intelligence.evidence_links import matching_rows

    rows = matching_rows(project_id, period=period, run_id=run_id, filters=filters)
    return compare_wording(rows, project_id, limit=limit, offset=offset)
