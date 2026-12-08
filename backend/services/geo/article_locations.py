"""Per-article locations for the news map: extract the places an article
names (analysis/location_extraction.py, one LLM call), store them as
article_location_mentions, and resolve each against the offline gazetteer
into article_location_resolutions.

Two entry points, matching the two tables' costs:
- locate_article(): extraction + resolution. Called after every successful
  analysis (reanalyze.py's locate_after_analysis hook) and by the
  locations-only backfill (location_backfill.py).
- reresolve(): resolution only, from the stored mentions - no model call.
  What to run after importing a gazetteer or adding overrides.

Nothing here calls the model unless a gazetteer has been imported: with no
places to resolve against, a mention could never reach the map.

Both entry points also set the article's region from its resolved event
sites (_apply_event_site_region): region_detection.py's text scan is the
first answer, the gazetteer's is the better one, and the dashboard's region
breakdown and the map should not name different countries for one article.
"""
from __future__ import annotations

import logging

import config
import db
from analysis import article_prep, location_extraction, region_detection
from services.geo import gazetteer
from services.geo.geocoder import Geocoder, shared_geocoder

logger = logging.getLogger(__name__)

# Articles per reresolve() transaction. Their rows stay locked until it
# commits, which holds up an analysis run trying to locate one of them, so
# kept small.
_REGION_BATCH = 50


def is_ready() -> bool:
    """Whether there is any gazetteer to resolve against. Places added by
    hand alone don't count: they are corrections to an imported gazetteer,
    and must not switch on the location stage's model call by themselves."""
    return any(dataset.get("country_code") != gazetteer.CUSTOM_DATASET_CODE
               for dataset in gazetteer.active_datasets())


def _region_hint(article: dict) -> str | None:
    """The article-level country region_detection already settled on - the
    fallback country hint for a mention the model gave no country for."""
    region = str(article.get("region") or "").strip()
    return None if not region or region.lower() == "unknown" else region


def _load_article(article_id: int) -> dict | None:
    return db.fetch_one("select id, title, text, region from articles where id = %s", (article_id,))


def _write_resolution(cur, mention_id: int, resolution, geocoder: Geocoder) -> None:
    cur.execute(
        """
        insert into article_location_resolutions
            (mention_id, place_key, dataset_id, match_method, confidence, resolved_at)
        values (%s, %s, %s, %s, %s, now())
        on conflict (mention_id) do update
           set place_key = excluded.place_key,
               dataset_id = excluded.dataset_id,
               match_method = excluded.match_method,
               confidence = excluded.confidence,
               resolved_at = now()
        """,
        (mention_id, resolution.place_key, geocoder.dataset_id_for(resolution.place),
         resolution.method, resolution.confidence),
    )


def _apply_event_site_region(cur, article_id: int, sites: list[tuple[str, float]],
                             current_region: str | None) -> dict | None:
    """Set the article's region from its resolved event sites. Leaves the
    region alone when none resolved - the text scan's answer stands. The
    copy in insight_json follows, so the article page agrees with the
    column the dashboard counts."""
    result = region_detection.region_from_event_sites(sites, current_region=current_region)
    if not result:
        return None
    cur.execute(
        """
        update articles
           set region = %s,
               region_confidence = %s,
               insight_json = case
                   when insight_json ? 'region'
                   then insight_json || jsonb_build_object('region', %s::text, 'region_confidence', %s::numeric)
                   else insight_json
               end
         where id = %s
        """,
        (result["region"], result["region_confidence"], result["region"], result["region_confidence"], article_id),
    )
    return result


def _event_site(role, resolution) -> tuple[str, float] | None:
    if role != "event_site" or not resolution.place:
        return None
    return resolution.place.country_code, resolution.confidence


def store_mentions(article_id: int, mentions: list[dict], *, geocoder: Geocoder,
                   region_hint: str | None = None, model: str | None = None) -> dict:
    """Replace the article's mentions and resolve them, in one transaction.
    The article row is locked first, so an analysis run and a backfill
    locating the same article at once queue up instead of both inserting
    a full set of mentions."""
    resolved = 0
    sites = []
    with db.transaction() as cur:
        cur.execute("select id from articles where id = %s for update", (article_id,))
        if not cur.fetchone():
            return {"ok": False, "error": "article_not_found"}
        cur.execute("delete from article_location_mentions where article_id = %s", (article_id,))
        for mention in mentions:
            country_hint = mention.get("country") or region_hint
            cur.execute(
                """
                insert into article_location_mentions
                    (article_id, mention_text, parent_hint, country_hint, role, snippet, model)
                values (%s, %s, %s, %s, %s, %s, %s)
                returning id
                """,
                (article_id, mention["name"], mention.get("parent"), country_hint,
                 mention["role"], mention.get("snippet"), model),
            )
            mention_id = cur.fetchone()["id"]
            resolution = geocoder.resolve(mention["name"], mention.get("parent"), country_hint)
            _write_resolution(cur, mention_id, resolution, geocoder)
            resolved += 1 if resolution.place else 0
            site = _event_site(mention["role"], resolution)
            if site:
                sites.append(site)
        region = _apply_event_site_region(cur, article_id, sites, region_hint)
        cur.execute(
            "update articles set locations_extracted_at = now(), locations_model = %s where id = %s",
            (model, article_id),
        )
    result = {"ok": True, "mentions": len(mentions), "resolved": resolved}
    if region:
        result["region"] = region["region"]
    return result


def locate_article(article_id: int, *, article: dict | None = None, geocoder: Geocoder | None = None) -> dict:
    """Extract and resolve one article's places. LLMError propagates (the
    backfill needs to tell "provider down" from "this article failed");
    an extraction that came back invalid is reported, not raised, and leaves
    the article un-located so a later pass retries it."""
    article = article or _load_article(article_id)
    if not article:
        return {"article_id": article_id, "ok": False, "error": "article_not_found"}
    prepared = article_prep.prepare_article(article)
    extraction = location_extraction.extract_locations(prepared["title"], prepared["text"])
    if extraction.failed:
        return {"article_id": article_id, "ok": False, "error": extraction.reason}
    result = store_mentions(
        article_id,
        extraction.mentions,
        geocoder=geocoder or shared_geocoder(),
        region_hint=_region_hint(article),
        model=location_extraction.model_id(),
    )
    return {"article_id": article_id, **result}


def locate_after_analysis(article_id: int, article: dict, analysis_result: dict) -> dict | None:
    """The hook reanalyze.py calls once an analysis has been saved. Never
    raises: the article's analysis already succeeded, and a failed location
    pass must not turn it into a failed article - the backfill picks it up
    later instead. None when the stage didn't run at all."""
    if not config.LOCATION_EXTRACTION_ENABLED or analysis_result.get("analysis_status") != "success":
        return None
    try:
        if not is_ready():
            return None
        merged = {**article, "region": analysis_result.get("region") or article.get("region")}
        return locate_article(article_id, article=merged)
    except Exception as exc:
        logger.warning("Location extraction failed for article %s: %s", article_id, exc)
        return {"article_id": article_id, "ok": False, "error": str(exc)}


def reresolve(*, project_id: int | None = None, article_ids=None, geocoder: Geocoder | None = None) -> dict:
    """Re-run resolution for every stored mention (one project's, these
    articles', or all) against the current gazetteer and overrides, then
    re-derive each article's region from its event sites. No model call.

    Works a batch of articles at a time, locking their rows before reading
    their mentions - the same lock store_mentions() takes - so an analysis
    run re-locating one of them meanwhile either finishes first (and this
    reads its new mentions) or waits, rather than having its region
    overwritten from mentions it already replaced."""
    geocoder = geocoder or shared_geocoder()
    params: tuple = ()
    scope = ""
    if article_ids is not None:
        scope = "where m.article_id = any(%s)"
        params = (sorted({int(article_id) for article_id in article_ids}),)
    elif project_id is not None:
        scope = "where m.article_id in (select article_id from article_projects where project_id = %s)"
        params = (int(project_id),)
    article_ids = [
        row["article_id"]
        for row in db.fetch_all(
            f"select distinct m.article_id from article_location_mentions m {scope} order by m.article_id",
            params,
        ) or []
    ]
    mentions = resolved = regions_updated = 0
    for start in range(0, len(article_ids), _REGION_BATCH):
        batch = article_ids[start:start + _REGION_BATCH]
        with db.transaction() as cur:
            cur.execute("select id, region from articles where id = any(%s) order by id for update", (batch,))
            current_regions = {row["id"]: row.get("region") for row in cur.fetchall() or []}
            cur.execute(
                "select id, article_id, mention_text, parent_hint, country_hint, role "
                "from article_location_mentions where article_id = any(%s) order by article_id, id",
                (batch,),
            )
            sites: dict[int, list[tuple[str, float]]] = {}
            for row in cur.fetchall() or []:
                resolution = geocoder.resolve(row["mention_text"], row.get("parent_hint"), row.get("country_hint"))
                _write_resolution(cur, row["id"], resolution, geocoder)
                mentions += 1
                resolved += 1 if resolution.place else 0
                site = _event_site(row.get("role"), resolution)
                sites.setdefault(row["article_id"], [])
                if site:
                    sites[row["article_id"]].append(site)
            for article_id, article_sites in sites.items():
                if article_id not in current_regions:
                    continue
                if _apply_event_site_region(cur, article_id, article_sites, current_regions[article_id]):
                    regions_updated += 1
    return {"mentions": mentions, "resolved": resolved, "unresolved": mentions - resolved,
            "regions_updated": regions_updated}


def articles_needing_locations(project_id: int) -> list[int]:
    """The project's successfully analyzed articles the location stage
    hasn't run on yet - the backfill's work set."""
    rows = db.fetch_all(
        """
        select a.id
        from articles a
        join article_projects ap on ap.article_id = a.id
        where ap.project_id = %s
          and a.locations_extracted_at is null
          and coalesce(a.analysis_status, 'pending') = 'success'
        order by a.id
        """,
        (int(project_id),),
    ) or []
    return [int(row["id"]) for row in rows]
