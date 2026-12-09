"""Verdict rules: signals in, verdict + confidence + the reasons out.

Kept as plain, testable rules rather than an LLM call. A detector score is a
probability from a classifier that degrades on compressed social-media
copies, so it is never allowed to *prove* authenticity: a low AI score caps
at "likely authentic" with at most MAX_DETECTOR_AUTHENTIC_CONFIDENCE, and
the middle band is reported as inconclusive rather than rounded either way.
"""

from __future__ import annotations

import re
import unicodedata

MEDIA_VERDICTS = ("likely_ai_generated", "manipulated", "likely_authentic", "inconclusive")
CLAIM_VERDICTS = ("supported", "refuted", "misleading", "mixed", "unverified")
REVIEW_VERDICTS = MEDIA_VERDICTS + tuple(v for v in CLAIM_VERDICTS if v not in MEDIA_VERDICTS)

AI_THRESHOLD = 0.85
AUTHENTIC_THRESHOLD = 0.15
DEEPFAKE_THRESHOLD = 0.70
MAX_DETECTOR_AUTHENTIC_CONFIDENCE = 0.85


def confidence_level(value: float | None) -> str | None:
    if value is None:
        return None
    if value >= 0.85:
        return "high"
    if value >= 0.65:
        return "medium"
    return "low"


def _signal(key, direction, strength, **detail):
    return {"key": key, "direction": direction, "strength": strength, "detail": detail}


def collect_media_signals(*, c2pa: dict | None, markers: dict | None, metadata: dict | None,
                          probe: dict | None, detector: dict | None) -> list[dict]:
    c2pa, markers, metadata, probe = c2pa or {}, markers or {}, metadata or {}, probe or {}
    signals = []

    if c2pa.get("present"):
        if c2pa.get("ai_generated"):
            signals.append(_signal("c2pa_ai", "ai", "strong", generator=c2pa.get("claim_generator"),
                                   issuer=c2pa.get("issuer"), valid=c2pa.get("valid")))
        elif any(t in ("digitalCapture", "computationalCapture") for t in c2pa.get("digital_source_types") or []):
            signals.append(_signal("c2pa_capture", "authentic", "strong" if c2pa.get("valid") else "medium",
                                   generator=c2pa.get("claim_generator"), issuer=c2pa.get("issuer"), valid=c2pa.get("valid")))
        else:
            signals.append(_signal("c2pa_present", "neutral", "weak", generator=c2pa.get("claim_generator"),
                                   issuer=c2pa.get("issuer"), actions=c2pa.get("actions")))
    elif markers.get("c2pa_marker"):
        signals.append(_signal("c2pa_unread", "neutral", "weak"))

    if markers.get("iptc_ai_source_type") and not c2pa.get("ai_generated"):
        signals.append(_signal("iptc_ai", "ai", "strong", source_type=markers["iptc_ai_source_type"]))
    if markers.get("xmp_ai_tool"):
        signals.append(_signal("xmp_ai_tool", "ai", "medium", tool=markers["xmp_ai_tool"]))

    if metadata.get("software_ai_tool"):
        signals.append(_signal("software_ai_tool", "ai", "strong", tool=metadata["software_ai_tool"]))
    if metadata.get("generation_parameters") or metadata.get("text_ai_tool"):
        signals.append(_signal("generation_parameters", "ai", "strong", tool=metadata.get("text_ai_tool"),
                               keys=sorted((metadata.get("generation_parameters") or {}).keys())))
    if probe.get("encoder_ai_tool"):
        signals.append(_signal("encoder_ai_tool", "ai", "strong", tool=probe["encoder_ai_tool"]))

    if metadata.get("software_edit_tool") or (probe.get("software") and _is_edit_tool(probe.get("software"))):
        signals.append(_signal("edit_software", "edited", "weak",
                               tool=metadata.get("software_edit_tool") or probe.get("software")))
    if metadata.get("has_camera") or probe.get("make") or probe.get("model"):
        signals.append(_signal("camera_metadata", "authentic", "weak",
                               make=metadata.get("make") or probe.get("make"), model=metadata.get("model") or probe.get("model"),
                               taken_at=metadata.get("dateTimeOriginal") or probe.get("creation_time")))
    elif metadata.get("available") or probe.get("available"):
        signals.append(_signal("no_camera_metadata", "neutral", "weak"))

    if detector and detector.get("ai_score") is not None:
        ai = detector["ai_score"]
        direction = "ai" if ai >= AI_THRESHOLD else "authentic" if ai <= AUTHENTIC_THRESHOLD else "neutral"
        signals.append(_signal("detector_ai", direction, "medium", score=ai, provider=detector.get("provider"),
                               generator=detector.get("generator"), frames=detector.get("frames_analyzed")))
    if detector and detector.get("deepfake_score") is not None:
        df = detector["deepfake_score"]
        signals.append(_signal("detector_deepfake", "edited" if df >= DEEPFAKE_THRESHOLD else "neutral", "medium",
                               score=df, provider=detector.get("provider")))
    return signals


def _is_edit_tool(software: str) -> bool:
    from .forensics import EDIT_TOOL_MARKERS, _find_marker
    return bool(_find_marker(software, EDIT_TOOL_MARKERS))


def decide_media(signals: list[dict], detector: dict | None) -> dict:
    by_key = {s["key"]: s for s in signals}
    strong_ai = [s for s in signals if s["direction"] == "ai" and s["strength"] == "strong"]
    ai = detector.get("ai_score") if detector else None
    deepfake = detector.get("deepfake_score") if detector else None
    camera_bonus = 0.05 if "camera_metadata" in by_key else 0.0

    if strong_ai:
        confidence = max(0.92, ai or 0)
        verdict = "likely_ai_generated"
        conflict = ai is not None and ai <= AUTHENTIC_THRESHOLD
    elif deepfake is not None and deepfake >= DEEPFAKE_THRESHOLD:
        verdict, confidence, conflict = "manipulated", deepfake, False
    elif "c2pa_capture" in by_key and by_key["c2pa_capture"]["strength"] == "strong":
        if ai is not None and ai >= 0.95:
            verdict, confidence, conflict = "inconclusive", None, True
        else:
            verdict, confidence, conflict = "likely_authentic", 0.9, bool(ai is not None and ai >= AI_THRESHOLD)
    elif ai is not None and ai >= AI_THRESHOLD:
        verdict, confidence, conflict = "likely_ai_generated", ai, "camera_metadata" in by_key
    elif ai is not None and ai <= AUTHENTIC_THRESHOLD:
        verdict = "likely_authentic"
        confidence = min(MAX_DETECTOR_AUTHENTIC_CONFIDENCE, (1 - ai) * 0.9 + camera_bonus)
        conflict = False
    else:
        verdict, confidence, conflict = "inconclusive", None, False

    return {
        "verdict": verdict,
        "confidence": round(confidence, 4) if confidence is not None else None,
        "confidence_level": confidence_level(confidence),
        "conflicting_signals": bool(conflict),
        "detector_available": ai is not None,
    }


# --- claims ------------------------------------------------------------------


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    # Arabic diacritics/tatweel and typographic quotes differ freely between a
    # model's quote and the page text without changing the words.
    text = re.sub(r"[ً-ٰٟـ]", "", text)
    text = text.replace("“", '"').replace("”", '"').replace("’", "'").replace("‘", "'")
    return re.sub(r"\s+", " ", text).strip()


def quote_in_text(quote: str, text: str) -> bool:
    q = _normalize(quote)
    return len(q) >= 12 and q in _normalize(text)


def validate_judgment(judgment: dict, evidence_by_id: dict[str, dict]) -> dict:
    """Keep only citations that point at evidence we actually fetched and
    whose quote really appears in it. A verdict left with no valid citation
    is downgraded to "unverified" - the model may not assert what it can't
    show."""
    verdict = judgment.get("verdict") if judgment.get("verdict") in CLAIM_VERDICTS else "unverified"
    citations = []
    for cite in judgment.get("citations") or []:
        if not isinstance(cite, dict):
            continue
        evidence = evidence_by_id.get(str(cite.get("evidence_id")))
        if not evidence:
            continue
        stance = cite.get("stance") if cite.get("stance") in ("supports", "refutes", "context") else "context"
        quote = (cite.get("quote") or "").strip()
        haystack = " ".join(filter(None, [evidence.get("title"), evidence.get("snippet"), evidence.get("text"),
                                          evidence.get("rating")]))
        if quote and not quote_in_text(quote, haystack):
            continue
        if not quote and evidence.get("type") != "fact_check":
            continue  # a fact-check's rating is itself the citation; anything else needs a quote
        citations.append({"evidence_id": evidence["id"], "stance": stance, "quote": quote[:600]})
    try:
        confidence = max(0.0, min(1.0, float(judgment.get("confidence"))))
    except (TypeError, ValueError):
        confidence = 0.5
    decisive = {"supported": "supports", "refuted": "refutes"}
    if verdict in ("supported", "refuted", "misleading", "mixed") and not citations:
        verdict, confidence = "unverified", None
    elif verdict in decisive and not any(c["stance"] == decisive[verdict] for c in citations):
        verdict, confidence = "unverified", None
    return {
        "verdict": verdict,
        "confidence": round(confidence, 4) if confidence is not None else None,
        "reasoning": (judgment.get("reasoning") or "").strip()[:1500],
        "citations": citations,
    }


def aggregate_claims(claim_results: list[dict]) -> dict:
    verdicts = [c.get("verdict") for c in claim_results]
    if not verdicts:
        return {"verdict": "unverified", "confidence": None, "confidence_level": None}
    if "refuted" in verdicts:
        overall = "refuted"
    elif "misleading" in verdicts:
        overall = "misleading"
    elif all(v == "supported" for v in verdicts):
        overall = "supported"
    elif "supported" in verdicts or "mixed" in verdicts:
        overall = "mixed"
    else:
        overall = "unverified"
    relevant = [c.get("confidence") for c in claim_results if c.get("verdict") == overall and c.get("confidence") is not None]
    confidence = round(min(relevant), 4) if relevant else None
    return {"verdict": overall, "confidence": confidence, "confidence_level": confidence_level(confidence)}
