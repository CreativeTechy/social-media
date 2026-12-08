"""Operator-set ownership metadata for a project's sources: owner type, home
country and alignment. source_trust.py answers "is this outlet reliable";
this answers "whose outlet is it", which in Middle East news usually matters
more. It sits on the same Sources-tab grouping (`real:<host>` /
`document:<source_url>`, articles_query.source_group_identity()) and is
edited from the same rows. There is no separate management page.

Fully offline with no seeded defaults: every source starts unassessed
(owner_type 'unknown', no country, no alignment) until an operator sets it.
Every change needs a reason and lands in the append-only
`source_profile_reviews` trail in the same transaction as the current row,
the same rules as source_trust.set_tier().

Display-only, like trust: a profile never changes sentiment aggregates or
anything else analysis produces. Its one consumer beyond the Sources tab is
the wording comparison (services/intelligence/wording_comparison.py), which
groups articles by their source's alignment.
"""
from __future__ import annotations

import logging
import re
import unicodedata

import db

logger = logging.getLogger(__name__)

OWNER_TYPES = ("state", "party_affiliated", "independent", "foreign_state", "unknown")
SOURCE_TYPES = ("real", "document")
ALIGNMENT_MAX_CHARS = 80
# The group every source without an alignment falls into when comparing.
UNASSIGNED = "unassigned"
_COUNTRY = re.compile(r"^[A-Z]{2}$")


def alignment_key(label) -> str:
    """The grouping key for an alignment label: NFKC, case-folded, runs of
    spaces/hyphens/underscores collapsed to one hyphen. "Gulf-aligned",
    "gulf aligned" and "GULF_ALIGNED" are one group. "" for a blank label."""
    text = unicodedata.normalize("NFKC", str(label or "")).strip().casefold()
    return re.sub(r"[\s_\-]+", "-", text).strip("-")


def empty_profile() -> dict:
    return {
        "owner_type": "unknown", "home_country": None, "alignment": None, "alignment_key": "",
        "reason": None, "set_by": None, "updated_at": None, "is_default": True,
    }


def _shape(row: dict, viewer_project_id) -> dict:
    # Same redaction as source_trust._redact_cross_project_override(): the
    # profile itself is global for a "real:" host, but the reason/author can
    # name specifics from the project it was set in.
    redact = (
        row.get("source_type") == "real"
        and row.get("project_id") is not None
        and viewer_project_id is not None
        and row.get("project_id") != viewer_project_id
    )
    alignment = row.get("alignment") or None
    return {
        "owner_type": row.get("owner_type") if row.get("owner_type") in OWNER_TYPES else "unknown",
        "home_country": row.get("home_country") or None,
        "alignment": alignment,
        "alignment_key": alignment_key(alignment),
        "reason": None if redact else row.get("reason"),
        "set_by": None if redact else row.get("set_by_name"),
        "updated_at": row.get("updated_at"),
        "is_default": False,
    }


def resolve_many(sources: list[dict], project_id=None) -> dict[str, dict]:
    """{key: profile} for every group in `sources` (dicts carrying `key`),
    one query for the lot. A group with no recorded profile gets
    empty_profile(). A failed read logs and falls back to empty profiles,
    so the Sources tab still renders."""
    keys = [source["key"] for source in sources if source.get("key")]
    if not keys:
        return {}
    try:
        rows = db.fetch_all(
            "select source_key, source_type, owner_type, home_country, alignment, reason, set_by_name, "
            "updated_at, project_id from source_profiles where source_key = any(%s)",
            (keys,),
        )
    except Exception:
        logger.warning("source_profile.resolve_many() failed; using empty profiles", exc_info=True)
        rows = []
    recorded = {row.get("source_key"): row for row in rows or [] if row.get("source_key")}
    return {
        key: _shape(recorded[key], project_id) if key in recorded else empty_profile()
        for key in keys
    }


def profile_by_source_key(rows: list[dict], project_id=None) -> dict[str, dict]:
    """{source_key: profile} for every source group article `rows` produce
    (rows need url/source/source_url/source_provenance, the shape the
    dashboard's row fetch already selects)."""
    from services.articles.articles_query import source_group_identity

    groups = {}
    for row in rows or []:
        key = source_group_identity(
            row.get("url"), row.get("source"), row.get("source_url"), row.get("source_provenance"),
        )[0]
        groups.setdefault(key, {"key": key})
    return resolve_many(list(groups.values()), project_id=project_id)


def alignment_labels(source_keys: list[str]) -> list[str]:
    """The distinct alignment labels already recorded for these sources, one
    spelling per group (the most recently edited), alphabetical. The Sources
    tab offers them as suggestions so operators reuse a label instead of
    coining a near-duplicate."""
    if not source_keys:
        return []
    try:
        rows = db.fetch_all(
            "select alignment from source_profiles where source_key = any(%s) "
            "and coalesce(alignment, '') != '' order by updated_at desc",
            (list(source_keys),),
        )
    except Exception:
        logger.warning("source_profile.alignment_labels() failed; returning none", exc_info=True)
        return []
    labels = {}
    for row in rows or []:
        label = str(row.get("alignment") or "").strip()
        labels.setdefault(alignment_key(label), label)
    return sorted(labels.values(), key=str.casefold)


def set_profile(source_key: str, source_type: str, *, owner_type: str, home_country, alignment,
                reason: str, user: dict, project_id=None) -> dict:
    """Record an operator's profile for one source group. All three fields
    are set together (a blank country/alignment clears it); a reason is
    required for every change, clearing included."""
    source_key = str(source_key or "").strip()
    source_type = str(source_type or "").strip()
    owner_type = str(owner_type or "unknown").strip()
    country = str(home_country or "").strip().upper() or None
    alignment = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(alignment or ""))).strip() or None
    reason = str(reason or "").strip()[:1000]
    if not source_key:
        raise ValueError("A source key is required.")
    if source_type not in SOURCE_TYPES:
        raise ValueError(f"Invalid source type: {source_type!r}")
    if owner_type not in OWNER_TYPES:
        raise ValueError(f"Invalid owner type: {owner_type!r}")
    if country and not _COUNTRY.match(country):
        raise ValueError("Home country must be a two-letter ISO country code.")
    if alignment and len(alignment) > ALIGNMENT_MAX_CHARS:
        raise ValueError(f"Alignment must be at most {ALIGNMENT_MAX_CHARS} characters.")
    if alignment and alignment_key(alignment) == UNASSIGNED:
        raise ValueError(f"'{alignment}' is reserved for sources with no alignment; leave it blank instead.")
    if not reason:
        raise ValueError("A reason is required to change a source's profile.")

    set_by_name = (user or {}).get("username") or (user or {}).get("email")
    set_by_user_id = (user or {}).get("id")
    values = (source_key, source_type, owner_type, country, alignment, reason, set_by_user_id, set_by_name, project_id)

    with db.transaction() as cur:
        cur.execute(
            """insert into source_profile_reviews
               (source_key, source_type, owner_type, home_country, alignment, reason,
                set_by_user_id, set_by_name, project_id)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            values,
        )
        cur.execute(
            """
            insert into source_profiles
                (source_key, source_type, owner_type, home_country, alignment, reason,
                 set_by_user_id, set_by_name, project_id)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (source_key) do update set
                source_type = excluded.source_type,
                owner_type = excluded.owner_type,
                home_country = excluded.home_country,
                alignment = excluded.alignment,
                reason = excluded.reason,
                set_by_user_id = excluded.set_by_user_id,
                set_by_name = excluded.set_by_name,
                project_id = excluded.project_id,
                updated_at = now()
            returning source_key, source_type, owner_type, home_country, alignment, reason,
                      set_by_name, updated_at, project_id
            """,
            values,
        )
        return _shape(cur.fetchone(), project_id)
