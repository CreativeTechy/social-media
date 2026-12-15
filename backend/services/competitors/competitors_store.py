"""Competitors, their channels, and the evidence attached to them.

A competitor is named by document_analysis.py from the articles a study's
uploaded documents were split into, entered by hand, or - with online
collection enabled - suggested by competitor_discovery.py. It is a name (plus
aliases, and optionally a website and country) that evidence is matched
against, and `competitor_findings` is what the analysis writes back.

Channels (`competitor_accounts`, phase 05, ported from strata-scraper) are a
competitor's X/LinkedIn/... profiles, feeds, review pages and search keywords.
Only a `valid` account is linked to the study's own project as a collection
source - through services/collection/sources_store, so the URL is validated
and normalized per source type, an existing source is reused as it is (never
renamed, retyped or re-enabled: another project may own it), and rejecting
an account removes only the link it created. Nothing is collected until an
operator enables collection and runs it.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urlparse

from psycopg.types.json import Jsonb

import db
from embeddings import build_competitor_embedding_text, get_embedding
from services.competitors.countries import COUNTRIES, validate_countries

logger = logging.getLogger(__name__)

COMPETITOR_COLUMNS = """
    id, project_id, name, website, domain, description, country,
    operates_in_countries, aliases, size_tier, size_rank, size_signals,
    relevance_score, status, discovery_source, discovery_query,
    generated_language, last_analyzed_at, created_at, updated_at
"""

MAX_ALIASES = 12
MAX_ALIAS_LENGTH = 80


def clean_aliases(value) -> list[str]:
    """Normalize user-supplied alternate names.

    Accepts a list or a comma-separated string, since the API takes both. Very
    short strings are dropped: a one- or two-character alias matches so much
    text that it cannot identify a company, and unlike the derived names these
    are never re-checked against a generic-word list - an alias here is trusted
    precisely because a human chose it.
    """
    if isinstance(value, str):
        candidates = value.split(",")
    elif isinstance(value, (list, tuple)):
        candidates = value
    else:
        return []

    cleaned: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        alias = str(item or "").strip()[:MAX_ALIAS_LENGTH]
        if len(alias) < 3 or alias.casefold() in seen:
            continue
        seen.add(alias.casefold())
        cleaned.append(alias)
    return cleaned[:MAX_ALIASES]

def _domain(url: str) -> str:
    host = urlparse(str(url or "").strip()).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _columns(spec: str) -> list[str]:
    """Column names from one of the multi-line SELECT specs above."""
    return [name.strip() for name in spec.replace("\n", " ").split(",") if name.strip()]


def _prefixed(spec: str, alias: str) -> str:
    """`id, name` -> `a.id, a.name`, for queries that join."""
    return ", ".join(f"{alias}.{name}" for name in _columns(spec))


# --------------------------------------------------------------------------- #
# Competitors
# --------------------------------------------------------------------------- #
def list_competitors(project_id: int, status: str | None = None) -> list[dict]:
    """Competitors for a project, largest first. Unranked rows sort last."""
    clauses = ["project_id = %s"]
    params: list = [int(project_id)]
    if status:
        clauses.append("status = %s")
        params.append(status)
    return db.fetch_all(
        f"""
        select {COMPETITOR_COLUMNS}
        from competitors
        where {' and '.join(clauses)}
        order by size_rank nulls last, lower(name)
        """,
        tuple(params),
    )


def get_competitor(competitor_id: int) -> dict | None:
    return db.fetch_one(
        f"select {COMPETITOR_COLUMNS} from competitors where id = %s",
        (int(competitor_id),),
    )


def upsert_competitor(project_id: int, values: dict) -> dict | None:
    """Create or update a competitor, keyed on domain (or name when there is none).

    Two discovery passes finding the same company must converge on one row, which
    is why the conflict targets are the partial unique indexes from migration 0004.
    """
    name = str(values.get("name") or "").strip()
    if not name:
        return None

    website = str(values.get("website") or "").strip() or None
    domain = str(values.get("domain") or "").strip().lower() or (_domain(website) if website else None) or None
    raw_country = str(values.get("country") or "").strip().upper()
    country = raw_country if raw_country in COUNTRIES else None

    payload = {
        "name": name,
        "website": website,
        "domain": domain,
        "description": str(values.get("description") or "").strip() or None,
        "country": country,
        "operates_in_countries": Jsonb(validate_countries(values.get("operates_in_countries"))),
        "aliases": Jsonb(clean_aliases(values.get("aliases"))),
        "size_tier": str(values.get("size_tier") or "unknown").strip().lower(),
        "size_rank": values.get("size_rank"),
        "size_signals": Jsonb(values.get("size_signals") or {}),
        "relevance_score": values.get("relevance_score"),
        "status": str(values.get("status") or "suggested").strip().lower(),
        "discovery_source": str(values.get("discovery_source") or "ai").strip().lower(),
        "discovery_query": str(values.get("discovery_query") or "").strip() or None,
        "generated_language": str(values.get("generated_language") or "").strip().lower() or None,
    }

    fields = list(payload)

    # An update must never destroy what a previous pass established. Discovery
    # runs more than once and manual edits arrive partial, so a call that omits
    # size_tier/size_rank/description would otherwise reset a ranked, described
    # competitor to "unknown" with no rank — silently reshuffling the workspace.
    # Each field below states what "no new information" looks like for it.
    KEEP_IF_ABSENT = (
        "website", "domain", "description", "country", "size_rank",
        "relevance_score", "discovery_query", "generated_language",
    )
    assignments_by_field = {
        # The user's decision to track outranks a later model suggestion.
        "status": "status = case when competitors.status = 'tracked' "
                  "then competitors.status else excluded.status end",
        # A human typed this competitor in themselves; a later AI pass that
        # happens to match the same domain/name must not relabel it as its own.
        "discovery_source": "discovery_source = case when competitors.discovery_source = 'manual' "
                            "then competitors.discovery_source else excluded.discovery_source end",
        # 'unknown' is the absence of a judgement, not a judgement of 'unknown'.
        "size_tier": "size_tier = case when excluded.size_tier = 'unknown' "
                     "then competitors.size_tier else excluded.size_tier end",
        # An empty object carries no signals; keep whatever we already knew.
        "size_signals": "size_signals = case when excluded.size_signals = '{}'::jsonb "
                        "then competitors.size_signals else excluded.size_signals end",
        # An empty list carries no new "where they compete with us" info.
        "operates_in_countries": "operates_in_countries = case when excluded.operates_in_countries = '[]'::jsonb "
                                 "then competitors.operates_in_countries else excluded.operates_in_countries end",
        # Same rule: a discovery pass that knows no alternate names must not
        # wipe the ones a human typed in to make this competitor matchable.
        "aliases": "aliases = case when excluded.aliases = '[]'::jsonb "
                   "then competitors.aliases else excluded.aliases end",
    }
    assignments = ", ".join(
        assignments_by_field.get(
            field,
            f"{field} = coalesce(excluded.{field}, competitors.{field})"
            if field in KEEP_IF_ABSENT
            else f"{field} = excluded.{field}",
        )
        for field in fields
    )
    conflict = "(project_id, domain) where domain is not null" if domain else "(project_id, lower(name)) where domain is null"

    row = db.fetch_one(
        f"""
        insert into competitors (project_id, {', '.join(fields)})
        values (%s, {', '.join(['%s'] * len(fields))})
        on conflict {conflict} do update set {assignments}
        returning {COMPETITOR_COLUMNS}
        """,
        (int(project_id), *[payload[field] for field in fields]),
    )
    if row:
        _persist_competitor_embedding(row)
    return row


class CompetitorEditError(ValueError):
    """An edit that can't be saved; `str(error)` is the code the route returns
    (`competitor_name_required`, `country_invalid`, `competitor_duplicate`)."""


def _website_url(value) -> str | None:
    website = str(value or "").strip()
    if website and not website.lower().startswith(("http://", "https://")):
        website = f"https://{website}"
    return website or None


def update_competitor(competitor_id: int, values: dict) -> dict | None:
    """Edit one competitor in place, by id - only the fields `values` names
    (name, website, description, country, aliases, operates_in_countries).

    upsert_competitor() can't do this: it finds the row by domain (or name when
    there is none), so a rename or a new website through it inserts a second
    competitor instead. A change that would collide with another competitor of
    the same study (same domain, or same name when neither has one) is refused
    with `competitor_duplicate` rather than merged. Returns None when the
    competitor doesn't exist."""
    current = get_competitor(competitor_id)
    if not current:
        return None
    values = values or {}
    sets: dict = {}
    if "name" in values:
        name = str(values.get("name") or "").strip()
        if not name:
            raise CompetitorEditError("competitor_name_required")
        sets["name"] = name
    if "website" in values:
        website = _website_url(values.get("website"))
        sets["website"] = website
        sets["domain"] = (_domain(website) or None) if website else None
    if "description" in values:
        sets["description"] = str(values.get("description") or "").strip() or None
    if "country" in values:
        raw_country = str(values.get("country") or "").strip().upper()
        if raw_country and raw_country not in COUNTRIES:
            raise CompetitorEditError("country_invalid")
        sets["country"] = raw_country or None
    if "aliases" in values:
        sets["aliases"] = Jsonb(clean_aliases(values.get("aliases")))
    if "operates_in_countries" in values:
        sets["operates_in_countries"] = Jsonb(validate_countries(values.get("operates_in_countries")))
    if not sets:
        return current

    name = sets.get("name", current["name"])
    domain = sets["domain"] if "domain" in sets else current.get("domain")
    clash = db.fetch_one(
        """
        select id from competitors
        where project_id = %s and id <> %s
          and ((%s::text is not null and domain = %s)
               or (%s::text is null and domain is null and lower(name) = lower(%s)))
        limit 1
        """,
        (int(current["project_id"]), int(competitor_id), domain, domain, domain, name),
    )
    if clash:
        raise CompetitorEditError("competitor_duplicate")

    fields = list(sets)
    row = db.fetch_one(
        f"""
        update competitors set {', '.join(f'{field} = %s' for field in fields)}, updated_at = now()
        where id = %s
        returning {COMPETITOR_COLUMNS}
        """,
        (*[sets[field] for field in fields], int(competitor_id)),
    )
    if row and {"name", "description", "aliases"} & set(fields):
        _persist_competitor_embedding(row)
    return row


def _persist_competitor_embedding(competitor: dict) -> None:
    """Keep the competitor's identity embedding (name + aliases + description)
    in step with every create/update, so semantic-similarity matching in
    competitor_analysis.py always has something current to compare articles
    against - not just the literal-name gate. Best-effort: an unavailable
    embedding model must not block saving the competitor itself.
    """
    text = build_competitor_embedding_text(competitor)
    if not text:
        return
    embedding = get_embedding(text)
    if not embedding:
        return
    db.execute(
        """
        update competitors
           set embedding_json = %s, embedding_model = %s,
               embedding_source = %s, embedded_at = %s
         where id = %s
        """,
        (
            Jsonb(embedding.get("embedding_json") or []),
            embedding.get("embedding_model"),
            embedding.get("embedding_source"),
            embedding.get("embedded_at"),
            int(competitor["id"]),
        ),
    )


def set_competitor_status(competitor_id: int, status: str) -> dict | None:
    if status not in {"suggested", "tracked", "ignored"}:
        return None
    return db.fetch_one(
        f"update competitors set status = %s where id = %s returning {COMPETITOR_COLUMNS}",
        (status, int(competitor_id)),
    )


def delete_competitor(competitor_id: int) -> bool:
    # Accounts cascade with the competitor; the project links they made
    # would not, so release them first.
    for account in db.fetch_all(
        f"select {ACCOUNT_COLUMNS} from competitor_accounts where competitor_id = %s and source_id is not null",
        (int(competitor_id),),
    ) or []:
        unlink_account_source(account)
    db.execute("delete from competitors where id = %s", (int(competitor_id),))
    return True


def rerank_competitors(project_id: int) -> None:
    """Renumber `size_rank` to be dense and gap-free, largest tier first."""
    tier_order = "case size_tier when 'enterprise' then 0 when 'mid_market' then 1 " \
                 "when 'smb' then 2 when 'startup' then 3 else 4 end"
    db.execute(
        f"""
        with ordered as (
            select id, row_number() over (
                order by {tier_order}, size_rank nulls last, lower(name)
            ) as rank
            from competitors
            where project_id = %s
        )
        update competitors c set size_rank = ordered.rank
        from ordered where ordered.id = c.id and
              (c.size_rank is distinct from ordered.rank)
        """,
        (int(project_id),),
    )


def competitor_overview(project_id: int) -> list[dict]:
    """Competitors with their account and finding counts, for the workspace list."""
    return db.fetch_all(
        f"""
        select {_prefixed(COMPETITOR_COLUMNS, 'c')},
               coalesce(acc.total, 0)::int      as account_count,
               coalesce(acc.valid, 0)::int      as valid_account_count,
               coalesce(acc.pending, 0)::int    as pending_account_count,
               coalesce(fin.total, 0)::int      as finding_count,
               coalesce(fin.high, 0)::int       as high_impact_count,
               fin.latest_generated_at
        from competitors c
        left join (
            select competitor_id,
                   count(*) as total,
                   count(*) filter (where validation_status = 'valid') as valid,
                   count(*) filter (where validation_status = 'pending') as pending
            from competitor_accounts group by competitor_id
        ) acc on acc.competitor_id = c.id
        left join (
            select competitor_id,
                   count(*) as total,
                   count(*) filter (where impact_level = 'high') as high,
                   max(generated_at) as latest_generated_at
            from competitor_findings group by competitor_id
        ) fin on fin.competitor_id = c.id
        where c.project_id = %s
        order by c.size_rank nulls last, lower(c.name)
        """,
        (int(project_id),),
    )


# --------------------------------------------------------------------------- #
# Accounts (phase 05) - a competitor's channels, and the bridge into
# collection sources.
# --------------------------------------------------------------------------- #
ACCOUNT_COLUMNS = """
    id, competitor_id, platform, handle, url, confidence,
    validation_status, validation_reason, source_id, owns_project_link, created_at, updated_at
"""

ACCOUNT_STATUSES = ("pending", "valid", "rejected")

# An account platform onto the `sources.source_type` vocabulary
# (services/collection/source_types.SOURCE_TYPES), so the collector needs no
# competitor-specific code. The first block is the source-type vocabulary
# itself (manual entry uses it); the rest are discovery's own labels: an X
# account is a `username` source, a site feed/blog is `rss`, the company's
# homepage and newsroom (`news`/`website`) and review pages are `web`, and a
# platform with no dedicated collector (YouTube, a legacy generic `social`)
# is a plain `web` page.
PLATFORM_SOURCE_TYPE = {
    "web": "web",
    "rss": "rss",
    "hashtag": "hashtag",
    "keyword": "keyword",
    "username": "username",
    "tweet": "tweet",
    "reddit": "reddit",
    "telegram": "telegram",
    "linkedin": "linkedin",
    "threads": "threads",
    "facebook": "facebook",
    "instagram": "instagram",
    "x": "username",
    "website": "web",
    "blog": "rss",
    "news": "web",
    "youtube": "web",
    "social": "web",
}
# Platforms whose value is a term (a handle, a tag, a search phrase) rather
# than a URL, so the handle field is read first.
TERM_PLATFORMS = {"hashtag", "keyword", "username"}
_HANDLE_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}")


def resolve_account_url(platform: str, url: str | None, handle: str | None, kind: str | None = None) -> str | None:
    """The canonical URL to store for an account, or None when the input can't
    be one. Normalized by the collection source rules
    (source_types.normalize_source) - the same URL a source created from it
    gets, so an account and its source always agree. No network call."""
    from services.collection import source_types

    platform = str(platform or "").strip().lower()
    source_type = PLATFORM_SOURCE_TYPE.get(platform)
    if not source_type:
        return None
    url = str(url or "").strip()
    handle = str(handle or "").strip()
    raw = (handle or url) if platform in TERM_PLATFORMS else (url or handle)
    if source_type in ("web", "rss"):
        if raw and not raw.lower().startswith(("http://", "https://")):
            raw = f"https://{raw}"
        host = urlparse(raw).netloc.lower()
        if not host or "." not in host:
            return None
    elif platform not in TERM_PLATFORMS and not raw.lower().startswith(("http://", "https://")):
        # A bare handle: the source rules would quietly strip spaces and
        # punctuation, turning a typo into somebody else's account.
        if not _HANDLE_RE.fullmatch(raw.lstrip("@")):
            return None
    try:
        normalized, _resolved_type = source_types.normalize_source(source_type, raw, handle or None, kind)
    except ValueError:
        return None
    return normalized or None


def get_account(account_id: int) -> dict | None:
    return db.fetch_one(f"select {ACCOUNT_COLUMNS} from competitor_accounts where id = %s", (int(account_id),))


def list_accounts(competitor_id: int) -> list[dict]:
    return db.fetch_all(
        f"""
        select {ACCOUNT_COLUMNS} from competitor_accounts
        where competitor_id = %s
        order by (validation_status = 'valid') desc, confidence desc nulls last, platform, id
        """,
        (int(competitor_id),),
    )


def list_accounts_for_project(project_id: int) -> list[dict]:
    return db.fetch_all(
        f"""
        select {_prefixed(ACCOUNT_COLUMNS, 'a')}, c.name as competitor_name
        from competitor_accounts a
        join competitors c on c.id = a.competitor_id
        where c.project_id = %s
        order by c.size_rank nulls last, a.platform, a.id
        """,
        (int(project_id),),
    )


def upsert_account(competitor_id: int, values: dict, *, link_sources: bool = True,
                   created_by: int | None = None) -> dict | None:
    """Create or update one account, keyed on (competitor, platform, url).

    A human decision (valid or rejected) is never reset back to pending by a
    later automated pass finding the same URL. An account that is `valid`
    after the write is linked as a source when `link_sources` (the caller may
    create and link sources); otherwise it waits, unlinked, until someone who
    may is validating it."""
    platform = str(values.get("platform") or "").strip().lower()
    handle_input = str(values.get("handle") or "").strip().lstrip("@")
    kind = str(values.get("kind") or "").strip().lower() or None
    url = resolve_account_url(platform, values.get("url"), handle_input, kind)
    if not url or not platform:
        return None
    status = str(values.get("validation_status") or "pending").strip().lower()
    if status not in ACCOUNT_STATUSES:
        status = "pending"
    try:
        confidence = values.get("confidence")
        confidence = None if confidence is None else max(0.0, min(float(confidence), 1.0))
    except (TypeError, ValueError):
        confidence = None

    row = db.fetch_one(
        f"""
        insert into competitor_accounts
            (competitor_id, platform, handle, url, confidence, validation_status, validation_reason)
        values (%s, %s, %s, %s, %s, %s, %s)
        on conflict (competitor_id, platform, lower(url)) do update set
            handle = coalesce(excluded.handle, competitor_accounts.handle),
            confidence = coalesce(excluded.confidence, competitor_accounts.confidence),
            validation_status = case when competitor_accounts.validation_status <> 'pending'
                                     then competitor_accounts.validation_status
                                     else excluded.validation_status end,
            validation_reason = case when competitor_accounts.validation_status <> 'pending'
                                     then competitor_accounts.validation_reason
                                     else excluded.validation_reason end
        returning {ACCOUNT_COLUMNS}
        """,
        (int(competitor_id), platform, handle_input or None, url, confidence, status,
         str(values.get("validation_reason") or "").strip() or None),
    )
    if not row:
        return None
    if link_sources and row["validation_status"] == "valid" and not row.get("source_id"):
        link_account_as_source(row, created_by=created_by)
        row = get_account(row["id"]) or row
    return row


def set_account_validation(account_id: int, status: str, reason: str = "", *,
                           created_by: int | None = None) -> dict | None:
    """Validate or reject an account. Validating links it in as a collection
    source of the study's project; rejecting removes the link it made."""
    if status not in ACCOUNT_STATUSES:
        return None
    row = db.fetch_one(
        f"""
        update competitor_accounts set validation_status = %s, validation_reason = %s
        where id = %s returning {ACCOUNT_COLUMNS}
        """,
        (status, str(reason or "").strip() or None, int(account_id)),
    )
    if not row:
        return None
    if status == "valid":
        link_account_as_source(row, created_by=created_by)
    else:
        unlink_account_source(row)
    return get_account(account_id)


class AccountEditError(ValueError):
    """An account edit that can't be saved; `str(error)` is the route's code
    (`account_platform_invalid`, `account_url_invalid`, `account_duplicate`)."""


def update_account(account_id: int, values: dict, *, link_sources: bool = True,
                   created_by: int | None = None) -> dict | None:
    """Edit one account in place: its platform and its URL or handle.

    `url` and `handle` are alternatives, as on the add form: naming one clears
    the other, naming neither keeps both. The URL is resolved exactly as on
    add (resolve_account_url), so an account and its source still agree. The
    validation status is kept. When the platform or URL changes, the old
    source link is removed first (only what this account made, as on reject),
    and a valid account is then linked under its new URL (`link_sources`, as
    upsert_account). A change that would duplicate another account of the same
    competitor is refused. Returns None when the account doesn't exist."""
    current = get_account(account_id)
    if not current:
        return None
    values = values or {}
    platform = str(values.get("platform") or current["platform"] or "").strip().lower()
    if platform not in PLATFORM_SOURCE_TYPE:
        raise AccountEditError("account_platform_invalid")
    if "url" in values or "handle" in values:
        url_input = values.get("url")
        handle = str(values.get("handle") or "").strip().lstrip("@") or None
    else:
        url_input = current["url"]
        handle = current.get("handle")
    kind = str(values.get("kind") or "").strip().lower() or None
    url = resolve_account_url(platform, url_input, handle, kind)
    if not url:
        raise AccountEditError("account_url_invalid")

    target_changed = platform != current["platform"] or url.lower() != str(current["url"] or "").lower()
    if target_changed:
        clash = db.fetch_one(
            """
            select id from competitor_accounts
            where competitor_id = %s and platform = %s and lower(url) = lower(%s) and id <> %s
            limit 1
            """,
            (int(current["competitor_id"]), platform, url, int(account_id)),
        )
        if clash:
            raise AccountEditError("account_duplicate")
        unlink_account_source(current)

    row = db.fetch_one(
        f"""
        update competitor_accounts set platform = %s, handle = %s, url = %s
        where id = %s returning {ACCOUNT_COLUMNS}
        """,
        (platform, handle, url, int(account_id)),
    )
    if not row:
        return None
    if target_changed and link_sources and row["validation_status"] == "valid":
        link_account_as_source(row, created_by=created_by)
    return get_account(account_id)


def delete_account(account_id: int) -> bool:
    row = get_account(account_id)
    if not row:
        return False
    unlink_account_source(row)
    db.execute("delete from competitor_accounts where id = %s", (int(account_id),))
    return True


def _account_project(account: dict) -> dict | None:
    return db.fetch_one(
        "select id, project_id, name, status from competitors where id = %s", (int(account["competitor_id"]),)
    )


def _source_payload(account: dict, competitor: dict) -> dict:
    platform = str(account.get("platform") or "web").lower()
    handle = str(account.get("handle") or "").strip()
    name = handle if platform in ("keyword", "hashtag") and handle else f"{competitor['name']} - {platform}"
    return {
        "url": account["url"],
        "name": name[:200],
        "source_type": PLATFORM_SOURCE_TYPE.get(platform, "web"),
        "enabled": True,
        "settings": {"competitor_account": True},
    }


def link_account_as_source(account: dict, *, created_by: int | None = None) -> int | None:
    """Link a valid account to its study's project as a collection source.

    The source is found by its normalized URL and reused untouched when it
    exists - another project may collect it under its own name/type/enabled
    state - and created through sources_store (type validation and URL
    normalization included) when it doesn't. Only the study's own project is
    linked, and only for a tracked competitor (tracking one later links its
    valid accounts through sync_project_sources). Returns the source id, or
    None when nothing was linked."""
    from services.collection import source_types, sources_store

    competitor = _account_project(account)
    if not competitor or competitor.get("status") != "tracked":
        return None
    payload = _source_payload(account, competitor)
    try:
        prepared = source_types.prepare(payload)
    except ValueError:
        logger.warning("competitor account %s has no valid source URL", account.get("id"))
        return None
    existing = db.fetch_one("select id from sources where url = %s", (prepared["url"],))
    if existing:
        source_id = int(existing["id"])
    else:
        try:
            source_id = int(sources_store.create_source(payload, created_by=created_by)["id"])
        except Exception:  # a concurrent validation created the same URL first
            existing = db.fetch_one("select id from sources where url = %s", (prepared["url"],))
            if not existing:
                logger.warning("could not create a source for competitor account %s", account.get("id"),
                               exc_info=True)
                return None
            source_id = int(existing["id"])
    created_link = sources_store.link_source(int(competitor["project_id"]), source_id)
    # A link another valid account of this project already owns stays its own.
    db.execute(
        """
        update competitor_accounts set source_id = %s,
               owns_project_link = case when source_id = %s then owns_project_link or %s else %s end
        where id = %s
        """,
        (source_id, source_id, created_link, created_link, int(account["id"])),
    )
    return source_id


def unlink_account_source(account: dict) -> None:
    """Detach an account from its source. The project link is removed only when
    this account created it and no other valid account of the same project
    still uses that source (ownership moves to that account instead); the
    `sources` row itself is never deleted - another project may collect it."""
    from services.collection import sources_store

    source_id = account.get("source_id")
    if not source_id:
        return
    competitor = _account_project(account)
    if competitor and account.get("owns_project_link"):
        heir = db.fetch_one(
            """
            select a.id from competitor_accounts a join competitors c on c.id = a.competitor_id
            where c.project_id = %s and a.source_id = %s and a.id <> %s and a.validation_status = 'valid'
            order by a.id limit 1
            """,
            (int(competitor["project_id"]), int(source_id), int(account["id"])),
        )
        if heir:
            db.execute("update competitor_accounts set owns_project_link = true where id = %s", (int(heir["id"]),))
        else:
            sources_store.unlink_source(int(competitor["project_id"]), int(source_id))
    db.execute(
        "update competitor_accounts set source_id = null, owns_project_link = false where id = %s",
        (int(account["id"]),),
    )


def sync_project_sources(project_id: int, *, link: bool = True, created_by: int | None = None) -> dict:
    """Make the project's links match its tracked competitors' valid accounts:
    link every valid account of a tracked competitor (only with `link` - the
    caller may create/link sources), unlink every account of one that isn't
    tracked (or isn't valid). Returns counts."""
    accounts = db.fetch_all(
        f"""
        select {_prefixed(ACCOUNT_COLUMNS, 'a')}, c.status as competitor_status
        from competitor_accounts a
        join competitors c on c.id = a.competitor_id
        where c.project_id = %s
        """,
        (int(project_id),),
    )
    linked = unlinked = 0
    for account in accounts:
        wanted = account["validation_status"] == "valid" and account["competitor_status"] == "tracked"
        if wanted and link and not account["source_id"]:
            if link_account_as_source(account, created_by=created_by):
                linked += 1
        elif not wanted and account["source_id"]:
            unlink_account_source(account)
            unlinked += 1
    return {"linked": linked, "unlinked": unlinked}


# Owned-account platforms whose `empty` outcome means the handle is wrong or
# dead, as opposed to a keyword or review page that can legitimately come
# back empty for a quiet week.
OWNED_ACCOUNT_PLATFORMS = ("x", "linkedin", "threads", "facebook", "instagram")


def disable_failing_accounts(project_id: int, runs: int | None = None) -> int:
    """Reject valid owned accounts whose last `runs` collection runs of this
    project all came back `empty` for their source: the fetch worked and found
    nothing (collector/crawl.source_outcome). `failed`, `skipped` (a provider
    not configured) and network-blocked outcomes say nothing about the account
    and never count. The account stays visible with the reason, a person can
    re-validate it, and a later discovery pass never resets it. Returns how
    many were switched off."""
    import config

    runs = int(config.COMPETITOR_ACCOUNT_DISABLE_AFTER_EMPTY_RUNS if runs is None else runs)
    if runs <= 0:
        return 0
    rows = db.fetch_all(
        """
        select ca.id
        from competitor_accounts ca
        join competitors c on c.id = ca.competitor_id
        where c.project_id = %s and c.status = 'tracked'
          and ca.validation_status = 'valid' and ca.source_id is not null
          and ca.platform = any(%s)
          and (
              select count(*) from (
                  select rs.status, rs.network_blocked
                  from collection_run_sources rs
                  join collection_runs r on r.id = rs.run_id
                  where r.project_id = %s and rs.source_id = ca.source_id
                    and r.status <> 'cancelled' and rs.status <> 'pending'
                  order by r.created_at desc
                  limit %s
              ) recent
              where recent.status = 'empty' and not recent.network_blocked
          ) = %s
        """,
        (int(project_id), list(OWNED_ACCOUNT_PLATFORMS), int(project_id), runs, runs),
    )
    for row in rows:
        set_account_validation(
            row["id"], "rejected",
            f"Switched off automatically: nothing collected in the last {runs} runs.",
        )
    return len(rows)


# --------------------------------------------------------------------------- #
# Studies - a competitor-mode project. Not "competitors" itself, but competitor_api.py's
# only other table access, so it lives here rather than in the route module.
# --------------------------------------------------------------------------- #
STUDY_COLUMNS = "id, name, mode, status, last_run_at, last_run_status"


def get_study(project_id: int) -> dict | None:
    return db.fetch_one(
        f"select {STUDY_COLUMNS} from projects where id = %s",
        (int(project_id),),
    )


def list_studies(visible_project_ids=None) -> list[dict]:
    """Competitor-mode projects with enough summary to render the index.

    `visible_project_ids=None` returns every study (admin/full_access view);
    otherwise only the given ids are returned, matching
    projects_store.list_projects()'s scoping for non-admin users."""
    where_sql = "where p.mode = 'competitor'"
    params: tuple = ()
    if visible_project_ids is not None:
        ids = [int(i) for i in visible_project_ids if i is not None]
        if not ids:
            return []
        where_sql += " and p.id = any(%s)"
        params = (ids,)
    return db.fetch_all(
        f"""
        with latest_findings as (
            -- One row per competitor's *current* card, not per generation
            -- event: generate_finding() always inserts (never updates), so
            -- re-running analysis on the same competitor leaves its older
            -- findings in place as history rather than superseding them in
            -- place. Counting competitor_findings directly counted every
            -- one of those, so the number grew on every re-run even with
            -- the competitor set unchanged, and didn't match the study's
            -- own findings grid - which shows one card per competitor, the
            -- newest, excluding rejected ones.
            select distinct on (competitor_id)
                   project_id, competitor_id, impact_level, generated_at
            from competitor_findings
            where validation_status != 'rejected'
            order by competitor_id, generated_at desc
        )
        select p.id, p.name, p.status, p.mode, p.created_at, p.updated_at,
               p.last_run_at, p.last_run_status,
               bp.name as business_name, bp.website as business_website,
               bp.market, bp.industry,
               coalesce(c.tracked, 0)::int   as tracked_competitors,
               coalesce(c.suggested, 0)::int as suggested_competitors,
               coalesce(f.total, 0)::int     as finding_count,
               coalesce(f.high, 0)::int      as high_impact_count,
               f.latest_generated_at
        from projects p
        left join business_profiles bp on bp.project_id = p.id
        left join (
            select project_id,
                   count(*) filter (where status = 'tracked')   as tracked,
                   count(*) filter (where status = 'suggested') as suggested
            from competitors group by project_id
        ) c on c.project_id = p.id
        left join (
            select project_id, count(*) as total,
                   count(*) filter (where impact_level = 'high') as high,
                   max(generated_at) as latest_generated_at
            from latest_findings group by project_id
        ) f on f.project_id = p.id
        {where_sql}
        order by p.created_at desc
        """,
        params,
    )


def create_study(name: str, status: str, description: str | None) -> dict | None:
    return db.fetch_one(
        """
        insert into projects (name, mode, status, description)
        values (%s, 'competitor', %s, %s)
        returning id, name, mode, status, created_at
        """,
        (name, status, description),
    )


def update_study(project_id: int, name: str, status: str, description: str | None) -> dict | None:
    return db.fetch_one(
        """
        update projects
           set name = %s, status = %s, description = %s, updated_at = now()
         where id = %s and mode = 'competitor'
        returning id, name, mode, status, description, created_at, updated_at
        """,
        (name, status, description, int(project_id)),
    )
