"""Claim Check and the shared plain-language explanation step.

Three LLM calls, all through the app-wide provider (llm_client - LLM_PROVIDER,
local Ollama by default), each narrow and each checked:

1. `decompose()` - split the input into <=4 checkable claims with search
   queries. Falls back to "the whole input is one claim" if the model fails.
2. `judge()` - per claim, a verdict over the numbered evidence only; its
   citations are validated by verdict.validate_judgment (ids must exist,
   quotes must appear verbatim in the text we hold).
3. `write_texts()` - a 2-4 sentence summary of an already-decided result in
   one interface language, plus (for a non-English language) the judge's
   English reasonings translated into it. Never changes the verdict; on
   failure the UI just shows the structured result without a summary.

The judge always reasons in English, so a result keeps one canonical set of
reasonings and gains a `translations[<lang>]` entry per interface language
it has been viewed in - written by the job for the requester's language and
on demand (POST /api/verify/{id}/translations) for any other.

Never logs prompt or claim text (core/logging.py's rule for this app).
"""

from __future__ import annotations

import json
import logging
import re

import config
import llm_client
from prompt_loader import load_prompt
from services.i18n.locales import LOCALE_NAMES

from . import verdict as verdict_mod

logger = logging.getLogger(__name__)

MAX_CLAIMS = 4
EVIDENCE_TEXT_CHARS = 1800

# Reasonings the code writes itself (no model involved) carry a code the
# dashboard translates, instead of a sentence that would need an LLM call to
# translate.
FALLBACK_REASONINGS = {
    "no_evidence": "No evidence about this claim could be found.",
    "not_assessed": "The evidence could not be assessed.",
}
_FALLBACK_CODES = {text: code for code, text in FALLBACK_REASONINGS.items()}

_ARABIC_RE = re.compile(r"[؀-ۿݐ-ݿࢠ-ࣿ]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def resolve_language(value) -> str:
    code = str(value or "").strip().lower()[:2]
    return code if code in config.SUPPORTED_LOCALES else config.DEFAULT_LOCALE


def text_matches_language(texts, language: str) -> bool:
    """For Arabic output: is the text mostly Arabic script? (URLs, names and
    quoted English may legitimately remain.)"""
    if language != "ar":
        return True
    blob = " ".join(t for t in _flatten(texts) if t)
    blob = re.sub(r"https?://\S+", "", blob)
    arabic = len(_ARABIC_RE.findall(blob))
    latin = len(_LATIN_RE.findall(blob))
    return arabic > 0 and arabic >= latin


def _flatten(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _flatten(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _flatten(item)


def reasoning_code(claim: dict) -> str | None:
    return claim.get("reasoning_code") or _FALLBACK_CODES.get((claim.get("reasoning") or "").strip())


def _fallback_judgment(code: str) -> dict:
    return {"verdict": "unverified", "confidence": None, "reasoning": FALLBACK_REASONINGS[code],
            "reasoning_code": code, "citations": []}


def _parse_json(raw: str) -> dict:
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in model reply")
    return json.loads(text[start:end + 1])


def _chat(system: str, user: str, max_tokens: int) -> dict:
    raw = llm_client.chat_completion(
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=0.0, max_tokens=max_tokens, json_mode=True,
    )
    return _parse_json(raw)


def decompose(text: str) -> dict:
    text = (text or "").strip()
    fallback = {"language": None, "claims": [{"claim": text[:600], "queries": [text[:200]]}]}
    try:
        parsed = _chat(load_prompt("verify_claim_decompose_system_prompt.txt"), text[:4000], 900)
    except llm_client.LLMError:
        raise
    except Exception as exc:
        logger.warning("Claim decomposition failed, checking the input as one claim: %s", exc.__class__.__name__)
        return fallback
    claims = []
    for item in parsed.get("claims") or []:
        if not isinstance(item, dict):
            continue
        claim = str(item.get("claim") or "").strip()
        if not claim:
            continue
        queries = [str(q).strip() for q in item.get("queries") or [] if str(q).strip()][:3] or [claim[:200]]
        claims.append({"claim": claim[:600], "queries": queries})
    if not claims:
        return fallback
    language = str(parsed.get("language") or "").strip().lower()[:5] or None
    return {"language": language, "claims": claims[:MAX_CLAIMS]}


def _evidence_block(evidence: list[dict]) -> str:
    lines = []
    for item in evidence:
        header = f"[{item['id']}] type={item['type']} publisher={item.get('publisher') or item.get('domain')} " \
                 f"trusted={'yes' if item.get('trusted') else 'no'} date={item.get('date') or 'unknown'}"
        if item.get("rating"):
            header += f" fact_check_rating={item['rating']!r}"
        body = (item.get("text") or item.get("snippet") or "")[:EVIDENCE_TEXT_CHARS]
        lines.append(f"{header}\nURL: {item['url']}\nTitle: {item.get('title') or ''}\nText: {body}")
    return "\n\n".join(lines)


def judge(claim: str, evidence: list[dict]) -> dict:
    if not evidence:
        return _fallback_judgment("no_evidence")
    user = f"CLAIM:\n{claim}\n\nEVIDENCE:\n{_evidence_block(evidence)}"
    try:
        parsed = _chat(load_prompt("verify_claim_judge_system_prompt.txt"), user, 1200)
    except llm_client.LLMError:
        raise
    except Exception as exc:
        logger.warning("Claim judgment failed: %s", exc.__class__.__name__)
        return _fallback_judgment("not_assessed")
    return verdict_mod.validate_judgment(parsed, {e["id"]: e for e in evidence})


def _texts_reply(system: str, payload: dict, language: str, expected: int) -> dict | None:
    parsed = _chat(system, json.dumps(payload, ensure_ascii=False, default=str)[:14000], 500 + 250 * expected)
    summary = str(parsed.get("summary") or "").strip()[:1500] or None
    reasonings = None
    if expected:
        raw = parsed.get("reasonings")
        if not isinstance(raw, list) or len(raw) != expected:
            raise ValueError("reasonings missing or the wrong length")
        reasonings = [str(item or "").strip()[:1500] or None for item in raw]
    # English output may legitimately quote an Arabic claim at length, so only
    # a non-English target is held to its script.
    if language != config.DEFAULT_LOCALE and not text_matches_language({"summary": summary, "reasonings": reasonings}, language):
        raise ValueError(f"reply is not written in {language}")
    return {"summary": summary, "reasonings": reasonings}


def write_texts(result_for_model: dict, language: str | None, reasonings: list[str | None] | None = None) -> dict | None:
    """The summary in `language`, and - when `reasonings` is given - each
    English reasoning translated into it (None entries stay None: those are
    coded fallbacks the dashboard translates itself). One call, one retry if
    the reply is malformed or in the wrong language; None when both fail."""
    code = resolve_language(language)
    name = LOCALE_NAMES.get(code, "English")
    system = load_prompt("verify_explain_system_prompt.txt") + (
        f"\n\nWrite the summary in {name}. Keep URLs, domain names and tool names as they are."
    )
    to_translate = [r if r else None for r in reasonings] if reasonings else []
    wanted = [r for r in to_translate if r]
    payload = dict(result_for_model)
    if wanted:
        system += (
            f"\n\nThe input also has `reasonings_to_translate`, a list of English texts. Translate each one into "
            f"{name}, faithfully and without adding, dropping or softening anything; keep names, numbers, dates and "
            f"quotes as they are. Reply with one JSON object only: "
            f'{{"summary": "...", "reasonings": ["...", ...]}} - `reasonings` in the same order and the same '
            f"length ({len(wanted)}) as `reasonings_to_translate`."
        )
        payload["reasonings_to_translate"] = wanted
    for attempt in range(2):
        try:
            reply = _texts_reply(system, payload, code, len(wanted))
        except Exception as exc:
            logger.warning("Writing the %s texts failed (attempt %d): %s", code, attempt + 1, exc.__class__.__name__)
            continue
        if reasonings is None:
            return {"summary": reply["summary"]}
        translated = iter(reply["reasonings"] or [])
        return {"summary": reply["summary"], "reasonings": [next(translated) if r else None for r in to_translate]}
    return None
