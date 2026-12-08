"""Shared label vocab for the analysis pipeline.

Single source of truth for the category/tone enums the zero-shot
classification stage classifies into and the rest of the pipeline validates
against - one definition rather than an enum copy-pasted per stage
and articles_query.py's VALID_TONES.
"""

VALID_CATEGORIES = (
    # News types first - the bulk of what gets uploaded.
    "event_report",
    "analysis",
    "opinion",
    "official_statement",
    "interview",
    "social_post",
    # Product and service content.
    "review",
    "comparison",
    "complaint",
    "ownership_experience",
    "buying_guide",
    "general_article",
    # Legacy: what an event report was labelled before the news types
    # existed. Still valid so stored rows read back, never offered to a model.
    "news",
)

# Human-readable hypothesis phrasing per category, fed to the zero-shot
# classifier as candidate labels (mDeBERTa-mnli scores label words directly,
# so plain nouns/phrases work better than snake_case tokens).
CATEGORY_HYPOTHESIS_LABELS = {
    "event_report": "a report of a news event",
    "analysis": "a news analysis",
    "opinion": "an opinion piece",
    "official_statement": "an official statement",
    "interview": "an interview",
    "social_post": "a social media post",
    "review": "a product or service review",
    "comparison": "a comparison between products or options",
    "complaint": "a complaint",
    "ownership_experience": "a personal ownership experience",
    "buying_guide": "a buying guide",
    "general_article": "a general article",
}

VALID_TONES = (
    "neutral",
    "positive",
    "enthusiastic",
    "optimistic",
    "critical",
    "skeptical",
    "negative",
    "concerned",
    "angry",
    "sarcastic",
    "humorous",
    "formal",
    "informal",
)

DEFAULT_CATEGORY = "general_article"

# An article's position toward the project's subject (structured_extraction's
# `stance`), separate from `sentiment`, which is whether the reported events
# are good or bad.
VALID_STANCE_POSITIONS = ("supportive", "critical", "neutral", "mixed", "not_applicable")

# Who a news article's actors are (structured_extraction's `actors`).
VALID_ACTOR_TYPES = (
    "government", "military", "armed_group", "political_party", "organization",
    "company", "media", "person", "civilians", "other",
)
DEFAULT_TONE = "neutral"

# What kind of thing a news article says is still to come (structured
# extraction's `upcoming`) - also the kinds of the Sunday Report's calendar
# (services/reports/sunday_report.py), which reads them.
UPCOMING_KINDS = (
    "speech", "session", "visit", "talks", "court", "election", "deadline", "summit", "protest", "other",
)

# What kind of event a news article reports (structured_extraction's
# event.type) - a fixed list modeled on ACLED's event categories, so events
# can be filtered and charted by kind, plus the everyday news ACLED leaves
# out (elections, disasters, crime, courts, health, accidents, diplomacy) so
# non-conflict coverage doesn't all land in "other". "other" is a real bucket
# here (an event that fits none of the rest), not a long-tail fold.
VALID_EVENT_TYPES = (
    "airstrike_shelling", "armed_clash", "explosion_ied", "protest", "arrest_detention",
    "displacement", "ceasefire_negotiation", "humanitarian_aid", "economic_measure",
    "political_decision", "diplomacy", "election", "legal_court", "crime", "health",
    "natural_disaster", "infrastructure_accident", "other",
)
# Near-misses a model may answer instead of the exact value.
EVENT_TYPE_ALIASES = {
    "airstrike": "airstrike_shelling", "air_strike": "airstrike_shelling", "shelling": "airstrike_shelling",
    "bombing": "airstrike_shelling", "bombardment": "airstrike_shelling", "drone_strike": "airstrike_shelling",
    "missile_strike": "airstrike_shelling", "strike": "airstrike_shelling",
    "clash": "armed_clash", "clashes": "armed_clash", "battle": "armed_clash", "fighting": "armed_clash",
    "armed_clashes": "armed_clash",
    "explosion": "explosion_ied", "ied": "explosion_ied", "bomb": "explosion_ied", "car_bomb": "explosion_ied",
    "remote_violence": "explosion_ied",
    "protests": "protest", "demonstration": "protest", "riot": "protest", "riots": "protest",
    "arrest": "arrest_detention", "arrests": "arrest_detention", "detention": "arrest_detention",
    "kidnapping": "arrest_detention", "abduction": "arrest_detention",
    "displaced": "displacement", "evacuation": "displacement",
    "ceasefire": "ceasefire_negotiation", "negotiation": "ceasefire_negotiation",
    "negotiations": "ceasefire_negotiation", "truce": "ceasefire_negotiation", "talks": "ceasefire_negotiation",
    "aid": "humanitarian_aid", "humanitarian": "humanitarian_aid",
    "economic": "economic_measure", "economy": "economic_measure",
    "political": "political_decision", "official_decision": "political_decision",
    "political_official_decision": "political_decision", "decision": "political_decision",
    "diplomatic": "diplomacy", "diplomatic_step": "diplomacy", "diplomatic_visit": "diplomacy",
    "summit": "diplomacy", "foreign_relations": "diplomacy", "foreign_policy": "diplomacy",
    "elections": "election", "electoral": "election", "vote": "election", "voting": "election",
    "referendum": "election", "polls": "election",
    "court": "legal_court", "trial": "legal_court", "verdict": "legal_court", "ruling": "legal_court",
    "court_ruling": "legal_court", "sentencing": "legal_court", "lawsuit": "legal_court",
    "legal": "legal_court", "judicial": "legal_court", "indictment": "legal_court",
    "criminal": "crime", "murder": "crime", "homicide": "crime", "robbery": "crime", "theft": "crime",
    "fraud": "crime", "smuggling": "crime", "drug_trafficking": "crime", "corruption": "crime",
    "public_health": "health", "health_crisis": "health", "outbreak": "health", "disease_outbreak": "health",
    "epidemic": "health", "pandemic": "health", "disease": "health", "medical": "health",
    "disaster": "natural_disaster", "earthquake": "natural_disaster", "flood": "natural_disaster",
    "flooding": "natural_disaster", "storm": "natural_disaster", "hurricane": "natural_disaster",
    "cyclone": "natural_disaster", "wildfire": "natural_disaster", "drought": "natural_disaster",
    "landslide": "natural_disaster", "heatwave": "natural_disaster",
    "accident": "infrastructure_accident", "infrastructure": "infrastructure_accident",
    "crash": "infrastructure_accident", "traffic_accident": "infrastructure_accident",
    "plane_crash": "infrastructure_accident", "building_collapse": "infrastructure_accident",
    "collapse": "infrastructure_accident", "fire": "infrastructure_accident",
    "industrial_accident": "infrastructure_accident", "power_outage": "infrastructure_accident",
    "blackout": "infrastructure_accident", "outage": "infrastructure_accident",
}

# What a counted figure counts (structured_extraction's figures.kind). Only
# these four get a parsed {min, max, approximate}; the rest keep just the
# text. The market kinds (an exchange rate, a gold price, a fuel or oil
# price, another commodity's price, a market index level, a bond yield, a
# cryptocurrency price, a freight rate) are read into numbers by the Sunday
# Report's indicators (services/reports/sunday_indicators.py), not here;
# "other" is a percentage change, an amount, anything else.
FIGURE_COUNT_KINDS = ("killed", "injured", "displaced", "arrested")
MARKET_FIGURE_KINDS = ("exchange_rate", "gold_price", "fuel_price", "commodity_price", "market_index", "bond_yield",
                       "crypto_price", "freight_rate")
VALID_FIGURE_KINDS = FIGURE_COUNT_KINDS + MARKET_FIGURE_KINDS + ("other",)

# Demographics of the people quoted/mentioned in an article (see
# analysis/structured_extraction.py's people_opinions extraction and
# analysis/aggregation.py's compute_dominant_demographics rollup) - closed
# vocab for gender/age_range so dashboard breakdowns group cleanly; region
# stays free text (see normalize.normalize_region) since it's canonicalized
# against a country list but not restricted to one.
VALID_GENDERS = ("male", "female", "unknown")
DEFAULT_GENDER = "unknown"

# The extraction model is asked for exactly "male"/"female"/"unknown" (see
# structured_extraction_system_prompt.txt), but it doesn't always comply -
# raw synonyms/abbreviations/translations it sometimes emits instead, mapped
# onto the closed vocab above rather than falling through to "unknown" and
# losing a signal the model actually gave us. Keyed lowercase; matched after
# normalize.normalize_gender lowercases the raw value. Arabic/French entries
# cover this product's non-English sources (see CLAUDE.md on Arabic-project
# evidence generation) since the extraction prompt asks for English field
# *values* like "positive"/"neutral" but a local model doesn't always follow
# that for a bare word like this.
GENDER_ALIASES = {
    "m": "male", "man": "male", "men": "male", "male": "male",
    "he": "male", "him": "male", "his": "male", "boy": "male", "gentleman": "male",
    "mr": "male", "mr.": "male", "monsieur": "male", "homme": "male",
    "f": "female", "woman": "female", "women": "female", "female": "female",
    "she": "female", "her": "female", "hers": "female", "girl": "female", "lady": "female",
    "mrs": "female", "mrs.": "female", "ms": "female", "ms.": "female", "miss": "female",
    "madame": "female", "femme": "female",
    "ذكر": "male", "رجل": "male", "الرجل": "male",
    "أنثى": "female", "انثى": "female", "امرأة": "female", "المرأة": "female",
}

VALID_AGE_RANGES = ("under_18", "18-24", "25-34", "35-44", "45-54", "55-64", "65_plus", "unknown")
DEFAULT_AGE_RANGE = "unknown"

# Same problem as GENDER_ALIASES, and worse here: two of the eight buckets
# ("under_18", "65_plus") are the only ones with an underscore instead of a
# hyphen, so the natural way to write them ("65+", "under 18") never survives
# normalize.normalize_age_range's exact-match check even though the model
# gave a perfectly clear answer. Keyed after the same lower+space-stripped
# transform normalize_age_range applies, so e.g. "25 to 34" strips to
# "25to34" here. Deliberately excludes bare decade words ("30s", "thirties")
# - "30-39" straddles both 25-34 and 35-44 with no correct single bucket, so
# guessing one would be worse than "unknown" - and, by the same reasoning,
# excludes "teen"/"teens"/"teenager": that spans roughly 13-19, straddling
# under_18 and 18-24, so it stays unresolved rather than guessing under_18.
AGE_RANGE_ALIASES = {
    "under18": "under_18", "under-18": "under_18", "below18": "under_18",
    "minor": "under_18", "minors": "under_18", "child": "under_18", "children": "under_18",
    "kid": "under_18", "kids": "under_18",
    "65+": "65_plus", "65plus": "65_plus", "over65": "65_plus", "above65": "65_plus",
    "senior": "65_plus", "seniors": "65_plus", "elderly": "65_plus", "seniorcitizen": "65_plus",
    "18to24": "18-24", "25to34": "25-34", "35to44": "35-44", "45to54": "45-54", "55to64": "55-64",
}

DEFAULT_REGION = "unknown"

# Open-vocab life-situation/occupation label (e.g. "unemployed", "small
# business owner") - no closed VALID_SEGMENTS list, same reasoning as region.
# Unlike region there's no fixed list to canonicalize against, so raw text
# is stored as-is here; embedding-similarity canonicalization into a shared
# vocabulary happens downstream at save time (see services/articles/store.py's
# _resolve_segment_label), not in this pure-normalization layer.
DEFAULT_SEGMENT = "unknown"
