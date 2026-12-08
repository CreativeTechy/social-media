"""Which of an edition's articles feed which Newspaper section - decided in code,
not by the model, so the routing is explainable and testable.

An article is tied to countries by three signals: the countries of its
resolved event sites (the location stage), its `region` (canonicalized like
the dashboard's region breakdown), and the registry country of each actor it
names (services/actors/). Keyword lists (English + Arabic, matched
Arabic-folded like search) catch what has no country of its own - the Bab
el-Mandeb and Hormuz straits are bodies of water, not gazetteer places - and
the operator's own aliases for the focus nation.

One article can feed several sections: a Houthi attack on a ship is Yemen
news and Bab el-Mandeb news. The rules live here as data (SUBSECTIONS,
LEBANON) so they can be edited without touching the prompts.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache

import config
import db
from analysis.figure_counts import fold

logger = logging.getLogger(__name__)

# Section keys in edition order.
NATION = "nation"
LEBANON_KEY = "lebanon"
REGIONAL = "regional"
IMPACT = "lebanon_impact"
SCENARIOS = "scenarios"
SECTION_KEYS = (NATION, LEBANON_KEY, REGIONAL, IMPACT, SCENARIOS)

# signals: which country signals count for a match. Actor countries are left
# out of "other" so an Israeli strike *in* Lebanon (actor IL, site LB) stays
# Lebanon news rather than also becoming "other regional" news.
LEBANON = {
    "countries": ("LB",),
    "signals": ("sites", "region", "actors"),
    "keywords": ("lebanon", "lebanese", "beirut", "لبنان", "اللبناني", "اللبنانية", "بيروت"),
}

SUBSECTIONS = (
    {
        "key": "yemen",
        "label": "Yemen",
        "countries": ("YE",),
        "signals": ("sites", "region", "actors"),
        "keywords": ("yemen", "yemeni", "houthi", "houthis", "ansar allah", "ansarallah", "sanaa", "sana'a",
                     "aden", "hodeidah", "marib", "اليمن", "اليمني", "اليمنية", "الحوثي", "الحوثيون",
                     "الحوثيين", "انصار الله", "صنعاء", "عدن", "الحديدة", "مارب"),
    },
    {
        "key": "saudi",
        "label": "Saudi Arabia",
        "countries": ("SA",),
        "signals": ("sites", "region", "actors"),
        "keywords": ("saudi", "riyadh", "jeddah", "السعودية", "السعودي", "الرياض", "جدة"),
    },
    {
        "key": "bab_el_mandeb",
        "label": "Bab el-Mandeb and the Red Sea",
        "countries": (),
        "signals": (),
        "keywords": ("bab el-mandeb", "bab al-mandab", "bab el mandeb", "bab al mandab", "mandeb", "mandab",
                     "red sea", "gulf of aden", "باب المندب", "البحر الاحمر", "خليج عدن"),
    },
    {
        "key": "hormuz",
        "label": "Strait of Hormuz",
        "countries": (),
        "signals": (),
        "keywords": ("hormuz", "gulf of oman", "هرمز", "خليج عمان"),
    },
    {
        "key": "other",
        "label": "Other regional tensions",
        "countries": ("IR", "IL", "PS", "SY", "IQ", "JO", "EG", "TR", "AE", "QA", "OM", "KW", "BH", "SD", "LY"),
        "signals": ("sites", "region"),
        "keywords": (),
    },
)
SUBSECTION_KEYS = tuple(s["key"] for s in SUBSECTIONS)

# What the model is asked to write for each section. Section 1 is generic on
# purpose: "{nation}" is the project's configured focus nation.
BRIEFS = {
    NATION: (
        "The military and political situation in {nation}. Cover military operations, security developments, "
        "the armed forces and armed groups, and political decisions, leadership, government, parties and "
        "diplomacy. Mark each point's aspect (military, political, security, diplomatic, economic, "
        "humanitarian or other) so military and political developments can be read apart."
    ),
    LEBANON_KEY: (
        "Lebanon: the period's main news, a summary, and the security situation. The points are the main news "
        "items, most important first. `security_situation` is a short assessment of the security situation in "
        "Lebanon - strikes, clashes, casualties, border incidents, army and armed-group activity, internal "
        "security - based only on the evidence."
    ),
    "regional.yemen": (
        "Wars and regional tensions - Yemen: the war, Houthi activity and attacks and their targets, the "
        "government and its allies, and Yemen's role in the wider regional confrontation."
    ),
    "regional.saudi": (
        "Wars and regional tensions - Saudi Arabia: its security, military and political moves, threats to it, "
        "and its role in the region's conflicts and diplomacy."
    ),
    "regional.bab_el_mandeb": (
        "Wars and regional tensions - Bab el-Mandeb and the Red Sea: shipping, attacks on vessels, naval "
        "deployments, maritime security and disruption to trade through the strait."
    ),
    "regional.hormuz": (
        "Wars and regional tensions - the Strait of Hormuz: shipping and tanker incidents, naval activity, "
        "threats to close or secure the strait, and oil and trade flows."
    ),
    "regional.other": (
        "Wars and regional tensions - the rest of the region: other wars, confrontations and escalations in the "
        "Middle East not covered by Yemen, Saudi Arabia, Bab el-Mandeb or Hormuz."
    ),
}


def brief(section_key: str, nation_name: str | None = None) -> str:
    return BRIEFS[section_key].replace("{nation}", nation_name or "the focus nation")


# --- matching -------------------------------------------------------------------


def _compile(terms) -> re.Pattern | None:
    """One regex over folded text: ASCII terms whole-word, Arabic ones as a
    substring (an Arabic word takes clitics - "وبيروت", "للحوثيين")."""
    parts = []
    for term in terms:
        folded = fold(term).strip()
        if not folded:
            continue
        escaped = re.escape(folded).replace(r"\ ", r"[\s\-]+")
        if folded.isascii():
            parts.append(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])")
        else:
            parts.append(escaped)
    if not parts:
        return None
    return re.compile("|".join(parts))


@lru_cache(maxsize=64)
def _pattern(terms: tuple) -> re.Pattern | None:
    return _compile(terms)


def _insight(row: dict) -> dict:
    value = row.get("insight_json")
    return value if isinstance(value, dict) else {}


def article_text(row: dict) -> str:
    """What the keyword lists are matched against, folded: the title, the
    summary and the extracted event and claims - not the full body, where a
    passing mention of a place would pull a story into the wrong section."""
    insight = _insight(row)
    parts = [row.get("title"), row.get("summary") or insight.get("summary")]
    event = insight.get("event")
    if isinstance(event, dict):
        parts.append(event.get("what"))
    for claim in insight.get("claims") or []:
        if isinstance(claim, dict):
            parts.append(claim.get("claim"))
    return fold(" \n ".join(str(p) for p in parts if p))


@lru_cache(maxsize=1)
def _country_codes_by_name() -> dict[str, str]:
    from services.competitors.countries import COUNTRIES
    return {name.lower(): code for code, name in COUNTRIES.items()}


def region_code(row: dict) -> str | None:
    from analysis.normalize import normalize_region
    region = normalize_region(row.get("region"))
    if not region or region == "unknown":
        return None
    if len(region) == 2 and region.isalpha():
        return region.upper()
    return _country_codes_by_name().get(region.lower())


def actor_countries(row: dict) -> set[str]:
    from services.actors.resolver import shared_resolver
    resolver = shared_resolver()
    codes = set()
    try:
        annotated = resolver.annotate(_insight(row).get("actors") or [])
    except Exception:
        logger.debug("Actor resolution failed for article %s", row.get("id"), exc_info=True)
        return codes
    for actor in annotated:
        entry = resolver.actor(actor.get("actor_key"))
        if entry is not None and entry.country:
            codes.add(entry.country.upper())
    return codes


def fetch_event_site_countries(article_ids) -> dict[int, set[str]]:
    """article id -> the country codes of its resolved event sites."""
    ids = sorted({int(i) for i in article_ids or () if i is not None})
    if not ids or not config.DATABASE_URL:
        return {}
    from services.articles.store import _table_exists
    if not _table_exists("article_location_mentions") or not _table_exists("geo_places"):
        return {}
    rows = db.fetch_all(
        """
        select distinct m.article_id, g.country_code
        from article_location_mentions m
        join articles a on a.id = m.article_id and a.locations_extracted_at is not null
        join article_location_resolutions r on r.mention_id = m.id
        join geo_places g on g.place_key = r.place_key
        join geo_gazetteer_datasets d on d.id = g.dataset_id and d.active
        where m.article_id = any(%s) and m.role = 'event_site' and coalesce(g.country_code, '') <> ''
        """,
        (ids,),
    ) or []
    out: dict[int, set[str]] = {}
    for row in rows:
        out.setdefault(int(row["article_id"]), set()).add(str(row["country_code"]).upper())
    return out


def article_signals(row: dict, site_countries: set[str] | None = None) -> dict:
    return {
        "sites": set(site_countries or ()),
        "region": {code} if (code := region_code(row)) else set(),
        "actors": actor_countries(row),
        "text": article_text(row),
    }


def matches(rule: dict, signals: dict) -> list[str]:
    """Why an article matches a rule ([] = it doesn't): which country
    signals hit, and/or "keyword"."""
    reasons = []
    countries = set(rule.get("countries") or ())
    for signal in rule.get("signals") or ():
        if countries & signals.get(signal, set()):
            reasons.append(signal)
    pattern = _pattern(tuple(rule.get("keywords") or ()))
    if pattern is not None and pattern.search(signals.get("text") or ""):
        reasons.append("keyword")
    return reasons


def nation_rule(nation: dict | None) -> dict | None:
    """The focus nation as a routing rule, or None when it isn't configured."""
    nation = nation or {}
    name_en = str(nation.get("name_en") or "").strip()
    name_ar = str(nation.get("name_ar") or "").strip()
    if not (name_en or name_ar):
        return None
    country = str(nation.get("country") or "").strip().upper()
    keywords = [name_en, name_ar, *[str(a) for a in nation.get("aliases") or []]]
    return {
        "key": NATION,
        "countries": (country,) if country else (),
        "signals": ("sites", "region", "actors") if country else (),
        "keywords": tuple(k.strip() for k in keywords if str(k or "").strip()),
    }


def route(rows: list[dict], nation: dict | None, site_countries: dict[int, set[str]] | None = None) -> dict:
    """{"nation": [rows], "lebanon": [rows], "regional": {subsection key: [rows]},
    "lebanon_impact": [rows], "reasons": {article id: {section: [reasons]}}}.

    "lebanon_impact" is the Lebanon articles that also match the nation or
    any regional subsection - the stories where the region touches Lebanon."""
    site_countries = site_countries or {}
    rule = nation_rule(nation)
    out = {NATION: [], LEBANON_KEY: [], REGIONAL: {key: [] for key in SUBSECTION_KEYS}, IMPACT: [], "reasons": {}}
    for row in rows:
        article_id = int(row["id"])
        signals = article_signals(row, site_countries.get(article_id))
        reasons: dict[str, list[str]] = {}
        if rule and (why := matches(rule, signals)):
            out[NATION].append(row)
            reasons[NATION] = why
        lebanon = matches(LEBANON, signals)
        if lebanon:
            out[LEBANON_KEY].append(row)
            reasons[LEBANON_KEY] = lebanon
        regional_hit = False
        for sub in SUBSECTIONS:
            why = matches(sub, signals)
            if why:
                out[REGIONAL][sub["key"]].append(row)
                reasons[f"{REGIONAL}.{sub['key']}"] = why
                regional_hit = True
        if lebanon and (regional_hit or NATION in reasons):
            out[IMPACT].append(row)
        if reasons:
            out["reasons"][article_id] = reasons
    return out
