"""Turn stored competitor evidence into decision-grade analysis cards.

Two stages, and the first one matters more than the second.

**Validation (`validate_competitor_articles`).** Reports here are read as input to
business decisions — what to build, what to price, where to move. So an article is
only allowed to inform a finding if it survives explicit gates, each of which
records *why* a row was dropped:

  - it passes the existing `content_guard` (no consent interstitials, no search pages)
  - it is not evergreen site furniture — a Contact Us or Careers page names the
    company in its own nav on every one, so presence alone can't tell it apart
    from news about the company
  - it has enough body text to say anything
  - **the competitor is actually named in it, prominently** — this is the gate
    that matters. A competitor's own domain publishes plenty that is about
    nobody in particular, and keyword-adjacent articles routinely mention a
    whole market. Without this, a report attributes the industry's news to one
    company. Prominence rather than presence, because a company named once in
    paragraph nine of a twenty-company roundup is not what that piece is about.
    When no name appears at all, a semantic fallback (`_semantic_match`)
    compares the article's existing embedding against the competitor's own
    (name + aliases + description) — a high-bar cosine floor, since this is
    the one gate with no literal evidence behind it.
  - it is not a near-duplicate of a story already counted, using `story_id` from
    migration 0003, so a press release carried by twenty outlets is one move and
    not twenty

Rejections are stored rather than discarded, because a silently dropped article
and a silently included irrelevant one are both ways a report ends up misleading,
and the user needs to be able to inspect both.

**Generation (`generate_findings`).** For each competitor, the surviving evidence
becomes one card answering exactly three questions: what they're up to, how it
affects us, and what we should do. Counts on the card come from SQL, never from
the model, and every card carries the evidence rows behind it.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from psycopg.types.json import Jsonb

import config
import db
from content_guard import is_blocked_article
from embeddings import build_project_embedding_text, cosine_similarity
from llm_client import LLMError, chat_completion
from prompt_loader import load_prompt
from services.competitors import analysis_runs_store
from services.competitors import business_profile_store
from services.competitors.idea_extraction import extract_frequent_ideas_for_documents
from services.articles.relevance_screening import screen_project_articles
from services.pipeline.pipeline_runs import update_pipeline_run, upsert_pipeline_run_document_stats
from services.projects.projects_store import get_project
from services.common.stored_messages import encode, exception_message, message as stored_message

logger = logging.getLogger(__name__)

PROMPT_VERSION = "competitor-analysis-2026-07-27"

MIN_BODY_CHARS = 400
# Uploaded-document candidates are LLM-split excerpts, often a paragraph or two
# by nature (see document_article_extraction_system_prompt.txt) - holding them
# to the full-article floor above (which still applies to anything brought in
# by a JSONL import) would reject good evidence as "too short" simply for being
# short-form, which is what it's supposed to be.
MIN_DOCUMENT_BODY_CHARS = 80
DOCUMENT_URL_PREFIX = "document://"
# Roughly 16 * MAX_TEXT_PER_EVIDENCE of prompt, so evidence costs about 7k
# tokens per competitor per run - double what 8 cost. The cap binds only where
# a competitor is covered often (a large company, or a long window); where
# coverage is thin the card simply uses what exists and the extra ceiling costs
# nothing. The three constants below are shares of this number and must move
# with it, or widening quietly rebalances the card.
MAX_EVIDENCE_PER_CARD = 16
MAX_TEXT_PER_EVIDENCE = 1800
DEFAULT_PERIOD_DAYS = 30

# How many of MAX_EVIDENCE_PER_CARD are held for the competitor's own site.
# What a company publishes about itself and what the press publishes about it
# are different kinds of evidence, and on pure recency the first can crowd out
# the second entirely - a shop that adds ten product pages in a week fills
# every slot. Reserving a share means each card sees both, and an unused
# reservation is given back rather than wasted. Kept at the same ~37% share it
# had at 8 slots: held flat while the total doubled, own-site coverage would
# have quietly fallen to under a fifth of the card.
OWN_SITE_SLOTS = 6

# Ceiling on how many slots one outlet can take, so a card is not the same
# publisher's angle rewritten a dozen times. Own-site rows are exempt: they are
# all one domain by definition, and OWN_SITE_SLOTS already bounds them.
# Deliberately not doubled with the total - at 6 a single outlet could take
# most of the ten third-party slots, which is the concentration this exists to
# prevent - but not left at 3 either, which would have made it a far tighter
# constraint than it was and underfill cards in markets with few outlets.
MAX_EVIDENCE_PER_DOMAIN = 4

# Recency is weighed against prominence rather than overriding it: at one
# half-life old, a headline mention still outranks a fresh passing one. Without
# this the ordering was pure date, and match_score - which validation computes
# for exactly this purpose - went unused.
RECENCY_HALF_LIFE_DAYS = 21

# Output budget for one card, sized from what the normalizers below actually
# allow rather than guessed. Six actions of 400 + 500 characters is ~1.4k
# tokens on its own; with whats_up, impact, confidence_reason and the headline
# a maximal card is ~2k tokens of *visible* output - so the previous 1600 could
# not fit one even before the evidence budget doubled, and a reasoning model
# spends part of this allowance before writing anything at all (a live run
# returned an empty response at 1600 and a truncated one at 3200).
#
# Generous on purpose: max_tokens is a ceiling, not a charge - unused budget
# costs nothing, while an exhausted one costs the whole card. A response cut
# off by the limit is chopped mid-JSON and therefore unusable, so the card is
# dropped entirely and the run reports a provider error.
ANALYSIS_MAX_TOKENS = 8000

# Bound on rows pulled before ranking. Far above a normal period's validated
# set; it exists so an all-time run on a large study can't load everything.
EVIDENCE_CANDIDATE_POOL = 200

# Below this, the competitor is mentioned but the piece is not about them.
# See _mention_profile for what the tiers mean; 0.35 admits a body-only mention
# that is either repeated or up front, and drops a lone late one.
MIN_MENTION_SCORE = 0.35

# Cosine-similarity floor for the semantic fallback (see _semantic_match
# below), only ever consulted when no alias was found in the text at all. A
# literal name is unambiguous evidence; a vector is not, so this only exists to
# catch what the text gate structurally cannot - a competitor referred to
# without its name (a rebrand, a translation, "the chain next door") - and is
# deliberately set high rather than tuned for recall. Both sides are the same
# normalized sentence-transformer space (config.EMBEDDING_MODEL) already used
# for article/project attribution, where unrelated passages typically land
# well below 0.3 and a shared-topic-but-different-company pair still commonly
# clears 0.5 - 0.6; a stricter floor is the deliberate trade against a report
# that quietly attributes someone else's coverage to this competitor. See
# config.COMPETITOR_SEMANTIC_MATCH_THRESHOLD.

IMPACT_LEVELS = {"high", "medium", "low"}

ANALYSIS_SYSTEM_PROMPT = load_prompt("competitor_analysis_system_prompt.txt")


def _strip_fences(text: str) -> str:
    text = str(text or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1] if "\n" in text else text
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


# Nav labels a discovery pass can come back with as a company name. As a
# plain-text matcher a word like this fires on any article that happens to
# contain it: the live data had a competitor named "Stories" matching "Fact
# Check: Photos Show..." at full title prominence, i.e. a fabricated signal
# carrying a confident score. A name that is only a common word cannot be
# matched on text alone, so it is not used as an alias at all.
_GENERIC_ALIASES = {
    "about", "blog", "brand", "brands", "cart", "collection", "collections",
    "contact", "event", "events", "gallery", "help", "home", "media", "menu",
    "menus", "news", "press", "product", "products", "service", "services",
    "shop", "stories", "story", "support", "team", "work",
}


def _aliases(competitor: dict) -> list[str]:
    """Names to look for in article text: the company name, its bare domain,
    and any alternate names recorded on the competitor.

    Derived names that are just a common word are dropped - see
    _GENERIC_ALIASES. A competitor left with none of them matches nothing,
    which is the intended outcome: no card at all beats a card built from every
    article containing the word "news".

    Names from `aliases` are exempt from that filter. They exist because a
    person stated that this string identifies this company - which is exactly
    the evidence the generic-word list stands in for when guessing. It is also
    how a company whose name *is* an ordinary word becomes analyzable again,
    and how one written differently in another language or script gets matched
    at all.
    """
    names = []
    name = str(competitor.get("name") or "").strip()
    if name:
        names.append(name)
        # "Acme Inc." also appears as plain "Acme".
        bare = re.sub(r"\b(inc|llc|ltd|limited|corp|corporation|gmbh|plc|sa|ag|co)\b\.?", "", name, flags=re.I)
        bare = bare.replace(",", " ").strip()
        if bare and bare.casefold() != name.casefold() and len(bare) >= 3:
            names.append(bare)
    domain = str(competitor.get("domain") or "").strip()
    if domain:
        label = domain.split(".")[0]
        if len(label) >= 3 and label.casefold() not in {n.casefold() for n in names}:
            names.append(label)

    resolved = [name for name in names if name.casefold() not in _GENERIC_ALIASES]

    known = {name.casefold() for name in resolved}
    for alias in competitor.get("aliases") or []:
        alias = str(alias or "").strip()
        if len(alias) >= 3 and alias.casefold() not in known:
            known.add(alias.casefold())
            resolved.append(alias)
    return resolved


def _mentions(text: str, aliases: list[str]) -> str | None:
    """Return the alias found in the text, or None. Whole-word match only.

    Substring matching would let "Ford" match "Bradford"; at report-grade stakes
    that is the difference between a real signal and a fabricated one.
    """
    haystack = str(text or "")
    for alias in aliases:
        if re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", haystack, re.IGNORECASE):
            return alias
    return None


# Evergreen furniture on a company's own site. Every one of these names the
# company in its nav and footer, so the mention gate passes them on presence
# alone, and an undated page is dated by when it entered the system - so a
# Contact Us page looks freshly published and never ages out of the window.
# Only reachable via imported articles now (a document candidate has no URL
# path to read), but an import of a crawler's export carries exactly these.
_BOILERPLATE_PATH_RE = re.compile(
    r"/(contact|about|about-us|careers?|jobs|work-with-us|team|locations?|stores?|"
    r"store-locator|find-us|franchise|faq|help|support|terms|privacy|policy|policies|"
    r"shipping|returns?|refunds?|cart|checkout|account|login|sign-?in|register|"
    r"wishlist|sitemap)(/|$|\?)",
    re.I,
)
_BOILERPLATE_TITLE_RE = re.compile(
    r"^\s*(contact|about|careers?|jobs|work with us|our team|locations?|stores?|"
    r"find us|franchise|faq|frequently asked|terms|privacy|shipping|returns?|"
    r"my account|shopping cart|checkout|log ?in|sign ?in|register|wishlist)\b",
    re.I,
)


def _is_boilerplate_page(url: str, title: str) -> bool:
    path = urlparse(str(url or "")).path
    return bool(_BOILERPLATE_PATH_RE.search(path) or _BOILERPLATE_TITLE_RE.search(str(title or "")))


# A single item in a shop. Not rejected - what a competitor sells is real
# competitive information, and a new product genuinely is a move. But a catalog
# is inexhaustible and each entry names the company in its own title, so on
# prominence alone every slot goes to "Branded Mug Green Color" while an
# announcement further down the list never gets read. Ranked below other
# evidence rather than filtered out, so the card still sees the shop when the
# shop is all there is.
_PRODUCT_PATH_RE = re.compile(
    r"/(products?|collections?|shop|store|item|catalogue|catalog|sku|p)/[^/]+",
    re.I,
)
PRODUCT_PAGE_RANK_FACTOR = 0.4


def _is_product_page(url: str) -> bool:
    return bool(_PRODUCT_PATH_RE.search(urlparse(str(url or "")).path))


def _mention_profile(title: str, summary: str, body: str, aliases: list[str]) -> tuple[str | None, float]:
    """Which alias the article names, and how central it is to the piece.

    Prominence, not presence. A competitor in the headline is what the article
    is about. A competitor named once, late, in a twenty-company market roundup
    is not — and handing that to the model as evidence of "what they're doing"
    is how a card ends up describing a move that never happened.

    The score is stored as `competitor_articles.match_score`, which until now
    was always a hardcoded 1.0 and therefore carried no information at all.
    """
    for field, score in ((title, 1.0), (summary, 0.7)):
        alias = _mentions(field, aliases)
        if alias:
            return alias, score

    alias = _mentions(body, aliases)
    if not alias:
        return None, 0.0

    hits = [match.start() for match in re.finditer(
        rf"(?<!\w){re.escape(alias)}(?!\w)", body, re.IGNORECASE
    )]
    # Repeated, or introduced up front: the piece keeps coming back to them.
    leads = bool(hits) and hits[0] < max(1, len(body)) * 0.25
    return alias, 0.45 if (len(hits) >= 3 or leads) else 0.2


def _effective_date(article: dict) -> datetime | None:
    """The date to judge an article's recency by.

    published_at is authoritative when it exists: an imported article carries
    the real publish timestamp its export recorded. An article split out of an
    uploaded document has none - the document says whatever it says about when
    things happened, and nothing reliable maps that onto a per-article date.

    Failing that, prefer when the body last *changed* over when the row was
    first written. That matters for imported pages that get re-imported: an
    upsert keys on url and leaves created_at alone, so dating by first-seen
    meant a page that changed today still looked as old as its first import and
    stayed outside the window forever.
    """
    return (
        article.get("published_at")
        or article.get("content_changed_at")
        or article.get("created_at")
    )


def _candidate_articles(project_id: int, pipeline_run_id: str | None = None,
                        document_ids: list[int] | None = None,
                        include_collected: bool = False) -> list[dict]:
    """Project articles that could plausibly concern a competitor.

    Scoped to a specific set of uploaded documents when `document_ids` is
    given - the run-analysis dialog's document scope, joined through
    `competitor_document_articles` rather than trusting every article ever
    linked to the project, so a document that hasn't been chosen for this run
    contributes nothing even if it has approved articles.

    Otherwise scoped to one pipeline run when `pipeline_run_id` is given -
    the (now-legacy) "Pipeline run" choice, mirroring the same filter Reports
    offers over `articles.pipeline_run_id`.

    `include_collected` adds the study's eligible collected articles
    (services/competitors/evidence_scope.py) to the document pool - same
    article ids, never copies - deduplicated against the document rows.
    """
    if include_collected:
        from services.competitors import evidence_scope

        pool = _candidate_articles(project_id, document_ids=document_ids) if document_ids else []
        seen = {int(row["id"]) for row in pool}
        for row in evidence_scope.collected_candidates(project_id):
            if int(row["id"]) not in seen:
                seen.add(int(row["id"]))
                pool.append(row)
        return pool
    if document_ids:
        # distinct: the same article can be approved more than once under a
        # document (re-extraction, a document re-uploaded under a new id with
        # overlapping content) - competitor_document_articles has one row per
        # approval, not per distinct article, so a plain join here would hand
        # the same article to the mention-validation loop below once per
        # approval row and double (or worse) count it as evidence.
        return db.fetch_all(
            """
            select distinct a.id, a.url, a.source, a.source_url, a.title, a.summary, a.text,
                   a.published_at, a.published_precision, a.created_at,
                   a.content_changed_at, a.story_id,
                   a.sentiment, a.article_category, a.embedding_json
            from articles a
            join competitor_document_articles cda on cda.article_id = a.id
            where cda.project_id = %s and cda.status = 'approved'
              and cda.document_id = any(%s)
            order by a.created_at desc
            """,
            (int(project_id), [int(d) for d in document_ids]),
        )
    clause = "and a.pipeline_run_id = %s" if pipeline_run_id else ""
    params = (int(project_id), str(pipeline_run_id)) if pipeline_run_id else (int(project_id),)
    return db.fetch_all(
        f"""
        select a.id, a.url, a.source, a.source_url, a.title, a.summary, a.text,
               a.published_at, a.published_precision, a.created_at,
               a.content_changed_at, a.story_id,
               a.sentiment, a.article_category, a.embedding_json
        from articles a
        join article_projects ap on ap.article_id = a.id
        where ap.project_id = %s {clause}
        order by a.created_at desc
        """,
        params,
    )


def _document_article_ids(project_id: int, document_ids: list[int]) -> dict[int, set[int]]:
    """Distinct approved article ids per document, for reconciling the
    per-document pipeline_run_documents breakdown with which of those
    articles actually ended up kept as evidence (see run_analysis_job)."""
    if not document_ids:
        return {}
    rows = db.fetch_all(
        """
        select distinct document_id, article_id
        from competitor_document_articles
        where project_id = %s and status = 'approved' and document_id = any(%s)
        """,
        (int(project_id), [int(d) for d in document_ids]),
    )
    mapping: dict[int, set[int]] = {}
    for row in rows:
        mapping.setdefault(int(row["document_id"]), set()).add(int(row["article_id"]))
    return mapping


def _competitor_embedding_map(competitors: list[dict]) -> dict[int, list[float]]:
    """Each competitor's identity vector (name + aliases + description), keyed
    by id - fetched fresh rather than trusted from the `competitors` list
    passed in, since callers select via COMPETITOR_COLUMNS, which does not
    carry embeddings (they're an internal matching detail, not workspace API
    surface).

    Also backfills on the fly: a competitor saved before this column existed
    has an empty vector forever unless something re-saves it, so a competitor
    that otherwise never gets edited would stay permanently unmatchable by
    this signal. Computed once here and persisted, so only the very first run
    after this feature shipped pays for it.
    """
    from services.competitors.competitors_store import _persist_competitor_embedding

    ids = [int(c["id"]) for c in competitors]
    if not ids:
        return {}

    rows = db.fetch_all(
        "select id, embedding_json from competitors where id = any(%s)",
        (ids,),
    )
    vectors = {int(row["id"]): (row.get("embedding_json") or []) for row in rows}

    by_id = {int(c["id"]): c for c in competitors}
    for competitor_id, vector in list(vectors.items()):
        if vector:
            continue
        competitor = by_id.get(competitor_id)
        if competitor is None:
            continue
        _persist_competitor_embedding(competitor)
        refreshed = db.fetch_one(
            "select embedding_json from competitors where id = %s", (competitor_id,)
        )
        vectors[competitor_id] = (refreshed or {}).get("embedding_json") or []

    return {competitor_id: vector for competitor_id, vector in vectors.items() if vector}


def _semantic_match(article_vector, competitor_vector) -> float | None:
    """Cosine similarity if it clears config.COMPETITOR_SEMANTIC_MATCH_THRESHOLD, else None."""
    if not article_vector or not competitor_vector:
        return None
    similarity = cosine_similarity(article_vector, competitor_vector)
    return similarity if similarity >= config.COMPETITOR_SEMANTIC_MATCH_THRESHOLD else None


def validate_competitor_articles(project_id: int, competitors: list[dict],
                                 period_days: int = DEFAULT_PERIOD_DAYS,
                                 pipeline_run_id: str | None = None,
                                 document_ids: list[int] | None = None, log=None,
                                 profile: dict | None = None,
                                 analysis_run_id: int | None = None,
                                 include_collected: bool = False) -> dict:
    """Attribute articles to competitors, recording accept/reject reasons.

    Returns per-competitor counts plus an aggregate rejection breakdown, so the
    workspace can show what was filtered and why instead of a bare total.

    `document_ids` scopes evidence to a specific set of uploaded documents -
    the run-analysis dialog's scope choice - and, like `pipeline_run_id`,
    means `period_days` is ignored entirely rather than applied on top, since
    the document set is already a fixed, bounded pool. `document_ids` takes
    precedence when both would otherwise apply.

    `profile` (the study's business profile) and `analysis_run_id` (the
    persisted competitor-analysis run this call is part of) together gate a
    first, project-scope pass before the per-competitor mention check below:
    services.articles.relevance_screening.screen_project_articles asks
    whether each candidate is even relevant to what this study tracks at all,
    independent of which competitor it might name. Falls back to the study's
    generic project fields (name/description/keywords - the same text an
    opinion-monitor project screens against) when there is no business
    profile yet, since most studies in practice never fill that wizard in and
    "no profile" would otherwise mean screening silently never runs. Skipped
    entirely only when there is no scope text at all (a bare, undescribed
    study) or this isn't tied to a persisted run (e.g. a non-UI caller).
    """
    log = log or (lambda *_args, **_kwargs: None)
    articles = _candidate_articles(project_id, pipeline_run_id, document_ids, include_collected)

    screening = None
    scope_text = (business_profile_store.build_scope_text(profile)
                  or build_project_embedding_text(get_project(project_id) or {}))
    if scope_text and analysis_run_id and articles:
        screening = screen_project_articles(
            project_id, str(analysis_run_id),
            article_ids=[int(a["id"]) for a in articles],
            scope_text=scope_text,
        )
        included_ids = set(screening["included_ids"])
        # Publish the screening outcome as soon as it exists, not only when the
        # whole run ends: the run detail page shows its relevance section from
        # these counters, and the (slow) per-competitor stage that follows
        # would otherwise leave it blank for the entire run.
        update_pipeline_run(
            str(analysis_run_id),
            articles_selected=len(articles),
            articles_screened=screening.get("screened") or 0,
            articles_included=screening.get("included") or 0,
            articles_excluded=screening.get("excluded") or 0,
            articles_needs_review=screening.get("needs_review") or 0,
            screening_mode=screening.get("mode"),
        )
        kept = [a for a in articles if int(a["id"]) in included_ids]
        # Count distinct articles: `articles` can hold one row per document an
        # article appears in, so subtracting row counts reports duplicates as
        # "excluded as not relevant".
        excluded_count = len({int(a["id"]) for a in articles} - included_ids)
        articles = kept
        if excluded_count:
            log(f"Excluded {excluded_count} article(s) as not relevant to this study's scope.",
                "excluded_irrelevant", {"count": excluded_count})

    since = None
    if not pipeline_run_id and not document_ids and not include_collected:
        since = datetime.now(timezone.utc) - timedelta(days=period_days) if period_days else None
        if since is not None:
            articles = [a for a in articles if (_effective_date(a) or since) >= since]
    # `window` in the log params is a code, not the English phrase, so the
    # dashboard can word "from the selected documents" in the UI's language.
    if document_ids:
        window = f"the selected document{'' if len(document_ids) == 1 else 's'}"
        window_params = {"window": "documents", "documents": len(document_ids)}
        if include_collected:
            window += " and collected articles"
            window_params["collected"] = True
    elif include_collected:
        window = "collected articles"
        window_params = {"window": "collected"}
    elif pipeline_run_id:
        window = "the selected pipeline run"
        window_params = {"window": "pipeline_run"}
    elif period_days:
        window = f"the last {period_days} days"
        window_params = {"window": "days", "days": period_days}
    else:
        window = "all time"
        window_params = {"window": "all_time"}
    log(f"Checking {len(articles)} article(s) from {window} against each competitor...",
        "checking_articles", {"count": len(articles), **window_params})

    alias_map = {int(c["id"]): _aliases(c) for c in competitors}
    embedding_map = _competitor_embedding_map(competitors)
    per_competitor: dict[int, dict] = {
        int(c["id"]): {"valid": 0, "rejected": 0, "stories": set()} for c in competitors
    }
    rejection_reasons: dict[str, int] = {}
    rows: list[tuple] = []

    for article in articles:
        body = str(article.get("text") or "")
        title = str(article.get("title") or "")
        summary = str(article.get("summary") or "")
        article_vector = article.get("embedding_json")

        blocked = is_blocked_article(article.get("url"), title)
        # Uploaded-document candidates are LLM-split excerpts, not crawled
        # pages: they have no URL path to read and are short-form by design
        # (see MIN_DOCUMENT_BODY_CHARS above), so both the site-furniture and
        # the prominence gates would reject them for being what they are.
        is_document = str(article.get("url") or "").startswith(DOCUMENT_URL_PREFIX)
        boilerplate = not is_document and _is_boilerplate_page(article.get("url"), title)
        too_short = len(body) < (MIN_DOCUMENT_BODY_CHARS if is_document else MIN_BODY_CHARS)

        for competitor_id, aliases in alias_map.items():
            matched, score = _mention_profile(title, summary, body, aliases) if aliases else (None, 0.0)
            similarity = None
            if matched is None:
                # No literal name anywhere in the piece - fall back to whether
                # it's about the same thing in substance. Only consulted when
                # the text gate found nothing, so a real name match is never
                # second-guessed by a vector.
                similarity = _semantic_match(article_vector, embedding_map.get(competitor_id))
                if similarity is not None:
                    matched, score = f"semantic:{similarity:.2f}", similarity
            if matched is None:
                continue  # not about this competitor at all: not a rejection, just unrelated

            reason = None
            if blocked:
                reason = "blocked_page"
            elif boilerplate:
                reason = "boilerplate_page"
            elif too_short:
                reason = "body_too_short"
            elif score < MIN_MENTION_SCORE and not is_document and similarity is None:
                reason = "passing_mention"
            else:
                story_id = article.get("story_id")
                if story_id is not None and story_id in per_competitor[competitor_id]["stories"]:
                    reason = "duplicate_story"

            if reason:
                per_competitor[competitor_id]["rejected"] += 1
                rejection_reasons[reason] = rejection_reasons.get(reason, 0) + 1
                rows.append((competitor_id, int(article["id"]), matched, score, "rejected", reason))
                continue

            if article.get("story_id") is not None:
                per_competitor[competitor_id]["stories"].add(article["story_id"])
            per_competitor[competitor_id]["valid"] += 1
            match_reason = matched if similarity is not None else f"mentions:{matched}"
            rows.append((competitor_id, int(article["id"]), match_reason, score, "valid", None))

    # Everything this run did *not* visit has to go, or the table stops
    # describing the period the card claims. Only in-window articles are
    # scanned above, and nothing here ever deleted, so a row written by an
    # earlier run against a longer window survived untouched and kept counting:
    # `_counts_for` has no date bound, so article_count grew monotonically for
    # the life of the study, and a 30-day card could report the numbers - and
    # serve the evidence - of a 365-day one. Rejections are pruned on the same
    # rule, so the audit trail stays consistent with the counts rather than
    # explaining filtering the card never did.
    with db.transaction() as cur:
        cur.execute(
            """
            delete from competitor_articles
             where competitor_id = any(%s)
               and not (article_id = any(%s))
            """,
            (list(alias_map.keys()), [int(article["id"]) for article in articles]),
        )
        if rows:
            cur.executemany(
                """
                insert into competitor_articles
                    (competitor_id, article_id, match_reason, match_score,
                     validation_status, rejected_reason)
                values (%s, %s, %s, %s, %s, %s)
                on conflict (competitor_id, article_id) do update set
                    match_reason = excluded.match_reason,
                    match_score = excluded.match_score,
                    validation_status = excluded.validation_status,
                    rejected_reason = excluded.rejected_reason
                """,
                rows,
            )

    # Deduplicated by article, not summed per-competitor: one article valid
    # for several competitors is still one analyzed article, and this number
    # is reported upstream as `articles_analyzed` against `articles_selected`
    # (a per-article count), so it must never exceed it.
    kept_article_ids = {row[1] for row in rows if row[4] == "valid"}
    kept = len(kept_article_ids)
    log(f"Kept {kept} article(s) as evidence.", "kept_evidence", {"count": kept})
    if rejection_reasons:
        ordered_reasons = sorted(rejection_reasons.items(), key=lambda item: -item[1])
        log("Filtered out: " + ", ".join(
            f"{count} {reason.replace('_', ' ')}" for reason, count in ordered_reasons
        ) + ".", "filtered_out", {"reasons": [{"reason": reason, "count": count}
                                              for reason, count in ordered_reasons]})
    for competitor in competitors:
        stats = per_competitor[int(competitor["id"])]
        if not stats["valid"]:
            log(f"{competitor.get('name')}: nothing usable found.",
                "nothing_usable", {"name": competitor.get("name")})

    return {
        "scanned": len(articles),
        "linked": len(rows),
        "kept": kept,
        "kept_article_ids": sorted(kept_article_ids),
        "per_competitor": {
            competitor_id: {
                "valid": stats["valid"],
                "rejected": stats["rejected"],
                "stories": len(stats["stories"]),
            }
            for competitor_id, stats in per_competitor.items()
        },
        "rejection_reasons": rejection_reasons,
        "period_days": None if (pipeline_run_id or document_ids or include_collected) else period_days,
        "include_collected": bool(include_collected),
        "pipeline_run_id": pipeline_run_id,
        "document_ids": document_ids,
        "screening": screening,
    }


def _evidence_candidates(competitor_id: int) -> list[dict]:
    """Every validated row for one competitor, one per story, newest first.

    Two orderings, and they have to be separate. `distinct on` forces its own
    expression to lead the `order by`, so the inner query can only rank rows
    *within* a story group - that is what picks the newest member of each. The
    result set then comes back ordered by story id, which is an identity
    sequence (migration 0003), i.e. oldest group first. Taking the top rows of
    that would hand the model the stalest stories it has and ask it what
    changed. The outer query re-sorts the deduplicated rows by date.
    """
    return db.fetch_all(
        """
        select * from (
            select distinct on (coalesce(a.story_id, -a.id))
                   a.id, a.url, a.source, a.source_url, a.title, a.summary, a.text,
                   a.published_at, a.created_at, a.story_id,
                   ca.match_reason, ca.match_score
            from competitor_articles ca
            join articles a on a.id = ca.article_id
            where ca.competitor_id = %s and ca.validation_status = 'valid'
            order by coalesce(a.story_id, -a.id),
                     coalesce(a.published_at, a.created_at) desc
        ) newest_per_story
        order by coalesce(published_at, created_at) desc
        limit %s
        """,
        (int(competitor_id), EVIDENCE_CANDIDATE_POOL),
    )


def _host_of(*values) -> str:
    """First parseable hostname among the given values, without `www.`."""
    for value in values:
        text = str(value or "").strip().lower()
        if not text:
            continue
        host = urlparse(text if "://" in text else f"https://{text}").netloc.removeprefix("www.")
        if host:
            return host
    return ""


def _competitor_hosts(competitor: dict) -> set[str]:
    hosts = {_host_of(competitor.get("domain")), _host_of(competitor.get("website"))}
    return {host for host in hosts if host}


def _aware(value):
    """DB timestamps are timestamptz, but a row assembled elsewhere may carry a
    naive datetime - treat those as UTC rather than raising on comparison."""
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _evidence_date(row: dict):
    return _aware(row.get("published_at")) or _aware(row.get("created_at"))


def _evidence_rank(row: dict, now: datetime) -> float:
    """How much this row deserves one of the card's few slots.

    Prominence decayed by age: a headline mention stays ahead of a fresh
    passing one for about a half-life, after which recency takes over.
    """
    score = float(row.get("match_score") or 0.0)
    when = _evidence_date(row)
    age_days = max(0.0, (now - when).total_seconds() / 86400) if when else 365.0
    rank = score * (0.5 ** (age_days / RECENCY_HALF_LIFE_DAYS))
    if _is_product_page(row.get("url")):
        rank *= PRODUCT_PAGE_RANK_FACTOR
    return rank


def _select_evidence(candidates: list[dict], competitor: dict,
                     limit: int | None = None) -> list[dict]:
    """Choose the rows the model actually reads.

    Ranked by prominence-and-recency rather than date alone, with the
    competitor's own site held to a reserved share and no single outlet
    allowed to dominate the rest. Selection is done here rather than in SQL
    because "one bucket lends its unused slots to the other" is not something
    a single query expresses readably.
    """
    # Resolved here rather than as a default argument: a default binds the
    # constant's value at import, so the card width could not be overridden per
    # call or adjusted at runtime, and a test that set it was silently ignored.
    limit = MAX_EVIDENCE_PER_CARD if limit is None else limit

    now = datetime.now(timezone.utc)
    own_hosts = _competitor_hosts(competitor)
    for row in candidates:
        host = _host_of(row.get("url"), row.get("source_url"), row.get("source"))
        row["_host"] = host
        row["_own_site"] = any(host == known or host.endswith(f".{known}") for known in own_hosts)
        row["_rank"] = _evidence_rank(row, now)

    own = sorted((r for r in candidates if r["_own_site"]), key=lambda r: -r["_rank"])
    third_party = sorted((r for r in candidates if not r["_own_site"]), key=lambda r: -r["_rank"])

    picked: list[dict] = []
    per_domain: Counter = Counter()

    chosen_ids: set = set()

    def take(pool, budget):
        taken = 0
        for row in pool:
            if taken >= budget or len(picked) >= limit:
                break
            if row["id"] in chosen_ids:
                continue
            # The cap is a property of the row, not of the pass - applying it
            # only on the first pass let the backfill hand every leftover slot
            # straight back to the loudest outlet. Own-site rows are exempt
            # because they are all one domain and OWN_SITE_SLOTS bounds them.
            if not row["_own_site"] and per_domain[row["_host"]] >= MAX_EVIDENCE_PER_DOMAIN:
                continue
            picked.append(row)
            chosen_ids.add(row["id"])
            per_domain[row["_host"]] += 1
            taken += 1

    take(third_party, limit - OWN_SITE_SLOTS)
    take(own, OWN_SITE_SLOTS)
    # Whatever either side left unclaimed goes to the best of the rest, so a
    # competitor with no press coverage still fills the card from its own site
    # (and vice versa) instead of handing the model a half-empty prompt. A card
    # can still come back short of `limit`: running out of distinct outlets is
    # a better outcome than eight rewrites of one.
    take(sorted(third_party + own, key=lambda r: -r["_rank"]), limit)

    picked.sort(key=lambda r: _evidence_date(r) or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True)
    return picked


def _evidence_for(competitor: dict, limit: int | None = None) -> list[dict]:
    return _select_evidence(_evidence_candidates(int(competitor["id"])), competitor, limit)


def _counts_for(competitor_id: int) -> dict:
    row = db.fetch_one(
        """
        select count(*)::int as articles,
               count(distinct coalesce(a.story_id, -a.id))::int as stories
        from competitor_articles ca
        join articles a on a.id = ca.article_id
        where ca.competitor_id = %s and ca.validation_status = 'valid'
        """,
        (int(competitor_id),),
    )
    return {"articles": int((row or {}).get("articles") or 0),
            "stories": int((row or {}).get("stories") or 0)}


def _normalize_actions(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    actions = []
    for item in value[:6]:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "").strip()
        if not action:
            continue
        effort = str(item.get("effort") or "medium").strip().lower()
        urgency = str(item.get("urgency") or "this_quarter").strip().lower()
        actions.append({
            "action": action[:400],
            "rationale": str(item.get("rationale") or "").strip()[:500],
            "effort": effort if effort in {"low", "medium", "high"} else "medium",
            "urgency": urgency if urgency in {"now", "this_quarter", "watch"} else "this_quarter",
        })
    return actions


def _format_evidence(rows: list[dict]) -> str:
    blocks = []
    for index, row in enumerate(rows, start=1):
        when = row.get("published_at") or row.get("created_at")
        date_label = when.strftime("%Y-%m-%d") if hasattr(when, "strftime") else "undated"
        body = (row.get("summary") or row.get("text") or "")[:MAX_TEXT_PER_EVIDENCE]
        # Marked because it changes what the row is worth: a company announcing
        # something on its own site is not corroboration, and the model is
        # asked to weigh exactly that when it explains its confidence.
        origin = " (the competitor's own site)" if row.get("_own_site") else ""
        blocks.append(
            f"[{index}] {date_label} | {row.get('source') or 'unknown source'}{origin}\n"
            f"    {row.get('title') or '(untitled)'}\n"
            f"    {body}"
        )
    return "\n\n".join(blocks)


def generate_finding(business_profile: dict, competitor: dict, period_days: int = DEFAULT_PERIOD_DAYS,
                     period_start: datetime | None = None, period_end: datetime | None = None,
                     pipeline_run_id: str | None = None, analysis_run_id: int | None = None) -> dict | None:
    """Build one analysis card for one competitor, or None when evidence is absent.

    `period_start`/`period_end`, when given, override the `period_days`-derived
    window stamped on the card - used when evidence was scoped to one pipeline
    run instead, so the card reports that run's actual start/finish rather than
    an arbitrary day count that was never applied. `pipeline_run_id` is stamped
    alongside so the reports list can later filter to "cards from this run".
    `analysis_run_id` is the (separate, persisted) competitor-analysis run that
    produced this card, stamped the same way so the reports toolbar can filter
    by it.
    """
    from services.competitors.business_profile_store import profile_context

    evidence = _evidence_for(competitor)
    if not evidence:
        return None

    counts = _counts_for(int(competitor["id"]))
    now = datetime.now(timezone.utc)
    if period_end is None:
        period_end = now
    if period_start is None:
        period_start = now - timedelta(days=period_days) if period_days else None

    user_prompt = (
        f"OUR BUSINESS:\n{profile_context(business_profile) or '(no profile on file)'}\n\n"
        f"COMPETITOR: {competitor.get('name')}\n"
        f"  website: {competitor.get('website') or 'unknown'}\n"
        f"  size: {competitor.get('size_tier') or 'unknown'}\n"
        f"  description: {competitor.get('description') or '(none)'}\n\n"
        f"EVIDENCE ({len(evidence)} distinct stories):\n{_format_evidence(evidence)}"
    )

    # LLMError (bad key, insufficient balance, rate limit, provider outage...) is
    # deliberately NOT caught here - it means the call never produced a usable
    # answer at all, which is a different situation from "no evidence" and must
    # not be reported as a silent skip. It propagates to generate_findings,
    # which surfaces it as a real error instead of a false "0 reports" success.
    raw = chat_completion(
        messages=[
            {"role": "system", "content": ANALYSIS_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.2,
        max_tokens=ANALYSIS_MAX_TOKENS,
        timeout=config.COMPETITOR_FINDING_TIMEOUT_SECONDS,
        # The card is parsed as JSON below and dropped entirely when that
        # fails, which the user sees as the indistinguishable "Analysis could
        # not be generated". Asking the provider to enforce the shape is free -
        # both api_styles support it (see llm_client._build_body).
        json_mode=True,
        model=config.COMPETITOR_LLM_CHAT_MODEL,
        api_key=config.COMPETITOR_LLM_API_KEY,
        base_url=config.COMPETITOR_LLM_CHAT_BASE_URL,
        api_style=config.COMPETITOR_LLM_API_STYLE,
        reasoning_effort=config.COMPETITOR_LLM_REASONING_EFFORT,
        api_key_env_name=config.COMPETITOR_LLM_API_KEY_ENV_NAME,
    )
    try:
        parsed = json.loads(_strip_fences(raw))
    except (json.JSONDecodeError, ValueError) as exc:
        logger.warning("Finding generation returned unparsable output for %s: %s", competitor.get("name"), exc)
        return None

    if not isinstance(parsed, dict):
        return None

    whats_up = str(parsed.get("whats_up") or "").strip()
    impact = str(parsed.get("impact") or "").strip()
    if not whats_up or not impact:
        return None

    impact_level = str(parsed.get("impact_level") or "medium").strip().lower()
    if impact_level not in IMPACT_LEVELS:
        impact_level = "medium"

    try:
        raw_confidence = parsed.get("confidence")
        confidence = max(0.0, min(float(raw_confidence), 1.0)) if raw_confidence is not None else None
    except (TypeError, ValueError):
        confidence = None

    # Left null rather than defaulted to a placeholder: a card whose model
    # didn't explain its score should show no explanation, not a fabricated
    # one. Pre-migration findings read the same way.
    confidence_reason = str(parsed.get("confidence_reason") or "").strip()[:500] or None

    signals = [str(s).strip().lower() for s in (parsed.get("signals") or []) if str(s).strip()][:8]

    from services.competitors import evidence_scope

    context = evidence_scope.citation_context(int(competitor["project_id"]), [row["id"] for row in evidence])
    evidence_payload = [
        {
            **(lambda c: {
                "origin": c.get("origin"),
                "scope": c.get("scope"),
                "review": c.get("review"),
                "origin_key": c.get("origin_key"),
            })(context.get(int(row["id"]), {})),
            "article_id": row["id"],
            "url": row.get("url"),
            "title": row.get("title"),
            "source": row.get("source"),
            "published_at": (row.get("published_at") or row.get("created_at")).isoformat()
            if (row.get("published_at") or row.get("created_at")) else None,
            "excerpt": (row.get("summary") or row.get("text") or "")[:400],
        }
        for row in evidence
    ]

    return db.fetch_one(
        """
        insert into competitor_findings (
            project_id, competitor_id, period_start, period_end, headline,
            whats_up, impact, impact_level, actions, signals, evidence,
            confidence, confidence_reason, article_count, story_count,
            validation_status, analysis_model, prompt_version, generated_at,
            pipeline_run_id, analysis_run_id, independent_origins
        )
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        returning id, project_id, competitor_id, period_start, period_end, headline,
                  whats_up, impact, impact_level, actions, signals, evidence,
                  confidence, confidence_reason, article_count, story_count,
                  validation_status, validation_notes, analysis_model,
                  prompt_version, generated_at, pipeline_run_id, analysis_run_id,
                  independent_origins
        """,
        (
            int(competitor["project_id"]),
            int(competitor["id"]),
            period_start,
            period_end,
            str(parsed.get("headline") or f"{competitor.get('name')} activity").strip()[:200],
            whats_up,
            impact,
            impact_level,
            Jsonb(_normalize_actions(parsed.get("actions"))),
            Jsonb(signals),
            Jsonb(evidence_payload),
            confidence,
            confidence_reason,
            counts["articles"],
            counts["stories"],
            "pending",
            config.COMPETITOR_LLM_CHAT_MODEL,
            PROMPT_VERSION,
            now,
            pipeline_run_id,
            int(analysis_run_id) if analysis_run_id is not None else None,
            evidence_scope.independent_origin_count(context),
        ),
    )


class AnalysisCancelled(Exception):
    """Raised at a checkpoint when the user has stopped the run."""


def generate_findings(project_id: int, period_days: int = DEFAULT_PERIOD_DAYS,
                      pipeline_run_id: str | None = None,
                      document_ids: list[int] | None = None,
                      analysis_run_id: int | None = None, log=None,
                      should_cancel=None, include_collected: bool = False) -> dict:
    """Validate evidence then produce one card per tracked competitor.

    `log` receives one human-readable progress line per step. It exists because
    this runs as a background job the user watches (see run_analysis_job) and
    the interesting part - which competitor is being analyzed, what evidence
    survived, what came back - is otherwise invisible until the whole thing
    finishes. Defaults to a no-op so the CLI/seed path can call this unchanged.

    `document_ids` scopes evidence to a specific set of uploaded documents -
    the run-analysis dialog's scope choice. `pipeline_run_id` scopes it to one
    (legacy, sentiment-pipeline) analysis run instead - see
    validate_competitor_articles for how the two interact. Either way, each
    card stamps that scope's actual start/finish as its period instead of a
    `period_days`-derived window that was never applied. `analysis_run_id` is
    the persisted competitor-analysis run this call is part of, stamped on
    every card it produces so the reports toolbar can filter by it.
    """
    from services.competitors.business_profile_store import get_profile
    from services.competitors.competitors_store import list_competitors

    log = log or (lambda *_args, **_kwargs: None)

    def _checkpoint() -> None:
        if should_cancel is not None and should_cancel():
            raise AnalysisCancelled()

    profile = get_profile(project_id)
    competitors = list_competitors(project_id, status="tracked")
    if not competitors:
        return {"generated": 0, "skipped": 0, "validation": None,
                "error": "No tracked competitors. Track at least one to analyze.",
                "error_message": stored_message("no_tracked_competitors")}

    log(f"Analyzing {len(competitors)} tracked competitor{'' if len(competitors) == 1 else 's'}.",
        "analyzing_competitors", {"count": len(competitors)})
    validation = validate_competitor_articles(project_id, competitors, period_days,
                                              pipeline_run_id, document_ids, log=log,
                                              profile=profile, analysis_run_id=analysis_run_id,
                                              include_collected=include_collected)
    _checkpoint()

    period_start = period_end = None
    if document_ids or include_collected:
        period_days = None  # not a time window - the document set already fixes the evidence pool
    elif pipeline_run_id:
        from services.pipeline.pipeline_runs import get_pipeline_run

        run = get_pipeline_run(pipeline_run_id)
        if run:
            period_start = run.get("started_at")
            period_end = run.get("finished_at") or run.get("started_at")

    generated = 0
    skipped: list[dict] = []
    llm_errors: list[LLMError] = []

    def _analyze(competitor: dict) -> tuple[dict, dict | None, LLMError | None]:
        """One competitor's card. Returns the error rather than raising it so a
        single provider failure doesn't cancel the rest of the pool."""
        _checkpoint()  # a stop lands before this competitor's LLM call, not mid-call
        name = competitor.get("name")
        stats = validation["per_competitor"].get(int(competitor["id"]), {})
        stories = stats.get("stories") or 0
        # Validation already reported the ones with nothing to read; claiming to
        # write a report from zero stories would just be noise contradicting it.
        if stories:
            log(f"{name}: writing a report from {stories} stor{'y' if stories == 1 else 'ies'}...",
                "writing_report", {"name": name, "count": stories})
        try:
            finding = generate_finding(profile, competitor, period_days, period_start, period_end,
                                       pipeline_run_id, analysis_run_id)
        except LLMError as exc:
            log(f"{name}: failed - {exc.user_message}",
                "competitor_failed", {"name": name, "error_code": exc.code})
            return competitor, None, exc
        if finding:
            log(f"{name}: {finding.get('impact_level')} impact - {finding.get('headline')}",
                "finding_generated", {"name": name, "impact": finding.get("impact_level"),
                                      "headline": finding.get("headline")})
        return competitor, finding, None

    # Independent LLM calls that were being awaited one at a time on a request
    # the user is sitting in front of. `map` keeps the results in competitor
    # order, so `skipped` stays deterministic. DB writes are left to the main
    # thread below; the reads inside generate_finding each open their own
    # connection (db.connect), which is why this is safe to thread at all.
    # Progress lines are appended from the worker threads, hence the lock in
    # JobRegistry.append_log - they interleave, which is the point: the user
    # sees several competitors in flight rather than a stalled single line.
    # config.COMPETITOR_ANALYSIS_CONCURRENCY is kept modest rather than
    # unbounded for the same reason config.ANALYSIS_CONCURRENCY is: the
    # ceiling is the provider's, and this shares an account with article
    # enrichment and Copilot chat.
    with ThreadPoolExecutor(max_workers=min(config.COMPETITOR_ANALYSIS_CONCURRENCY, len(competitors))) as pool:
        results = list(pool.map(_analyze, competitors))
    _checkpoint()

    for competitor, finding, error in results:
        if error is not None:
            logger.warning("Finding generation failed for %s: %s", competitor.get("name"), error.detail or error)
            llm_errors.append(error)
            continue
        if finding:
            generated += 1
            db.execute(
                "update competitors set last_analyzed_at = now() where id = %s",
                (int(competitor["id"]),),
            )
        else:
            stats = validation["per_competitor"].get(int(competitor["id"]), {})
            if not stats.get("valid"):
                if not _aliases(competitor):
                    # Distinguishable from "nothing was published": nothing could
                    # have been matched by name, and the fix is to give the
                    # competitor a real name/domain, not to widen the period.
                    # Checked only once semantic matching has also come up
                    # empty (stats["valid"] would be nonzero otherwise), since
                    # that fallback doesn't depend on aliases at all.
                    reason_code = "generic_name"
                    reason = "Name is too generic to identify in article text. Add a website or a more specific name."
                else:
                    reason_code = "no_evidence"
                    reason = "No validated evidence in this period."
            else:
                reason_code = "not_generated"
                reason = "Analysis could not be generated."
            log(f"{competitor['name']}: skipped - {reason}",
                "competitor_skipped", {"name": competitor["name"], "reason_code": reason_code})
            skipped.append({
                "competitor_id": competitor["id"],
                "name": competitor["name"],
                "reason": reason,
                "reason_code": reason_code,
            })

    # An LLM/provider failure (bad key, insufficient balance, rate limit,
    # outage...) is never reported as a plain "0 reports generated" success -
    # that reads as "nothing needed reporting" when the real story is the AI
    # provider call itself failed. Surface it as an error even if some
    # competitors did get findings, so the caller doesn't miss it.
    error = None
    error_code = None
    error_message = None
    if llm_errors:
        first = llm_errors[0]
        affected = len(llm_errors)
        error_code = first.code
        error = (
            f"{first.user_message} ({affected} of {len(competitors)} "
            f"competitor{'s' if len(competitors) != 1 else ''} could not be analyzed "
            f"- provider error: {first.code})"
        )
        # What a run stores and the dashboard words in the reader's language.
        error_message = stored_message(
            "competitor_llm_failed", {"failed": affected, "total": len(competitors)},
            cause=stored_message(first.code),
        )

    log(f"Done. Generated {generated} report{'' if generated == 1 else 's'}"
        + (f", skipped {len(skipped)}." if skipped else "."),
        "done", {"generated": generated, "skipped": len(skipped)})

    return {
        "generated": generated,
        "skipped": skipped,
        "validation": validation,
        "error": error,
        "error_code": error_code,
        "error_message": error_message,
    }


def _regenerate_idea_comparisons(project_id: int) -> None:
    """Refresh cross-source idea comparisons after a competitor analysis run -
    the mirror of pipeline._regenerate_idea_comparisons for opinion-monitor
    runs, now that extract_frequent_ideas_for_documents gives competitor
    studies something for idea_clusters to hold. Best-effort: a failure here
    (e.g. the LLM provider being down) must not turn an otherwise-successful
    analysis run into a failed one."""
    from services.articles.idea_comparisons import generate_idea_comparisons

    try:
        generate_idea_comparisons(project_id)
    except Exception:
        logger.exception("competitor analysis run for project %s: idea comparison regeneration failed", project_id)


# --------------------------------------------------------------------------- #
# Background job
# --------------------------------------------------------------------------- #
# Analysis is one LLM call per tracked competitor. Against a local model that
# is minutes, not seconds, and it was being awaited inline in the POST handler -
# the user stared at a spinner with no idea which competitor it was on or
# whether it had hung. It runs as a FastAPI BackgroundTask against a
# persisted run (see analysis_runs_store) instead, streaming progress lines
# the UI polls for.
def run_analysis_job(run_id: int, project_id: int, scope: str,
                     document_ids: list[int] | None = None,
                     include_collected: bool = False) -> None:
    """Resolve the scope to a concrete document set, then validate the stored
    evidence and write one card per competitor.

    Every failure path ends as a `failed` run carrying a readable message
    rather than an exception nobody sees: this executes after the response has
    already been sent, so raising here would only reach the server log.

    Mirrors status/counters into pipeline_runs (same id, created by
    competitor_api.analyze()) alongside each analysis_runs_store call, so this
    run's progress shows up on the main Analysis Runs dashboard too.
    """
    log = analysis_runs_store.logger(run_id)
    if analysis_runs_store.is_cancelled(run_id):
        _finish_cancelled(run_id, log)
        return
    analysis_runs_store.mark_running(run_id)
    update_pipeline_run(str(run_id), status="running", stage="analyze",
                        message=encode(stored_message("run_analyzing_competitors")))

    def should_cancel() -> bool:
        return analysis_runs_store.is_cancelled(run_id)

    try:
        resolved = analysis_runs_store.resolve_scope(project_id, scope, document_ids)
        collected = 0
        if include_collected:
            from services.competitors import evidence_scope

            collected = evidence_scope.collected_count(project_id)
            log(f"Scope: {collected} collected article{'' if collected == 1 else 's'}.",
                "scope_collected", {"count": collected})
        if not resolved and not collected:
            code, message = (
                ("scope_empty_selected", "No documents matched this selection.")
                if scope == "selected"
                else ("scope_empty_pending", "Every document has already been analyzed by a previous run.")
                if scope == "pending"
                else ("scope_empty", "No documents with approved articles to analyze.")
            )
            log(message, code)
            stored = encode(stored_message(code))
            analysis_runs_store.mark_failed(run_id, stored)
            update_pipeline_run(str(run_id), status="failed", stage="error", error=stored)
            return

        if resolved:
            log(f"Scope: {len(resolved)} document{'' if len(resolved) == 1 else 's'}.",
                "scope_documents", {"count": len(resolved)})
        resolved_set = set(resolved)
        upsert_pipeline_run_document_stats(str(run_id), {
            doc["original_filename"] or f"Document {doc['id']}": {
                "document_id": doc["id"],
                "selected": doc["approved_article_count"],
                "analyzed": 0,
                "failed": 0,
            }
            for doc in analysis_runs_store.documents_with_scope(project_id)
            if int(doc["id"]) in resolved_set
        })
        if should_cancel():
            raise AnalysisCancelled()
        if resolved:
            extract_frequent_ideas_for_documents(project_id, resolved, log=log)
        if should_cancel():
            raise AnalysisCancelled()
        result = generate_findings(project_id, document_ids=resolved or None, analysis_run_id=run_id, log=log,
                                   should_cancel=should_cancel, include_collected=bool(collected))

        # A provider failure is a failed run, not a run that generated zero
        # reports - same distinction generate_findings itself draws.
        if result.get("error"):
            stored = encode(result.get("error_message")
                            or stored_message("error_detail", {"detail": result["error"]}))
            if analysis_runs_store.mark_failed(
                run_id, stored, result.get("generated") or 0,
                result.get("skipped"), result.get("validation"),
            ) is None:
                raise AnalysisCancelled()
            update_pipeline_run(str(run_id), status="failed", stage="error", error=stored)
            return

        # Coverage is recorded before the success transition so a failure here
        # can't leave a 'success' run with uncovered documents. Coverage only
        # counts for 'success' runs (analyzed_document_ids), so if the run was
        # stopped after the last checkpoint, mark_success returns None, the run
        # stays cancelled, and these rows cover nothing.
        analysis_runs_store.record_covered_documents(run_id, resolved)
        if analysis_runs_store.mark_success(
            run_id, result["generated"], result["skipped"], result["validation"],
        ) is None:
            raise AnalysisCancelled()
        validation = result["validation"] or {}
        screening = validation.get("screening") or {}

        # The stats written above (just before generate_findings) are a
        # placeholder (selected = approved articles, analyzed = 0 until validation
        # has actually run) so the
        # dashboard has something to show while the run is in flight. Now
        # that validation has actually run, replace them with how many of
        # each document's approved articles were kept as evidence, so the
        # per-document breakdown doesn't permanently disagree with the
        # articles_analyzed/articles_excluded totals computed from the same
        # validation result. Best-effort: a failure reconciling these must
        # not turn an otherwise-successful run into a failed one.
        try:
            kept_ids = set(validation.get("kept_article_ids") or [])
            article_doc_map = _document_article_ids(project_id, resolved)
            upsert_pipeline_run_document_stats(str(run_id), {
                doc["original_filename"] or f"Document {doc['id']}": {
                    "document_id": doc["id"],
                    "selected": doc["approved_article_count"],
                    "analyzed": len(article_doc_map.get(int(doc["id"]), set()) & kept_ids),
                    "failed": 0,
                }
                for doc in analysis_runs_store.documents_with_scope(project_id)
                if int(doc["id"]) in resolved_set
            })
        except Exception:
            logger.exception("Failed to reconcile per-document stats for run %s.", run_id)

        update_pipeline_run(
            str(run_id), status="success", stage="done",
            message=encode(stored_message("run_generated_reports", {"count": result["generated"]})),
            articles_selected=validation.get("scanned") or 0,
            # "kept" is articles actually used as evidence for at least one
            # competitor - "linked" counts competitor-article link rows
            # (valid + rejected, and one article can link to several
            # competitors), which is a different, usually larger number that
            # doesn't mean "analyzed" in the dashboard's sense.
            articles_analyzed=validation.get("kept") or 0,
            articles_screened=screening.get("screened") or 0,
            articles_included=screening.get("included") or 0,
            articles_excluded=screening.get("excluded") or 0,
            articles_needs_review=screening.get("needs_review") or 0,
            screening_mode=screening.get("mode"),
        )
        _regenerate_idea_comparisons(project_id)
    except AnalysisCancelled:
        _finish_cancelled(run_id, log)
    except Exception as exc:  # noqa: BLE001 - terminal state must carry the reason
        if analysis_runs_store.is_cancelled(run_id):
            _finish_cancelled(run_id, log)
            return
        logger.warning("Competitor analysis run %s failed", run_id, exc_info=True)
        error = encode(exception_message(exc))
        # params.error is the stored message; the dashboard's log formatter
        # words it (lib/competitorAnalysisLog.js).
        log("Analysis failed.", "analysis_failed", {"error": error})
        analysis_runs_store.mark_failed(run_id, error)
        update_pipeline_run(str(run_id), status="failed", stage="error", error=error)


def _finish_cancelled(run_id: int, log) -> None:
    """Terminal bookkeeping for a stopped run. Idempotent: the stop endpoint
    has normally already marked both rows; this covers a job that reaches its
    checkpoint first."""
    analysis_runs_store.mark_cancelled(run_id)
    log("Analysis stopped by user.", "analysis_cancelled")
    now = datetime.now(timezone.utc).isoformat()
    update_pipeline_run(
        str(run_id), status="cancelled", stage="cancelled", message=encode(stored_message("run_cancelled")),
        cancelled_at=now, finished_at=now,
    )


# --------------------------------------------------------------------------- #
# Reads
# --------------------------------------------------------------------------- #
FINDING_COLUMNS = """
    id, project_id, competitor_id, period_start, period_end, headline,
    whats_up, impact, impact_level, actions, signals, evidence, confidence,
    confidence_reason, article_count, story_count, validation_status,
    validation_notes, analysis_model, prompt_version, generated_at,
    pipeline_run_id, analysis_run_id, independent_origins
"""

_IMPACT_ORDER = "case impact_level when 'high' then 0 when 'medium' then 1 else 2 end"


def list_findings(project_id: int, competitor_id: int | None = None,
                  impact_level: str | None = None, latest_only: bool = True,
                  search: str | None = None, date_from: str | None = None,
                  date_to: str | None = None, pipeline_run_id: str | None = None,
                  analysis_run_id: int | None = None) -> list[dict]:
    """Findings for the workspace, highest impact and most recent first.

    `latest_only` keeps one card per competitor — the newest — so the card grid
    shows the current picture rather than every historical run.

    `analysis_run_id`, when given, restricts to findings generated by that one
    persisted competitor-analysis run (see run_analysis_job) - the current
    "Analysis run" filter. `pipeline_run_id` is the older, sentiment-pipeline-
    scoped equivalent, kept for findings generated before this run tracking
    existed. Either way, a finding generated over a `period_days` date window
    instead simply has neither and is excluded, the same as a date-range
    filter would exclude it. The three are mutually exclusive, in that order
    of priority.
    """
    clauses = ["f.project_id = %s"]
    params: list = [int(project_id)]
    if competitor_id:
        clauses.append("f.competitor_id = %s")
        params.append(int(competitor_id))
    if impact_level in IMPACT_LEVELS:
        clauses.append("f.impact_level = %s")
        params.append(impact_level)
    search = (search or "").strip()
    if search:
        clauses.append("(f.headline ilike %s or f.whats_up ilike %s or c.name ilike %s)")
        like = f"%{search}%"
        params.extend([like, like, like])
    if analysis_run_id:
        clauses.append("f.analysis_run_id = %s")
        params.append(int(analysis_run_id))
    elif pipeline_run_id:
        clauses.append("f.pipeline_run_id = %s")
        params.append(str(pipeline_run_id))
    else:
        if date_from:
            clauses.append("f.generated_at >= %s")
            params.append(date_from)
        if date_to:
            clauses.append("f.generated_at < (%s::date + interval '1 day')")
            params.append(date_to)

    dedupe = (
        "distinct on (f.competitor_id) " if latest_only else ""
    )
    ordering = (
        "f.competitor_id, f.generated_at desc"
        if latest_only
        else f"{_IMPACT_ORDER.replace('impact_level', 'f.impact_level')}, f.generated_at desc"
    )

    rows = db.fetch_all(
        f"""
        select {dedupe}{_finding_select()},
               c.name as competitor_name, c.website as competitor_website,
               c.domain as competitor_domain, c.size_tier, c.size_rank
        from competitor_findings f
        join competitors c on c.id = f.competitor_id
        where {' and '.join(clauses)}
        order by {ordering}
        """,
        tuple(params),
    )
    if latest_only:
        rows.sort(key=lambda row: (
            {"high": 0, "medium": 1, "low": 2}.get(row.get("impact_level"), 3),
            row.get("size_rank") or 999,
        ))
    return rows


def list_recent_findings(project_id: int, limit: int = 10, offset: int = 0) -> tuple[list[dict], int]:
    """Findings for one study, highest impact first, with a total count for pagination."""
    where = "f.project_id = %s and f.validation_status != 'rejected'"

    total = (db.fetch_one(
        f"select count(*)::int as total from competitor_findings f where {where}",
        (int(project_id),),
    ) or {}).get("total") or 0

    rows = db.fetch_all(
        f"""
        select {_finding_select()},
               c.name as competitor_name, c.size_tier,
               p.id as study_id, p.name as study_name
        from competitor_findings f
        join competitors c on c.id = f.competitor_id
        join projects p on p.id = f.project_id
        where {where}
        order by {_IMPACT_ORDER.replace('impact_level', 'f.impact_level')}, f.generated_at desc
        limit %s offset %s
        """,
        (int(project_id), int(limit), int(offset)),
    )
    return rows, total


def _finding_select() -> str:
    return ", ".join(f"f.{name.strip()}" for name in FINDING_COLUMNS.replace("\n", " ").split(",") if name.strip())


def get_finding(finding_id: int) -> dict | None:
    return db.fetch_one(
        f"""
        select {_finding_select()},
               c.name as competitor_name, c.website as competitor_website,
               c.domain as competitor_domain, c.description as competitor_description,
               c.size_tier, c.size_rank, c.size_signals, c.status as competitor_status
        from competitor_findings f
        join competitors c on c.id = f.competitor_id
        where f.id = %s
        """,
        (int(finding_id),),
    )


def set_finding_validation(finding_id: int, status: str, notes: str = "") -> dict | None:
    if status not in {"pending", "validated", "rejected"}:
        return None
    return db.fetch_one(
        f"""
        update competitor_findings
           set validation_status = %s, validation_notes = %s
         where id = %s
        returning {FINDING_COLUMNS}
        """,
        (status, notes.strip() or None, int(finding_id)),
    )


def rejected_evidence(competitor_id: int, limit: int = 50) -> list[dict]:
    """What was filtered out and why — the audit trail behind a card's numbers."""
    return db.fetch_all(
        """
        select a.id, a.url, a.title, a.source, ca.rejected_reason,
               coalesce(a.published_at, a.created_at) as dated
        from competitor_articles ca
        join articles a on a.id = ca.article_id
        where ca.competitor_id = %s and ca.validation_status = 'rejected'
        order by dated desc
        limit %s
        """,
        (int(competitor_id), int(limit)),
    )
