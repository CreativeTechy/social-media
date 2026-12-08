"""Incidents: one real event reported by many outlets.

idea_clusters group articles by what they say and certainty.py by who said
it independently; this groups them by *what happened*: the same place, the
same few days, the same actors. Rules only, no LLM call, from what analysis
already produced:

- where: the article's resolved `event_site` mentions (services/geo), each
  widened to its ancestors so a neighborhood and its city still meet. Sharing
  a city-or-finer place is a `fine` match, sharing only a governorate an
  `area` match, only a country a `country` match - the coarser the shared
  place, the more the other signals have to agree.
- when: insight_json.event.event_date (day precision), else the publish day;
  an article joins an incident only within INCIDENT_DATE_WINDOW_DAYS of the
  incident's first day.
- what kind: an event type when analysis provides one (event.type) - two
  different types never join. Until then this rule simply never fires.
- who: insight_json.actors resolved through the actor registry, so
  "Hezbollah" and "حزب الله" are one actor here as everywhere else.
- tie-breaker: the article embeddings' cosine similarity - support when the
  texts are close, a strike against when they are clearly about something
  else.

An article must have an event and a resolved event site to be placed at
all; an incident needs INCIDENT_MIN_ARTICLES articles. Syndicated copies
(same story_id or identical body) always land together.

Recomputed wholesale per project (compute_project_incidents) at the end of
every analysis run and after a locations backfill, because an incident moves
as articles arrive. Display-only: nothing here feeds sentiment totals.
"""
from __future__ import annotations

import logging
import math
import threading
from collections import Counter
from datetime import date, datetime, timedelta

import config
import db
from psycopg.types.json import Jsonb
from services.actors.resolver import shared_resolver
from services.articles import certainty
from services.articles.articles_query import source_group_identity, trust_tier_by_source_key
from services.articles.store import _table_exists
from services.geo import gazetteer
from services.geo.geocoder import Geocoder
from services.incidents import figures as incident_figures

logger = logging.getLogger(__name__)

RULES_VERSION = "incidents-v1"
LEVELS = ("confirmed", "likely", "unverified", "disputed")

FINE_LEVELS = frozenset({"city", "village", "district", "neighborhood", "landmark"})
# Sharing one of these exactly is evidence by itself; sharing a whole city is not.
SPECIFIC_LEVELS = frozenset({"village", "district", "neighborhood", "landmark"})
_TIER_NEED = {"fine": 1, "area": 2, "country": 3}
_TIER_BONUS = {"fine": 2, "area": 1, "country": 0}
_EXCLUDED_CATEGORIES = frozenset({"opinion"})
MAX_ARTICLES_PER_OUTLET = 10
MAX_SITES = 10
MAX_ACTORS = 12


# --- reading an article ---------------------------------------------------

def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def _to_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def event_day(event: dict, published_at) -> tuple[date | None, bool]:
    """(the day the event happened, whether the article said so to the day).
    A month-only event date ("2026-03") keeps the publish day when that falls
    inside the month; otherwise only the publish day is known."""
    published_day = _to_date(published_at)
    raw = str(_as_dict(event).get("event_date") or "").strip()
    if len(raw) == 10:
        try:
            return date.fromisoformat(raw), True
        except ValueError:
            pass
    elif len(raw) == 7 and published_day and published_day.isoformat()[:7] == raw:
        return published_day, False
    return published_day, False


def event_type_of(row: dict) -> str | None:
    event = _as_dict(row.get("event"))
    value = event.get("type") or event.get("event_type") or row.get("event_type")
    text = str(value or "").strip().lower()
    return text or None


def _normalized(vector) -> tuple[float, ...] | None:
    values = [float(x) for x in _as_list(vector) if isinstance(x, (int, float))]
    norm = math.sqrt(sum(x * x for x in values))
    if not values or not norm:
        return None
    return tuple(x / norm for x in values)


def _cosine(left, right) -> float | None:
    if left is None or right is None or len(left) != len(right):
        return None
    return sum(a * b for a, b in zip(left, right))


def site_keys(place_keys, geocoder) -> dict[str, set[str]]:
    """{"exact", "fine", "area", "country"} key sets for an article's resolved
    event sites. `fine` holds each site and its ancestors down from city
    level; a governorate goes to `area`, a country to `country`."""
    keys = {"exact": set(), "specific": set(), "fine": set(), "area": set(), "country": set()}
    for place_key in place_keys:
        place = geocoder.place(place_key)
        if place is None:
            continue
        keys["exact"].add(place.place_key)
        if place.level in SPECIFIC_LEVELS:
            keys["specific"].add(place.place_key)
        for node in (place, *geocoder.ancestors(place)):
            if node.level in FINE_LEVELS:
                keys["fine"].add(node.place_key)
            elif node.level == "governorate":
                keys["area"].add(node.place_key)
            elif node.level == "country":
                keys["country"].add(node.place_key)
        if place.country_code:
            keys["country"].add(f"cc:{place.country_code.upper()}")
    return keys


def build_items(rows: list[dict], sites_by_article: dict[int, list[str]], geocoder,
                embeddings: dict[int, object], resolver) -> list[dict]:
    """The articles that can be part of an incident, with everything the
    matcher compares. `rows` must already be the project's analyzed rows."""
    items = []
    for row in rows:
        article_id = int(row["id"])
        event = _as_dict(row.get("event"))
        if not str(event.get("what") or "").strip():
            continue
        if str(row.get("article_category") or "").lower() in _EXCLUDED_CATEGORIES:
            continue
        sites = site_keys(sites_by_article.get(article_id, ()), geocoder)
        if not sites["exact"]:
            continue
        day, precise = event_day(event, row.get("published_at"))
        if day is None:
            continue
        actors = {entry["actor_key"] for entry in resolver.annotate(_as_list(row.get("actors")))}
        story = set()
        if row.get("story_id"):
            story.add(f"story:{row['story_id']}")
        if row.get("body_hash"):
            story.add(f"body:{row['body_hash']}")
        event_type = event_type_of(row)
        items.append({
            "id": article_id,
            "row": row,
            "day": day,
            "precise": precise,
            "sites": sites,
            "actors": actors,
            "types": {event_type} if event_type else set(),
            "story": story,
            "embedding": _normalized(embeddings.get(article_id)),
        })
    items.sort(key=lambda item: (item["day"], _sort_time(item["row"].get("published_at")), item["id"]))
    return items


def _sort_time(value) -> float:
    if not isinstance(value, datetime):
        return float("inf")
    try:
        return value.timestamp()
    except (OverflowError, OSError, ValueError):
        return float("inf")


# --- matching -------------------------------------------------------------

def _new_group(item: dict) -> dict:
    return {
        "anchor": item["day"],
        "members": [item],
        "exact": set(item["sites"]["exact"]),
        "specific": set(item["sites"]["specific"]),
        "fine": set(item["sites"]["fine"]),
        "area": set(item["sites"]["area"]),
        "country": set(item["sites"]["country"]),
        "actors": set(item["actors"]),
        "types": set(item["types"]),
        "story": set(item["story"]),
        "precise_days": {item["day"]} if item["precise"] else set(),
        "match": {item["id"]: {"seed": True}},
    }


def _add(group: dict, item: dict, verdict: dict) -> None:
    group["members"].append(item)
    for key in ("exact", "specific", "fine", "area", "country"):
        group[key] |= item["sites"][key]
    group["actors"] |= item["actors"]
    group["types"] |= item["types"]
    group["story"] |= item["story"]
    if item["precise"]:
        group["precise_days"].add(item["day"])
    group["anchor"] = min(group["anchor"], item["day"])
    group["match"][item["id"]] = verdict


def match(item: dict, group: dict, *, high: float, low: float) -> dict | None:
    """Whether `item` reports the same incident as `group`, and how sure:
    None, or {score, tier, reasons, shared_actors, cosine}."""
    if item["types"] and group["types"] and not (item["types"] & group["types"]):
        return None
    copy = bool(item["story"] & group["story"])
    sites = item["sites"]
    tier = ("fine" if sites["fine"] & group["fine"] else
            "area" if sites["area"] & group["area"] else
            "country" if sites["country"] & group["country"] else None)
    if tier is None and not copy:
        return None

    support, against, reasons = 0, 0, []
    if copy:
        support += 3
        reasons.append("same_story")
    if sites["specific"] & group["specific"]:
        support += 1
        reasons.append("same_place")
    shared_actors = sorted(item["actors"] & group["actors"])
    if shared_actors:
        support += 1
        reasons.append("shared_actors")
    elif item["actors"] and group["actors"]:
        against += 1
        reasons.append("different_actors")
    if item["types"] & group["types"]:
        support += 1
        reasons.append("same_event_type")
    if item["precise"] and item["day"] in group["precise_days"]:
        support += 1
        reasons.append("same_event_date")
    similarities = [s for s in (_cosine(item["embedding"], m["embedding"]) for m in group["members"]) if s is not None]
    cosine = max(similarities) if similarities else None
    if cosine is not None:
        if cosine >= high:
            support += 2
            reasons.append("similar_text")
        elif cosine >= low:
            support += 1
            reasons.append("related_text")
        else:
            against += 1
            reasons.append("different_text")

    if not copy:
        strong_text = cosine is not None and cosine >= high
        # A shared governorate or country says little by itself: the actors
        # or the text have to agree too.
        if tier == "area" and not (shared_actors or strong_text):
            return None
        if tier == "country" and not (shared_actors and strong_text):
            return None
    net = support - against
    if net < (1 if copy else _TIER_NEED[tier]):
        return None
    return {
        "score": round(net + _TIER_BONUS.get(tier, 0) + (cosine or 0), 4),
        "tier": tier or "story",
        "reasons": reasons,
        "shared_actors": shared_actors,
        "cosine": round(cosine, 4) if cosine is not None else None,
    }


def group_items(items: list[dict], *, window_days: int, high: float, low: float) -> list[dict]:
    """Greedy, oldest first: each article joins the best-matching open
    incident whose first day is within the window, or starts its own."""
    window = timedelta(days=max(0, int(window_days)))
    groups: list[dict] = []
    for item in items:
        best, best_verdict = None, None
        for group in groups:
            if abs(item["day"] - group["anchor"]) > window:
                continue
            verdict = match(item, group, high=high, low=low)
            if verdict and (best_verdict is None or verdict["score"] > best_verdict["score"]):
                best, best_verdict = group, verdict
        if best is None:
            groups.append(_new_group(item))
        else:
            _add(best, item, best_verdict)
    return groups


# --- describing an incident ----------------------------------------------

def _place_view(place, geocoder) -> dict | None:
    if place is None:
        return None
    return {
        "place_key": place.place_key,
        "label_en": geocoder.display_label(place, "en"),
        "label_ar": geocoder.display_label(place, "ar"),
        "level": place.level,
        "country_code": place.country_code,
        "lat": place.lat,
        "lon": place.lon,
    }


def _iso(value) -> str | None:
    return value.isoformat() if isinstance(value, (datetime, date)) else None


def describe(group: dict, *, origins: dict[int, str], tier_of: dict[int, str], geocoder, resolver) -> dict:
    members = group["members"]
    rows = {item["id"]: item["row"] for item in members}
    by_time = sorted(members, key=lambda item: (_sort_time(item["row"].get("published_at")), item["id"]))
    first = by_time[0]

    # Where: the place most of its articles named, finest first.
    exact_counts = Counter(key for item in members for key in item["sites"]["exact"])
    places = [geocoder.place(key) for key, _ in exact_counts.most_common()]
    places = [place for place in places if place is not None]
    fine_places = [place for place in places if place.level in FINE_LEVELS]
    main_place = (fine_places or places or [None])[0]

    actor_counts = Counter(key for item in members for key in item["actors"])
    actors = []
    for actor_key, count in actor_counts.most_common(MAX_ACTORS):
        resolution = resolver.resolve_key(actor_key)
        actors.append({"actor_key": actor_key, "label": resolution.label, "name_en": resolution.name_en,
                       "name_ar": resolution.name_ar, "articles": count})

    days = sorted({item["day"] for item in members if item["precise"]}) or sorted({item["day"] for item in members})
    types = Counter(t for item in members for t in item["types"])

    # Every outlet's version: articles collapsed into independent origins.
    outlets: dict[str, dict] = {}
    reports = []
    hedged_all = True
    for item in by_time:
        row = item["row"]
        origin = origins.get(item["id"], f"article:{item['id']}")
        tier = tier_of.get(item["id"], "unknown")
        event = _as_dict(row.get("event"))
        hedged = certainty._is_hedged(row.get("title"), event.get("what"))
        hedged_all = hedged_all and hedged
        outlet = outlets.setdefault(origin, {
            "label": certainty._source_label(row), "tier": tier, "first_published": _iso(row.get("published_at")),
            "articles": [],
        })
        if certainty.TRUST_WEIGHTS[tier] > certainty.TRUST_WEIGHTS[outlet["tier"]]:
            outlet["tier"] = tier
        figures_raw = [f for f in _as_list(row.get("figures")) if isinstance(f, dict)]
        if len(outlet["articles"]) < MAX_ARTICLES_PER_OUTLET:
            outlet["articles"].append({
                "id": item["id"],
                "title": row.get("title") or "",
                "published": _iso(row.get("published_at")),
                "what": event.get("what") or "",
                "event_date": event.get("event_date") or None,
                "sentiment": row.get("sentiment"),
                "hedged": hedged,
                "figures": [{"label": f.get("label"), "value": f.get("value")} for f in figures_raw],
            })
        reports.append({
            "article_id": item["id"], "origin": origin, "source": outlet["label"],
            "published_at": row.get("published_at"),
            "figures": [fig for fig in (incident_figures.read_figure(f) for f in figures_raw) if fig],
        })

    figure_rows = incident_figures.compare(reports)
    disagreeing = [entry["key"] for entry in figure_rows if entry["status"] == "disagree"]

    origin_tiers = [outlet["tier"] for outlet in outlets.values()]
    level = certainty._corroboration_level(origin_tiers)
    reasons = [f"corroboration_{level}"]
    if disagreeing:
        level, reasons = "disputed", ["figures_disagree"]
    elif hedged_all and certainty._RANK[level] > certainty._RANK["unverified"]:
        level, reasons = "unverified", ["hedged_wording"]

    timeline: dict[str, dict] = {}
    seen_origins: set[str] = set()
    undated = 0
    for item in by_time:
        day = _to_date(item["row"].get("published_at"))
        if day is None:
            undated += 1
            continue
        origin = origins.get(item["id"], f"article:{item['id']}")
        entry = timeline.setdefault(day.isoformat(), {"date": day.isoformat(), "articles": 0, "sources": set(),
                                                      "new_sources": 0})
        entry["articles"] += 1
        entry["sources"].add(origin)
        if origin not in seen_origins:
            seen_origins.add(origin)
            entry["new_sources"] += 1

    first_row = first["row"]
    title = str(_as_dict(first_row.get("event")).get("what") or first_row.get("title") or "").strip()
    published = [row.get("published_at") for row in rows.values() if isinstance(row.get("published_at"), datetime)]
    return {
        "incident_key": f"inc-{min(rows)}",
        "title": title,
        "event_type": types.most_common(1)[0][0] if types else None,
        "event_date_start": days[0] if days else None,
        "event_date_end": days[-1] if days else None,
        "place": _place_view(main_place, geocoder),
        "first_article_id": first["id"],
        "first_published_at": min(published) if published else None,
        "last_published_at": max(published) if published else None,
        "article_count": len(members),
        "independent_sources": len(outlets),
        "certainty": {"level": level, "reasons": reasons},
        "has_conflicts": bool(disagreeing),
        "detail": {
            "first_report": {
                "article_id": first["id"],
                "title": first_row.get("title") or "",
                "what": _as_dict(first_row.get("event")).get("what") or "",
                "published": _iso(first_row.get("published_at")),
                "source": certainty._source_label(first_row),
                "tier": tier_of.get(first["id"], "unknown"),
            },
            "sites": [
                {**_place_view(place, geocoder), "articles": exact_counts[place.place_key]}
                for place in places[:MAX_SITES]
            ],
            "actors": actors,
            "outlets": sorted(outlets.values(), key=lambda o: (o["first_published"] is None, o["first_published"] or "")),
            "figures": figure_rows,
            "timeline": [
                {"date": e["date"], "articles": e["articles"], "sources": len(e["sources"]), "new_sources": e["new_sources"]}
                for e in sorted(timeline.values(), key=lambda e: e["date"])
            ],
            "undated_articles": undated,
            "certainty_reasons": reasons,
        },
        "members": {item["id"]: group["match"].get(item["id"], {}) for item in members},
    }


def assess_project(project_id: int, rows: list[dict], sites_by_article: dict[int, list[str]], geocoder,
                   embeddings: dict[int, object], resolver, *, window_days: int | None = None,
                   min_articles: int | None = None, high: float | None = None, low: float | None = None) -> list[dict]:
    """The pure half of compute_project_incidents(): every incident with
    at least `min_articles` articles, busiest first."""
    analyzed = [row for row in rows if str(row.get("analysis_status") or "").lower() == "success"]
    items = build_items(analyzed, sites_by_article, geocoder, embeddings, resolver)
    if not items:
        return []
    groups = group_items(
        items,
        window_days=config.INCIDENT_DATE_WINDOW_DAYS if window_days is None else window_days,
        high=config.INCIDENT_EMBEDDING_HIGH if high is None else high,
        low=config.INCIDENT_EMBEDDING_LOW if low is None else low,
    )
    minimum = max(2, config.INCIDENT_MIN_ARTICLES if min_articles is None else min_articles)
    groups = [group for group in groups if len(group["members"]) >= minimum]
    if not groups:
        return []

    origins = certainty.origin_components(analyzed)
    tiers_by_key = trust_tier_by_source_key(analyzed, project_id=project_id)
    tier_of = {}
    for row in analyzed:
        key = source_group_identity(row.get("url"), row.get("source"), row.get("source_url"),
                                    row.get("source_provenance"))[0]
        tier_of[int(row["id"])] = tiers_by_key.get(key, "unknown")
    incidents = [describe(group, origins=origins, tier_of=tier_of, geocoder=geocoder, resolver=resolver)
                 for group in groups]
    incidents.sort(key=lambda inc: (-inc["article_count"], -inc["independent_sources"], inc["incident_key"]))
    return incidents


# --- storage --------------------------------------------------------------

def _fetch_rows(project_id: int) -> list[dict]:
    return db.fetch_all(
        """
        select a.id, a.url, a.source, a.source_url, a.source_provenance, a.author, a.story_id,
               a.title, a.analysis_status, a.published_at, a.sentiment, a.article_category,
               a.insight_json -> 'event' as event,
               a.insight_json -> 'event_type' as event_type,
               a.insight_json -> 'actors' as actors,
               a.insight_json -> 'figures' as figures,
               case when coalesce(a.text, '') <> '' then md5(a.text) end as body_hash
        from articles a
        join article_projects ap on ap.article_id = a.id
        where ap.project_id = %s and a.analysis_status = 'success'
        """,
        (int(project_id),),
    ) or []


def _fetch_event_sites(article_ids: list[int]) -> dict[int, list[str]]:
    if not article_ids or not _table_exists("article_location_resolutions"):
        return {}
    rows = db.fetch_all(
        """
        select m.article_id, r.place_key
        from article_location_mentions m
        join articles a on a.id = m.article_id and a.locations_extracted_at is not null
        join article_location_resolutions r on r.mention_id = m.id
        where m.article_id = any(%s) and m.role = 'event_site' and r.place_key is not null
        """,
        (list(article_ids),),
    ) or []
    sites: dict[int, list[str]] = {}
    for row in rows:
        sites.setdefault(int(row["article_id"]), []).append(row["place_key"])
    return sites


def _fetch_embeddings(article_ids: list[int]) -> dict[int, object]:
    if not article_ids:
        return {}
    rows = db.fetch_all(
        "select id, embedding_json from articles where id = any(%s) and embedding_json is not null",
        (list(article_ids),),
    ) or []
    return {int(row["id"]): row.get("embedding_json") for row in rows}


def _has_tables() -> bool:
    return bool(config.DATABASE_URL) and _table_exists("incidents") and _table_exists("incident_articles")


_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def compute_project_incidents(project_id: int, run_id: str | None = None) -> int:
    """Rebuild and store every incident in this project. Returns how many
    were written; no-op on a database without the tables. Calls for one
    project wait for each other in-process before taking a connection, the
    advisory lock covering other processes."""
    if not _has_tables():
        return 0
    project_id = int(project_id)
    with _locks_guard:
        lock = _locks.setdefault(project_id, threading.Lock())
    with lock:
        return _recompute(project_id, run_id)


def _recompute(project_id: int, run_id: str | None) -> int:
    with db.transaction(pin=True) as cur:
        cur.execute("select pg_advisory_xact_lock(hashtext('incidents'), %s::int)", (project_id,))
        rows = _fetch_rows(project_id)
        candidate_ids = [int(row["id"]) for row in rows
                         if str(_as_dict(row.get("event")).get("what") or "").strip()]
        sites = _fetch_event_sites(candidate_ids)
        located_ids = [article_id for article_id in candidate_ids if sites.get(article_id)]
        geocoder = Geocoder(gazetteer.active_places_with_ancestors(
            {key for article_id in located_ids for key in sites[article_id]}
        ))
        incidents = assess_project(project_id, rows, sites, geocoder, _fetch_embeddings(located_ids),
                                   shared_resolver())
        cur.execute("delete from incidents where project_id = %s", (project_id,))
        for incident in incidents:
            place = incident["place"] or {}
            cur.execute(
                """
                insert into incidents (
                    project_id, incident_key, title, event_type, event_date_start, event_date_end,
                    place_key, place_label, country_code, first_article_id, first_published_at,
                    last_published_at, article_count, independent_sources, certainty_level,
                    has_conflicts, detail, rules_version, run_id
                ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (project_id, incident["incident_key"], incident["title"], incident["event_type"],
                 incident["event_date_start"], incident["event_date_end"], place.get("place_key"),
                 place.get("label_en"), place.get("country_code"), incident["first_article_id"],
                 incident["first_published_at"], incident["last_published_at"], incident["article_count"],
                 incident["independent_sources"], incident["certainty"]["level"], incident["has_conflicts"],
                 Jsonb({**incident["detail"], "place": incident["place"]}), RULES_VERSION, run_id),
            )
            for article_id, verdict in incident["members"].items():
                cur.execute(
                    "insert into incident_articles (project_id, article_id, incident_key, match) values (%s, %s, %s, %s)",
                    (project_id, article_id, incident["incident_key"], Jsonb(verdict)),
                )
    logger.info("Incidents recomputed: project=%s incidents=%d", project_id, len(incidents))
    return len(incidents)


# --- reading --------------------------------------------------------------

def _summary(row: dict) -> dict:
    detail = _as_dict(row.get("detail"))
    return {
        "incident_key": row["incident_key"],
        "title": row.get("title") or "",
        "event_type": row.get("event_type"),
        "event_date_start": _iso(row.get("event_date_start")),
        "event_date_end": _iso(row.get("event_date_end")),
        "place": detail.get("place"),
        "article_count": int(row.get("article_count") or 0),
        "independent_sources": int(row.get("independent_sources") or 0),
        "certainty": {"level": row["certainty_level"], "reasons": detail.get("certainty_reasons") or []},
        "has_conflicts": bool(row.get("has_conflicts")),
        "first_published_at": _iso(row.get("first_published_at")),
        "last_published_at": _iso(row.get("last_published_at")),
    }


def get_incident(project_id: int, incident_key: str) -> dict | None:
    if not _has_tables():
        return None
    row = db.fetch_one(
        "select * from incidents where project_id = %s and incident_key = %s",
        (int(project_id), str(incident_key)),
    )
    if not row:
        return None
    detail = _as_dict(row.get("detail"))
    return {
        **_summary(row),
        "first_report": detail.get("first_report"),
        "sites": detail.get("sites") or [],
        "actors": detail.get("actors") or [],
        "outlets": detail.get("outlets") or [],
        "figures": detail.get("figures") or [],
        "timeline": detail.get("timeline") or [],
        "undated_articles": int(detail.get("undated_articles") or 0),
        "rules_version": row.get("rules_version"),
        "computed_at": _iso(row.get("computed_at")),
    }


def incidents_for_articles(project_id: int, article_ids) -> dict[int, dict]:
    """article id -> its incident's summary, for the articles that are in one."""
    ids = [int(i) for i in article_ids or () if i is not None]
    if not ids or not _has_tables():
        return {}
    rows = db.fetch_all(
        """
        select ia.article_id, i.*
        from incident_articles ia
        join incidents i on i.project_id = ia.project_id and i.incident_key = ia.incident_key
        where ia.project_id = %s and ia.article_id = any(%s)
        """,
        (int(project_id), ids),
    ) or []
    return {int(row["article_id"]): _summary(row) for row in rows}


def incident_for_article(project_id: int, article_id: int) -> dict | None:
    return incidents_for_articles(project_id, [article_id]).get(int(article_id))


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# An incident's own span: its event days, else the days it was published -
# an incident whose articles carried no event date still has a place in time.
_SPAN_START = "coalesce(event_date_start, (first_published_at at time zone 'UTC')::date)"
_SPAN_END = ("coalesce(event_date_end, event_date_start, (last_published_at at time zone 'UTC')::date, "
             "(first_published_at at time zone 'UTC')::date)")


def _list_filter(project_id: int, conflicts_only: bool, query: str | None,
                 event_types: list[str] | None, date_from: date | None = None,
                 date_to: date | None = None) -> tuple[str, list]:
    """The where clause a listing page and its `total` share. `query` matches
    the title and the place's English/Arabic label; `event_types` are the
    event types whose label (in the dashboard's language, which only the
    dashboard knows) matches the same search, so they widen it - an incident
    matches either way. `date_from`/`date_to` (inclusive, either may be open)
    keep the incidents whose span (_SPAN_START.._SPAN_END) overlaps that
    range, so a multi-day incident shows in every week it touched; an
    incident with no date at all is left out once either bound is set."""
    clauses, params = ["project_id = %s"], [int(project_id)]
    if conflicts_only:
        clauses.append("has_conflicts")
    if date_from is not None:
        clauses.append(f"{_SPAN_END} >= %s")
        params.append(date_from)
    if date_to is not None:
        clauses.append(f"{_SPAN_START} <= %s")
        params.append(date_to)
    needle = str(query or "").strip()
    if needle:
        like = f"%{_escape_like(needle)}%"
        alternatives = [
            "title ilike %s",
            "coalesce(detail->'place'->>'label_en', '') ilike %s",
            "coalesce(detail->'place'->>'label_ar', '') ilike %s",
        ]
        params += [like, like, like]
        types = [str(value).strip() for value in (event_types or []) if str(value).strip()]
        if types:
            alternatives.append("event_type = any(%s)")
            params.append(types)
        clauses.append("(" + " or ".join(alternatives) + ")")
    return " and ".join(clauses), params


def list_incidents(project_id: int, *, limit: int = 50, offset: int = 0, conflicts_only: bool = False,
                   query: str | None = None, event_types: list[str] | None = None,
                   date_from: date | None = None, date_to: date | None = None) -> list[dict]:
    """Busiest first: `limit` (1..500) starting at `offset`. `conflicts_only`,
    the search (`query`, `event_types`) and the date range (`date_from`,
    `date_to` - see _list_filter) apply in the query, so a match is found
    however far down the size order it sits."""
    if not _has_tables():
        return []
    where, params = _list_filter(project_id, conflicts_only, query, event_types, date_from, date_to)
    rows = db.fetch_all(
        f"""
        select * from incidents where {where}
        order by article_count desc, independent_sources desc, incident_key
        limit %s offset %s
        """,
        (*params, max(1, min(int(limit), 500)), max(0, int(offset))),
    ) or []
    return [_summary(row) for row in rows]


def count_matching_incidents(project_id: int, *, conflicts_only: bool = False, query: str | None = None,
                             event_types: list[str] | None = None, date_from: date | None = None,
                             date_to: date | None = None) -> int:
    """How many incidents list_incidents() pages through for these filters."""
    if not _has_tables():
        return 0
    where, params = _list_filter(project_id, conflicts_only, query, event_types, date_from, date_to)
    row = db.fetch_one(f"select count(*) as n from incidents where {where}", tuple(params))
    return int((row or {}).get("n") or 0)


# The Incidents page's PDF export: at most this many incidents, busiest
# first, and this many articles listed under each (the rest counted).
EXPORT_MAX_INCIDENTS = 200
EXPORT_MAX_ARTICLES = 50


def incidents_for_export(project_id: int, *, conflicts_only: bool = False, query: str | None = None,
                         event_types: list[str] | None = None, date_from: date | None = None,
                         date_to: date | None = None, limit: int = EXPORT_MAX_INCIDENTS) -> list[dict]:
    """The incidents the Incidents page lists for these filters (same where
    clause and order as list_incidents()), each with its places (`sites`),
    actors and every member article, oldest first - capped at
    EXPORT_MAX_ARTICLES, with `article_count` still the full number."""
    if not _has_tables():
        return []
    where, params = _list_filter(project_id, conflicts_only, query, event_types, date_from, date_to)
    rows = db.fetch_all(
        f"""
        select * from incidents where {where}
        order by article_count desc, independent_sources desc, incident_key
        limit %s
        """,
        (*params, max(1, min(int(limit), EXPORT_MAX_INCIDENTS))),
    ) or []
    if not rows:
        return []
    members = db.fetch_all(
        """
        select ia.incident_key, a.id, a.title, a.url, a.source, a.source_provenance, a.published_at, a.sentiment
        from incident_articles ia
        join articles a on a.id = ia.article_id
        where ia.project_id = %s and ia.incident_key = any(%s)
        order by a.published_at asc nulls last, a.id
        """,
        (int(project_id), [row["incident_key"] for row in rows]),
    ) or []
    articles: dict[str, list[dict]] = {}
    for member in members:
        listed = articles.setdefault(member["incident_key"], [])
        if len(listed) < EXPORT_MAX_ARTICLES:
            listed.append({
                "id": int(member["id"]),
                "title": member.get("title") or "",
                "source": certainty._source_label(member),
                "published": _iso(member.get("published_at")),
                "sentiment": member.get("sentiment"),
            })
    exported = []
    for row in rows:
        detail = _as_dict(row.get("detail"))
        exported.append({
            **_summary(row),
            "sites": detail.get("sites") or [],
            "actors": detail.get("actors") or [],
            "articles": articles.get(row["incident_key"], []),
        })
    return exported


def project_ids_for_article(article_id: int) -> list[int]:
    """The projects where this article is part of an incident - the ones to
    regroup once it is deleted outright."""
    if not _has_tables():
        return []
    rows = db.fetch_all(
        "select distinct project_id from incident_articles where article_id = %s",
        (int(article_id),),
    ) or []
    return sorted(int(row["project_id"]) for row in rows)


def article_ids_for_incident(project_id: int, incident_key: str) -> list[int]:
    """Every article grouped into one incident - the Articles page's
    `incident` filter (GET /api/articles), so an incident's "View all"
    opens exactly its `article_count` articles."""
    if not _has_tables():
        return []
    rows = db.fetch_all(
        "select article_id from incident_articles where project_id = %s and incident_key = %s",
        (int(project_id), str(incident_key)),
    ) or []
    return sorted(int(row["article_id"]) for row in rows)


def incident_counts(project_id: int) -> dict:
    """{total, with_conflicts, by_certainty} over every incident in the
    project, not just one listing page - the dashboard's incident tile."""
    counts = {"total": 0, "with_conflicts": 0, "by_certainty": {level: 0 for level in LEVELS}}
    if not _has_tables():
        return counts
    for row in db.fetch_all(
        """
        select certainty_level, count(*) as n, count(*) filter (where has_conflicts) as conflicts
        from incidents where project_id = %s group by certainty_level
        """,
        (int(project_id),),
    ) or []:
        n = int(row["n"] or 0)
        counts["total"] += n
        counts["with_conflicts"] += int(row["conflicts"] or 0)
        if row["certainty_level"] in counts["by_certainty"]:
            counts["by_certainty"][row["certainty_level"]] += n
    return counts
