"""Local, free forensic signals: embedded metadata, C2PA Content Credentials,
perceptual hash, and video keyframes.

None of these needs an external provider, so they always run. They are
deliberately reported as *signals*, not a verdict - missing metadata proves
nothing (every social platform strips it), but metadata that is present can
be decisive: Google, OpenAI, Meta and Adobe all write the IPTC
`trainedAlgorithmicMedia` source type or a C2PA manifest into what their
generators produce.
"""

from __future__ import annotations

import json
import logging
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import config

logger = logging.getLogger(__name__)

# IPTC "digital source type" values (written into XMP and C2PA manifests).
AI_SOURCE_TYPES = ("trainedAlgorithmicMedia", "compositeWithTrainedAlgorithmicMedia", "algorithmicMedia")
CAPTURE_SOURCE_TYPES = ("digitalCapture", "computationalCapture", "negativeFilm", "positiveFilm", "print")

# Software/generator names that identify an AI generator when they appear in
# EXIF Software, PNG text chunks, XMP CreatorTool, or a C2PA claim generator.
AI_TOOL_MARKERS = (
    "midjourney", "dall-e", "dall·e", "dalle", "openai", "chatgpt", "stable diffusion", "stablediffusion",
    "sdxl", "comfyui", "automatic1111", "novelai", "adobe firefly", "firefly", "imagen", "gemini",
    "flux", "leonardo.ai", "ideogram", "runwayml", "runway gen", "sora", "veo", "kling", "pika",
    "luma ai", "dream machine", "dreamstudio", "invokeai", "fooocus", "grok", "aurora", "bing image creator",
    "image creator from microsoft", "nightcafe", "playground ai", "krea", "hailuo", "minimax",
)
EDIT_TOOL_MARKERS = (
    "photoshop", "gimp", "lightroom", "snapseed", "picsart", "facetune", "canva", "affinity photo",
    "pixelmator", "capcut", "premiere", "after effects", "final cut", "davinci", "faceapp", "remini",
)

# PNG text keys Stable Diffusion front-ends write their generation settings into.
SD_PNG_KEYS = ("parameters", "prompt", "workflow", "sd-metadata", "invokeai_metadata", "dream")


_MARKER_PATTERNS: dict[str, re.Pattern] = {}


def _find_marker(text: str, markers) -> str | None:
    """First marker found as a whole word - short names like "veo" or "flux"
    must not match inside unrelated words."""
    lowered = (text or "").lower()
    if not lowered:
        return None
    for marker in markers:
        pattern = _MARKER_PATTERNS.get(marker)
        if pattern is None:
            pattern = _MARKER_PATTERNS[marker] = re.compile(rf"(?<![a-z0-9]){re.escape(marker)}(?![a-z0-9])")
        if pattern.search(lowered):
            return marker
    return None


def scan_raw_markers(path: Path, limit: int = 8 * 1024 * 1024) -> dict:
    """Byte-level scan for provenance markers that survive in any container
    (JPEG APP segments, PNG chunks, MP4 boxes): IPTC source types, a C2PA
    JUMBF box, and AI-tool names in embedded XMP."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(limit)
    except OSError:
        return {}
    text = data.decode("latin-1", errors="ignore")
    ai_type = next((t for t in AI_SOURCE_TYPES if t in text), None)
    capture_type = next((t for t in CAPTURE_SOURCE_TYPES if f"digitalsourcetype/{t}" in text), None)
    xmp_tool = None
    start = text.find("<x:xmpmeta")
    if start != -1:
        end = text.find("</x:xmpmeta>", start)
        xmp = text[start:end if end != -1 else start + 20000]
        xmp_tool = _find_marker(xmp, AI_TOOL_MARKERS)
    return {
        "iptc_ai_source_type": ai_type,
        "iptc_capture_source_type": capture_type,
        "c2pa_marker": "c2pa" in text and ("jumb" in text or "jumd" in text),
        "xmp_ai_tool": xmp_tool,
    }


def read_image_metadata(path: Path) -> dict:
    """EXIF camera/software/date fields and PNG text chunks."""
    try:
        from PIL import Image, ExifTags
    except ImportError:
        return {"available": False}
    out: dict = {"available": True}
    try:
        with Image.open(path) as img:
            out["width"], out["height"] = img.size
            out["format"] = img.format
            exif = img.getexif()
            names = {ExifTags.TAGS.get(k, str(k)): v for k, v in exif.items()}
            try:
                sub = exif.get_ifd(0x8769)
                names.update({ExifTags.TAGS.get(k, str(k)): v for k, v in sub.items()})
            except Exception:
                pass
            for key in ("Make", "Model", "Software", "DateTime", "DateTimeOriginal", "Artist", "LensModel"):
                value = names.get(key)
                if value not in (None, ""):
                    out[key[0].lower() + key[1:]] = str(value).strip("\x00 ").strip()[:200]
            try:
                out["has_gps"] = bool(exif.get_ifd(0x8825))
            except Exception:
                out["has_gps"] = False
            texts = {}
            for key, value in (img.info or {}).items():
                if isinstance(value, str) and key not in ("icc_profile",):
                    texts[str(key)] = value[:2000]
            sd_keys = [k for k in texts if k.lower() in SD_PNG_KEYS]
            if sd_keys:
                out["generation_parameters"] = {k: texts[k][:500] for k in sd_keys}
            # PNG/WebP carry Software as a text chunk rather than an EXIF tag.
            if not out.get("software"):
                software = next((v for k, v in texts.items() if k.lower() in ("software", "creatortool", "creator tool")), None)
                if software:
                    out["software"] = software.strip()[:200]
            text_blob = " ".join(texts.values())
            out["text_ai_tool"] = _find_marker(text_blob, AI_TOOL_MARKERS)
    except Exception as exc:
        out["error"] = str(exc)[:200]
    out["software_ai_tool"] = _find_marker(out.get("software", ""), AI_TOOL_MARKERS)
    out["software_edit_tool"] = _find_marker(out.get("software", ""), EDIT_TOOL_MARKERS)
    out["has_camera"] = bool(out.get("make") or out.get("model"))
    return out


def read_c2pa(path: Path, mime: str) -> dict:
    """Parse a C2PA manifest with c2pa-python when installed. Returns
    {"present": False} when there is none, and {"present": None} when the
    library is unavailable (the raw byte scan still reports a marker)."""
    try:
        import c2pa  # optional dependency
    except ImportError:
        return {"present": None, "reason": "c2pa library not installed"}
    raw = None
    try:
        reader_cls = getattr(c2pa, "Reader", None)
        if reader_cls is None:
            return {"present": None, "reason": "unsupported c2pa library version"}
        try:
            reader = reader_cls(str(path))
        except TypeError:
            reader = reader_cls.from_file(str(path))
        try:
            raw = reader.json()
        finally:
            close = getattr(reader, "close", None)
            if callable(close):
                close()
    except Exception as exc:
        message = str(exc)
        if "ManifestNotFound" in message or "no JUMBF" in message or "NotFound" in type(exc).__name__:
            return {"present": False}
        return {"present": False, "error": message[:200]}
    return summarize_c2pa(json.loads(raw) if isinstance(raw, str) else (raw or {}))


def summarize_c2pa(store: dict) -> dict:
    manifests = store.get("manifests") or {}
    active = manifests.get(store.get("active_manifest") or "") or (next(iter(manifests.values()), None) if manifests else None)
    if not active:
        return {"present": False}
    generator = active.get("claim_generator") or ""
    info = active.get("claim_generator_info") or []
    if not generator and info:
        generator = " ".join(f"{i.get('name', '')} {i.get('version', '')}".strip() for i in info if isinstance(i, dict))
    source_types, actions = [], []
    for assertion in active.get("assertions") or []:
        label = assertion.get("label") or ""
        if label.startswith("c2pa.actions"):
            for action in (assertion.get("data") or {}).get("actions") or []:
                actions.append(action.get("action"))
                dst = action.get("digitalSourceType") or ""
                if dst:
                    source_types.append(dst.rsplit("/", 1)[-1])
    signature = active.get("signature_info") or {}
    validation = store.get("validation_status") or []
    return {
        "present": True,
        "claim_generator": generator[:200],
        "issuer": signature.get("issuer"),
        "signed_at": signature.get("time"),
        "title": active.get("title"),
        "actions": [a for a in actions if a][:20],
        "digital_source_types": sorted(set(source_types)),
        "ai_generated": any(t in AI_SOURCE_TYPES for t in source_types) or bool(_find_marker(generator, AI_TOOL_MARKERS)),
        "valid": not any("fail" in str(v.get("code", "")).lower() or "mismatch" in str(v.get("code", "")).lower()
                         for v in validation if isinstance(v, dict)),
        "validation_issues": [v.get("code") for v in validation if isinstance(v, dict)][:10],
    }


def dhash(path: Path, size: int = 8) -> str | None:
    """64-bit difference hash as hex: robust to re-encoding and resizing, so
    two copies of the same picture hash (nearly) the same."""
    try:
        from PIL import Image
        with Image.open(path) as img:
            img = img.convert("L").resize((size + 1, size))
            pixels = list(img.tobytes())
    except Exception:
        return None
    bits = 0
    for row in range(size):
        for col in range(size):
            left = pixels[row * (size + 1) + col]
            right = pixels[row * (size + 1) + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return f"{bits:0{size * size // 4}x}"


def make_thumbnail(src: Path, dest: Path, max_side: int = 640) -> Path | None:
    try:
        from PIL import Image
        with Image.open(src) as img:
            img = img.convert("RGB")
            img.thumbnail((max_side, max_side))
            dest.parent.mkdir(parents=True, exist_ok=True)
            img.save(dest, "JPEG", quality=82)
        return dest
    except Exception:
        return None


# --- video -------------------------------------------------------------------


def ffmpeg_available() -> bool:
    return bool(shutil.which(config.FFMPEG_PATH) and shutil.which(config.FFPROBE_PATH))


def probe_video(path: Path) -> dict:
    if not ffmpeg_available():
        return {"available": False}
    try:
        proc = subprocess.run(
            [config.FFPROBE_PATH, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, timeout=60, check=False,
        )
        data = json.loads(proc.stdout or b"{}")
    except Exception as exc:
        return {"available": True, "error": str(exc)[:200]}
    fmt = data.get("format") or {}
    video = next((s for s in data.get("streams") or [] if s.get("codec_type") == "video"), {})
    has_audio = any(s.get("codec_type") == "audio" for s in data.get("streams") or [])
    tags = {**(fmt.get("tags") or {}), **(video.get("tags") or {})}
    lowered = {str(k).lower(): str(v) for k, v in tags.items()}
    encoder = lowered.get("encoder") or lowered.get("handler_name") or ""
    try:
        duration = float(fmt.get("duration") or video.get("duration") or 0)
    except ValueError:
        duration = 0.0
    return {
        "available": True,
        "duration": round(duration, 2),
        "width": video.get("width"),
        "height": video.get("height"),
        "codec": video.get("codec_name"),
        "has_audio": has_audio,
        "creation_time": lowered.get("creation_time"),
        "make": lowered.get("com.apple.quicktime.make") or lowered.get("make"),
        "model": lowered.get("com.apple.quicktime.model") or lowered.get("model"),
        "software": lowered.get("com.apple.quicktime.software") or lowered.get("software") or encoder,
        "encoder_ai_tool": _find_marker(" ".join(lowered.values()), AI_TOOL_MARKERS),
    }


def keyframe_times(duration: float, max_frames: int, max_seconds: int) -> list[float]:
    """Evenly spaced sample points over the (capped) duration, mid-segment so
    the first frame (often a black fade-in) is avoided."""
    span = min(duration or 0, max_seconds) if duration else 0
    if span <= 0:
        return [0.0]
    count = max(1, min(max_frames, math.ceil(span / 3)))
    return [round((i + 0.5) * span / count, 2) for i in range(count)]


def extract_keyframes(path: Path, duration: float) -> tuple[list[dict], Path | None]:
    """Write sampled frames as JPEGs into a fresh temp dir. Returns
    ([{"t": seconds, "path": Path}], tmpdir) - the caller removes tmpdir."""
    if not ffmpeg_available():
        return [], None
    tmpdir = Path(tempfile.mkdtemp(prefix="verify-frames-"))
    frames = []
    for index, t in enumerate(keyframe_times(duration, config.VERIFY_MAX_KEYFRAMES, config.VERIFY_MAX_VIDEO_SECONDS)):
        out = tmpdir / f"frame_{index:02d}.jpg"
        try:
            subprocess.run(
                [config.FFMPEG_PATH, "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1",
                 "-vf", "scale='min(1280,iw)':-2", "-q:v", "3", "-y", str(out)],
                capture_output=True, timeout=60, check=False,
            )
        except Exception as exc:
            logger.warning("Keyframe extraction failed at %ss: %s", t, exc)
            continue
        if out.exists() and out.stat().st_size > 0:
            frames.append({"t": t, "path": out})
    return frames, tmpdir
