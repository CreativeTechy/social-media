"""The Actors page: one project's actors, counted after resolution, and the
operator's merge/split corrections (actor_overrides) - the actor
counterpart of the Sources tab's trust editing.

Counts are distinct successfully analyzed articles, read from each
article's current `insight_json.actors` and resolved on the way
(resolver.py), so the list always reflects the latest overrides with no
re-resolve step. Every spelling an actor was found under is listed as a
variant with how it got there, which is what decides the corrections it
offers:
- a spelling an operator merge brought in (`merged_from`) can be unmerged;
- a spelling the registry (or a name override) attached can be split off
  into its own actor;
- a split-off spelling can be restored to what the registry says.
Overrides are global (resolver.py), so a merge made on one project's page
applies wherever the same names appear.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import logging

import db
from services.actors.registry import actor_name_key, is_raw_key, raw_key
from services.actors.resolver import ACTOR_PREFIX, NAME_PREFIX, ActorResolver, clear_shared_resolver, shared_resolver

logger = logging.getLogger(__name__)


def _project_actor_rows(project_id: int) -> list[dict]:
    return db.fetch_all(
        """
        select a.id, a.insight_json -> 'actors' as actors
        from articles a
        join article_projects ap on ap.article_id = a.id
        where ap.project_id = %s
          and coalesce(a.analysis_status, 'pending') = 'success'
          and jsonb_typeof(a.insight_json -> 'actors') = 'array'
        """,
        (int(project_id),),
    ) or []


def summarize_actors(rows: list[dict], resolver: ActorResolver) -> list[dict]:
    """Rows of {id, actors} -> one entry per resolved actor, busiest first.
    Split out of list_project_actors() so tests can run it without a
    database."""
    articles: dict[str, set[int]] = defaultdict(set)
    labels: dict[str, Counter] = defaultdict(Counter)
    types: dict[str, Counter] = defaultdict(Counter)
    resolutions: dict[str, object] = {}
    # (actor_key, variant name key) -> spellings / articles / origin
    variant_spellings: dict[tuple, Counter] = defaultdict(Counter)
    variant_articles: dict[tuple, set[int]] = defaultdict(set)
    variant_origin: dict[tuple, tuple] = {}
    for row in rows:
        article_id = int(row["id"])
        for item in row.get("actors") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            resolution = resolver.resolve(name)
            if resolution is None:
                continue
            key = resolution.actor_key
            resolutions[key] = resolution
            articles[key].add(article_id)
            labels[key][resolution.label] += 1
            if item.get("type"):
                types[key][str(item["type"])] += 1
            variant = (key, actor_name_key(name) or name.casefold())
            variant_spellings[variant][name] += 1
            variant_articles[variant].add(article_id)
            if variant not in variant_origin:
                origin_key, origin_method, _ = resolver.origin(name)
                variant_origin[variant] = (origin_key, origin_method, resolver.has_name_override(name))

    variants_by_actor: dict[str, list[dict]] = defaultdict(list)
    for (key, name_key), spellings in variant_spellings.items():
        name = spellings.most_common(1)[0][0]
        origin_key, origin_method, overridden = variant_origin[(key, name_key)]
        own = raw_key(name)
        variants_by_actor[key].append({
            "name": name,
            "spellings": sorted(spellings),
            "article_count": len(variant_articles[(key, name_key)]),
            "match": origin_method,
            # Came in through an operator merge of `origin_key` into this actor.
            "merged_from": origin_key if origin_key != key else None,
            # A spelling the registry or a name override attached - it can be
            # split off into an actor of its own.
            "can_split": origin_key == key and origin_key != own,
            # A name override is in play (a split or pin) - restorable.
            "overridden": overridden,
        })

    actors = []
    for key, article_ids in articles.items():
        resolution = resolutions[key]
        variants = sorted(variants_by_actor[key], key=lambda v: (-v["article_count"], v["name"]))
        merged_from = {}
        for variant in variants:
            if variant["merged_from"]:
                merged_from.setdefault(variant["merged_from"], variant["name"])
        actors.append({
            "actor_key": key,
            "label": resolution.label if resolution.in_registry else labels[key].most_common(1)[0][0],
            "name_en": resolution.name_en,
            "name_ar": resolution.name_ar,
            "type": resolution.type or (types[key].most_common(1)[0][0] if types[key] else "other"),
            "in_registry": resolution.in_registry,
            "article_count": len(article_ids),
            "variants": variants,
            "merged_from": [{"actor_key": source, "label": label} for source, label in merged_from.items()],
        })
    actors.sort(key=lambda a: (-a["article_count"], a["label"].casefold()))
    return actors


def list_project_actors(project_id: int) -> dict:
    resolver = shared_resolver()
    actors = summarize_actors(_project_actor_rows(project_id), resolver)
    return {
        "actors": actors,
        "registry_version": resolver.version,
        # Merge targets the project hasn't seen yet - a new spelling can be
        # attached to a registry actor before any article names it the
        # registry's way.
        "registry": [actor.to_dict() for actor in sorted(resolver.actors, key=lambda a: a.name_en.casefold())],
    }


# --- operator corrections --------------------------------------------------------------


def _upsert(cur, source_key: str, actor_key: str, display_name: str | None, user: dict | None,
            project_id: int | None, note: str | None = None) -> None:
    cur.execute(
        """
        insert into actor_overrides (source_key, actor_key, display_name, note, project_id, reviewed_by)
        values (%s, %s, %s, %s, %s, %s)
        on conflict (source_key) do update
           set actor_key = excluded.actor_key,
               display_name = excluded.display_name,
               note = excluded.note,
               project_id = excluded.project_id,
               reviewed_by = excluded.reviewed_by
        """,
        (source_key, actor_key, display_name, note, project_id, (user or {}).get("id")),
    )


def merge_actor(source_key: str, target_key: str, *, target_label: str | None = None, user: dict | None = None,
                project_id: int | None = None, note: str | None = None) -> dict:
    """Count every spelling of `source_key` as `target_key` from now on.
    Both are resolved through existing merges first, and the chain is kept
    flat: anything previously merged into the source moves to the target
    with it."""
    resolver = ActorResolver.load()
    source, _, _ = resolver.follow(str(source_key))
    target, _, _ = resolver.follow(str(target_key))
    if source == target:
        raise ValueError("Those are already the same actor.")
    display = None if resolver.actor(target) else (target_label or target.removeprefix("raw:"))
    with db.transaction() as cur:
        _upsert(cur, ACTOR_PREFIX + source, target, display, user, project_id, note)
        # Only earlier merges are re-pointed. A split's name override keeps
        # pointing at its own raw actor, which now redirects here - so
        # unmerging later puts the spelling back on its own, not on `target`.
        cur.execute(
            "update actor_overrides set actor_key = %s, display_name = %s "
            "where actor_key = %s and source_key like 'actor:%%'",
            (target, display, source),
        )
    clear_shared_resolver()
    return {"source_key": source, "actor_key": target}


def unmerge_actor(source_key: str) -> dict:
    """Undo a merge: `source_key` counts as itself again."""
    with db.transaction() as cur:
        cur.execute("delete from actor_overrides where source_key = %s", (ACTOR_PREFIX + str(source_key),))
        removed = cur.rowcount
    clear_shared_resolver()
    if not removed:
        raise LookupError("That actor isn't merged into another.")
    return {"actor_key": str(source_key)}


def split_variant(name: str, *, user: dict | None = None, project_id: int | None = None,
                  note: str | None = None) -> dict:
    """Make one spelling its own actor (`raw:<its key>`), out of whatever
    the registry or an earlier override attached it to. A merge of that
    raw actor into another is lifted too, or the split would land it right
    back where it was."""
    name = str(name or "").strip()
    own = raw_key(name)
    if not actor_name_key(name):
        raise ValueError("Not an actor name.")
    resolver = ActorResolver.load()
    default, _ = resolver.default_key(name)
    with db.transaction() as cur:
        cur.execute("delete from actor_overrides where source_key = %s", (ACTOR_PREFIX + own,))
        if default == own:
            cur.execute("delete from actor_overrides where source_key = %s", (NAME_PREFIX + actor_name_key(name),))
        else:
            _upsert(cur, NAME_PREFIX + actor_name_key(name), own, name, user, project_id, note)
    clear_shared_resolver()
    return {"name": name, "actor_key": own}


def restore_variant(name: str) -> dict:
    """Drop a spelling's name override - back to what the registry says."""
    with db.transaction() as cur:
        cur.execute("delete from actor_overrides where source_key = %s", (NAME_PREFIX + actor_name_key(name),))
        removed = cur.rowcount
    clear_shared_resolver()
    if not removed:
        raise LookupError("That spelling has no override.")
    resolution = shared_resolver().resolve(name)
    return {"name": name, "actor_key": resolution.actor_key if resolution else None}


def project_actor_keys(project_id: int) -> dict[str, dict]:
    """{actor_key: actor} for the project's current actors - what the API
    validates a merge/split against, so a user who sees one project can't
    blind-write overrides for names they've never seen."""
    return {actor["actor_key"]: actor for actor in list_project_actors(project_id)["actors"]}


def is_valid_target(actor_key: str, project_actors: dict[str, dict]) -> bool:
    if actor_key in project_actors:
        return True
    return not is_raw_key(actor_key) and shared_resolver().actor(actor_key) is not None
