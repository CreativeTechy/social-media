"""AI-generated / deepfake detection, behind one small adapter interface.

`detect_image(path)` returns a normalized result whatever the vendor:

    {"provider": "sightengine", "ai_score": 0.0-1.0 | None,
     "deepfake_score": 0.0-1.0 | None, "generator": str | None, "error": str | None}

Videos are checked frame by frame (keyframes from forensics.py) and folded
with `aggregate_frames()`, which keeps the vendor choice independent of
whether the vendor has a video endpoint, and caps cost at
VERIFY_MAX_KEYFRAMES calls per video.

Which vendor runs is `providers.detector_provider()`, and only for a check
that opted in to external providers (jobs.py asks the job's ExternalUse
first); otherwise the detector signal is reported as unavailable, never
guessed.
"""

from __future__ import annotations

import logging
from pathlib import Path

import requests

import config

logger = logging.getLogger(__name__)

SIGHTENGINE_URL = "https://api.sightengine.com/1.0/check.json"
HIVE_URL = "https://api.thehive.ai/api/v2/task/sync"

# Hive's ai_generated_media model also returns a class per known generator.
HIVE_GENERATOR_CLASSES = {
    "midjourney", "dalle", "stablediffusion", "stablediffusionxl", "sdxlinpaint", "firefly", "imagen",
    "flux", "ideogram", "leonardo", "gemini", "sora", "runway", "pika", "kling", "luma", "hailuo",
    "bing_image_creator", "gpt4o", "grok", "recraft", "dreamina", "veo", "hedra", "mochi", "wan",
}


def _result(provider, ai_score=None, deepfake_score=None, generator=None, error=None):
    return {"provider": provider, "ai_score": ai_score, "deepfake_score": deepfake_score,
            "generator": generator, "error": error}


def _clamp(value):
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return None


def parse_sightengine(payload: dict) -> dict:
    if (payload or {}).get("status") != "success":
        message = ((payload or {}).get("error") or {}).get("message") or "Sightengine request failed."
        return _result("sightengine", error=message)
    kind = payload.get("type") or {}
    return _result("sightengine", ai_score=_clamp(kind.get("ai_generated")), deepfake_score=_clamp(kind.get("deepfake")))


def _sightengine(path: Path) -> dict:
    with open(path, "rb") as fh:
        resp = requests.post(
            SIGHTENGINE_URL,
            data={"models": "genai,deepfake", "api_user": config.SIGHTENGINE_API_USER,
                  "api_secret": config.SIGHTENGINE_API_SECRET},
            files={"media": fh},
            timeout=60,
        )
    try:
        payload = resp.json()
    except ValueError:
        return _result("sightengine", error=f"HTTP {resp.status_code}")
    return parse_sightengine(payload)


def parse_hive(payload: dict) -> dict:
    try:
        output = payload["status"][0]["response"]["output"][0]
        classes = {c["class"]: float(c["score"]) for c in output.get("classes") or []}
    except (KeyError, IndexError, TypeError, ValueError):
        return _result("hive", error=(payload or {}).get("message") or "Unexpected Hive response.")
    ai = classes.get("ai_generated")
    if ai is None and "not_ai_generated" in classes:
        ai = 1 - classes["not_ai_generated"]
    generators = {k: v for k, v in classes.items() if k in HIVE_GENERATOR_CLASSES}
    generator = max(generators, key=generators.get) if generators else None
    if generator and generators[generator] < 0.5:
        generator = None
    return _result("hive", ai_score=_clamp(ai), deepfake_score=_clamp(classes.get("deepfake")), generator=generator)


def _hive(path: Path) -> dict:
    with open(path, "rb") as fh:
        resp = requests.post(
            HIVE_URL,
            headers={"Authorization": f"Token {config.HIVE_API_KEY}"},
            files={"media": fh},
            timeout=90,
        )
    try:
        payload = resp.json()
    except ValueError:
        return _result("hive", error=f"HTTP {resp.status_code}")
    if not resp.ok:
        return _result("hive", error=payload.get("message") or f"HTTP {resp.status_code}")
    return parse_hive(payload)


_PROVIDERS = {"sightengine": _sightengine, "hive": _hive}


def detect_image(path: Path, provider: str | None) -> dict | None:
    """Run `provider` (sightengine | hive) on one image. None = no provider."""
    if not provider or provider not in _PROVIDERS:
        return None
    try:
        return _PROVIDERS[provider](path)
    except requests.RequestException as exc:
        logger.warning("Detector %s failed: %s", provider, exc.__class__.__name__)
        return _result(provider, error=f"Request failed: {exc.__class__.__name__}")


def aggregate_frames(frame_results: list[dict]) -> dict | None:
    """Fold per-frame detector results into one video-level result.

    A generated clip is usually generated throughout, while a real clip may
    have one frame that trips the detector (motion blur, compression) - so the
    video score is the mean of the top half of frame scores: one outlier frame
    can't make a real clip look generated, but a clip that is mostly
    generated still scores high. Deepfake (face swap) is the max, since a
    swap may only be on screen for a few frames.
    """
    usable = [r for r in frame_results if r and not r.get("error") and r.get("ai_score") is not None]
    if not frame_results:
        return None
    provider = next((r.get("provider") for r in frame_results if r), None)
    if not usable:
        errors = [r.get("error") for r in frame_results if r and r.get("error")]
        return _result(provider, error=errors[0] if errors else "No frame could be analyzed.")
    scores = sorted((r["ai_score"] for r in usable), reverse=True)
    top = scores[: max(1, (len(scores) + 1) // 2)]
    deepfakes = [r["deepfake_score"] for r in usable if r.get("deepfake_score") is not None]
    generators = [r["generator"] for r in usable if r.get("generator")]
    result = _result(
        provider,
        ai_score=round(sum(top) / len(top), 4),
        deepfake_score=round(max(deepfakes), 4) if deepfakes else None,
        generator=max(set(generators), key=generators.count) if generators else None,
    )
    result["frames_analyzed"] = len(usable)
    result["frame_scores"] = [round(r["ai_score"], 4) for r in usable]
    return result
