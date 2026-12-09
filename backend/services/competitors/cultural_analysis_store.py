"""How well the business fits the culture(s) it chose to target.

Ported from strata-scraper. One model call over the already-derived business
profile (business_profile_store.profile_context: name, industry, market,
positioning, offerings, audience, target countries) - never documents,
articles or evidence. Not an online feature: it fetches nothing and runs on
the competitor model (COMPETITOR_LLM_*, local by default), so it works with
collection off. Optional and study-scoped: a study with no target countries
gets none (build_analysis refuses).

Written in the requested interface language (`generated_language`); a reply
in the wrong script is retried once, and a failed regeneration never
overwrites the last good analysis.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

import config
import db
from llm_client import LLMError
from prompt_loader import load_prompt
from services.competitors import business_profile_store, competitor_llm
from services.competitors.countries import country_label, validate_countries
from services.i18n.locales import language_instruction
from services.news_collector.language import text_matches_output_language

logger = logging.getLogger(__name__)

PROMPT_VERSION = "cultural-analysis-2026-12-08"
CULTURAL_ANALYSIS_SYSTEM_PROMPT = load_prompt("cultural_analysis_system_prompt.txt")

COLUMNS = """
    id, project_id, status, target_countries, summary, success_factors,
    benefits, challenges, insights, error, analysis_model, prompt_version,
    generated_language, generated_at, created_at, updated_at
"""
LIST_FIELDS = ("success_factors", "benefits", "challenges", "insights")


class CulturalAnalysisError(ValueError):
    """A precondition the caller can fix (`profile_required`, `target_countries_required`)."""


def _as_list(value, limit: int = 12) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value[:limit]:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def derive_cultural_analysis(profile: dict, target_countries: list[str], locale: str = "en") -> dict:
    """The profile + target countries as a cultural assessment; {} on failure."""
    context = business_profile_store.profile_context(profile)
    countries_line = ", ".join(country_label(code) for code in target_countries)
    messages = [
        {"role": "system", "content": f"{CULTURAL_ANALYSIS_SYSTEM_PROMPT}\n\n{language_instruction(locale)}"},
        {"role": "user", "content": f"{context}\n\nAssess this business's fit for competing in: {countries_line}"},
    ]
    for attempt in range(2):
        try:
            raw = competitor_llm.chat(messages, temperature=0.2, max_tokens=4000,
                                      timeout=config.COMPETITOR_DISCOVERY_LLM_TIMEOUT_SECONDS)
            parsed = json.loads(competitor_llm.strip_fences(raw))
        except (LLMError, json.JSONDecodeError, ValueError) as exc:
            logger.warning("Cultural analysis failed (%s)", type(exc).__name__)
            return {}
        if not isinstance(parsed, dict):
            return {}
        result = {"summary": str(parsed.get("summary") or "").strip(),
                  **{field: _as_list(parsed.get(field)) for field in LIST_FIELDS}}
        if result["summary"] and text_matches_output_language(result, locale):
            return result
        if attempt == 0:
            messages += [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": "The prose is not in the requested output language. Return the same "
                                            f"JSON again, following this rule exactly: {language_instruction(locale)}"},
            ]
    return {}


def get_analysis(project_id: int) -> dict | None:
    return db.fetch_one(f"select {COLUMNS} from cultural_analyses where project_id = %s", (int(project_id),))


def upsert_analysis(project_id: int, values: dict) -> dict | None:
    payload = {
        "status": str(values.get("status") or "pending"),
        "target_countries": Jsonb(validate_countries(values.get("target_countries"))),
        "summary": str(values.get("summary") or "").strip() or None,
        **{field: Jsonb(_as_list(values.get(field))) for field in LIST_FIELDS},
        "error": str(values.get("error") or "").strip() or None,
        "analysis_model": str(values.get("analysis_model") or "").strip() or None,
        "prompt_version": PROMPT_VERSION,
        "generated_language": str(values.get("generated_language") or "").strip() or None,
        "generated_at": values.get("generated_at"),
    }
    fields = list(payload)
    assignments = ", ".join(f"{field} = excluded.{field}" for field in fields)
    return db.fetch_one(
        f"""
        insert into cultural_analyses (project_id, {', '.join(fields)})
        values (%s, {', '.join(['%s'] * len(fields))})
        on conflict (project_id) do update set {assignments}
        returning {COLUMNS}
        """,
        (int(project_id), *[payload[field] for field in fields]),
    )


def build_analysis(project_id: int, locale: str = "en") -> dict:
    """Derive and persist the study's cultural analysis. Raises
    CulturalAnalysisError without a profile or without target countries.
    A failed model call returns `{..., regeneration_failed: True}` and leaves
    the saved analysis as it was."""
    profile = business_profile_store.get_profile(project_id)
    if not profile:
        raise CulturalAnalysisError("profile_required")
    target_countries = validate_countries(profile.get("target_countries"))
    if not target_countries:
        raise CulturalAnalysisError("target_countries_required")

    derived = derive_cultural_analysis(profile, target_countries, locale)
    if not derived:
        return {
            **(get_analysis(project_id) or {}),
            "status": "failed",
            "error": "cultural_analysis_failed",
            "regeneration_failed": True,
        }
    return upsert_analysis(project_id, {
        "status": "success",
        "target_countries": target_countries,
        **derived,
        "error": None,
        "analysis_model": competitor_llm.model_name(),
        "generated_language": locale,
        "generated_at": datetime.now(timezone.utc),
    })
