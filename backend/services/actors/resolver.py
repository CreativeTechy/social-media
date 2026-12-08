"""Resolve an extracted actor name ("Hizbullah", "أنصار الله") to one actor
in the registry - offline, against registry.py's seed list and the
operator's overrides.

Resolution is kept apart from extraction the way the gazetteer keeps
geocoding apart from the location stage's LLM call, and goes one step
further: since it depends only on the name, nothing is stored per article
at all. Every reader (prediction signals, the article page, the Actors
page) resolves `insight_json.actors` through shared_resolver() as it reads,
so a registry refresh or an operator merge applies to every article,
every saved run snapshot included, on the next read - the free re-resolve
pass is simply the next read, with no model call and nothing to backfill.

Order, per name:
1. A name override (`name:<key>` in actor_overrides) - an operator split a
   spelling off, or pinned it to an actor.
2. The registry: the name's exact key matching exactly one actor's names,
   else its consonant skeleton matching exactly one. A name two actors
   share resolves to neither - it stays its own raw actor rather than
   being counted with the wrong one.
3. Otherwise the name is its own raw actor (`raw:<key>`).
Then actor redirects (`actor:<key>` in actor_overrides - an operator merged
one actor into another) are followed from whatever step 1-3 gave.

Pure once constructed: ActorResolver(actors, overrides) is what the tests
build directly; ActorResolver.load() reads the overrides from the database.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import threading
import time

import config
import db
from services.actors import registry
from services.actors.registry import Actor, actor_name_key, actor_skeleton_key, is_raw_key, raw_key

logger = logging.getLogger(__name__)

NAME_PREFIX = "name:"
ACTOR_PREFIX = "actor:"
# Redirect chains are flattened when written (overrides.merge_actor), so a
# long one only arises from hand-edited rows; this just keeps a cycle from
# looping forever.
_MAX_REDIRECTS = 10


@dataclass(frozen=True)
class ActorResolution:
    actor_key: str
    label: str
    name_en: str | None
    name_ar: str | None
    type: str | None
    method: str  # registry | registry_fuzzy | override | merged | unknown

    @property
    def in_registry(self) -> bool:
        return not is_raw_key(self.actor_key)


class ActorResolver:
    def __init__(self, actors: tuple[Actor, ...] | list[Actor], overrides: dict[str, dict] | None = None,
                 version: str = ""):
        self.version = version
        self._by_key = {actor.actor_key: actor for actor in actors}
        self._by_name: dict[str, set[str]] = {}
        self._by_skeleton: dict[str, set[str]] = {}
        for actor in actors:
            for name in actor.all_names():
                key = actor_name_key(name)
                if key:
                    self._by_name.setdefault(key, set()).add(actor.actor_key)
                skeleton = actor_skeleton_key(name)
                if skeleton:
                    self._by_skeleton.setdefault(skeleton, set()).add(actor.actor_key)
        # {source_key: {"actor_key": target, "display_name": label or None}}
        self._overrides = dict(overrides or {})

    @classmethod
    def load(cls) -> "ActorResolver":
        version, actors = registry.load_registry()
        return cls(actors, _load_overrides(), version)

    def actor(self, actor_key: str | None) -> Actor | None:
        return self._by_key.get(actor_key) if actor_key else None

    @property
    def actors(self) -> list[Actor]:
        return list(self._by_key.values())

    def default_key(self, name) -> tuple[str, str]:
        """(actor_key, method) from the registry alone - what the name means
        with no operator override in play."""
        key = actor_name_key(name)
        exact = self._by_name.get(key) if key else None
        if exact and len(exact) == 1:
            return next(iter(exact)), "registry"
        if not exact:
            skeleton = actor_skeleton_key(name)
            fuzzy = self._by_skeleton.get(skeleton) if skeleton else None
            if fuzzy and len(fuzzy) == 1:
                return next(iter(fuzzy)), "registry_fuzzy"
        return raw_key(name), "unknown"

    def follow(self, actor_key: str) -> tuple[str, str | None, bool]:
        """Where an actor_key ends up after the operator's merges:
        (final key, the display name the last hop set, whether any hop did)."""
        display, moved, seen = None, False, {actor_key}
        for _ in range(_MAX_REDIRECTS):
            override = self._overrides.get(ACTOR_PREFIX + actor_key)
            if not override or override["actor_key"] in seen:
                break
            actor_key = override["actor_key"]
            seen.add(actor_key)
            display = override.get("display_name") or display
            moved = True
        return actor_key, display, moved

    def has_name_override(self, name) -> bool:
        return NAME_PREFIX + actor_name_key(name) in self._overrides

    def origin(self, name) -> tuple[str, str, str | None]:
        """(actor_key, method, display name) before any merge is followed -
        steps 1-3 of the module docstring. What the Actors page needs to
        tell a merged-in spelling from the actor's own."""
        override = self._overrides.get(NAME_PREFIX + actor_name_key(name))
        if override:
            return override["actor_key"], "override", override.get("display_name")
        actor_key, method = self.default_key(name)
        return actor_key, method, None

    def resolve(self, name) -> ActorResolution | None:
        """None for a blank name."""
        written = str(name or "").strip()
        if not written:
            return None
        actor_key, method, display = self.origin(written)
        actor_key, merged_display, moved = self.follow(actor_key)
        if moved:
            method = "merged"
            display = merged_display or display
        return self._build(actor_key, display or written, method)

    def resolve_key(self, actor_key: str, label: str | None = None) -> ActorResolution:
        """The resolution an actor_key stands for, after merges."""
        final, display, moved = self.follow(actor_key)
        return self._build(final, display or label or final.removeprefix(registry.RAW_PREFIX),
                           "merged" if moved else ("unknown" if is_raw_key(final) else "registry"))

    def _build(self, actor_key: str, raw_label: str, method: str) -> ActorResolution:
        actor = self.actor(actor_key)
        if actor:
            return ActorResolution(actor_key, actor.name_en, actor.name_en, actor.name_ar or None, actor.type, method)
        return ActorResolution(actor_key, raw_label, None, None, None, method)

    def annotate(self, actors) -> list[dict]:
        """An article's extracted actors with their resolution added, one
        entry per resolved actor (an article naming both "Hezbollah" and
        "حزب الله" names one actor). `name` stays as written; `label` is the
        canonical name, `name_en`/`name_ar` the registry's (None for an
        actor it doesn't know); `type` is the registry's when it has one."""
        annotated, seen = [], set()
        for item in actors if isinstance(actors, list) else []:
            if not isinstance(item, dict):
                continue
            resolution = self.resolve(item.get("name"))
            if resolution is None or resolution.actor_key in seen:
                continue
            seen.add(resolution.actor_key)
            annotated.append({
                **item,
                "name": str(item.get("name")).strip(),
                "actor_key": resolution.actor_key,
                "label": resolution.label,
                "name_en": resolution.name_en,
                "name_ar": resolution.name_ar,
                "type": resolution.type or item.get("type") or "other",
                "match": resolution.method,
            })
        return annotated


_shared_lock = threading.Lock()
_shared: dict = {"signature": None, "resolver": None, "checked_at": 0.0}
# How stale a merge made from another process may be before this one sees it.
_RECHECK_SECONDS = 5.0


def _signature() -> tuple | None:
    """What a cached resolver was built from: the registry version plus the
    overrides table's size and latest edit - re-checked on every
    shared_resolver() call, so a merge made from another process shows up
    without a restart."""
    version, _ = registry.load_registry()
    if not config.DATABASE_URL:
        return (version,)
    try:
        row = db.fetch_one("select count(*) as n, max(updated_at) as latest from actor_overrides") or {}
    except Exception:
        logger.warning("actor_overrides unreadable; resolving without overrides", exc_info=True)
        row = {}
    return (version, row.get("n"), str(row.get("latest")))


def shared_resolver() -> ActorResolver:
    """An ActorResolver reused across calls while nothing it was built from
    has changed. Cheap to build (a few hundred names), but read paths call
    it per article - prediction signals once per evidence group member - so
    the signature itself is re-read at most every _RECHECK_SECONDS. A change
    made in this process clears the cache outright (clear_shared_resolver)."""
    now = time.monotonic()
    with _shared_lock:
        if _shared["resolver"] is not None and now - _shared["checked_at"] < _RECHECK_SECONDS:
            return _shared["resolver"]
    signature = _signature()
    with _shared_lock:
        if _shared["resolver"] is not None and _shared["signature"] == signature:
            _shared["checked_at"] = now
            return _shared["resolver"]
    resolver = ActorResolver.load()
    with _shared_lock:
        _shared.update(signature=signature, resolver=resolver, checked_at=now)
    return resolver


def clear_shared_resolver() -> None:
    with _shared_lock:
        _shared.update(signature=None, resolver=None, checked_at=0.0)


def _load_overrides() -> dict[str, dict]:
    if not config.DATABASE_URL:
        return {}
    try:
        rows = db.fetch_all("select source_key, actor_key, display_name from actor_overrides")
    except Exception:
        logger.warning("actor_overrides unreadable; resolving without overrides", exc_info=True)
        return {}
    return {
        row["source_key"]: {"actor_key": row["actor_key"], "display_name": row.get("display_name")}
        for row in rows or []
        if isinstance(row, dict) and row.get("source_key") and row.get("actor_key")
    }
