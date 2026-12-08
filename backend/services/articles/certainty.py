"""Per-article certainty label: how well the project's own uploaded material
backs the ideas an article states. It is a corroboration signal, not a truth
verdict - the app never fetches anything to check a claim, so "confirmed"
means "independent sources in this project agree", nothing more.

Built entirely from what analysis already produced, with no LLM call:

- ideas: idea_clusters/idea_cluster_articles (idea_clustering.py), the same
  cross-article grouping the Frequent Ideas panel and idea comparisons use.
- independence: articles are collapsed into origins before counting, so one
  publisher, one syndicated story (articles.story_id, dedup.py) or one copied
  body counts once. Deliberately not evidence/workspace.py's _origin_keys():
  that one also joins every article split out of the same uploaded file,
  which would merge a whole JSONL export of many outlets into one origin.
- trust: the Sources tab's own tier per source (trust_tier_by_source_key), so
  a label never disagrees with the tier an operator set.
- disagreement: sources stating different values for the same idea, refined
  by idea_comparisons' LLM `diverges` verdict where one exists.

Display-only: nothing here feeds sentiment totals. The whole project is
recomputed at once (compute_project_certainty) because an article's label
moves when other articles arrive.
"""

from __future__ import annotations

import logging
import re
import threading
from urllib.parse import urlsplit

import config
import db
from psycopg.types.json import Jsonb
from services.articles.articles_query import real_source_url, source_group_identity, trust_tier_by_source_key
from services.articles.publisher_identity import publisher_domain
from services.articles.store import _table_exists
from services.evidence.workspace import _AR_FORECAST, _AR_OPINION, _FORECAST, _OPINION

logger = logging.getLogger(__name__)

RULES_VERSION = "certainty-v2"
LEVELS = ("confirmed", "likely", "unverified", "disputed", "not_checkable")
# Weakest first: an article is only as certain as its least-backed idea.
_RANK = {"disputed": 0, "unverified": 1, "likely": 2, "confirmed": 3}
TRUST_WEIGHTS = {"trusted": 1.0, "mixed": 0.6, "unknown": 0.4, "untrusted": 0.15}
# Caps on the per-idea source list stored with every article's label.
MAX_SOURCES_PER_IDEA = 20
MAX_ARTICLES_PER_SOURCE = 5

# Wording that marks a statement as second-hand or unconfirmed by the writer
# themselves - such an article is never more than unverified, however many
# others repeat it.
_HEDGE = re.compile(
    r"\b(reportedly|allegedly|alleged|unconfirmed|unverified|rumou?rs?|rumou?red|"
    r"sources? (?:say|said|claim)|it is (?:believed|claimed|said)|is said to)\b",
    re.I,
)
_AR_HEDGE = re.compile(
    r"(?:يُزعم|يزعم|مزعوم|غير مؤكد|غير مؤكدة|شائعات|شائعة|أفادت مصادر|مصادر مطلعة|"
    r"بحسب مصادر|وفق مصادر|تداول ناشطون|يُقال|يقال)"
)

# One domain hosting many unrelated authors: the account, not the site, is
# the origin there.
_SOCIAL_DOMAINS = {
    "x.com", "twitter.com", "facebook.com", "fb.com", "instagram.com", "threads.net", "threads.com",
    "t.me", "telegram.me", "youtube.com", "tiktok.com", "reddit.com", "linkedin.com",
}


def _provenance(row: dict) -> dict:
    value = row.get("source_provenance")
    return value if isinstance(value, dict) else {}


def _social_account(url: str, author: str) -> str:
    if author:
        return author.casefold()
    try:
        path = urlsplit(url if "://" in url else f"//{url}").path
    except ValueError:
        return ""
    return next((part.casefold() for part in path.split("/") if part), "")


def _origin_keys(row: dict) -> set[str]:
    provenance = _provenance(row)
    keys: set[str] = set()
    origin_group = str(provenance.get("origin_group") or "").strip().casefold()
    if origin_group:
        keys.add(f"origin:{origin_group}")
    publisher = str(provenance.get("publisher") or "").strip().casefold()
    if publisher:
        keys.add(f"publisher:{publisher}")
    # collection_source_url: a record whose only link was a `source_url`
    # field (records.py) keeps its outlet there, not in `url`.
    for value in (provenance.get("original_url"), row.get("url"), provenance.get("collection_source_url")):
        domain = publisher_domain(value)
        if not domain:
            continue
        if domain in _SOCIAL_DOMAINS:
            account = _social_account(str(value), str(row.get("author") or "").strip())
            keys.add(f"host:{domain}/{account}" if account else f"host:{domain}")
        else:
            keys.add(f"host:{domain}")
    if not keys:
        # No publisher identity at all (an LLM split of a PDF): the uploaded
        # file is the only origin we can name.
        keys.add(f"document:{row.get('source_url') or row.get('source') or row.get('id')}")
    if row.get("story_id"):
        keys.add(f"story:{row['story_id']}")
    if row.get("body_hash"):
        keys.add(f"body:{row['body_hash']}")
    return keys


def origin_components(rows: list[dict]) -> dict[int, str]:
    """article id -> origin id, joining articles that share any identity key
    (union-find, so A~B and B~C puts all three in one origin)."""
    parents: dict[str, str] = {}

    def find(key: str) -> str:
        parents.setdefault(key, key)
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    def union(left: str, right: str) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parents[max(left_root, right_root)] = min(left_root, right_root)

    row_keys = {}
    for row in rows:
        keys = sorted(_origin_keys(row))
        row_keys[int(row["id"])] = keys
        for key in keys[1:]:
            union(keys[0], key)
    return {article_id: find(keys[0]) for article_id, keys in row_keys.items()}


def _source_label(row: dict) -> str:
    """The outlet's host for display, the uploaded file's name only when the
    article has no real link."""
    link = real_source_url(row.get("url"), row.get("source_provenance"))
    if link:
        try:
            host = urlsplit(link if "://" in link else f"//{link}").hostname or ""
        except ValueError:
            host = ""
        if host:
            return host.removeprefix("www.")
    return str(row.get("source") or "").strip() or "Unknown source"


def _idea_sources(members: list[dict], article_id: int, origins: dict[int, str], tier_of: dict[int, str],
                  info_of: dict[int, dict]) -> list[dict]:
    """Every independent source stating this idea, with its articles - the
    article's own source first, then trusted before the rest."""
    own_origin = origins.get(article_id)
    by_origin: dict[str, dict] = {}
    for member in members:
        member_id = member["article_id"]
        origin = origins.get(member_id)
        if origin is None:
            continue
        info = info_of.get(member_id, {})
        tier = tier_of.get(member_id, "unknown")
        source = by_origin.setdefault(origin, {
            "label": info.get("label") or "Unknown source",
            "tier": tier,
            "is_own": origin == own_origin,
            "articles": [],
        })
        if TRUST_WEIGHTS[tier] > TRUST_WEIGHTS[source["tier"]]:
            source["tier"] = tier
        if len(source["articles"]) < MAX_ARTICLES_PER_SOURCE:
            source["articles"].append({
                "id": member_id,
                "title": info.get("title") or "",
                "value": member.get("value") or None,
            })
    ordered = sorted(
        by_origin.values(),
        key=lambda s: (not s["is_own"], -TRUST_WEIGHTS[s["tier"]], s["label"].casefold()),
    )
    return ordered[:MAX_SOURCES_PER_IDEA]


def _is_hedged(*texts) -> bool:
    return any(_HEDGE.search(t) or _AR_HEDGE.search(t) for t in (str(x or "") for x in texts) if t)


def _is_checkable(idea: str, idea_type: str) -> bool:
    if idea_type == "suggestion":
        return False
    return not (_FORECAST.search(idea) or _AR_FORECAST.search(idea) or _OPINION.search(idea) or _AR_OPINION.search(idea))


def _normalize_value(value: str) -> str:
    return re.sub(r"[^\w%.$£€]+", " ", str(value or "").casefold()).strip()


def _corroboration_level(origin_tiers: list[str]) -> str:
    """Level for a checkable idea backed by these independent origins (each
    origin's best tier), before disagreement and hedging."""
    trusted = sum(1 for tier in origin_tiers if tier == "trusted")
    if len(origin_tiers) >= 2 and trusted:
        return "confirmed"
    if trusted:
        return "likely"
    if len(origin_tiers) >= 2 and any(tier != "untrusted" for tier in origin_tiers):
        return "likely"
    return "unverified"


def _assess_idea(cluster: dict, article_id: int, origins: dict[int, str], tier_of: dict[int, str],
                 llm_diverges: bool | None, info_of: dict[int, dict] | None = None) -> dict:
    members = cluster["members"]
    origin_tier: dict[str, str] = {}
    origin_values: dict[str, set[str]] = {}
    for member in members:
        origin = origins.get(member["article_id"])
        if origin is None:
            continue
        tier = tier_of.get(member["article_id"], "unknown")
        best = origin_tier.get(origin)
        if best is None or TRUST_WEIGHTS[tier] > TRUST_WEIGHTS[best]:
            origin_tier[origin] = tier
        value = _normalize_value(member.get("value"))
        if value:
            origin_values.setdefault(origin, set()).add(value)

    tiers = list(origin_tier.values())
    score = round(sum(TRUST_WEIGHTS[t] for t in tiers), 2)
    own_value = next((m.get("value") for m in members if m["article_id"] == article_id), None)
    result = {
        "idea_cluster_id": cluster["id"],
        "idea": cluster["idea"],
        "value": own_value or None,
        "independent_sources": len(tiers),
        "trusted_sources": sum(1 for t in tiers if t == "trusted"),
        "untrusted_sources": sum(1 for t in tiers if t == "untrusted"),
        "score": score,
        "reasons": [],
        "sources": _idea_sources(members, article_id, origins, tier_of, info_of or {}),
    }

    if not _is_checkable(cluster["idea"], cluster["type"]):
        result["level"] = "not_checkable"
        result["reasons"].append("opinion_or_forecast")
        return result

    distinct_values = set().union(*origin_values.values()) if origin_values else set()
    value_conflict = len(origin_values) >= 2 and len(distinct_values) >= 2
    # The LLM comparison read the actual wording ("$98" vs "98 dollars"), so
    # its verdict wins over the plain string comparison where it exists.
    disputed = llm_diverges if llm_diverges is not None else value_conflict
    if disputed:
        result["level"] = "disputed"
        result["reasons"].append("sources_disagree")
        return result

    result["level"] = _corroboration_level(tiers)
    result["reasons"].append(f"corroboration_{result['level']}")
    return result


def _article_level(ideas: list[dict], own_tier: str, hedged: bool) -> tuple[str, list[str]]:
    checkable = [idea for idea in ideas if idea["level"] != "not_checkable"]
    reasons: list[str] = []
    if checkable:
        level = min((idea["level"] for idea in checkable), key=_RANK.__getitem__)
        reasons.append("weakest_idea")
    elif ideas:
        return "not_checkable", ["only_opinion_or_forecast"]
    else:
        # No ideas extracted: all we know is who published it.
        level = "likely" if own_tier == "trusted" else "unverified"
        reasons.append("no_ideas_source_only")
    if hedged and _RANK[level] > _RANK["unverified"]:
        level = "unverified"
        reasons.append("hedged_wording")
    return level, reasons


def _fetch_rows(project_id: int) -> list[dict]:
    return db.fetch_all(
        """
        select a.id, a.url, a.source, a.source_url, a.source_provenance, a.author,
               a.story_id, a.title, a.analysis_status,
               a.insight_json -> 'frequent_ideas' as frequent_ideas,
               case when coalesce(a.text, '') <> '' then md5(a.text) end as body_hash
        from articles a
        join article_projects ap on ap.article_id = a.id
        where ap.project_id = %s
        """,
        (int(project_id),),
    ) or []


def _fetch_clusters(project_id: int, article_ids: set[int]) -> dict[int, dict]:
    rows = db.fetch_all(
        """
        select ic.id, ic.idea, ic.type, ica.article_id, ica.value
        from idea_clusters ic
        join idea_cluster_articles ica on ica.idea_cluster_id = ic.id
        where ic.project_id = %s
        """,
        (int(project_id),),
    ) or []
    clusters: dict[int, dict] = {}
    for row in rows:
        if int(row["article_id"]) not in article_ids:
            continue
        cluster = clusters.setdefault(row["id"], {
            "id": row["id"], "idea": row["idea"], "type": row["type"], "members": [],
        })
        cluster["members"].append({"article_id": int(row["article_id"]), "value": str(row.get("value") or "").strip()})
    return clusters


def _fetch_llm_divergence(project_id: int) -> dict[int, bool]:
    if not _table_exists("idea_comparisons"):
        return {}
    rows = db.fetch_all(
        "select idea_cluster_id, diverges from idea_comparisons where project_id = %s and run_id = ''",
        (int(project_id),),
    ) or []
    return {row["idea_cluster_id"]: bool(row["diverges"]) for row in rows if row.get("diverges") is not None}


def _own_wording(row: dict, ideas: list[dict]) -> list[str]:
    """What this article itself wrote: its title, the ideas its own analysis
    extracted, and the values it stated. Never the cluster's `idea` text -
    that is whichever member was seen first, so its hedging ("reportedly")
    would cap every other outlet stating the same thing plainly."""
    texts = [row.get("title")]
    own_ideas = row.get("frequent_ideas")
    for item in own_ideas if isinstance(own_ideas, list) else []:
        if isinstance(item, dict):
            texts.extend((item.get("idea"), item.get("value")))
        else:
            texts.append(item)
    texts.extend(idea.get("value") for idea in ideas)
    return texts


def assess_project(project_id: int, rows: list[dict], clusters: dict[int, dict],
                   llm_divergence: dict[int, bool]) -> list[dict]:
    """The pure half of compute_project_certainty(): one result per analyzed
    article in `rows`."""
    analyzed = [row for row in rows if str(row.get("analysis_status") or "").lower() == "success"]
    origins = origin_components(analyzed)
    tiers_by_key = trust_tier_by_source_key(analyzed, project_id=project_id)
    tier_of = {}
    for row in analyzed:
        key = source_group_identity(
            row.get("url"), row.get("source"), row.get("source_url"), row.get("source_provenance"),
        )[0]
        tier_of[int(row["id"])] = tiers_by_key.get(key, "unknown")
    info_of = {int(row["id"]): {"label": _source_label(row), "title": row.get("title")} for row in analyzed}

    ideas_by_article: dict[int, list[dict]] = {}
    for cluster in clusters.values():
        for member in cluster["members"]:
            if member["article_id"] in tier_of:
                ideas_by_article.setdefault(member["article_id"], []).append(
                    _assess_idea(cluster, member["article_id"], origins, tier_of, llm_divergence.get(cluster["id"]), info_of)
                )

    results = []
    for row in analyzed:
        article_id = int(row["id"])
        ideas = sorted(
            ideas_by_article.get(article_id, []),
            key=lambda idea: (_RANK.get(idea["level"], 9), -idea["independent_sources"]),
        )
        hedged = _is_hedged(*_own_wording(row, ideas))
        level, reasons = _article_level(ideas, tier_of[article_id], hedged)
        checkable = [idea for idea in ideas if idea["level"] != "not_checkable"]
        weakest = checkable[0] if checkable else None
        results.append({
            "article_id": article_id,
            "level": level,
            "source_tier": tier_of[article_id],
            "independent_sources": weakest["independent_sources"] if weakest else 1,
            "score": weakest["score"] if weakest else TRUST_WEIGHTS[tier_of[article_id]],
            "hedged": hedged,
            "reasons": reasons,
            "ideas": ideas,
        })
    return results


class _ProjectRecompute:
    """Per-project bookkeeping for compute_project_certainty(): `requested`
    counts calls, `covered` is the newest call a finished pass started after
    (so read every change that call could have seen)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.requested = 0
        self.covered = 0
        self.written = 0
        self.run_id: str | None = None


_recomputes: dict[int, _ProjectRecompute] = {}
_recomputes_lock = threading.Lock()


def compute_project_certainty(project_id: int, run_id: str | None = None) -> int:
    """Recompute and store every analyzed article's label in this project.
    Returns how many were written. No-op on a database without the table.

    A run ending, each trust-tier change and the manual endpoint can all start
    one, so calls for one project are serialized in-process *before* a pooled
    connection is checked out - waiting on the advisory lock alone parked one
    connection per waiter, and a burst of trust changes starved the whole
    pool. A burst also collapses: a call still waiting when a later pass
    starts is covered by that pass, which reads its inputs after the call was
    made."""
    if not config.DATABASE_URL or not _table_exists("article_certainty"):
        return 0
    project_id = int(project_id)
    with _recomputes_lock:
        state = _recomputes.setdefault(project_id, _ProjectRecompute())
        state.requested += 1
        ticket = state.requested
        if run_id:
            state.run_id = run_id
    with state.lock:
        with _recomputes_lock:
            if state.covered >= ticket:
                return state.written
            starts_after = state.requested
            pass_run_id, state.run_id = state.run_id, None
        try:
            written = _recompute(project_id, pass_run_id)
        except Exception:
            with _recomputes_lock:
                state.run_id = state.run_id or pass_run_id
            raise
        with _recomputes_lock:
            state.covered, state.written = starts_after, written
        return written


def _recompute(project_id: int, run_id: str | None) -> int:
    # pin=True: the reads below (rows, clusters, divergence, and the trust
    # tiers assess_project() resolves through source_trust/iffy_dataset) run
    # on this transaction's connection instead of checking out a second one
    # while it is held - otherwise passes for enough different projects at
    # once hold every pooled connection and wait on each other for a second.
    with db.transaction(pin=True) as cur:
        # The cross-process guard: two overlapping delete-then-insert passes
        # would collide on the primary key and the later one - the one that
        # read the newest tiers - would roll back. Inputs are read only once
        # the lock is held, so the last pass to finish saw every change
        # committed before it. In-process callers never wait here (see
        # compute_project_certainty), so a waiter never holds a connection.
        cur.execute("select pg_advisory_xact_lock(hashtext('article_certainty'), %s::int)", (int(project_id),))
        rows = _fetch_rows(project_id)
        article_ids = {int(row["id"]) for row in rows}
        clusters = _fetch_clusters(project_id, article_ids) if _table_exists("idea_clusters") else {}
        results = assess_project(project_id, rows, clusters, _fetch_llm_divergence(project_id))
        cur.execute("delete from article_certainty where project_id = %s", (int(project_id),))
        for item in results:
            cur.execute(
                """
                insert into article_certainty (
                    project_id, article_id, level, independent_sources, score, hedged,
                    reasons, ideas, rules_version, run_id
                ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (int(project_id), item["article_id"], item["level"], item["independent_sources"],
                 item["score"], item["hedged"], Jsonb(item["reasons"]),
                 Jsonb({"source_tier": item["source_tier"], "items": item["ideas"]}),
                 RULES_VERSION, run_id),
            )
    logger.info("Certainty recomputed: project=%s articles=%d", project_id, len(results))
    return len(results)


def _shape(row: dict) -> dict:
    ideas = row.get("ideas") or {}
    return {
        "level": row["level"],
        "independent_sources": int(row.get("independent_sources") or 0),
        "score": float(row.get("score") or 0),
        "hedged": bool(row.get("hedged")),
        "reasons": row.get("reasons") or [],
        "source_tier": ideas.get("source_tier") if isinstance(ideas, dict) else None,
        "ideas": ideas.get("items", []) if isinstance(ideas, dict) else [],
        "computed_at": row["computed_at"].isoformat() if row.get("computed_at") else None,
    }


def certainty_by_article(project_id: int, article_ids: list[int]) -> dict[int, dict]:
    """article id -> label summary (no per-idea detail) for a listing page."""
    ids = [int(i) for i in article_ids if i is not None]
    if not ids or not config.DATABASE_URL or not _table_exists("article_certainty"):
        return {}
    rows = db.fetch_all(
        """
        select article_id, level, independent_sources, score, hedged
        from article_certainty where project_id = %s and article_id = any(%s)
        """,
        (int(project_id), ids),
    ) or []
    return {
        int(row["article_id"]): {
            "level": row["level"],
            "independent_sources": int(row.get("independent_sources") or 0),
            "hedged": bool(row.get("hedged")),
        }
        for row in rows
    }


def get_article_certainty(project_id: int, article_id: int) -> dict | None:
    if not config.DATABASE_URL or not _table_exists("article_certainty"):
        return None
    row = db.fetch_one(
        "select * from article_certainty where project_id = %s and article_id = %s",
        (int(project_id), int(article_id)),
    )
    return _shape(row) if row else None


def article_ids_for_level(project_id: int, level: str) -> list[int]:
    if level not in LEVELS or not config.DATABASE_URL or not _table_exists("article_certainty"):
        return []
    rows = db.fetch_all(
        "select article_id from article_certainty where project_id = %s and level = %s",
        (int(project_id), level),
    ) or []
    return [int(row["article_id"]) for row in rows]


def level_counts(project_id: int) -> dict[str, int]:
    counts = {level: 0 for level in LEVELS}
    if not config.DATABASE_URL or not _table_exists("article_certainty"):
        return counts
    for row in db.fetch_all(
        "select level, count(*) as n from article_certainty where project_id = %s group by level",
        (int(project_id),),
    ) or []:
        counts[row["level"]] = int(row["n"])
    return counts
