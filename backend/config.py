"""Central configuration for the analysis pipeline.

Single source of truth for the credentials and tuning every stage needs.
Everything reads from here, so rotating keys or pointing the app at a
different local model is a one-place change.
"""

import os
from pathlib import Path
import db

BASE_DIR = Path(__file__).resolve().parent
DOTENV_FILE = BASE_DIR / ".env"

def _load_dotenv():
    """Load simple KEY=VALUE pairs from backend/.env if present."""
    if not DOTENV_FILE.exists():
        return

    try:
        for raw_line in DOTENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except Exception:
        # If dotenv parsing fails, keep going with the already-loaded env.
        pass


_load_dotenv()


DATABASE_URL = db.get_database_url()

# --- LLM provider ------------------------------------------------------------
# `LLM_PROVIDER` picks which backend every AI feature (article analysis,
# Intelligence Copilot chat, project metadata suggestions, document splitting)
# talks to. It defaults to `ollama`: this product is meant to run against a
# model on the operator's own hardware, and the uploaded documents it analyzes
# are exactly the kind of material that should not leave the machine. The
# hosted providers stay supported for anyone who wants them. Everything provider-specific - credentials, base URL, default model, and
# request/response shape - is resolved here and in llm_client.py; feature
# modules only ever call llm_client.chat_completion() and never branch on the
# provider themselves.
#
# OpenAI uses its Responses API; DeepSeek (and any other OpenAI-compatible
# provider) uses the chat-completions shape. Adding a new OpenAI-compatible
# provider only requires a new entry in _LLM_PROVIDER_DEFAULTS plus its two
# env vars below - no changes to llm_client.py's request logic.
_LLM_PROVIDER_DEFAULTS = {
    "openai": {
        "api_key_env": "OPENAI_API_KEY",
        "base_url_env": "OPENAI_CHAT_BASE_URL",
        "model_env": "OPENAI_CHAT_MODEL",
        "default_base_url": "https://api.openai.com/v1/responses",
        "default_model": "gpt-5-nano",
        "api_style": "responses",
    },
    "deepseek": {
        "api_key_env": "DEEPSEEK_API_KEY",
        "base_url_env": "DEEPSEEK_CHAT_BASE_URL",
        "model_env": "DEEPSEEK_CHAT_MODEL",
        "default_base_url": "https://api.deepseek.com/v1/chat/completions",
        # "deepseek-chat"/"deepseek-reasoner" are DeepSeek's deprecated legacy
        # model aliases - this is the current supported model name.
        "default_model": "deepseek-v4-pro",
        "api_style": "chat_completions",
    },
    "ollama": {
        # Ollama serves an OpenAI-compatible chat-completions endpoint on
        # localhost and ignores the Authorization header entirely, so there
        # is no real key to set - OLLAMA_API_KEY exists only so LLM_API_KEY
        # is non-empty and llm_client's "not configured" guard doesn't fire.
        "api_key_env": "OLLAMA_API_KEY",
        "base_url_env": "OLLAMA_CHAT_BASE_URL",
        "model_env": "OLLAMA_CHAT_MODEL",
        "default_base_url": "http://localhost:11434/v1/chat/completions",
        "default_model": "llama3.1",
        "api_style": "chat_completions",
    },
}

LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "ollama").strip().lower() or "ollama"
if LLM_PROVIDER not in _LLM_PROVIDER_DEFAULTS:
    LLM_PROVIDER = "ollama"

# Per-provider env vars are kept as top-level names (OPENAI_API_KEY et al. are
# unchanged from before this switch existed, so existing deployments that only
# ever set the OpenAI vars keep working with no changes). Only the active
# provider's values are used by llm_client.py, via LLM_API_KEY/LLM_CHAT_*
# below.
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
# OPENAI_CHAT_BASE_URL/OPENAI_CHAT_MODEL are kept as the env var names for
# backward compatibility with existing deployments; they now point at the
# Responses API (see llm_client.py), not chat completions.
OPENAI_CHAT_BASE_URL = os.environ.get(
    "OPENAI_CHAT_BASE_URL", _LLM_PROVIDER_DEFAULTS["openai"]["default_base_url"]
)
OPENAI_CHAT_MODEL = os.environ.get("OPENAI_CHAT_MODEL", _LLM_PROVIDER_DEFAULTS["openai"]["default_model"])
# gpt-5-nano (the default OPENAI_CHAT_MODEL) is a reasoning model: the
# Responses API spends part of max_output_tokens on hidden reasoning tokens
# before writing any visible output. Left unset, OpenAI's default effort
# ("medium") can burn the *entire* budget on reasoning and return nothing
# visible even after llm_client.py's automatic retry-with-more-tokens - "low"
# leaves enough room for the actual JSON/text reply. One of minimal/low/medium/high.
OPENAI_REASONING_EFFORT = os.environ.get("OPENAI_REASONING_EFFORT", "low").strip().lower()

DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DEEPSEEK_CHAT_BASE_URL = os.environ.get(
    "DEEPSEEK_CHAT_BASE_URL", _LLM_PROVIDER_DEFAULTS["deepseek"]["default_base_url"]
)
DEEPSEEK_CHAT_MODEL = os.environ.get("DEEPSEEK_CHAT_MODEL", _LLM_PROVIDER_DEFAULTS["deepseek"]["default_model"])

# See the "ollama" entry above re: this key being a placeholder, not a secret.
OLLAMA_API_KEY = os.environ.get("OLLAMA_API_KEY", "ollama")
OLLAMA_CHAT_BASE_URL = os.environ.get(
    "OLLAMA_CHAT_BASE_URL", _LLM_PROVIDER_DEFAULTS["ollama"]["default_base_url"]
)
OLLAMA_CHAT_MODEL = os.environ.get("OLLAMA_CHAT_MODEL", _LLM_PROVIDER_DEFAULTS["ollama"]["default_model"])

_LLM_PROVIDER_VALUES = {
    "openai": {
        "api_key": OPENAI_API_KEY,
        "base_url": OPENAI_CHAT_BASE_URL,
        "model": OPENAI_CHAT_MODEL,
        "reasoning_effort": OPENAI_REASONING_EFFORT,
    },
    "deepseek": {
        "api_key": DEEPSEEK_API_KEY,
        "base_url": DEEPSEEK_CHAT_BASE_URL,
        "model": DEEPSEEK_CHAT_MODEL,
        "reasoning_effort": None,
    },
    "ollama": {
        "api_key": OLLAMA_API_KEY,
        "base_url": OLLAMA_CHAT_BASE_URL,
        "model": OLLAMA_CHAT_MODEL,
        "reasoning_effort": None,
    },
}

# Provider-neutral values llm_client.py (and, indirectly, every feature
# module) actually reads. Switching providers is a single env var
# (LLM_PROVIDER) away - nothing else needs to change.
_active_provider = _LLM_PROVIDER_DEFAULTS[LLM_PROVIDER]
_active_values = _LLM_PROVIDER_VALUES[LLM_PROVIDER]
LLM_API_KEY = _active_values["api_key"]
LLM_CHAT_BASE_URL = _active_values["base_url"]
LLM_CHAT_MODEL = _active_values["model"]
LLM_API_STYLE = _active_provider["api_style"]
LLM_API_KEY_ENV_NAME = _active_provider["api_key_env"]
LLM_REASONING_EFFORT = _active_values["reasoning_effort"]

# Competitor analysis (backend/services/competitors/ - document splitting,
# competitor naming, and finding generation) can run against a different
# provider than the rest of the app (article analysis, Intelligence Copilot,
# project metadata suggestions) - e.g. a larger local model for the long
# reasoning that finding generation does, and a fast one for everything else. Left unset (the default), it just inherits
# LLM_PROVIDER above - nothing changes unless this is explicitly set.
#
# COMPETITOR_ANALYSIS_LLM_PROVIDER_EXPLICIT records whether the env var was
# actually set, as opposed to having fallen back to inheriting LLM_PROVIDER -
# services/settings/runtime_settings.py reads this to decide whether a live
# LLM_PROVIDER override should keep carrying the competitor scope along with
# it (inherited case) or leave it alone (explicitly pinned case).
COMPETITOR_ANALYSIS_LLM_PROVIDER_EXPLICIT = bool(os.environ.get("COMPETITOR_ANALYSIS_LLM_PROVIDER", "").strip())
COMPETITOR_ANALYSIS_LLM_PROVIDER = os.environ.get("COMPETITOR_ANALYSIS_LLM_PROVIDER", "").strip().lower()
if COMPETITOR_ANALYSIS_LLM_PROVIDER not in _LLM_PROVIDER_DEFAULTS:
    COMPETITOR_ANALYSIS_LLM_PROVIDER = LLM_PROVIDER

_competitor_provider = _LLM_PROVIDER_DEFAULTS[COMPETITOR_ANALYSIS_LLM_PROVIDER]
_competitor_values = _LLM_PROVIDER_VALUES[COMPETITOR_ANALYSIS_LLM_PROVIDER]
COMPETITOR_LLM_API_KEY = _competitor_values["api_key"]
COMPETITOR_LLM_CHAT_BASE_URL = _competitor_values["base_url"]
COMPETITOR_LLM_CHAT_MODEL = _competitor_values["model"]
COMPETITOR_LLM_API_STYLE = _competitor_provider["api_style"]
COMPETITOR_LLM_API_KEY_ENV_NAME = _competitor_provider["api_key_env"]
COMPETITOR_LLM_REASONING_EFFORT = _competitor_values["reasoning_effort"]


# Discovery (phase 06): the model the *online* discovery steps call - project
# discovery (services/projects/project_discovery.py) and the competitor
# workflow's network steps (website profile, competitor discovery, channel
# finding). These steps see only what an operator typed for them and public
# search results, never uploaded documents, so they can use a hosted model
# while document analysis stays on the local one: setting
# DISCOVERY_LLM_PROVIDER=openai changes these calls only - LLM_PROVIDER and
# COMPETITOR_ANALYSIS_LLM_PROVIDER, and so every call that can carry document
# text, keep their own setting. Unset, discovery keeps calling what it called
# before (the app provider for project discovery, the competitor provider for
# the competitor steps), read at call time so a runtime LLM_PROVIDER override
# still carries it along.
DISCOVERY_LLM_PROVIDER_EXPLICIT = bool(os.environ.get("DISCOVERY_LLM_PROVIDER", "").strip())
DISCOVERY_LLM_PROVIDER = os.environ.get("DISCOVERY_LLM_PROVIDER", "").strip().lower()
if DISCOVERY_LLM_PROVIDER not in _LLM_PROVIDER_DEFAULTS:
    DISCOVERY_LLM_PROVIDER = ""
    DISCOVERY_LLM_PROVIDER_EXPLICIT = False


def discovery_llm_overrides() -> dict:
    """llm_client.chat_completion() keyword overrides for a discovery call:
    the DISCOVERY_LLM_PROVIDER's credentials/base URL/model, or {} when it is
    not set (the caller then uses its usual provider)."""
    if not DISCOVERY_LLM_PROVIDER_EXPLICIT or not DISCOVERY_LLM_PROVIDER:
        return {}
    provider = _LLM_PROVIDER_DEFAULTS[DISCOVERY_LLM_PROVIDER]
    values = _LLM_PROVIDER_VALUES[DISCOVERY_LLM_PROVIDER]
    return {
        "model": values["model"],
        "api_key": values["api_key"],
        "base_url": values["base_url"],
        "api_style": provider["api_style"],
        "reasoning_effort": values["reasoning_effort"],
        "api_key_env_name": provider["api_key_env"],
    }


def apply_llm_provider_override(scope: str, provider: str) -> None:
    """Recompute the provider-neutral attributes llm_client.py actually reads
    (LLM_* for scope="app", COMPETITOR_LLM_* for scope="competitor") for a
    runtime override - see services/settings/runtime_settings.py, the only
    caller. Mirrors what this module already does once at import from
    _LLM_PROVIDER_DEFAULTS/_LLM_PROVIDER_VALUES above; credentials still come
    from whatever that provider's env var was set to at process start (e.g.
    OPENAI_API_KEY) - switching *to* a hosted provider here does not invent a
    key for it out of nowhere."""
    global LLM_PROVIDER, LLM_API_KEY, LLM_CHAT_BASE_URL, LLM_CHAT_MODEL
    global LLM_API_STYLE, LLM_API_KEY_ENV_NAME, LLM_REASONING_EFFORT
    global COMPETITOR_ANALYSIS_LLM_PROVIDER, COMPETITOR_LLM_API_KEY, COMPETITOR_LLM_CHAT_BASE_URL
    global COMPETITOR_LLM_CHAT_MODEL, COMPETITOR_LLM_API_STYLE, COMPETITOR_LLM_API_KEY_ENV_NAME
    global COMPETITOR_LLM_REASONING_EFFORT

    if provider not in _LLM_PROVIDER_DEFAULTS:
        raise ValueError(f"Unknown LLM provider: {provider!r}")
    provider_defaults = _LLM_PROVIDER_DEFAULTS[provider]
    provider_values = _LLM_PROVIDER_VALUES[provider]

    if scope == "app":
        LLM_PROVIDER = provider
        LLM_API_KEY = provider_values["api_key"]
        LLM_CHAT_BASE_URL = provider_values["base_url"]
        LLM_CHAT_MODEL = provider_values["model"]
        LLM_API_STYLE = provider_defaults["api_style"]
        LLM_API_KEY_ENV_NAME = provider_defaults["api_key_env"]
        LLM_REASONING_EFFORT = provider_values["reasoning_effort"]
    elif scope == "competitor":
        COMPETITOR_ANALYSIS_LLM_PROVIDER = provider
        COMPETITOR_LLM_API_KEY = provider_values["api_key"]
        COMPETITOR_LLM_CHAT_BASE_URL = provider_values["base_url"]
        COMPETITOR_LLM_CHAT_MODEL = provider_values["model"]
        COMPETITOR_LLM_API_STYLE = provider_defaults["api_style"]
        COMPETITOR_LLM_API_KEY_ENV_NAME = provider_defaults["api_key_env"]
        COMPETITOR_LLM_REASONING_EFFORT = provider_values["reasoning_effort"]
    else:
        raise ValueError(f"Unknown provider override scope: {scope!r}")

# How long a single chat_completion() HTTP call waits for a response before
# giving up (see llm_client.py's own default). Raise this for a slow remote
# backend (e.g. a Colab-hosted Ollama instance behind an ngrok tunnel) where
# a real response can legitimately take longer than 60s, especially under
# ANALYSIS_CONCURRENCY > 1 competing for the same GPU. This is the default
# used by any chat_completion() call that doesn't pass its own timeout (e.g.
# the Intelligence Copilot chat) - the per-call-site overrides below exist
# because those calls have historically needed a longer budget than a plain
# chat reply (larger documents, larger max_tokens).
try:
    LLM_REQUEST_TIMEOUT_SECONDS = int(os.environ.get("LLM_REQUEST_TIMEOUT_SECONDS", "60"))
except ValueError:
    LLM_REQUEST_TIMEOUT_SECONDS = 60

# Project metadata suggestion (backend/services/projects/projects_ai.py) -
# a short prompt/short reply, so it gets a tighter budget than the general
# default above.
PROJECT_METADATA_LLM_TIMEOUT_SECONDS = int(os.environ.get("PROJECT_METADATA_LLM_TIMEOUT_SECONDS", "35") or 35)

# Business profile derivation (backend/services/competitors/business_profile_store.py).
BUSINESS_PROFILE_LLM_TIMEOUT_SECONDS = int(os.environ.get("BUSINESS_PROFILE_LLM_TIMEOUT_SECONDS", "90") or 90)

# Opinion-monitor document -> candidate articles splitting
# (backend/services/projects/project_document_articles.py) - a full document
# in the prompt and up to 3000 output tokens, so it gets more time than a
# plain chat reply.
PROJECT_DOCUMENT_SPLIT_TIMEOUT_SECONDS = int(
    os.environ.get("PROJECT_DOCUMENT_SPLIT_TIMEOUT_SECONDS", "90") or 90
)

# Competitor study document -> candidate articles splitting
# (backend/services/competitors/competitor_document_articles.py) - same shape
# of call as PROJECT_DOCUMENT_SPLIT_TIMEOUT_SECONDS above, just on the
# competitor side.
COMPETITOR_DOCUMENT_SPLIT_TIMEOUT_SECONDS = int(
    os.environ.get("COMPETITOR_DOCUMENT_SPLIT_TIMEOUT_SECONDS", "90") or 90
)

# .json/.jsonl/.ndjson uploads (backend/services/documents/records.py, shared
# by both project and competitor document flows) skip the LLM split - each
# record becomes one candidate directly - so this cap is just memory/review-list
# size, not model cost. Raise it for operators regularly importing exports in
# the thousands of records; a file that still exceeds it is truncated, not
# rejected (see records.py's MAX_ERRORS_REPORTED/truncated handling).
RECORD_IMPORT_MAX_RECORDS = int(os.environ.get("RECORD_IMPORT_MAX_RECORDS", "5000") or 5000)

# Per-file upload size cap, shared by both document-upload flows
# (services/projects/project_documents_store.py and
# services/competitors/competitor_documents_store.py). A single PDF/image
# rarely needs more than a few MB, but a .json/.jsonl/.ndjson export bundles
# many records into one file, so the cap has to cover that case rather than
# being sized for the smallest consumer.
DOCUMENT_MAX_FILE_SIZE_MB = int(os.environ.get("DOCUMENT_MAX_FILE_SIZE_MB", "100") or 100)

# Naming the companies a competitor study's approved articles are actually
# about (backend/services/competitors/document_analysis.py) - a full article
# corpus in the prompt, so it gets the same longer budget as finding
# generation below.
COMPETITOR_NAMING_TIMEOUT_SECONDS = int(os.environ.get("COMPETITOR_NAMING_TIMEOUT_SECONDS", "120") or 120)

# Competitor finding generation (backend/services/competitors/competitor_analysis.py)
# - the heaviest of these calls (most evidence in the prompt, most reasoning),
# so it gets the longest default budget.
COMPETITOR_FINDING_TIMEOUT_SECONDS = int(os.environ.get("COMPETITOR_FINDING_TIMEOUT_SECONDS", "120") or 120)

# BAAI/bge-m3 is multilingual with an 8192-token context (1024-dim), so an
# article's title/summary/key points are embedded in full rather than cut at the
# 128-512 tokens of mpnet/e5. It is much heavier than those on CPU, which is what
# EMBEDDING_MAX_SEQ_LENGTH is for: tokens actually fed to the model (0 = the
# model's own limit). Switch EMBEDDING_MODEL to multilingual-e5-small for a
# lightweight setup.
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "BAAI/bge-m3").strip()
EMBEDDING_DEVICE = os.environ.get("EMBEDDING_DEVICE", "cpu")
try:
    EMBEDDING_MAX_SEQ_LENGTH = max(0, int(os.environ.get("EMBEDDING_MAX_SEQ_LENGTH", "1024") or 0))
except ValueError:
    EMBEDDING_MAX_SEQ_LENGTH = 1024

# Local cross-encoder reranker (backend/reranker.py): a second pass over the
# shortlist the embedding already narrowed - article relevance screening's
# borderline band (scored before the LLM sees it, so a clear answer skips the
# call) and evidence passage screening (picks and labels each article's best
# passage). bge-reranker-v2-m3 is multilingual (Arabic/English) and pairs with
# bge-m3. Off by default because it is a second ~2 GB model on the same CPU;
# fails open to the embedding-only behaviour when it can't load. Its scores
# are a 0..1 sigmoid, not cosine, so it has its own thresholds below.
RERANKER_ENABLED = (os.environ.get("RERANKER_ENABLED", "false") or "false").strip().lower() \
    in ("1", "true", "yes", "on")
RERANKER_MODEL = os.environ.get("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3").strip()
RERANKER_DEVICE = os.environ.get("RERANKER_DEVICE", EMBEDDING_DEVICE)
try:
    RERANKER_MAX_LENGTH = max(64, int(os.environ.get("RERANKER_MAX_LENGTH", "512") or 512))
except ValueError:
    RERANKER_MAX_LENGTH = 512
try:
    RERANKER_BATCH_SIZE = max(1, int(os.environ.get("RERANKER_BATCH_SIZE", "16") or 16))
except ValueError:
    RERANKER_BATCH_SIZE = 16

# Article-to-project relevance screening runs before the expensive analysis and
# evidence stages (see services/articles/relevance_screening.py). "observe"
# records what would be excluded without skipping it - the safe default,
# since a scoring pass over real production data is what surfaces whether the
# thresholds are actually right for this project's articles before anything
# is ever silently dropped from analysis. Switch to "enforce" only after
# reviewing that recorded output. "off" bypasses screening entirely. Cosine
# similarity is not a probability, so these values are deliberately
# configurable rather than presented as confidence percentages. The defaults
# are calibrated for multilingual-e5-small, which scores nearly every pair in
# a narrow 0.7-0.9 band (an unrelated article measured 0.80-0.81 against a
# fuel-crisis project, a relevant one 0.84-0.88): an accept line any lower
# auto-accepts off-topic articles without the borderline LLM check. Re-measure
# if EMBEDDING_MODEL changes.
# `enforce` (default since the unified run): an article scored not relevant is
# skipped by analysis but stays stored and linked, so an operator can
# override it. It is never deleted or unlinked.
ARTICLE_RELEVANCE_SCREENING_MODE = os.environ.get(
    "ARTICLE_RELEVANCE_SCREENING_MODE", "enforce"
).strip().lower()
if ARTICLE_RELEVANCE_SCREENING_MODE not in {"off", "observe", "enforce"}:
    ARTICLE_RELEVANCE_SCREENING_MODE = "enforce"
try:
    ARTICLE_RELEVANCE_ACCEPT_THRESHOLD = float(
        os.environ.get("ARTICLE_RELEVANCE_ACCEPT_THRESHOLD", "0.88")
    )
except ValueError:
    ARTICLE_RELEVANCE_ACCEPT_THRESHOLD = 0.88
ARTICLE_RELEVANCE_ACCEPT_THRESHOLD = max(-1.0, min(1.0, ARTICLE_RELEVANCE_ACCEPT_THRESHOLD))
try:
    ARTICLE_RELEVANCE_EXCLUDE_THRESHOLD = float(
        os.environ.get("ARTICLE_RELEVANCE_EXCLUDE_THRESHOLD", "0.65")
    )
except ValueError:
    ARTICLE_RELEVANCE_EXCLUDE_THRESHOLD = 0.65
ARTICLE_RELEVANCE_EXCLUDE_THRESHOLD = max(-1.0, min(1.0, ARTICLE_RELEVANCE_EXCLUDE_THRESHOLD))
if ARTICLE_RELEVANCE_EXCLUDE_THRESHOLD > ARTICLE_RELEVANCE_ACCEPT_THRESHOLD:
    ARTICLE_RELEVANCE_EXCLUDE_THRESHOLD = ARTICLE_RELEVANCE_ACCEPT_THRESHOLD
# Reranker cut-offs for the borderline band (only used with RERANKER_ENABLED).
# At or above ACCEPT is accepted, at or below EXCLUDE is excluded, anything in
# between still goes to the LLM. Deliberately wide apart until measured on
# real articles.
try:
    ARTICLE_RELEVANCE_RERANK_ACCEPT_THRESHOLD = float(
        os.environ.get("ARTICLE_RELEVANCE_RERANK_ACCEPT_THRESHOLD", "0.80")
    )
    ARTICLE_RELEVANCE_RERANK_EXCLUDE_THRESHOLD = float(
        os.environ.get("ARTICLE_RELEVANCE_RERANK_EXCLUDE_THRESHOLD", "0.05")
    )
except ValueError:
    ARTICLE_RELEVANCE_RERANK_ACCEPT_THRESHOLD = 0.80
    ARTICLE_RELEVANCE_RERANK_EXCLUDE_THRESHOLD = 0.05
ARTICLE_RELEVANCE_RERANK_ACCEPT_THRESHOLD = max(0.0, min(1.0, ARTICLE_RELEVANCE_RERANK_ACCEPT_THRESHOLD))
ARTICLE_RELEVANCE_RERANK_EXCLUDE_THRESHOLD = max(0.0, min(
    ARTICLE_RELEVANCE_RERANK_ACCEPT_THRESHOLD, ARTICLE_RELEVANCE_RERANK_EXCLUDE_THRESHOLD
))
try:
    ARTICLE_RELEVANCE_BATCH_SIZE = max(
        1, int(os.environ.get("ARTICLE_RELEVANCE_BATCH_SIZE", "50") or 50)
    )
except ValueError:
    ARTICLE_RELEVANCE_BATCH_SIZE = 50

EVIDENCE_RELEVANCE_MODE = os.environ.get("EVIDENCE_RELEVANCE_MODE", "llm").strip().lower()
if EVIDENCE_RELEVANCE_MODE not in {"llm", "embedding"}:
    EVIDENCE_RELEVANCE_MODE = "llm"
try:
    EVIDENCE_RELEVANCE_DIRECT_THRESHOLD = float(os.environ.get("EVIDENCE_RELEVANCE_DIRECT_THRESHOLD", "0.78"))
    EVIDENCE_RELEVANCE_CONTEXTUAL_THRESHOLD = float(os.environ.get("EVIDENCE_RELEVANCE_CONTEXTUAL_THRESHOLD", "0.72"))
except ValueError:
    EVIDENCE_RELEVANCE_DIRECT_THRESHOLD = 0.78
    EVIDENCE_RELEVANCE_CONTEXTUAL_THRESHOLD = 0.72
EVIDENCE_RELEVANCE_DIRECT_THRESHOLD = max(-1.0, min(1.0, EVIDENCE_RELEVANCE_DIRECT_THRESHOLD))
EVIDENCE_RELEVANCE_CONTEXTUAL_THRESHOLD = max(-1.0, min(
    EVIDENCE_RELEVANCE_DIRECT_THRESHOLD, EVIDENCE_RELEVANCE_CONTEXTUAL_THRESHOLD
))
try:
    EVIDENCE_PASSAGE_DIRECT_THRESHOLD = float(os.environ.get("EVIDENCE_PASSAGE_DIRECT_THRESHOLD", "0.72"))
    EVIDENCE_PASSAGE_CONTEXTUAL_THRESHOLD = float(os.environ.get("EVIDENCE_PASSAGE_CONTEXTUAL_THRESHOLD", "0.62"))
except ValueError:
    EVIDENCE_PASSAGE_DIRECT_THRESHOLD = 0.72
    EVIDENCE_PASSAGE_CONTEXTUAL_THRESHOLD = 0.62
# With RERANKER_ENABLED, the best passage is picked and labelled by reranker
# score against these instead of the cosine thresholds above.
try:
    EVIDENCE_PASSAGE_RERANK_DIRECT_THRESHOLD = float(
        os.environ.get("EVIDENCE_PASSAGE_RERANK_DIRECT_THRESHOLD", "0.60")
    )
    EVIDENCE_PASSAGE_RERANK_CONTEXTUAL_THRESHOLD = float(
        os.environ.get("EVIDENCE_PASSAGE_RERANK_CONTEXTUAL_THRESHOLD", "0.25")
    )
except ValueError:
    EVIDENCE_PASSAGE_RERANK_DIRECT_THRESHOLD = 0.60
    EVIDENCE_PASSAGE_RERANK_CONTEXTUAL_THRESHOLD = 0.25
EVIDENCE_PASSAGE_RERANK_DIRECT_THRESHOLD = max(0.0, min(1.0, EVIDENCE_PASSAGE_RERANK_DIRECT_THRESHOLD))
EVIDENCE_PASSAGE_RERANK_CONTEXTUAL_THRESHOLD = max(0.0, min(
    EVIDENCE_PASSAGE_RERANK_DIRECT_THRESHOLD, EVIDENCE_PASSAGE_RERANK_CONTEXTUAL_THRESHOLD
))
EVIDENCE_PASSAGE_DIRECT_THRESHOLD = max(-1.0, min(1.0, EVIDENCE_PASSAGE_DIRECT_THRESHOLD))
EVIDENCE_PASSAGE_CONTEXTUAL_THRESHOLD = max(-1.0, min(
    EVIDENCE_PASSAGE_DIRECT_THRESHOLD, EVIDENCE_PASSAGE_CONTEXTUAL_THRESHOLD
))

# How long an analysis run may sit in queued/running before a new run for the
# same project is allowed to start anyway. Without this, a backend that died
# mid-run would block that project's analysis forever.
STALE_RUN_MINUTES = int(os.environ.get("STALE_RUN_MINUTES", "180") or 180)


# --- Reports: Export Summary PDF ---------------------------------------------
# The timezone used to display analysis-run dates in the Reports PDF. IANA
# name, e.g. "UTC" or "Africa/Cairo" - resolved via zoneinfo, so
# an invalid value fails fast at first use rather than silently drifting.
REPORT_TIMEZONE = os.environ.get("REPORT_TIMEZONE", "UTC").strip() or "UTC"

# Scheduled PDF reports (services/reports/scheduled_reports.py): a background
# thread in the backend that generates the Incidents/Events PDFs on the
# timetables listed on Admin > Scheduled reports. Their times and the days
# they cover follow REPORT_TIMEZONE. Set false to keep the schedules but stop
# this process from running them (e.g. a second backend instance).
SCHEDULED_REPORTS_ENABLED = os.environ.get("SCHEDULED_REPORTS_ENABLED", "true").strip().lower() not in {
    "0", "false", "no", "off",
}

# How many of a report's ranked articles make the "Top articles" section.
REPORT_TOP_ARTICLES_LIMIT = int(os.environ.get("REPORT_TOP_ARTICLES_LIMIT", "10") or 10)

# Per-side cap on how many articles' evidence (summary/topics/key points) is
# fed into the "variation from last run" LLM prompt. A project with a large
# corpus would otherwise blow past context limits long before it added useful
# signal - see services/reports/yesterday_comparison.py's sampling, which
# discloses when this truncates either side rather than doing it silently.
REPORT_COMPARISON_MAX_ARTICLES_PER_SIDE = int(
    os.environ.get("REPORT_COMPARISON_MAX_ARTICLES_PER_SIDE", "40") or 40
)

# The "variation from last run" narrative is one structured-JSON call over a
# larger evidence bundle than the plain trend summary (two runs' worth of
# articles' summaries/topics/key points), so it gets a longer budget than the
# general chat_completion() default.
REPORT_VARIATION_LLM_TIMEOUT_SECONDS = int(
    os.environ.get("REPORT_VARIATION_LLM_TIMEOUT_SECONDS", "360") or 360
)

# --- Reports: AI Predictions (services/reports/predictions.py) ----------------
# The evidence bundle is sized for a local model: at most this many
# de-duplicated evidence groups, and an approximate token budget (chars / 4)
# for all of their summaries together. What is left out is disclosed as
# coverage, never silently dropped.
PREDICTION_MAX_EVIDENCE = int(os.environ.get("PREDICTION_MAX_EVIDENCE", "60") or 60)
PREDICTION_INPUT_TOKEN_BUDGET = int(os.environ.get("PREDICTION_INPUT_TOKEN_BUDGET", "6000") or 6000)
PREDICTION_SUMMARY_MAX_CHARS = int(os.environ.get("PREDICTION_SUMMARY_MAX_CHARS", "500") or 500)
# Fewer independent evidence groups than this is an "insufficient evidence"
# result without any model call.
PREDICTION_MIN_EVIDENCE = int(os.environ.get("PREDICTION_MIN_EVIDENCE", "3") or 3)
# The reply itself is ~1-3k tokens, but a reasoning model (deepseek-v4-pro)
# spends its hidden reasoning out of the same budget and came back cut off
# at 8000. chat_completion() doubles this once on a truncated reply (capped
# at 16000), and a non-reasoning model just stops early, so a high cap costs
# nothing there.
PREDICTION_MAX_OUTPUT_TOKENS = int(os.environ.get("PREDICTION_MAX_OUTPUT_TOKENS", "8000") or 8000)
# A serverless GPU endpoint (RunPod) can queue or cold-start for several
# minutes before generating a few hundred tokens.
PREDICTION_LLM_TIMEOUT_SECONDS = int(os.environ.get("PREDICTION_LLM_TIMEOUT_SECONDS", "600") or 600)
# A generation whose worker has not touched its row for this long is treated
# as abandoned (a backend restart mid-generation), so it can't block the
# scope forever. The heartbeat ticks before each model attempt but not
# during one, and a single chat_completion() can itself make up to three
# requests, so this stays above 3 x PREDICTION_LLM_TIMEOUT_SECONDS.
PREDICTION_STALE_MINUTES = int(os.environ.get("PREDICTION_STALE_MINUTES", "45") or 45)
# The per-theme pipeline (services/reports/prediction_themes.py): `auto` uses
# it only when the scope's evidence doesn't fit one call, `themes` always,
# `single` never. Its cost is about one call per batch of a multi-batch theme
# plus one per theme - at most MAX_THEMES * (MAX_CHUNKS_PER_THEME + 1) - and
# digests are cached, so a regeneration mostly pays for what changed.
PREDICTION_PIPELINE = (os.environ.get("PREDICTION_PIPELINE", "auto") or "auto").strip().lower()
if PREDICTION_PIPELINE not in ("auto", "themes", "single"):
    PREDICTION_PIPELINE = "auto"
PREDICTION_MAX_THEMES = max(1, int(os.environ.get("PREDICTION_MAX_THEMES", "8") or 8))
PREDICTION_MAX_CHUNKS_PER_THEME = max(1, int(os.environ.get("PREDICTION_MAX_CHUNKS_PER_THEME", "8") or 8))
PREDICTION_THEME_MAX_PREDICTIONS = max(1, int(os.environ.get("PREDICTION_THEME_MAX_PREDICTIONS", "3") or 3))
# Model calls in flight at once. Kept low for the same reason as
# ANALYSIS_CONCURRENCY: with a local model the ceiling is one model server.
PREDICTION_CONCURRENCY = max(1, int(os.environ.get("PREDICTION_CONCURRENCY", "2") or 2))
# One extra model call per final prediction (at most 5) that checks it
# against its cited and related evidence (services/reports/prediction_review.py).
PREDICTION_REVIEW_ENABLED = (os.environ.get("PREDICTION_REVIEW_ENABLED", "true") or "true").strip().lower() \
    not in ("0", "false", "no", "off")

# The Newspaper page (services/reports/newspaper.py): one edition per project
# and day, written section by section from that day's analyzed articles.
# Evidence per section call (items and chars/4 budget), the fewest independent
# reports a section needs before the model writes prose for it (below that it
# just lists the articles), the output budget/timeout per call, when a quiet
# generation is abandoned, and the scenario horizon in days.
NEWSPAPER_MAX_EVIDENCE = max(1, int(os.environ.get("NEWSPAPER_MAX_EVIDENCE", "40") or 40))
NEWSPAPER_SECTION_TOKEN_BUDGET = max(500, int(os.environ.get("NEWSPAPER_SECTION_TOKEN_BUDGET", "5000") or 5000))
NEWSPAPER_MIN_EVIDENCE = max(1, int(os.environ.get("NEWSPAPER_MIN_EVIDENCE", "2") or 2))
NEWSPAPER_MAX_OUTPUT_TOKENS = int(os.environ.get("NEWSPAPER_MAX_OUTPUT_TOKENS", "6000") or 6000)
NEWSPAPER_LLM_TIMEOUT_SECONDS = int(os.environ.get("NEWSPAPER_LLM_TIMEOUT_SECONDS", "600") or 600)
NEWSPAPER_STALE_MINUTES = int(os.environ.get("NEWSPAPER_STALE_MINUTES", "60") or 60)
NEWSPAPER_SCENARIO_DAYS = max(1, int(os.environ.get("NEWSPAPER_SCENARIO_DAYS", "7") or 7))
# A section whose reports don't fit one call is read in budget-sized batches,
# each condensed into a cited digest first (one extra call per batch, cached
# by exact input). Past this many batches the oldest reports are left out
# and disclosed.
NEWSPAPER_MAX_BATCHES = max(1, int(os.environ.get("NEWSPAPER_MAX_BATCHES", "8") or 8))

# The Sunday Report (services/reports/sunday_report.py): a weekly analysis
# read from a Monday-Sunday week's daily newspaper editions. The chars/4
# budget the week's editions get in the summary and key-changes calls, how
# many articles one scenario-evaluation call is shown, how many articles the
# calendar call reads, the output budget/timeout per call, and when a quiet
# generation is abandoned (it may first write the week's missing editions,
# so it is generous; a live generation heartbeats every minute regardless).
SUNDAY_REPORT_INPUT_TOKEN_BUDGET = max(1000, int(os.environ.get("SUNDAY_REPORT_INPUT_TOKEN_BUDGET", "8000") or 8000))
SUNDAY_REPORT_JUDGE_MAX_ARTICLES = max(3, int(os.environ.get("SUNDAY_REPORT_JUDGE_MAX_ARTICLES", "20") or 20))
SUNDAY_REPORT_CALENDAR_MAX_ARTICLES = max(3, int(os.environ.get("SUNDAY_REPORT_CALENDAR_MAX_ARTICLES", "30") or 30))
SUNDAY_REPORT_MAX_OUTPUT_TOKENS = int(os.environ.get("SUNDAY_REPORT_MAX_OUTPUT_TOKENS", "6000") or 6000)
SUNDAY_REPORT_LLM_TIMEOUT_SECONDS = int(os.environ.get("SUNDAY_REPORT_LLM_TIMEOUT_SECONDS", "600") or 600)
SUNDAY_REPORT_STALE_MINUTES = int(os.environ.get("SUNDAY_REPORT_STALE_MINUTES", "30") or 30)


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


# Optional second-pass evidence adjudication. It only receives claims and exact
# frozen-document passages; failures fall back to the conservative local rules.
EVIDENCE_LLM_ASSESSMENT = _env_bool("EVIDENCE_LLM_ASSESSMENT", False)
# Retained for compatibility with older configurations. Current Evidence rules
# do not use embedding similarity to merge assertions.
EVIDENCE_CLAIM_SIMILARITY_THRESHOLD = float(
    os.environ.get("EVIDENCE_CLAIM_SIMILARITY_THRESHOLD", "0.82") or 0.82
)


# --- Hugging Face Inference API (optional) -----------------------------------
HF_API_TOKEN = os.environ.get("HF_API_TOKEN", os.environ.get("HF_TOKEN", "")).strip()
# Leave unset (the default) to use HF's shared "hf-inference" provider
# routing - InferenceClient resolves the current host itself, so this repo
# doesn't hardcode a URL that HF can (and has) moved. Only set this to point
# at a dedicated HF Inference Endpoint's own URL instead.
HF_API_BASE_URL = os.environ.get("HF_API_BASE_URL", "").strip()
HF_API_TIMEOUT_SECONDS = float(os.environ.get("HF_API_TIMEOUT_SECONDS", "30") or 30)

# Dedicated sentiment call (analysis/news_sentiment.py): one short LLM call per
# article that decides sentiment on its own - reason first, then the label, and
# whether the article is only a market/price report - instead of sentiment
# being one field among ~30 in the structured-extraction JSON, where a small
# local model tends to answer "neutral". Tried first; the extraction field is
# the fallback, and with neither the article's sentiment is not assessed -
# there is no sentiment classifier model. One extra call per article.
SENTIMENT_LLM_ENABLED = _env_bool("SENTIMENT_LLM_ENABLED", True)
# How much of the article body the call sees (the title and the extraction
# summary are always included). Sentiment needs the gist, not every paragraph.
SENTIMENT_LLM_MAX_INPUT_CHARS = int(os.environ.get("SENTIMENT_LLM_MAX_INPUT_CHARS", "4000") or 4000)
# Room for a thinking model's reasoning block plus the short JSON answer.
SENTIMENT_LLM_MAX_TOKENS = int(os.environ.get("SENTIMENT_LLM_MAX_TOKENS", "1500") or 1500)
# Whether market/price reports (insight_json.market_report) count in the
# sentiment figures: "exclude" (default) leaves them out of every sentiment
# aggregate - they have no polarity of their own and pile up as neutral -
# "include" counts them under their own label like any other article. Read at
# query time (services/intelligence/intelligence.py's sentiment_bucket()), so
# switching it from the Settings page re-counts what is already stored.
SENTIMENT_MARKET_REPORTS = os.environ.get("SENTIMENT_MARKET_REPORTS", "exclude").strip().lower()


# --- Modular analysis pipeline (backend/analysis/) ---------------------------
# One model per stage, all configurable via env var, all lazy-loaded and
# reused across articles (see analysis/model_utils.py). Devices accept "cpu",
# "cuda"/"cuda:0", or "auto" (CUDA if available, else CPU).
#
# NOTE on migration pressure: changing EMBEDDING_MODEL (above) changes vector
# dimensionality (e.g. multilingual-e5-small is 384-dim,
# paraphrase-multilingual-mpnet-base-v2 is 768-dim). embeddings.cosine_similarity
# silently returns 0.0 when comparing vectors of different lengths, so existing
# rows embedded under an old model just stop matching anything - they are not
# flagged as stale. Re-embedding existing articles/projects after changing this
# is a manual follow-up (no automatic migration is run here).

# Zero-shot category + tone classification (MoritzLaurer/mDeBERTa-v3-base-mnli-xnli).
CLASSIFICATION_MODEL = os.environ.get(
    "CLASSIFICATION_MODEL", "MoritzLaurer/mDeBERTa-v3-base-mnli-xnli"
).strip()
# Only relevant when CLASSIFICATION_PROVIDER is "local".
CLASSIFICATION_DEVICE = os.environ.get("CLASSIFICATION_DEVICE", "cpu").strip()
CLASSIFICATION_CONFIDENCE_THRESHOLD = float(
    os.environ.get("CLASSIFICATION_CONFIDENCE_THRESHOLD", "0.4") or 0.4
)
# "local" (default) or "hf_api" - see the Hugging Face Inference API section above.
CLASSIFICATION_PROVIDER = os.environ.get("CLASSIFICATION_PROVIDER", "local").strip().lower()

# Structured extraction (summary/feedback lists/opinions/ideas/key points) now
# goes through the configured LLM provider (llm_client.chat_completion), the
# same one used for enrichment/Copilot/discovery - no local model is loaded
# for this stage. STRUCTURED_EXTRACTION_MODEL/_DEVICE are no-op compatibility
# settings kept only so old .env files with these set don't break; they are
# not read by structured_extraction.py.
STRUCTURED_EXTRACTION_MODEL = os.environ.get("STRUCTURED_EXTRACTION_MODEL", "").strip()
STRUCTURED_EXTRACTION_DEVICE = os.environ.get("STRUCTURED_EXTRACTION_DEVICE", "cpu").strip()
STRUCTURED_EXTRACTION_MAX_NEW_TOKENS = int(
    os.environ.get("STRUCTURED_EXTRACTION_MAX_NEW_TOKENS", "900") or 900
)
STRUCTURED_EXTRACTION_TEMPERATURE = float(
    os.environ.get("STRUCTURED_EXTRACTION_TEMPERATURE", "0.0") or 0.0
)
# One retry with a correction prompt when the first pass isn't valid JSON /
# doesn't match the expected shape; 0 disables the retry.
STRUCTURED_EXTRACTION_MAX_RETRIES = int(
    os.environ.get("STRUCTURED_EXTRACTION_MAX_RETRIES", "1") or 1
)

# Optional dedicated NER model for entity extraction. Empty (default) means
# the stage is disabled and entities fall back to whatever structured
# extraction already produced (organizations/entities fields).
ENTITY_EXTRACTION_MODEL = os.environ.get("ENTITY_EXTRACTION_MODEL", "").strip()
ENTITY_EXTRACTION_DEVICE = os.environ.get("ENTITY_EXTRACTION_DEVICE", "cpu").strip()
ENTITY_EXTRACTION_CONFIDENCE_THRESHOLD = float(
    os.environ.get("ENTITY_EXTRACTION_CONFIDENCE_THRESHOLD", "0.5") or 0.5
)

# Region detection (analysis/region_detection.py) is a deterministic local
# stage, not a model - this threshold only controls the region_low_confidence
# flag used for logging/observability. The raw region/region_confidence are
# always stored regardless of this threshold.
REGION_DETECTION_CONFIDENCE_THRESHOLD = float(
    os.environ.get("REGION_DETECTION_CONFIDENCE_THRESHOLD", "0.5") or 0.5
)
# "off" (default) or "on" - "on" bypasses the rule-based scan entirely and
# answers region from a single direct LLM call instead (see
# region_detection.py's _llm_only_region()), through the same configured
# provider as the rest of the pipeline (config.LLM_PROVIDER). Off by default
# for the same reason the stage is rule-based to begin with: a per-article
# LLM round trip against a single local Ollama server isn't free.
REGION_DETECTION_LLM_FALLBACK = os.environ.get("REGION_DETECTION_LLM_FALLBACK", "off").strip().lower()

# "off" (default) or "on" - "on" bypasses the majority vote over
# structured_extraction's per-quote gender/age_range tags entirely and
# answers from a single direct LLM call instead (see
# analysis/demographics_detection.py's _llm_only_demographics()), through the
# same configured provider as the rest of the pipeline (config.LLM_PROVIDER).
# Off by default for the same reason as REGION_DETECTION_LLM_FALLBACK above -
# a per-article LLM round trip against a single local Ollama server isn't free.
DEMOGRAPHICS_LLM_FALLBACK = os.environ.get("DEMOGRAPHICS_LLM_FALLBACK", "off").strip().lower()

# Pages built around a military/political, Lebanon-and-region news focus
# (Newspaper, Sunday Report, Incidents, Events, Event types, Scheduled
# reports): "off" (default) hides each from the sidebar and from the links
# into it elsewhere in the dashboard; "on" shows it. Display only - the routes,
# APIs and scheduled jobs keep working either way. Switched per page on the
# Settings page (services/settings/runtime_settings.py's PAGE_VISIBILITY_KEYS).
SHOW_PAGE_NEWSPAPER = os.environ.get("SHOW_PAGE_NEWSPAPER", "off").strip().lower()
SHOW_PAGE_SUNDAY_REPORT = os.environ.get("SHOW_PAGE_SUNDAY_REPORT", "off").strip().lower()
SHOW_PAGE_INCIDENTS = os.environ.get("SHOW_PAGE_INCIDENTS", "off").strip().lower()
SHOW_PAGE_EVENTS = os.environ.get("SHOW_PAGE_EVENTS", "off").strip().lower()
SHOW_PAGE_EVENT_TYPES = os.environ.get("SHOW_PAGE_EVENT_TYPES", "off").strip().lower()
SHOW_PAGE_SCHEDULED_REPORTS = os.environ.get("SHOW_PAGE_SCHEDULED_REPORTS", "off").strip().lower()

# Location stage for the news map (analysis/location_extraction.py,
# services/geo/article_locations.py): one extra LLM call per analyzed
# article, naming the places it mentions down to neighborhood level. On by
# default but skipped automatically - no model call at all - until a
# gazetteer has been imported (scripts/import_geo_gazetteer.py), so a
# deployment that never sets up the map pays nothing for it. Set it to
# false to keep the gazetteer but stop new analysis from paying for the call;
# the locations-only backfill still works.
LOCATION_EXTRACTION_ENABLED = _env_bool("LOCATION_EXTRACTION_ENABLED", True)
LOCATION_EXTRACTION_MAX_NEW_TOKENS = int(os.environ.get("LOCATION_EXTRACTION_MAX_NEW_TOKENS", "700") or 700)
LOCATION_EXTRACTION_MAX_RETRIES = int(os.environ.get("LOCATION_EXTRACTION_MAX_RETRIES", "1") or 1)
# Per-article cap on stored mentions - a long round-up naming every
# district in a country would otherwise drown the map in one article.
LOCATION_EXTRACTION_MAX_MENTIONS = int(os.environ.get("LOCATION_EXTRACTION_MAX_MENTIONS", "15") or 15)

# Incidents (services/incidents/incidents.py): rules that group articles
# reporting the same event. The window is measured from an incident's first
# day; the embedding thresholds are cosine on articles.embedding_json
# (bge-m3 by default) - at or above HIGH the texts count as strong support,
# below LOW as a strike against.
INCIDENT_DATE_WINDOW_DAYS = int(os.environ.get("INCIDENT_DATE_WINDOW_DAYS", "2") or 2)
INCIDENT_MIN_ARTICLES = int(os.environ.get("INCIDENT_MIN_ARTICLES", "2") or 2)
INCIDENT_EMBEDDING_HIGH = float(os.environ.get("INCIDENT_EMBEDDING_HIGH", "0.80") or 0.80)
INCIDENT_EMBEDDING_LOW = float(os.environ.get("INCIDENT_EMBEDDING_LOW", "0.65") or 0.65)

# Chunking for long article text: applied uniformly by article_prep.py before
# handing text to any model with a limited context window.
ANALYSIS_CHUNK_SIZE_CHARS = int(os.environ.get("ANALYSIS_CHUNK_SIZE_CHARS", "2000") or 2000)
ANALYSIS_CHUNK_OVERLAP_CHARS = int(os.environ.get("ANALYSIS_CHUNK_OVERLAP_CHARS", "200") or 200)
# Hard cap on how much article text ever reaches a model, pre-chunking.
ANALYSIS_MAX_INPUT_CHARS = int(os.environ.get("ANALYSIS_MAX_INPUT_CHARS", "20000") or 20000)

# Source-language detection: metadata only (source_language/source_language_confidence
# on the articles table) - never used to translate or alter stored text, and
# every other stage's model is already multilingual-capable.
LANGUAGE_DETECTION_MODEL = os.environ.get(
    "LANGUAGE_DETECTION_MODEL", "papluca/xlm-roberta-base-language-detection"
).strip()
LANGUAGE_DETECTION_DEVICE = os.environ.get("LANGUAGE_DETECTION_DEVICE", "cpu").strip()
LANGUAGE_DETECTION_CONFIDENCE_THRESHOLD = float(
    os.environ.get("LANGUAGE_DETECTION_CONFIDENCE_THRESHOLD", "0.5") or 0.5
)

# --- Analysis concurrency ----------------------------------------------------
# How many articles one analysis run (services/pipeline/pipeline.py) analyzes
# in parallel. Deliberately low: with the default `ollama` provider the
# limiting factor is one local model server, which also competes with the local
# embedding model for the same CPU/GPU, so a high number here mostly produces
# queueing and timeouts rather than throughput. Raise it only after watching
# what your own host actually sustains - and further still if you point
# LLM_PROVIDER at a hosted provider, whose ceiling is an account-level
# concurrency/rate limit instead.
try:
    ANALYSIS_CONCURRENCY = max(1, int(os.environ.get("ANALYSIS_CONCURRENCY", "2")))
except ValueError:
    ANALYSIS_CONCURRENCY = 2


# --- Similarity thresholds ---------------------------------------------------
# Every embedding-based attach-or-create/match decision in the app compares a
# cosine similarity score (embeddings.cosine_similarity, all in the same
# config.EMBEDDING_MODEL space) against a floor tuned for that decision's own
# precision/recall trade-off. Collected here rather than left as a local
# constant in each module, so tuning one doesn't require finding it first.
# None of these are empirically validated - they are conservative starting
# points favoring precision over recall.

# services/articles/store.py's save_articles(): the score at/above which a
# freshly saved article with no explicit project_id gets auto-linked to the
# project whose stored embedding it best matches.
PROJECT_ATTRIBUTION_SIMILARITY_THRESHOLD = float(
    os.environ.get("PROJECT_ATTRIBUTION_SIMILARITY_THRESHOLD", "0.78") or 0.78
)

# services/articles/articles_search.py's search_results(): the score at/above
# which the semantic ranking pass counts a result as a real match rather than
# background noise from the bounded corpus scan.
SEARCH_SEMANTIC_MATCH_THRESHOLD = float(
    os.environ.get("SEARCH_SEMANTIC_MATCH_THRESHOLD", "0.78") or 0.78
)
# ...and how far above the query's own median similarity to the scanned
# articles it must also be. A fixed threshold alone can't tell a match from
# noise: multilingual-e5 squeezes every cosine into ~0.7-0.9, so gibberish like
# "kkkkkkkkkk" cleared 0.78 against over half a project's articles. What a real
# match does that noise doesn't is stand out from the rest of the corpus for
# that same query. The median is taken over the project's unfiltered newest
# scan, so narrowing the list with a filter never raises the bar. Below
# SEARCH_SEMANTIC_BASELINE_MIN_ROWS embedded articles the median says too
# little, and the margin is added to the threshold instead.
SEARCH_SEMANTIC_MIN_MARGIN = float(
    os.environ.get("SEARCH_SEMANTIC_MIN_MARGIN", "0.08") or 0.08
)
SEARCH_SEMANTIC_BASELINE_MIN_ROWS = int(
    os.environ.get("SEARCH_SEMANTIC_BASELINE_MIN_ROWS", "10") or 10
)


# services/competitors/competitor_analysis.py's semantic-mention fallback:
# only ever consulted when no literal name/alias was found in the text, so
# this is set high (unrelated passages typically score well below 0.3; a
# shared-topic-but-different-company pair still commonly clears 0.5-0.6) as a
# deliberate trade against misattributing someone else's coverage.
COMPETITOR_SEMANTIC_MATCH_THRESHOLD = float(
    os.environ.get("COMPETITOR_SEMANTIC_MATCH_THRESHOLD", "0.62") or 0.62
)

# services/articles/idea_clustering.py: the score at/above which a new idea
# attaches to an existing idea_clusters row instead of starting a new one.
IDEA_SIMILARITY_THRESHOLD = float(os.environ.get("IDEA_SIMILARITY_THRESHOLD", "0.86") or 0.86)

# services/articles/idea_clustering.py: same pattern applied to
# segment_taxonomy. Segment phrases are short (2-4 words), which tends to
# score lower on cosine similarity than full sentences even when they mean
# the same thing - hence the slightly lower bar than IDEA_SIMILARITY_THRESHOLD.
SEGMENT_SIMILARITY_THRESHOLD = float(os.environ.get("SEGMENT_SIMILARITY_THRESHOLD", "0.80") or 0.80)

# services/articles/idea_comparisons.py: how many of a project's idea_clusters
# (highest frequency_estimate first) get a comparison card per regeneration.
# Each qualifying cluster costs one LLM call, so this bounds that the same way
# competitor findings cap evidence per competitor - a project with hundreds of
# clusters must not turn one "Regenerate" click into hundreds of calls against
# a local model.
IDEA_COMPARISON_MAX_CLUSTERS = int(os.environ.get("IDEA_COMPARISON_MAX_CLUSTERS", "20") or 20)

# services/articles/idea_comparisons.py's generate_idea_comparisons(): a wall
# clock budget for the whole regenerate-all-clusters loop, not any single LLM
# call (chat_completion already times out per-call via
# LLM_REQUEST_TIMEOUT_SECONDS). Without this, IDEA_COMPARISON_MAX_CLUSTERS
# clusters each taking up to LLM_REQUEST_TIMEOUT_SECONDS can turn one
# "Regenerate" click into several minutes with no ceiling. Hitting the budget
# stops before the next cluster rather than mid-call, so it always returns a
# clean partial result (already-written clusters saved, nothing half-done).
IDEA_COMPARISON_REGENERATE_TIMEOUT_SECONDS = float(
    os.environ.get("IDEA_COMPARISON_REGENERATE_TIMEOUT_SECONDS", "180") or 180
)

# services/competitors/competitor_analysis.py's run_analysis_job(): one LLM
# call per competitor, run through a small thread pool for the same reason
# ANALYSIS_CONCURRENCY above is kept low - the ceiling is the provider's, and
# this shares an account with article enrichment and Copilot chat. Distinct
# from ANALYSIS_CONCURRENCY because it bounds a different pipeline (competitor
# finding generation, not article sentiment analysis) with its own workload
# shape.
try:
    COMPETITOR_ANALYSIS_CONCURRENCY = max(1, int(os.environ.get("COMPETITOR_ANALYSIS_CONCURRENCY", "4")))
except ValueError:
    COMPETITOR_ANALYSIS_CONCURRENCY = 4

# services/competitors/finding_translation.py's localize_findings(): same
# per-request wall-clock budget as IDEA_COMPARISON_REGENERATE_TIMEOUT_SECONDS
# above, but for GET /studies/{id}/findings and GET /findings/{id} translating
# a whole findings list (plus its history) into a non-default locale. Without
# it, a study with several uncached findings turns one dashboard/report load
# into one serial LLM_REQUEST_TIMEOUT_SECONDS-bounded call per finding, which
# a slow/local model can carry past nginx's own proxy_read_timeout. Any
# finding still untranslated once the budget runs out is returned as its
# canonical (English) version - the same locale_fallback shape a single
# failed translation already returns - and its background call keeps running
# to populate the cache for the next request rather than being abandoned.
try:
    FINDING_TRANSLATION_BUDGET_SECONDS = float(os.environ.get("FINDING_TRANSLATION_BUDGET_SECONDS", "20") or 20)
except ValueError:
    FINDING_TRANSLATION_BUDGET_SECONDS = 20.0


# Apply pending schema migrations when the API starts. Set false to manage them
# out of band (`python migrate.py`) — e.g. when several backend replicas share
# one database and only a deploy step should migrate it.
MIGRATE_ON_STARTUP = _env_bool("MIGRATE_ON_STARTUP", True)


# --- Auth -------------------------------------------------------------------
SESSION_COOKIE_NAME = os.environ.get("SESSION_COOKIE_NAME", "strata_session")
CSRF_COOKIE_NAME = os.environ.get("CSRF_COOKIE_NAME", "strata_csrf")
SESSION_TTL_HOURS = int(os.environ.get("SESSION_TTL_HOURS", "12") or 12)
# Cookies default to Secure (HTTPS-only). Set COOKIE_SECURE=false for plain-http
# local/dev deployments (e.g. this repo's compose.yaml stack, which has no TLS
# termination configured) - the browser silently drops Secure cookies over http.
COOKIE_SECURE = _env_bool("COOKIE_SECURE", True)
COOKIE_SAMESITE = os.environ.get("COOKIE_SAMESITE", "lax").strip().lower()

# Comma-separated list of origins allowed to make credentialed cross-origin
# requests. The dashboard is normally served same-origin behind nginx/Vite's
# proxy, so this is mainly for local dev where the Vite dev server runs on a
# different port than uvicorn.
CORS_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("CORS_ALLOWED_ORIGINS", "http://localhost:5173").split(",")
    if origin.strip()
]

# Bootstrap admin, created on startup if the users table is empty.
ADMIN_BOOTSTRAP_USERNAME = os.environ.get("ADMIN_BOOTSTRAP_USERNAME", "").strip()
ADMIN_BOOTSTRAP_EMAIL = os.environ.get("ADMIN_BOOTSTRAP_EMAIL", "").strip()
ADMIN_BOOTSTRAP_PASSWORD = os.environ.get("ADMIN_BOOTSTRAP_PASSWORD", "").strip()


# --- OCR ----------------------------------------------------------------------
# Tesseract language string passed straight through to pytesseract
# (services/documents/extraction.py's image_to_string(lang=...) calls).
# "eng+ara" by default so a scanned/image document in either interface
# language OCRs correctly out of the box - the backend container image installs both
# tesseract-ocr-eng and tesseract-ocr-ara so that default actually works there.
# Any Tesseract-recognized language code (or +-joined combination) is valid;
# an unavailable one fails loudly at OCR time via pytesseract's own error
# rather than being validated here against the installed pack list.
OCR_LANGUAGES = os.environ.get("OCR_LANGUAGES", "eng+ara").strip() or "eng+ara"


# --- Locale (interface language / AI output language) --------------------------
# The closed set of locales the frontend's interface language switcher, and any
# locale-aware backend output (Intelligence Copilot replies, generated report
# summaries), may request. This is deliberately not user-editable input - see
# services/i18n/locales.py, which is the only place a request-supplied locale
# string is turned into either a validated code from this list or a rejection;
# nothing downstream ever sees an unvalidated locale value.
SUPPORTED_LOCALES = ("en", "ar")
DEFAULT_LOCALE = "en"


# --- Online collection (integration phases 03-04) ---------------------------
# The app is a collection-and-analysis app by default: COLLECTION_ENABLED is
# ON, as are the keyless providers and discovery tiers below (Google News,
# GDELT, DuckDuckGo search, URL resolving). What stays OFF until an operator
# opts in: every provider that needs a credential or scrapes a social
# platform (X, Telegram, Reddit, Apify), and Under Scope's external providers.
# Set COLLECTION_ENABLED=false for a document-only deployment that fetches
# nothing (docs/deployment.md). COLLECTION_ENABLED gates the whole online
# tier - the API refuses to queue a collection run without it and the
# collector worker refuses to start. It is read by both processes, so set it
# in backend/.env. Uploaded text, evidence, private prompts and credentials
# never go to any of these, whatever is enabled.
COLLECTION_ENABLED = _env_bool("COLLECTION_ENABLED", True)
# Identity this worker process records on the runs it claims.
COLLECTOR_WORKER_ID = os.environ.get("COLLECTOR_WORKER_ID", "").strip()
# How often the worker looks for queued runs, and how often a running crawl
# proves it is alive. A run whose heartbeat is older than
# COLLECTION_STALE_MINUTES is reclaimed as interrupted.
COLLECTOR_POLL_SECONDS = float(os.environ.get("COLLECTOR_POLL_SECONDS", "5") or 5)
COLLECTOR_HEARTBEAT_SECONDS = float(os.environ.get("COLLECTOR_HEARTBEAT_SECONDS", "15") or 15)
COLLECTION_STALE_MINUTES = int(os.environ.get("COLLECTION_STALE_MINUTES", "15") or 15)
# A worker whose own heartbeat (collection_workers) is older than this is
# reported as stopped by GET /api/collection/health.
COLLECTOR_WORKER_STALE_SECONDS = int(os.environ.get("COLLECTOR_WORKER_STALE_SECONDS", "90") or 90)
# Whether the worker also queues due scheduled runs (project_collection_settings).
# Leave true on every worker: the claim is atomic, so several schedulers never
# double-start a project.
COLLECTOR_SCHEDULER_ENABLED = _env_bool("COLLECTOR_SCHEDULER_ENABLED", True)
# Relevance screening of what a collection run observed (services/collection/
# screening.py): off | observe (record decisions only). `enforce` is retired: it read as
# observe - skipping what is not relevant is the analysis gate's job.
COLLECTION_RELEVANCE_SCREENING_MODE = (
    os.environ.get("COLLECTION_RELEVANCE_SCREENING_MODE", "observe").strip().lower() or "observe"
)
# Crawl politeness (Scrapy): strata-scraper's defaults.
COLLECTION_ROBOTSTXT_OBEY = _env_bool("COLLECTION_ROBOTSTXT_OBEY", True)
COLLECTION_DOWNLOAD_DELAY = float(os.environ.get("COLLECTION_DOWNLOAD_DELAY", "1") or 0)
COLLECTION_MAX_ITEMS_PER_SOURCE = int(os.environ.get("COLLECTION_MAX_ITEMS_PER_SOURCE", "100") or 100)
COLLECTION_MIN_TEXT_CHARS = int(os.environ.get("COLLECTION_MIN_TEXT_CHARS", "300") or 300)
COLLECTION_USER_AGENT = os.environ.get(
    "COLLECTION_USER_AGENT", "Mozilla/5.0 (compatible; StrataUnifiedCollector/1.0)"
).strip()
# The SSRF guard refuses private/loopback targets. Only a local test harness
# (a controlled HTTP feed on 127.0.0.1) should ever turn this on.
COLLECTION_ALLOW_PRIVATE_HOSTS = _env_bool("COLLECTION_ALLOW_PRIVATE_HOSTS", False)


# --- Online collection providers (phase 04) ---------------------------------
# strata-scraper's per-source-type providers (collector/providers/). Each
# needs COLLECTION_ENABLED *and* its own setting or credential below; the
# keyless Google News and GDELT are on by default, the rest are off or empty.
# A source whose provider is not enabled is reported `skipped` on the run
# (naming the setting it needs), never fetched.
# Credentials are read only from the environment and are never logged or put
# into a run's notes (collector/providers/common.redact). Nothing uploaded, no
# evidence and no prompt is ever sent to a provider: a request carries only
# the source's own URL or search term.


def _collection_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _collection_list(name: str, *, upper: bool = False) -> list[str]:
    values = [part.strip() for part in os.environ.get(name, "").split(",") if part.strip()]
    return [value.upper() if upper else value.lower() for value in values]


# `keyword` sources: Google News RSS search feeds (news.google.com), each
# item's news.google.com redirect link decoded to the publisher's own URL
# (googlenewsdecoder, GOOGLE_NEWS_DECODE_CONCURRENCY decodes at a time).
COLLECTION_GOOGLE_NEWS_ENABLED = _env_bool("COLLECTION_GOOGLE_NEWS_ENABLED", True)
GOOGLE_NEWS_DECODE_CONCURRENCY = max(1, _collection_int("GOOGLE_NEWS_DECODE_CONCURRENCY", 8))
# `keyword` sources: GDELT DOC 2.0 news search (free, no key). Optional
# publisher country (ISO 3166-1 alpha-2) / language filters; a project's
# business profile target countries win over GDELT_SOURCE_COUNTRIES, and a
# source's own settings.gdelt_countries/gdelt_languages win over both.
COLLECTION_GDELT_ENABLED = _env_bool("COLLECTION_GDELT_ENABLED", True)
COLLECTION_GDELT_MAX_RECORDS = max(1, min(250, _collection_int("COLLECTION_GDELT_MAX_RECORDS", 10)))
GDELT_SOURCE_COUNTRIES = _collection_list("GDELT_SOURCE_COUNTRIES", upper=True)
GDELT_SOURCE_LANGUAGES = _collection_list("GDELT_SOURCE_LANGUAGES")
# `username`/`hashtag`/`tweet` sources without Apify: fetch x.com pages and
# hydrate single posts through the public api.fxtwitter.com.
COLLECTION_X_ENABLED = _env_bool("COLLECTION_X_ENABLED", False)
# `telegram` sources: public channel previews (t.me/s/<channel>) and their
# discussion widgets.
COLLECTION_TELEGRAM_ENABLED = _env_bool("COLLECTION_TELEGRAM_ENABLED", False)
# `reddit` sources: Apify (APIFY_API_TOKEN) when configured, else Reddit's
# OAuth API with an app-only token (REDDIT_OAUTH_CLIENT_ID/SECRET), else the
# public reddit.com/*.json endpoints - only when this is true.
COLLECTION_REDDIT_PUBLIC_ENABLED = _env_bool("COLLECTION_REDDIT_PUBLIC_ENABLED", False)
REDDIT_OAUTH_CLIENT_ID = os.environ.get("REDDIT_OAUTH_CLIENT_ID", "").strip()
REDDIT_OAUTH_CLIENT_SECRET = os.environ.get("REDDIT_OAUTH_CLIENT_SECRET", "").strip()
REDDIT_OAUTH_USER_AGENT = os.environ.get("REDDIT_OAUTH_USER_AGENT", "").strip()


def reddit_oauth_configured() -> bool:
    return bool(REDDIT_OAUTH_CLIENT_ID and REDDIT_OAUTH_CLIENT_SECRET)


# Optional outbound proxies (may embed user:pass; never logged). Reddit and
# Telegram requests fall back to SCRAPE_PROXY_URL when their own is unset.
SCRAPE_PROXY_URL = os.environ.get("SCRAPE_PROXY_URL", "").strip()
REDDIT_PROXY_URL = os.environ.get("REDDIT_PROXY_URL", "").strip()
TELEGRAM_PROXY_URL = os.environ.get("TELEGRAM_PROXY_URL", "").strip()

# Apify hosted actors: the only path for `facebook`/`instagram`/`linkedin`/
# `threads` sources, the preferred one for `reddit`, and tweet search for
# `keyword`/`hashtag`. Token unset = those paths are skipped.
APIFY_API_TOKEN = os.environ.get("APIFY_API_TOKEN", "").strip()
APIFY_TIMEOUT_SECONDS = _collection_int("APIFY_TIMEOUT_SECONDS", 120)


def apify_configured() -> bool:
    return bool(APIFY_API_TOKEN)


APIFY_TWITTER_SEARCH_ACTOR = os.environ.get("APIFY_TWITTER_SEARCH_ACTOR", "apidojo/tweet-scraper").strip()
APIFY_TWITTER_MAX_TWEETS = _collection_int("APIFY_TWITTER_MAX_TWEETS", 20)
APIFY_TWITTER_SEARCH_TIMEOUT_SECONDS = _collection_int("APIFY_TWITTER_SEARCH_TIMEOUT_SECONDS", APIFY_TIMEOUT_SECONDS)
APIFY_REDDIT_SEARCH_ACTOR = os.environ.get("APIFY_REDDIT_SEARCH_ACTOR", "trudax/reddit-scraper-lite").strip()
APIFY_REDDIT_MAX_ITEMS = _collection_int("APIFY_REDDIT_MAX_ITEMS", 20)
APIFY_REDDIT_SEARCH_TIMEOUT_SECONDS = _collection_int("APIFY_REDDIT_SEARCH_TIMEOUT_SECONDS", 240)
APIFY_LINKEDIN_POSTS_ACTOR = os.environ.get("APIFY_LINKEDIN_POSTS_ACTOR", "harvestapi/linkedin-company-posts").strip()
APIFY_LINKEDIN_SEARCH_ACTOR = os.environ.get("APIFY_LINKEDIN_SEARCH_ACTOR", "harvestapi/linkedin-post-search").strip()
APIFY_LINKEDIN_MAX_POSTS = _collection_int("APIFY_LINKEDIN_MAX_POSTS", 20)
APIFY_LINKEDIN_POSTS_TIMEOUT_SECONDS = _collection_int("APIFY_LINKEDIN_POSTS_TIMEOUT_SECONDS", APIFY_TIMEOUT_SECONDS)
APIFY_LINKEDIN_SEARCH_TIMEOUT_SECONDS = _collection_int("APIFY_LINKEDIN_SEARCH_TIMEOUT_SECONDS", APIFY_TIMEOUT_SECONDS)
APIFY_THREADS_ACTOR = os.environ.get("APIFY_THREADS_ACTOR", "automation-lab/threads-scraper").strip()
APIFY_THREADS_MAX_POSTS = _collection_int("APIFY_THREADS_MAX_POSTS", 20)
APIFY_THREADS_TIMEOUT_SECONDS = _collection_int("APIFY_THREADS_TIMEOUT_SECONDS", APIFY_TIMEOUT_SECONDS)
APIFY_FACEBOOK_PAGES_ACTOR = os.environ.get("APIFY_FACEBOOK_PAGES_ACTOR", "apify/facebook-posts-scraper").strip()
APIFY_FACEBOOK_GROUPS_ACTOR = os.environ.get("APIFY_FACEBOOK_GROUPS_ACTOR", "apify/facebook-groups-scraper").strip()
APIFY_FACEBOOK_SEARCH_ACTOR = os.environ.get(
    "APIFY_FACEBOOK_SEARCH_ACTOR", "cleansyntax/facebook-profile-posts-scraper"
).strip()
APIFY_FACEBOOK_PROFILE_ACTOR = os.environ.get(
    "APIFY_FACEBOOK_PROFILE_ACTOR", "cleansyntax/facebook-profile-posts-scraper"
).strip()
APIFY_FACEBOOK_MAX_POSTS = _collection_int("APIFY_FACEBOOK_MAX_POSTS", 20)
APIFY_FACEBOOK_PROFILE_MAX_POSTS = _collection_int("APIFY_FACEBOOK_PROFILE_MAX_POSTS", 5)
APIFY_FACEBOOK_PAGES_TIMEOUT_SECONDS = _collection_int("APIFY_FACEBOOK_PAGES_TIMEOUT_SECONDS", APIFY_TIMEOUT_SECONDS)
APIFY_FACEBOOK_GROUPS_TIMEOUT_SECONDS = _collection_int("APIFY_FACEBOOK_GROUPS_TIMEOUT_SECONDS", APIFY_TIMEOUT_SECONDS)
APIFY_FACEBOOK_SEARCH_TIMEOUT_SECONDS = _collection_int("APIFY_FACEBOOK_SEARCH_TIMEOUT_SECONDS", APIFY_TIMEOUT_SECONDS)
APIFY_FACEBOOK_PROFILE_TIMEOUT_SECONDS = _collection_int("APIFY_FACEBOOK_PROFILE_TIMEOUT_SECONDS", 180)
APIFY_INSTAGRAM_ACTOR = os.environ.get("APIFY_INSTAGRAM_ACTOR", "apify/instagram-scraper").strip()
APIFY_INSTAGRAM_MAX_POSTS = _collection_int("APIFY_INSTAGRAM_MAX_POSTS", 20)
APIFY_INSTAGRAM_TIMEOUT_SECONDS = _collection_int("APIFY_INSTAGRAM_TIMEOUT_SECONDS", APIFY_TIMEOUT_SECONDS)

# --- AI News Collector (phase 04) ---
# strata-scraper's AI News Collector (services/news_collector/), ported as a
# step of a collection run (`collection_runs.options.news_collector`). It only
# ever runs when COLLECTION_ENABLED is true *and* the project has
# `project_collection_settings.news_collector_enabled` set; everything here
# only tunes it. Every optional provider (GDELT, DeepSeek search/fetch, web
# discovery, Yahoo Finance) is off by default and needs its own flag (and,
# where it is paid, its credential). What may leave the machine: search
# queries built from the project's News Collector topics, the public pages it
# fetches, and those pages' text sent to the configured LLM - never uploaded
# documents, evidence or private prompts.
def _nc_int(name: str, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(os.environ.get(name, "") or default))
    except ValueError:
        return max(minimum, default)


def _nc_float(name: str, default: float, low: float = -1.0, high: float = 1.0) -> float:
    try:
        value = float(os.environ.get(name, "") or default)
    except ValueError:
        value = default
    return max(low, min(high, value))


# LLM call budget per briefing; 0 = automatic (2 x count + 45).
NEWS_COLLECTOR_MAX_LLM_CALLS = _nc_int("NEWS_COLLECTOR_MAX_LLM_CALLS", 0)
# A successful briefing for the same project/day/language newer than this is
# reused instead of re-run (a run's options.force overrides). 0 = never reuse.
NEWS_COLLECTOR_REFRESH_HOURS = _nc_int("NEWS_COLLECTOR_REFRESH_HOURS", 6)
NEWS_COLLECTOR_LLM_CONCURRENCY = _nc_int("NEWS_COLLECTOR_LLM_CONCURRENCY", 2, 1)
NEWS_COLLECTOR_FETCH_CONCURRENCY = _nc_int("NEWS_COLLECTOR_FETCH_CONCURRENCY", 4, 1)
NEWS_COLLECTOR_CANDIDATES_PER_TOPIC = _nc_int("NEWS_COLLECTOR_CANDIDATES_PER_TOPIC", 40, 5)
NEWS_COLLECTOR_MAX_DAYS_BACK = _nc_int("NEWS_COLLECTOR_MAX_DAYS_BACK", 30)
NEWS_COLLECTOR_INDICATOR_LOOKBACK_DAYS = _nc_int("NEWS_COLLECTOR_INDICATOR_LOOKBACK_DAYS", 14)
NEWS_COLLECTOR_DEFAULT_TIMEZONE = (os.environ.get("NEWS_COLLECTOR_DEFAULT_TIMEZONE", "") or "Asia/Beirut").strip()
NEWS_COLLECTOR_LLM_TIMEOUT_SECONDS = _nc_int("NEWS_COLLECTOR_LLM_TIMEOUT_SECONDS", 90, 5)
# The worker LLM for the small JSON steps. Unset = the app-wide LLM_PROVIDER.
# NEWS_COLLECTOR_LLM_BASE_URL points the collector alone at another
# OpenAI-compatible chat-completions endpoint (a local vLLM/Ollama).
NEWS_COLLECTOR_LLM_BASE_URL = os.environ.get("NEWS_COLLECTOR_LLM_BASE_URL", "").strip()
NEWS_COLLECTOR_LLM_MODEL = os.environ.get("NEWS_COLLECTOR_LLM_MODEL", "").strip()
NEWS_COLLECTOR_LLM_API_KEY = os.environ.get("NEWS_COLLECTOR_LLM_API_KEY", "").strip() or "ollama"
# Search backends. Google News RSS is the free default searcher (it is what
# the collector *is*, once a project turns it on); the rest are opt-in.
NEWS_COLLECTOR_GOOGLE_NEWS = _env_bool("NEWS_COLLECTOR_GOOGLE_NEWS", True)
NEWS_COLLECTOR_GDELT = _env_bool("NEWS_COLLECTOR_GDELT", False)
# DeepSeek's paid Search/Fetch APIs; both also need DEEPSEEK_API_KEY.
NEWS_COLLECTOR_DEEPSEEK_SEARCH = _env_bool("NEWS_COLLECTOR_DEEPSEEK_SEARCH", False)
NEWS_COLLECTOR_DEEPSEEK_FETCH_FALLBACK = _env_bool("NEWS_COLLECTOR_DEEPSEEK_FETCH_FALLBACK", False)
NEWS_COLLECTOR_DEEPSEEK_SEARCH_URL = os.environ.get(
    "NEWS_COLLECTOR_DEEPSEEK_SEARCH_URL", "https://api.deepseek.com/v1/tools/search").strip()
NEWS_COLLECTOR_DEEPSEEK_FETCH_URL = os.environ.get(
    "NEWS_COLLECTOR_DEEPSEEK_FETCH_URL", "https://api.deepseek.com/v1/tools/fetch").strip()
# Web discovery: a web-enabled model suggests extra candidates per topic.
# off | deepseek (DEEPSEEK_API_KEY) | openai (OPENAI_API_KEY) | ollama (a local
# model driving this app's own search code as a tool).
NEWS_COLLECTOR_DISCOVERY_PROVIDER = (os.environ.get("NEWS_COLLECTOR_DISCOVERY_PROVIDER", "") or "off").strip().lower()
NEWS_COLLECTOR_DISCOVERY_DEEP = _env_bool("NEWS_COLLECTOR_DISCOVERY_DEEP", False)
NEWS_COLLECTOR_DISCOVERY_MODEL = os.environ.get("NEWS_COLLECTOR_DISCOVERY_MODEL", "").strip()
NEWS_COLLECTOR_DISCOVERY_MAX_STEPS = _nc_int("NEWS_COLLECTOR_DISCOVERY_MAX_STEPS", 8, 1)
# Market indicators (gold, Brent, WTI daily closes) from Yahoo Finance's
# keyless chart API. Off: those indicators are simply left out; the searched
# indicators (fuel prices, exchange rates) don't need it.
NEWS_COLLECTOR_YAHOO_FINANCE = _env_bool("NEWS_COLLECTOR_YAHOO_FINANCE", False)
# Candidate screening before triage (local embeddings only, never an LLM call).
# off | observe | enforce; unset = ARTICLE_RELEVANCE_SCREENING_MODE.
NEWS_COLLECTOR_RELEVANCE_SCREENING_MODE = (os.environ.get("NEWS_COLLECTOR_RELEVANCE_SCREENING_MODE", "") or "").strip().lower()
if NEWS_COLLECTOR_RELEVANCE_SCREENING_MODE not in ("", "off", "observe", "enforce"):
    NEWS_COLLECTOR_RELEVANCE_SCREENING_MODE = ""
# Title+snippet vs a topic scores far lower than a full article vs a project,
# hence thresholds of their own (strata-scraper's, calibrated on bge-m3).
NEWS_COLLECTOR_RELEVANCE_ACCEPT_THRESHOLD = _nc_float("NEWS_COLLECTOR_RELEVANCE_ACCEPT_THRESHOLD", 0.45)
NEWS_COLLECTOR_RELEVANCE_EXCLUDE_THRESHOLD = _nc_float("NEWS_COLLECTOR_RELEVANCE_EXCLUDE_THRESHOLD", 0.25)
if NEWS_COLLECTOR_RELEVANCE_EXCLUDE_THRESHOLD > NEWS_COLLECTOR_RELEVANCE_ACCEPT_THRESHOLD:
    NEWS_COLLECTOR_RELEVANCE_EXCLUDE_THRESHOLD = NEWS_COLLECTOR_RELEVANCE_ACCEPT_THRESHOLD
# --- end AI News Collector (phase 04) ---

# --- Project discovery (phase 04) ---
# Discovery (services/projects/project_discovery.py, routes under
# /api/projects/{id}/discovery/...) suggests keywords, hashtags, accounts and
# collection sources for a project. It is an online feature: every route
# answers 409 `collection_disabled` unless COLLECTION_ENABLED is true, and it
# only ever sends the project's own metadata (name, description, location,
# target audience, keywords, hashtags, usernames) - never uploaded documents,
# articles, evidence or private prompts. The configured LLM (LLM_PROVIDER)
# drafts suggestions; each outbound tier below is a separate opt-in, all off,
# so with only COLLECTION_ENABLED=true discovery asks the model alone and
# fetches nothing else.
#
# Web search engines that ground suggestions in real results, tried in order
# (strata-scraper used "duckduckgo,bing"). Default duckduckgo; set the
# variable empty for no web search.
PROJECT_DISCOVERY_SEARCH_ENGINES = [
    engine.strip().lower()
    for engine in os.environ.get("PROJECT_DISCOVERY_SEARCH_ENGINES", "duckduckgo").split(",")
    if engine.strip().lower() in {"duckduckgo", "bing"}
]
# Fetch each suggested URL (HEAD, then a streamed GET) to drop dead links and
# resolve a site to its RSS/Atom feed. Off = suggestions stay unverified.
PROJECT_DISCOVERY_RESOLVE_URLS = _env_bool("PROJECT_DISCOVERY_RESOLVE_URLS", True)
# Ask GDELT's DOC API which publishers cover the project's keywords, fetch
# each publisher's homepage and suggest the feed it advertises (a publisher
# without one is skipped). Optional language filter: GDELT language names,
# comma-separated (e.g. "arabic,english").
PROJECT_DISCOVERY_GDELT_ENABLED = _env_bool("PROJECT_DISCOVERY_GDELT_ENABLED", True)
PROJECT_DISCOVERY_GDELT_LANGUAGES = [
    lang.strip().lower()
    for lang in os.environ.get("PROJECT_DISCOVERY_GDELT_LANGUAGES", "").split(",")
    if lang.strip()
]
# Check each suggested X handle against fxtwitter before offering it: a
# missing account is dropped, a confirmed one is offered, the rest are pending.
# Off = every suggested handle comes back pending for a person to confirm.
PROJECT_DISCOVERY_VERIFY_X_HANDLES = _env_bool("PROJECT_DISCOVERY_VERIFY_X_HANDLES", False)
PROJECT_DISCOVERY_LLM_TIMEOUT_SECONDS = float(os.environ.get("PROJECT_DISCOVERY_LLM_TIMEOUT_SECONDS", "90") or 90)
PROJECT_DISCOVERY_HTTP_TIMEOUT_SECONDS = float(os.environ.get("PROJECT_DISCOVERY_HTTP_TIMEOUT_SECONDS", "15") or 15)
PROJECT_DISCOVERY_MAX_SOURCES = int(os.environ.get("PROJECT_DISCOVERY_MAX_SOURCES", "10") or 10)
PROJECT_DISCOVERY_USER_AGENT = os.environ.get(
    "PROJECT_DISCOVERY_USER_AGENT", "Mozilla/5.0 (compatible; StrataUnifiedDiscovery/1.0)"
).strip()

# --- Online competitor workflow (phase 05) ---
# strata-scraper's competitor discovery, channel finding and business-website
# scrape (services/competitors/competitor_discovery.py, channel_finder.py,
# business_profile_store.scrape_website). Online: every such route answers
# 409 `collection_disabled` unless COLLECTION_ENABLED is true, and each
# outbound tier reuses the project-discovery switches above - web search
# (PROJECT_DISCOVERY_SEARCH_ENGINES), fetching a competitor's website or a
# suggested URL (PROJECT_DISCOVERY_RESOLVE_URLS) and the fxtwitter handle
# check (PROJECT_DISCOVERY_VERIFY_X_HANDLES). The business-website scrape is
# its own explicit action (POST .../profile/scrape). Only business-profile
# and competitor metadata (names, websites, industry, market, countries) is
# ever sent - never documents, articles or evidence. Model calls use the
# competitor provider (COMPETITOR_LLM_*).
COMPETITOR_DISCOVERY_LLM_TIMEOUT_SECONDS = float(os.environ.get("COMPETITOR_DISCOVERY_LLM_TIMEOUT_SECONDS", "120") or 120)
# A discovery job whose heartbeat is older than this is marked abandoned (the
# backend restarted mid-run) and no longer blocks a new one.
COMPETITOR_DISCOVERY_STALE_MINUTES = int(os.environ.get("COMPETITOR_DISCOVERY_STALE_MINUTES", "20") or 20)
# How many tracked competitors' channels are looked up in parallel.
COMPETITOR_DISCOVERY_CONCURRENCY = max(1, int(os.environ.get("COMPETITOR_DISCOVERY_CONCURRENCY", "3") or 3))
# A valid owned social account (x/linkedin/facebook/instagram/threads) whose
# last N collection runs all came back `empty` is switched to rejected. 0 = never.
COMPETITOR_ACCOUNT_DISABLE_AFTER_EMPTY_RUNS = int(os.environ.get("COMPETITOR_ACCOUNT_DISABLE_AFTER_EMPTY_RUNS", "3") or 0)

# --- Under Scope verification (phase 05) ---
# Media checks (is this image/video AI-generated or manipulated? where did it
# first appear?) and claim checks (services/verify/, routes under /api/verify,
# dashboard /under-scope). See docs/under-scope.md.
#
# Offline by default: with nothing below set, a media check runs only local
# forensics (embedded metadata, C2PA when c2pa-python is installed, EXIF,
# perceptual hash, ffmpeg keyframes when ffmpeg is installed) and a claim
# check searches only articles in projects the requester can see, judged by
# the configured LLM (LLM_PROVIDER). An external provider needs THREE things
# before it receives anything: this master switch, its own setting or
# credential, and the requester ticking "use external providers" on that
# one check (services/verify/providers.py).
VERIFY_EXTERNAL_PROVIDERS_ENABLED = _env_bool("VERIFY_EXTERNAL_PROVIDERS_ENABLED", False)

# AI-media detectors (receive the image, or a video's keyframes).
# auto = the first one with credentials; none = off.
VERIFY_DETECTOR_PROVIDER = (os.environ.get("VERIFY_DETECTOR_PROVIDER", "") or "auto").strip().lower()
SIGHTENGINE_API_USER = os.environ.get("SIGHTENGINE_API_USER", "").strip()
SIGHTENGINE_API_SECRET = os.environ.get("SIGHTENGINE_API_SECRET", "").strip()
HIVE_API_KEY = os.environ.get("HIVE_API_KEY", "").strip()

# Reverse image search. Google Vision receives the image bytes; SerpApi's
# Google Lens only the media link of a check started from a URL.
VERIFY_REVERSE_SEARCH_PROVIDER = (os.environ.get("VERIFY_REVERSE_SEARCH_PROVIDER", "") or "auto").strip().lower()
GOOGLE_VISION_API_KEY = os.environ.get("GOOGLE_VISION_API_KEY", "").strip()
SERPAPI_API_KEY = os.environ.get("SERPAPI_API_KEY", "").strip()

# Claim evidence beyond the local corpus (each receives the claim's search
# queries): Google Fact Check Tools (its key), SerpApi web search
# (SERPAPI_API_KEY plus this switch) and GDELT's DOC API (keyless, this switch).
GOOGLE_FACTCHECK_API_KEY = os.environ.get("GOOGLE_FACTCHECK_API_KEY", "").strip()
VERIFY_WEB_SEARCH_ENABLED = _env_bool("VERIFY_WEB_SEARCH_ENABLED", False)
VERIFY_GDELT_ENABLED = _env_bool("VERIFY_GDELT_ENABLED", False)

# Fetching from the web: a pasted link (a direct file, else the page's
# og:image / og:video), X posts through fxtwitter's public API, platform
# posts through yt-dlp (optional install) and reading the pages a reverse or
# web search found (to date or quote them). Each is its own opt-in.
VERIFY_URL_FETCH_ENABLED = _env_bool("VERIFY_URL_FETCH_ENABLED", False)
VERIFY_FXTWITTER_ENABLED = _env_bool("VERIFY_FXTWITTER_ENABLED", False)
VERIFY_YTDLP_ENABLED = _env_bool("VERIFY_YTDLP_ENABLED", False)
VERIFY_PAGE_FETCH_ENABLED = _env_bool("VERIFY_PAGE_FETCH_ENABLED", False)


def _verify_int(name: str, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


VERIFY_MAX_UPLOAD_MB = _verify_int("VERIFY_MAX_UPLOAD_MB", 50, 1)
VERIFY_MAX_VIDEO_SECONDS = _verify_int("VERIFY_MAX_VIDEO_SECONDS", 180, 1)
VERIFY_MAX_KEYFRAMES = _verify_int("VERIFY_MAX_KEYFRAMES", 8, 1)
# Reverse search is billed per image, so only the first few keyframes of a
# video are searched (detection still covers every keyframe).
VERIFY_REVERSE_SEARCH_FRAMES = _verify_int("VERIFY_REVERSE_SEARCH_FRAMES", 3, 1)
# 0 = no quota. Reviewers (verify.review / full access) are never limited.
VERIFY_DAILY_QUOTA_PER_USER = _verify_int("VERIFY_DAILY_QUOTA_PER_USER", 50)
VERIFY_MEDIA_RETENTION_DAYS = _verify_int("VERIFY_MEDIA_RETENTION_DAYS", 30, 1)
VERIFY_CACHE_DAYS = _verify_int("VERIFY_CACHE_DAYS", 7)
# A queued/running check whose row hasn't moved for this long is marked
# failed (at startup and when it is read) - only those, so restarting one
# backend process never fails a check another process is still running.
VERIFY_STALE_MINUTES = _verify_int("VERIFY_STALE_MINUTES", 30, 1)
VERIFY_STORAGE_DIR = Path(os.environ.get("VERIFY_STORAGE_DIR", "").strip() or (BASE_DIR.parent / "storage" / "verify"))
FFMPEG_PATH = os.environ.get("FFMPEG_PATH", "ffmpeg").strip() or "ffmpeg"
FFPROBE_PATH = os.environ.get("FFPROBE_PATH", "ffprobe").strip() or "ffprobe"
VERIFY_HTTP_USER_AGENT = os.environ.get(
    "VERIFY_HTTP_USER_AGENT", "Mozilla/5.0 (compatible; StrataUnifiedVerify/1.0)"
).strip()
# --- end Under Scope verification (phase 05) ---
