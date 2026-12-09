"""Under Scope (services/verify/), without a database.

Ported from strata-scraper's tests/test_verify.py and adapted to this
product's offline-first rules. Every provider response comes from a
recorded fixture (tests/fixtures/verify/); outbound HTTP goes through
`FakeHTTP`, and any other network access raises (`_no_network`). The real
Postgres half - visibility, quota, overrides, the explicit-action gate end
to end - is tests/integration/test_verify_api.py.
"""

from __future__ import annotations

import io
import json
import socket
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

import config
from services.verify import (claims, detectors, evidence, forensics, ingest, jobs, net, providers, provenance,
                             reverse_search, verdict, verify_store)
from ssrf_guard import UnsafeUrlError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "verify"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _scratch_storage(tmp_path, monkeypatch):
    """No test writes into the real storage/verify (a test may still patch
    its own directory on top of this)."""
    monkeypatch.setattr(config, "VERIFY_STORAGE_DIR", tmp_path / "verify")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Any real socket use off the loopback interface in this module is a bug
    (loopback stays open: the TestClient's event loop uses a local socket
    pair on Windows)."""
    loopback = {"127.0.0.1", "::1", "localhost"}
    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def connect(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in loopback:
            raise RuntimeError("network access attempted in an Under Scope test")
        return real_connect(sock, address)

    def getaddrinfo(host, *args, **kwargs):
        if host not in loopback:
            raise RuntimeError("network access attempted in an Under Scope test")
        return real_getaddrinfo(host, *args, **kwargs)

    def create_connection(*_args, **_kwargs):
        raise RuntimeError("network access attempted in an Under Scope test")

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.ok = status < 400

    def json(self):
        return self._payload


class FakeHTTP:
    """Serves recorded fixtures by URL prefix and records every call (URL
    and what kind of body was sent - never asserted on the bytes)."""

    def __init__(self, routes: dict[str, str]):
        self.routes = routes
        self.calls: list[dict] = []

    def _serve(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, "files": bool(kwargs.get("files")),
                           "json": kwargs.get("json") is not None, "params": kwargs.get("params") or {}})
        for prefix, name in self.routes.items():
            if url.startswith(prefix):
                return FakeResponse(fixture(name))
        raise AssertionError(f"unexpected outbound request to {url}")

    def get(self, url, **kwargs):
        return self._serve("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self._serve("POST", url, **kwargs)


def _png_bytes(text_chunks=None, size=(32, 24), color=(200, 30, 30)):
    from PIL import Image, PngImagePlugin
    img = Image.new("RGB", size, color)
    for x in range(size[0] // 2):
        for y in range(size[1]):
            img.putpixel((x, y), (10, 10, 240))
    info = PngImagePlugin.PngInfo()
    for key, value in (text_chunks or {}).items():
        info.add_text(key, value)
    buf = io.BytesIO()
    img.save(buf, "PNG", pnginfo=info)
    return buf.getvalue()


def _external_config(stack: ExitStack, **overrides):
    """Turn the master switch and the named providers on for one test."""
    values = {"VERIFY_EXTERNAL_PROVIDERS_ENABLED": True, "VERIFY_DETECTOR_PROVIDER": "auto",
              "VERIFY_REVERSE_SEARCH_PROVIDER": "auto", "SIGHTENGINE_API_USER": "", "SIGHTENGINE_API_SECRET": "",
              "HIVE_API_KEY": "", "GOOGLE_VISION_API_KEY": "", "SERPAPI_API_KEY": "", "GOOGLE_FACTCHECK_API_KEY": "",
              "VERIFY_WEB_SEARCH_ENABLED": False, "VERIFY_GDELT_ENABLED": False, "VERIFY_URL_FETCH_ENABLED": False,
              "VERIFY_FXTWITTER_ENABLED": False, "VERIFY_YTDLP_ENABLED": False, "VERIFY_PAGE_FETCH_ENABLED": False}
    values.update(overrides)
    for key, value in values.items():
        stack.enter_context(patch.object(config, key, value))


# --- providers: the offline-first gate ------------------------------------------------


class ProviderGateTests(unittest.TestCase):
    def test_master_switch_off_disables_every_provider_even_with_keys(self):
        with ExitStack() as stack:
            _external_config(stack, VERIFY_EXTERNAL_PROVIDERS_ENABLED=False, HIVE_API_KEY="k",
                             GOOGLE_VISION_API_KEY="k", GOOGLE_FACTCHECK_API_KEY="k", SERPAPI_API_KEY="k",
                             VERIFY_WEB_SEARCH_ENABLED=True, VERIFY_GDELT_ENABLED=True, VERIFY_URL_FETCH_ENABLED=True,
                             VERIFY_PAGE_FETCH_ENABLED=True)
            self.assertFalse(any(providers.available().values()))
            self.assertIsNone(providers.detector_provider())
            self.assertEqual(providers.planned("media", "url"), [])
            self.assertFalse(providers.ExternalUse(1, True).allows("hive"))

    def test_each_provider_needs_its_own_setting(self):
        with ExitStack() as stack:
            _external_config(stack, HIVE_API_KEY="k")
            avail = providers.available()
            self.assertTrue(avail["hive"])
            self.assertFalse(avail["google_vision"] or avail["google_factcheck"] or avail["gdelt"] or avail["url_fetch"])
            self.assertEqual(providers.planned("media", "upload"), ["hive"])
            self.assertEqual(providers.planned("claim", "text"), [])

    def test_without_the_requests_opt_in_nothing_is_allowed_or_recorded(self):
        recorded = []
        with ExitStack() as stack:
            _external_config(stack, HIVE_API_KEY="k")
            use = providers.ExternalUse(1, False, recorder=lambda rid, entry: recorded.append(entry))
            self.assertFalse(use.allows("hive"))
            with self.assertRaises(PermissionError):
                use.record("hive")
            opted = providers.ExternalUse(1, True, recorder=lambda rid, entry: recorded.append(entry))
            self.assertTrue(opted.allows("hive"))
            opted.record("hive", 3)
        self.assertEqual(recorded, [{"provider": "hive", "sent": "media", "count": 3}])

    def test_lens_and_link_fetchers_only_apply_to_a_link(self):
        with ExitStack() as stack:
            _external_config(stack, SERPAPI_API_KEY="k", VERIFY_REVERSE_SEARCH_PROVIDER="serpapi",
                             VERIFY_URL_FETCH_ENABLED=True)
            self.assertEqual(providers.planned("media", "upload"), [])
            self.assertEqual(providers.planned("media", "url"), ["serpapi_lens", "url_fetch"])


# --- ingest -----------------------------------------------------------------------------


class SniffTests(unittest.TestCase):
    def test_known_signatures(self):
        self.assertEqual(ingest.sniff_mime(b"\xff\xd8\xff\xe0" + b"\0" * 20), "image/jpeg")
        self.assertEqual(ingest.sniff_mime(b"\x89PNG\r\n\x1a\n" + b"\0" * 20), "image/png")
        self.assertEqual(ingest.sniff_mime(b"RIFF\0\0\0\0WEBPVP8 "), "image/webp")
        self.assertEqual(ingest.sniff_mime(b"\0\0\0\x18ftypisom" + b"\0" * 8), "video/mp4")
        self.assertEqual(ingest.sniff_mime(b"\0\0\0\x14ftypqt  " + b"\0" * 8), "video/quicktime")
        self.assertEqual(ingest.sniff_mime(b"\x1a\x45\xdf\xa3....webm"), "video/webm")

    def test_unsupported_and_spoofed_files_are_rejected(self):
        self.assertIsNone(ingest.sniff_mime(b"<!doctype html><html>"))
        self.assertIsNone(ingest.sniff_mime(b"\0\0\0\x18ftypheic" + b"\0" * 8))
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "VERIFY_STORAGE_DIR", Path(tmp)):
            with self.assertRaises(ingest.IngestError):
                ingest.ingest_bytes(b"<html>not an image</html>", filename="photo.jpg")
            with self.assertRaises(ingest.IngestError):
                ingest.ingest_bytes(b"")

    def test_ingest_stores_content_addressed(self):
        data = _png_bytes()
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "VERIFY_STORAGE_DIR", Path(tmp)):
            first = ingest.ingest_bytes(data, filename="a.png")
            second = ingest.ingest_bytes(data, filename="../../b.png")
            self.assertEqual(first.path, second.path)
            self.assertEqual(first.media_type, "image")
            self.assertTrue(first.path.exists())
            self.assertEqual(first.path.parent.name, first.sha256[:2])
            # The client's filename never reaches the path.
            self.assertEqual(first.path.name, f"{first.sha256}.png")
            self.assertTrue(Path(tmp).resolve() in first.path.resolve().parents)

    def test_size_limit(self):
        with patch.object(config, "VERIFY_MAX_UPLOAD_MB", 0):
            with self.assertRaises(ingest.IngestError):
                ingest.ingest_bytes(_png_bytes() * 50000)


class LinkIngestGateTests(unittest.TestCase):
    def test_a_link_is_never_fetched_without_the_url_fetch_permission(self):
        with ExitStack() as stack:
            _external_config(stack, VERIFY_URL_FETCH_ENABLED=True)
            get = stack.enter_context(patch("services.verify.net.requests.get"))
            for use in (None, providers.ExternalUse(1, False)):
                with self.assertRaises(ingest.LinkFetchNotAllowed):
                    ingest.ingest_url("https://example.com/a.jpg", use=use)
            _external_config(stack, VERIFY_URL_FETCH_ENABLED=False)
            with self.assertRaises(ingest.LinkFetchNotAllowed):
                ingest.ingest_url("https://example.com/a.jpg", use=providers.ExternalUse(1, True))
        get.assert_not_called()

    def test_fxtwitter_is_used_only_when_enabled(self):
        png = _png_bytes()
        with ExitStack() as stack, tempfile.TemporaryDirectory() as tmp:
            _external_config(stack, VERIFY_URL_FETCH_ENABLED=True, VERIFY_FXTWITTER_ENABLED=False,
                             VERIFY_STORAGE_DIR=Path(tmp))
            stack.enter_context(patch("services.verify.ingest.check_url_is_safe"))
            fx = stack.enter_context(patch("services.verify.ingest._try_fxtwitter"))
            stack.enter_context(patch("services.verify.ingest.net.download_bytes",
                                      return_value=(png, "image/png", "https://x.com/a/status/1")))
            use = providers.ExternalUse(1, True)
            media = ingest.ingest_url("https://x.com/a/status/1", use=use)
        fx.assert_not_called()
        self.assertEqual(media.media_type, "image")
        self.assertEqual([c["provider"] for c in use.calls], ["url_fetch"])


class OgTests(unittest.TestCase):
    def test_video_tags_come_before_images_and_relative_urls_resolve(self):
        html = """
        <meta property="og:image" content="/img/cover.jpg">
        <meta content="https://cdn.example.com/v.mp4" property="og:video:secure_url">
        <meta name='twitter:image' content='https://cdn.example.com/t.jpg'>
        """
        self.assertEqual(
            ingest.og_media_urls(html, "https://news.example.com/story/1"),
            ["https://cdn.example.com/v.mp4", "https://news.example.com/img/cover.jpg", "https://cdn.example.com/t.jpg"],
        )


class SafeGetTests(unittest.TestCase):
    def test_redirect_to_a_private_address_is_refused(self):
        redirect = MagicMock(is_redirect=True, status_code=302, headers={"Location": "http://169.254.169.254/latest"})

        def check(url):
            if "169.254" in url:
                raise UnsafeUrlError("non-public address")

        with patch("services.verify.net.check_url_is_safe", side_effect=check), \
                patch("services.verify.net.requests.get", return_value=redirect) as get:
            with self.assertRaises(UnsafeUrlError):
                net.safe_get("https://public.example.com/a")
        self.assertEqual(get.call_count, 1)  # the private hop was never requested


class YtdlpTests(unittest.TestCase):
    """yt-dlp only extracts; the file is downloaded by net.download_bytes."""

    def _fake_yt_dlp(self, info, calls):
        class FakeYoutubeDL:
            def __init__(self, opts):
                calls["opts"] = opts

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def urlopen(self, req):
                return "response"

            def extract_info(self, url, download=True):
                calls["download"] = download
                return info

        module = MagicMock()
        module.YoutubeDL = FakeYoutubeDL
        return module

    def test_the_generic_extractor_is_never_loaded(self):
        import re
        loaded = lambda name: any(re.fullmatch(p, name, re.I) for p in ingest.YTDLP_EXTRACTORS)  # noqa: E731
        for name in ("generic", "html5mediaembed", "brightcove:new", "kaltura", "twitter:shortener"):
            self.assertFalse(loaded(name), name)
        for name in ("reddit", "youtube", "twitter", "twitter:card", "tiktok", "instagram:story", "facebook:reel"):
            self.assertTrue(loaded(name), name)

    def test_a_hand_off_off_the_platform_list_is_refused_before_any_request(self):
        resolved = []

        class Base:
            def extract_info(self, url, *args, **kwargs):
                resolved.append(url)
                return {}

        guarded = ingest._guarded_ytdlp_class(Base)()
        with patch("services.verify.ingest.check_url_is_safe") as check:
            for url in ("https://t.co/abc123", "http://attacker.example/r", "http://169.254.169.254/latest/",
                        "//attacker.example/r", "ftp://reddit.com/x", "https://reddit.com.attacker.example/x"):
                with self.assertRaises(UnsafeUrlError, msg=url):
                    guarded.extract_info(url, download=False)
            check.assert_not_called()
            guarded.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False)
            check.assert_called_once_with("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(resolved, ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"])

    def test_the_chosen_format_is_downloaded_through_the_guarded_fetcher(self):
        video = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
        info = {"extractor_key": "Reddit", "webpage_url": "https://www.reddit.com/r/a/comments/1/x/",
                "upload_date": "20261101", "uploader": "bob", "formats": [
                    {"url": "https://v.redd.it/1/HLS.m3u8", "protocol": "m3u8_native", "ext": "mp4", "height": 720},
                    {"url": "https://v.redd.it/1/1080.mp4", "protocol": "https", "ext": "mp4", "height": 1080},
                    {"url": "https://v.redd.it/1/480.mp4", "protocol": "https", "ext": "mp4", "height": 480,
                     "http_headers": {"Referer": "https://www.reddit.com/"}},
                ]}
        calls = {}
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "VERIFY_STORAGE_DIR", Path(tmp)), \
                patch.object(config, "VERIFY_YTDLP_ENABLED", True), \
                patch.dict("sys.modules", {"yt_dlp": self._fake_yt_dlp(info, calls)}), \
                patch("services.verify.ingest.check_url_is_safe"), \
                patch("services.verify.ingest.net.download_bytes", return_value=(video, "video/mp4", "u")) as download:
            media = ingest._try_ytdlp("https://www.reddit.com/r/a/comments/1/x/", lambda *a, **k: None)
        self.assertFalse(calls["download"])
        self.assertEqual(download.call_args.args[0], "https://v.redd.it/1/480.mp4")
        self.assertEqual(media.media_type, "video")
        self.assertEqual(media.origin["posted_at"], "2026-11-01")


# --- forensics ------------------------------------------------------------------------


class ForensicsTests(unittest.TestCase):
    def test_stable_diffusion_parameters_are_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.png"
            path.write_bytes(_png_bytes({"parameters": "a cat, Steps: 30, Sampler: Euler a, Model: sdxl"}))
            meta = forensics.read_image_metadata(path)
        self.assertIn("parameters", meta["generation_parameters"])
        self.assertEqual(meta["text_ai_tool"], "sdxl")
        self.assertFalse(meta["has_camera"])

    def test_raw_marker_scan_finds_iptc_ai_source_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.jpg"
            path.write_bytes(b"\xff\xd8\xff<x:xmpmeta>Iptc4xmpExt:DigitalSourceType="
                             b"\"http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia\" "
                             b"CreatorTool=\"Midjourney\"</x:xmpmeta>")
            markers = forensics.scan_raw_markers(path)
        self.assertEqual(markers["iptc_ai_source_type"], "trainedAlgorithmicMedia")
        self.assertEqual(markers["xmp_ai_tool"], "midjourney")

    def test_short_tool_names_only_match_whole_words(self):
        self.assertIsNone(forensics._find_marker("developer influx reflux", forensics.AI_TOOL_MARKERS))
        self.assertEqual(forensics._find_marker("Made with FLUX.1 dev", forensics.AI_TOOL_MARKERS), "flux")

    def test_dhash_is_stable_across_resizes(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            small, large = Path(tmp) / "s.png", Path(tmp) / "l.png"
            small.write_bytes(_png_bytes(size=(32, 24)))
            Image.open(small).resize((320, 240)).save(large)
            self.assertEqual(forensics.dhash(small), forensics.dhash(large))
            self.assertEqual(len(forensics.dhash(small)), 16)

    def test_keyframe_times_are_capped_and_spread(self):
        times = forensics.keyframe_times(600, max_frames=8, max_seconds=180)
        self.assertEqual(len(times), 8)
        self.assertTrue(all(0 < t < 180 for t in times))
        self.assertEqual(forensics.keyframe_times(2, 8, 180), [1.0])
        self.assertEqual(forensics.keyframe_times(0, 8, 180), [0.0])

    def test_without_ffmpeg_a_video_probe_reports_unavailable(self):
        with patch("services.verify.forensics.shutil.which", return_value=None):
            self.assertEqual(forensics.probe_video(Path("x.mp4")), {"available": False})
            self.assertEqual(forensics.extract_keyframes(Path("x.mp4"), 10), ([], None))

    def test_c2pa_summary(self):
        store = {
            "active_manifest": "m1",
            "manifests": {"m1": {
                "claim_generator": "Adobe_Firefly c2pa-rs/0.30",
                "signature_info": {"issuer": "Adobe Inc.", "time": "2025-03-01T10:00:00Z"},
                "assertions": [{"label": "c2pa.actions.v2", "data": {"actions": [{
                    "action": "c2pa.created",
                    "digitalSourceType": "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"}]}}],
            }},
        }
        summary = forensics.summarize_c2pa(store)
        self.assertTrue(summary["present"])
        self.assertTrue(summary["ai_generated"])
        self.assertEqual(forensics.summarize_c2pa({}), {"present": False})

    def test_c2pa_library_missing_is_reported_not_guessed(self):
        with patch.dict("sys.modules", {"c2pa": None}):
            self.assertIsNone(forensics.read_c2pa(Path("x.jpg"), "image/jpeg")["present"])


# --- provider parsing (recorded fixtures) ----------------------------------------------


class DetectorParsingTests(unittest.TestCase):
    def test_sightengine(self):
        result = detectors.parse_sightengine(fixture("sightengine_genai.json"))
        self.assertEqual((result["ai_score"], result["deepfake_score"]), (0.97, 0.02))
        failed = detectors.parse_sightengine(fixture("sightengine_error.json"))
        self.assertEqual(failed["error"], "Incorrect API user or API secret")

    def test_hive(self):
        result = detectors.parse_hive(fixture("hive_ai_generated.json"))
        self.assertEqual(result["ai_score"], 0.91)
        self.assertEqual(result["generator"], "midjourney")
        self.assertIsNotNone(detectors.parse_hive(fixture("hive_error.json"))["error"])

    def test_one_outlier_frame_cannot_flip_a_real_video(self):
        frames = [{"provider": "hive", "ai_score": s, "deepfake_score": 0.0, "generator": None, "error": None}
                  for s in (0.02, 0.03, 0.01, 0.99)]
        agg = detectors.aggregate_frames(frames)
        self.assertLess(agg["ai_score"], verdict.AI_THRESHOLD)
        self.assertEqual(agg["frames_analyzed"], 4)

    def test_mostly_generated_video_scores_high(self):
        frames = [{"provider": "hive", "ai_score": s, "deepfake_score": None, "generator": "sora", "error": None}
                  for s in (0.95, 0.97, 0.9, 0.4)]
        agg = detectors.aggregate_frames(frames)
        self.assertGreaterEqual(agg["ai_score"], verdict.AI_THRESHOLD)
        self.assertEqual(agg["generator"], "sora")

    def test_no_provider_returns_none(self):
        self.assertIsNone(detectors.detect_image(Path("x.jpg"), None))

    def test_sightengine_request_goes_through_the_fake_transport(self):
        http = FakeHTTP({detectors.SIGHTENGINE_URL: "sightengine_genai.json"})
        with tempfile.TemporaryDirectory() as tmp, patch("services.verify.detectors.requests", http):
            path = Path(tmp) / "x.png"
            path.write_bytes(_png_bytes())
            result = detectors.detect_image(path, "sightengine")
        self.assertEqual(result["ai_score"], 0.97)
        self.assertEqual(http.calls[0]["files"], True)


class ReverseSearchParsingTests(unittest.TestCase):
    def test_vision_web_detection(self):
        result = reverse_search.parse_vision(fixture("vision_web_detection.json"))
        self.assertEqual([p["match"] for p in result["pages"]], ["full", "partial"])
        self.assertEqual(result["pages"][0]["title"], "Flood in town")
        self.assertEqual(result["entities"], ["Flood"])

    def test_serpapi_lens(self):
        result = reverse_search.parse_serpapi_lens(fixture("serpapi_lens.json"))
        self.assertEqual(result["pages"][0]["match"], "full")
        self.assertEqual(result["best_guess"], ["2019 flood"])

    def test_serpapi_needs_a_public_url(self):
        self.assertIsNotNone(reverse_search._serpapi(Path("x.jpg"), None)["error"])

    def test_merge_keeps_the_strongest_match_per_page(self):
        merged = reverse_search.merge([
            {"provider": "google_vision", "pages": [{"url": "https://a.com", "match": "similar", "title": ""}]},
            {"provider": "google_vision", "pages": [{"url": "https://a.com", "match": "full", "title": ""}]},
        ])
        self.assertEqual(merged["pages"], [{"url": "https://a.com", "match": "full", "title": ""}])


class EvidenceParsingTests(unittest.TestCase):
    def test_claim_reviews_become_trusted_evidence(self):
        items = evidence.parse_fact_checks(fixture("factcheck_claims.json"))
        self.assertEqual(items[0]["rating"], "False")
        self.assertEqual(items[0]["date"], "2026-12-01")
        self.assertTrue(items[0]["trusted"])
        self.assertIn("Rating by AFP Fact Check: False", items[0]["text"])

    def test_web_hits(self):
        hits = evidence.parse_web_hits(fixture("serpapi_web.json"))
        self.assertEqual([h["url"] for h in hits], ["https://news.example/bridge"])

    def test_query_words_fold_arabic_and_drop_stopwords(self):
        self.assertEqual(evidence.query_words("The bridge opened in the city"), ["bridge", "opened", "city"])
        words = evidence.query_words("افتتاح الجسر في المدينة")
        self.assertIn("افتتاح", words)
        self.assertNotIn("في", words)

    def test_local_search_with_no_visible_project_reads_nothing(self):
        with patch.object(config, "DATABASE_URL", "postgresql://x"), patch("services.verify.evidence.db.fetch_all") as fetch:
            self.assertEqual(evidence.local_articles("bridge opened", project_ids=[]), [])
        fetch.assert_not_called()

    def test_local_search_is_scoped_to_the_given_projects(self):
        with patch.object(config, "DATABASE_URL", "postgresql://x"), \
                patch("services.verify.evidence.db.fetch_all", return_value=[]) as fetch:
            evidence.local_articles("bridge opened monday", project_ids=[4, 9])
        sql, params = fetch.call_args.args
        self.assertIn("ap.project_id = any(%s)", sql)
        self.assertIn([4, 9], params)

    def test_gather_without_opt_in_uses_the_local_corpus_only(self):
        http = FakeHTTP({})
        local = [{"type": "local_article", "article_id": 3, "url": "https://n.example/a", "title": "t",
                  "domain": "n.example", "date": None, "snippet": "", "text": "x", "trusted": False}]
        with ExitStack() as stack:
            _external_config(stack, GOOGLE_FACTCHECK_API_KEY="k", SERPAPI_API_KEY="k", VERIFY_WEB_SEARCH_ENABLED=True,
                             VERIFY_GDELT_ENABLED=True, VERIFY_PAGE_FETCH_ENABLED=True)
            stack.enter_context(patch("services.verify.evidence.requests", http))
            stack.enter_context(patch("services.verify.evidence.local_articles", return_value=local))
            gdelt = stack.enter_context(patch("services.news_collector.gdelt.gdelt_search"))
            items = evidence.gather(["bridge"], use=providers.ExternalUse(1, False), project_ids=[1])
        self.assertEqual([i["type"] for i in items], ["local_article"])
        self.assertEqual(http.calls, [])
        gdelt.assert_not_called()

    def test_gather_with_opt_in_uses_fixtures_and_records_each_provider(self):
        http = FakeHTTP({evidence.FACTCHECK_URL: "factcheck_claims.json", evidence.SERPAPI_URL: "serpapi_web.json"})
        recorded = []
        with ExitStack() as stack:
            _external_config(stack, GOOGLE_FACTCHECK_API_KEY="k", SERPAPI_API_KEY="k", VERIFY_WEB_SEARCH_ENABLED=True,
                             VERIFY_GDELT_ENABLED=True)
            stack.enter_context(patch("services.verify.evidence.requests", http))
            stack.enter_context(patch("services.verify.evidence.local_articles", return_value=[]))
            stack.enter_context(patch("services.news_collector.gdelt.gdelt_search",
                                      return_value=[dict(a) for a in fixture("gdelt_artlist.json")["articles"]]))
            use = providers.ExternalUse(1, True, recorder=lambda rid, e: recorded.append(e["provider"]))
            items = evidence.gather(["bridge collapsed"], use=use, project_ids=[1])
        self.assertEqual(recorded, ["google_factcheck", "serpapi_web", "gdelt"])  # page_fetch off: snippets only
        self.assertEqual([i["type"] for i in items], ["fact_check", "web", "news"])
        self.assertEqual([i["id"] for i in items], ["e1", "e2", "e3"])
        self.assertEqual(items[1]["text"], items[1]["snippet"])


class PagesTests(unittest.TestCase):
    def test_plain_extraction_without_trafilatura(self):
        html = ("<html><head><title>Bridge opens | Example</title>"
                '<meta property="article:published_time" content="2026-11-30T08:00:00Z">'
                '<meta property="og:site_name" content="Example News"></head>'
                "<body><nav><p>Menu menu menu menu menu menu menu menu</p></nav>"
                "<p>The new bridge opened to traffic on Monday morning, officials said.</p></body></html>")
        with patch.dict("sys.modules", {"trafilatura": None}):
            page = __import__("services.verify.pages", fromlist=["x"]).extract_page("https://n.example/a", html)
        self.assertTrue(page["ok"])
        self.assertEqual(page["date"], "2026-11-30")
        self.assertEqual(page["sitename"], "Example News")
        self.assertEqual(page["text"], "The new bridge opened to traffic on Monday morning, officials said.")


# --- provenance -----------------------------------------------------------------------


class ProvenanceTests(unittest.TestCase):
    NOW = datetime(2026, 11, 1, tzinfo=timezone.utc)

    def _fetch(self, dates):
        return lambda urls: [{"url": u, "date": dates.get(u), "title": u, "domain": u.split("/")[2],
                              "trusted": "reuters" in u} for u in urls]

    def test_earliest_full_match_is_the_source_and_reuse_is_flagged(self):
        reverse = {"provider": "google_vision", "pages": [
            {"url": "https://blog.example/new", "match": "full"},
            {"url": "https://www.reuters.com/old", "match": "full"},
            {"url": "https://lookalike.example/x", "match": "similar"},
        ]}
        dates = {"https://blog.example/new": "2026-10-30", "https://www.reuters.com/old": "2019-05-04",
                 "https://lookalike.example/x": "2010-01-01"}
        result = provenance.build_provenance(reverse, origin={"posted_at": "2026-10-31"}, now=self.NOW,
                                             fetch=self._fetch(dates))
        self.assertEqual(result["earliest"]["url"], "https://www.reuters.com/old")
        self.assertEqual(result["context_flag"]["type"], "older_than_post")

    def test_without_page_fetch_hits_stay_undated(self):
        reverse = reverse_search.parse_vision(fixture("vision_web_detection.json"))
        result = provenance.build_provenance(reverse, now=self.NOW, fetch=jobs._no_fetch)
        self.assertEqual(len(result["appearances"]), 2)
        self.assertIsNone(result["earliest"])

    def test_no_provider(self):
        self.assertFalse(provenance.build_provenance(None)["available"])


# --- verdict rules ----------------------------------------------------------------------


class MediaVerdictTests(unittest.TestCase):
    def _decide(self, **kwargs):
        detector = kwargs.pop("detector", None)
        signals = verdict.collect_media_signals(detector=detector, **{k: kwargs.get(k) for k in ("c2pa", "markers", "metadata", "probe")})
        return verdict.decide_media(signals, detector), signals

    def test_metadata_naming_a_generator_is_decisive(self):
        decision, _ = self._decide(metadata={"available": True, "software_ai_tool": "midjourney"})
        self.assertEqual(decision["verdict"], "likely_ai_generated")
        self.assertEqual(decision["confidence_level"], "high")

    def test_high_detector_score(self):
        decision, _ = self._decide(detector={"provider": "hive", "ai_score": 0.93})
        self.assertEqual(decision["verdict"], "likely_ai_generated")

    def test_low_detector_score_is_capped_below_certainty(self):
        decision, _ = self._decide(detector={"provider": "hive", "ai_score": 0.0},
                                   metadata={"available": True, "has_camera": True, "make": "Canon"})
        self.assertEqual(decision["verdict"], "likely_authentic")
        self.assertLessEqual(decision["confidence"], verdict.MAX_DETECTOR_AUTHENTIC_CONFIDENCE)

    def test_middle_band_is_inconclusive(self):
        decision, _ = self._decide(detector={"provider": "hive", "ai_score": 0.5})
        self.assertEqual(decision["verdict"], "inconclusive")
        self.assertIsNone(decision["confidence"])

    def test_no_detector_and_no_metadata_is_inconclusive(self):
        decision, _ = self._decide(metadata={"available": True})
        self.assertEqual(decision["verdict"], "inconclusive")
        self.assertFalse(decision["detector_available"])

    def test_deepfake(self):
        decision, _ = self._decide(detector={"provider": "sightengine", "ai_score": 0.3, "deepfake_score": 0.88})
        self.assertEqual(decision["verdict"], "manipulated")

    def test_signed_camera_capture_wins_unless_detector_is_near_certain(self):
        c2pa = {"present": True, "valid": True, "digital_source_types": ["digitalCapture"], "ai_generated": False}
        decision, _ = self._decide(c2pa=c2pa, detector={"provider": "hive", "ai_score": 0.4})
        self.assertEqual(decision["verdict"], "likely_authentic")
        decision, _ = self._decide(c2pa=c2pa, detector={"provider": "hive", "ai_score": 0.98})
        self.assertEqual(decision["verdict"], "inconclusive")
        self.assertTrue(decision["conflicting_signals"])


class ClaimVerdictTests(unittest.TestCase):
    EVIDENCE = {
        "e1": {"id": "e1", "type": "news", "title": "Bridge opened", "text": "The new bridge opened to traffic on Monday morning, officials said."},
        "e2": {"id": "e2", "type": "fact_check", "title": "No, the bridge did not collapse", "text": "", "rating": "False"},
    }

    def test_verbatim_quotes_survive(self):
        judged = verdict.validate_judgment({"verdict": "supported", "confidence": 0.8, "citations": [
            {"evidence_id": "e1", "stance": "supports", "quote": "the new bridge opened to traffic on Monday"}]}, self.EVIDENCE)
        self.assertEqual(judged["verdict"], "supported")

    def test_invented_quotes_and_ids_are_dropped_and_the_verdict_downgraded(self):
        judged = verdict.validate_judgment({"verdict": "refuted", "confidence": 0.9, "citations": [
            {"evidence_id": "e1", "stance": "refutes", "quote": "the bridge collapsed on Monday morning"},
            {"evidence_id": "e9", "stance": "refutes", "quote": "anything at all goes here"}]}, self.EVIDENCE)
        self.assertEqual(judged["verdict"], "unverified")
        self.assertEqual(judged["citations"], [])
        self.assertIsNone(judged["confidence"])

    def test_a_fact_check_rating_is_a_citation_without_a_quote(self):
        judged = verdict.validate_judgment({"verdict": "refuted", "confidence": 0.9, "citations": [
            {"evidence_id": "e2", "stance": "refutes", "quote": ""}]}, self.EVIDENCE)
        self.assertEqual(judged["verdict"], "refuted")

    def test_supported_needs_a_supporting_citation(self):
        judged = verdict.validate_judgment({"verdict": "supported", "confidence": 0.9, "citations": [
            {"evidence_id": "e2", "stance": "context", "quote": ""}]}, self.EVIDENCE)
        self.assertEqual(judged["verdict"], "unverified")

    def test_arabic_quotes_match_despite_diacritics(self):
        ev = {"e1": {"id": "e1", "type": "news", "text": "أعلنت الوزارة افتتاح الجسر الجديد يوم الاثنين"}}
        judged = verdict.validate_judgment({"verdict": "supported", "confidence": 0.7, "citations": [
            {"evidence_id": "e1", "stance": "supports", "quote": "أعلنت الوزارةُ افتتاحَ الجسر الجديد"}]}, ev)
        self.assertEqual(judged["verdict"], "supported")

    def test_aggregation(self):
        agg = verdict.aggregate_claims
        self.assertEqual(agg([{"verdict": "supported", "confidence": 0.9}, {"verdict": "refuted", "confidence": 0.7}])["verdict"], "refuted")
        self.assertEqual(agg([{"verdict": "supported", "confidence": 0.9}, {"verdict": "supported", "confidence": 0.7}]),
                         {"verdict": "supported", "confidence": 0.7, "confidence_level": "medium"})
        self.assertEqual(agg([])["verdict"], "unverified")


# --- claim pipeline ---------------------------------------------------------------------


def _patch_store(stack, updates, request=None):
    stack.enter_context(patch("services.verify.jobs.verify_store.update_request",
                              side_effect=lambda rid, **f: updates.append(f)))
    stack.enter_context(patch("services.verify.jobs.verify_store.get_request",
                              return_value=request or {"user_id": 5, "use_external_providers": False}))
    stack.enter_context(patch("services.verify.jobs._visible_scope", return_value=(5, [1])))
    stack.enter_context(patch("services.verify.jobs.verify_store.expired_media_assets", return_value=[]))
    stack.enter_context(patch("services.verify.jobs.verify_store.record_external_call"))
    return stack.enter_context(patch("services.verify.jobs.verify_store.append_log"))


class ClaimPipelineTests(unittest.TestCase):
    def test_decompose_falls_back_to_the_whole_input(self):
        with patch("services.verify.claims.llm_client.chat_completion", return_value="not json"):
            parsed = claims.decompose("The minister resigned yesterday over the scandal.")
        self.assertEqual(len(parsed["claims"]), 1)

    def test_decompose_caps_claims(self):
        reply = '{"language": "en", "claims": [' + ",".join('{"claim": "c%d", "queries": ["q"]}' % i for i in range(9)) + "]}"
        with patch("services.verify.claims.llm_client.chat_completion", return_value=reply):
            parsed = claims.decompose("long text")
        self.assertEqual(len(parsed["claims"]), claims.MAX_CLAIMS)

    def test_judge_without_evidence_is_unverified_and_skips_the_model(self):
        with patch("services.verify.claims.llm_client.chat_completion") as chat:
            self.assertEqual(claims.judge("x", [])["verdict"], "unverified")
        chat.assert_not_called()

    def test_claim_check_end_to_end_with_local_evidence_and_no_providers(self):
        replies = iter([
            '{"language": "en", "claims": [{"claim": "The bridge opened on Monday", "queries": ["bridge opened"]}]}',
            '{"verdict": "supported", "confidence": 0.8, "reasoning": "r", "citations": [{"evidence_id": "e1", "stance": "supports", "quote": "The new bridge opened to traffic on Monday"}]}',
            '{"summary": "Supported by an article in your project."}',
        ])
        local = [{"type": "local_article", "article_id": 3, "url": "https://n.example/1", "title": "t",
                  "domain": "n.example", "date": None, "snippet": "",
                  "text": "The new bridge opened to traffic on Monday morning.", "trusted": False}]
        updates = []
        http = FakeHTTP({})
        with ExitStack() as stack:
            _external_config(stack, GOOGLE_FACTCHECK_API_KEY="k")
            _patch_store(stack, updates)
            stack.enter_context(patch("services.verify.claims.llm_client.chat_completion", side_effect=lambda **_: next(replies)))
            stack.enter_context(patch("services.verify.evidence.local_articles", return_value=local))
            stack.enter_context(patch("services.verify.evidence.requests", http))
            jobs.run_claim_job(7, "The bridge opened on Monday", "en")
        final = updates[-1]
        self.assertEqual(final["status"], "success")
        self.assertEqual(final["verdict"], "supported")
        self.assertEqual(final["result"]["claims"][0]["evidence"][0]["article_id"], 3)
        self.assertNotIn("text", final["result"]["claims"][0]["evidence"][0])
        self.assertIn("google_factcheck", final["result"]["unavailable"])
        self.assertFalse(final["result"]["external"])
        self.assertEqual(http.calls, [])

    def test_claim_check_end_to_end_with_recorded_fact_check(self):
        replies = iter([
            '{"language": "en", "claims": [{"claim": "The bridge collapsed on Monday", "queries": ["bridge collapsed"]}]}',
            '{"verdict": "refuted", "confidence": 0.9, "reasoning": "AFP rated it false.", "citations": [{"evidence_id": "e1", "stance": "refutes", "quote": ""}]}',
            '{"summary": "A fact-checker rated this false."}',
        ])
        updates = []
        http = FakeHTTP({evidence.FACTCHECK_URL: "factcheck_claims.json"})
        with ExitStack() as stack:
            _external_config(stack, GOOGLE_FACTCHECK_API_KEY="k")
            _patch_store(stack, updates, {"user_id": 5, "use_external_providers": True})
            stack.enter_context(patch("services.verify.claims.llm_client.chat_completion", side_effect=lambda **_: next(replies)))
            stack.enter_context(patch("services.verify.evidence.local_articles", return_value=[]))
            stack.enter_context(patch("services.verify.evidence.requests", http))
            recorder = stack.enter_context(patch("services.verify.providers.ExternalUse.record",
                                                 autospec=True, side_effect=lambda self, name, count=1: None))
            jobs.run_claim_job(8, "The bridge collapsed on Monday", "en")
        final = updates[-1]
        self.assertEqual(final["verdict"], "refuted")
        self.assertEqual(final["result"]["claims"][0]["evidence"][0]["rating"], "False")
        self.assertEqual([c.args[1] for c in recorder.call_args_list], ["google_factcheck"])
        self.assertEqual(len(http.calls), 1)

    def test_claim_job_in_arabic_translates_the_reasonings_and_codes_the_log(self):
        replies = iter([
            '{"language": "en", "claims": [{"claim": "The bridge opened on Monday", "queries": ["bridge opened"]}]}',
            '{"verdict": "supported", "confidence": 0.8, "reasoning": "A news report says it opened.", "citations": [{"evidence_id": "e1", "stance": "supports", "quote": "The new bridge opened to traffic on Monday"}]}',
            json.dumps({"summary": "تؤكد تقارير إخبارية ذلك.", "reasonings": ["يذكر تقرير إخباري أنه افتُتح."]}, ensure_ascii=False),
        ])
        ev = [{"id": "e1", "type": "local_article", "url": "https://n.example/1", "title": "t", "domain": "n.example",
               "date": None, "snippet": "", "text": "The new bridge opened to traffic on Monday morning.", "trusted": False}]
        updates = []
        with ExitStack() as stack:
            append_log = _patch_store(stack, updates)
            stack.enter_context(patch("services.verify.claims.llm_client.chat_completion", side_effect=lambda **_: next(replies)))
            stack.enter_context(patch("services.verify.jobs.evidence.gather", return_value=ev))
            jobs.run_claim_job(7, "The bridge opened on Monday", "ar")
        result = updates[-1]["result"]
        self.assertEqual(result["claims"][0]["reasoning"], "A news report says it opened.")
        self.assertEqual(result["translations"]["ar"]["reasonings"], ["يذكر تقرير إخباري أنه افتُتح."])
        codes = [c.args[2] for c in append_log.call_args_list]
        self.assertIn("claims_found", codes)
        self.assertIn("done", codes)

    def test_an_unreachable_model_fails_the_check_with_a_code(self):
        import llm_client
        updates = []
        with ExitStack() as stack:
            _patch_store(stack, updates)
            stack.enter_context(patch("services.verify.claims.llm_client.chat_completion",
                                      side_effect=llm_client.LLMConnectionError("down")))
            jobs.run_claim_job(7, "The bridge opened on Monday", "en")
        self.assertEqual(updates[-1]["status"], "failed")
        self.assertEqual(updates[-1]["error_code"], "llm_unavailable")


class LocalizedTextsTests(unittest.TestCase):
    CLAIM_RESULT = {
        "decision": {"verdict": "unverified"},
        "claims": [
            {"claim": "a", "verdict": "unverified", "reasoning": "Too weak.", "citations": [], "evidence": []},
            {"claim": "b", "verdict": "unverified", "reasoning": "No evidence about this claim could be found.",
             "citations": [], "evidence": []},
        ],
    }

    def test_coded_fallback_reasonings_are_not_sent_for_translation(self):
        sent = {}

        def reply(**kwargs):
            sent["payload"] = json.loads(kwargs["messages"][1]["content"])
            return json.dumps({"summary": "تؤكد تقارير إخبارية ذلك.", "reasonings": ["يذكر تقرير إخباري أنه افتُتح."]}, ensure_ascii=False)

        with patch("services.verify.claims.llm_client.chat_completion", side_effect=reply):
            texts = jobs.localize_texts(self.CLAIM_RESULT, "claim", "ar")
        self.assertEqual(sent["payload"]["reasonings_to_translate"], ["Too weak."])
        self.assertEqual(texts["reasonings"], ["يذكر تقرير إخباري أنه افتُتح.", None])

    def test_a_reply_in_the_wrong_language_is_retried_then_dropped(self):
        with patch("services.verify.claims.llm_client.chat_completion",
                   return_value='{"summary": "Written in English instead."}') as chat:
            self.assertIsNone(jobs.localize_texts({"decision": {}}, "media", "ar"))
        self.assertEqual(chat.call_count, 2)


# --- media job --------------------------------------------------------------------------


class MediaJobTests(unittest.TestCase):
    def _run_upload(self, tmp, *, opted_in, http, **external):
        media = ingest.ingest_bytes(_png_bytes({"Software": "Adobe Photoshop 25.0"}), filename="x.png")
        asset = {"sha256": media.sha256, "mime": media.mime, "media_type": "image", "size_bytes": media.size_bytes,
                 "storage_path": str(media.path)}
        updates, recorded = [], []
        with ExitStack() as stack:
            _external_config(stack, VERIFY_STORAGE_DIR=Path(tmp), **external)
            _patch_store(stack, updates, {"user_id": 5, "media_sha256": media.sha256, "input_ref": "x.png",
                                          "use_external_providers": opted_in})
            stack.enter_context(patch("services.verify.jobs.verify_store.record_external_call",
                                      side_effect=lambda rid, e: recorded.append(e)))
            stack.enter_context(patch("services.verify.jobs.verify_store.get_media_asset", return_value=asset))
            stack.enter_context(patch("services.verify.jobs.verify_store.find_cached_media_result", return_value=None))
            stack.enter_context(patch("services.verify.jobs.verify_store.find_requests_by_phash", return_value=[]))
            stack.enter_context(patch("services.verify.jobs.verify_store.update_media_asset"))
            stack.enter_context(patch("services.verify.detectors.requests", http))
            stack.enter_context(patch("services.verify.reverse_search.requests", http))
            stack.enter_context(patch("services.verify.jobs.claims_mod.write_texts", return_value=None))
            jobs.run_media_job(3, None, "en")
        return updates[-1], recorded

    def test_image_job_without_providers_still_completes(self):
        http = FakeHTTP({})
        with tempfile.TemporaryDirectory() as tmp:
            final, recorded = self._run_upload(tmp, opted_in=False, http=http, HIVE_API_KEY="k",
                                               GOOGLE_VISION_API_KEY="k")
        self.assertEqual(final["status"], "success")
        self.assertEqual(final["verdict"], "inconclusive")
        self.assertIn("detector", final["result"]["unavailable"])
        self.assertIn("reverse_search", final["result"]["unavailable"])
        self.assertTrue(final["result"]["media"]["has_thumbnail"])
        self.assertIn("edit_software", [s["key"] for s in final["result"]["signals"]])
        self.assertEqual(http.calls, [])
        self.assertEqual(recorded, [])

    def test_opted_in_image_job_uses_the_recorded_detector_and_reverse_search(self):
        http = FakeHTTP({detectors.HIVE_URL: "hive_ai_generated.json", reverse_search.VISION_URL: "vision_web_detection.json"})
        with tempfile.TemporaryDirectory() as tmp:
            final, recorded = self._run_upload(tmp, opted_in=True, http=http, HIVE_API_KEY="k",
                                               GOOGLE_VISION_API_KEY="k")
        self.assertEqual(final["status"], "success")
        self.assertEqual(final["verdict"], "likely_ai_generated")
        self.assertEqual(final["result"]["detector"]["generator"], "midjourney")
        self.assertEqual(final["result"]["provenance"]["total_matches"], 2)
        self.assertEqual([r["provider"] for r in recorded], ["hive", "google_vision"])
        self.assertEqual([c["url"] for c in http.calls], [detectors.HIVE_URL, reverse_search.VISION_URL])

    CACHED = {
        "id": 7, "verdict": "likely_authentic", "confidence": 0.8,
        "result": {
            "media": {"mime": "image/jpeg", "media_type": "image", "filename": "leaked_memo_draft.jpg",
                      "source_url": "https://cdn.a.example/secret.jpg", "has_thumbnail": True},
            "origin": {"platform": "x", "post_url": "https://x.com/alice/status/1", "author": "alice",
                       "text": "original post", "posted_at": "2019-05-04"},
            "provenance": {"available": True, "context_flag": None,
                           "earliest": {"url": "https://www.reuters.com/old", "date": "2019-05-04", "match": "full"}},
            "decision": {"verdict": "likely_authentic", "confidence": 0.8, "confidence_level": "medium",
                         "conflicting_signals": False, "detector_available": True},
            "previous_checks": [{"id": 2, "verdict": "likely_authentic"}],
            "detector": {"provider": "hive", "ai_score": 0.05},
            "summary": "Posted by alice.", "summary_language": "en", "translations": {"en": {"summary": "Posted by alice."}},
        },
    }

    def _media(self, **kwargs):
        return ingest.IngestedMedia(sha256="ab" * 32, mime="image/jpeg", media_type="image", size_bytes=10,
                                    path=Path("x.jpg"), **kwargs)

    def test_a_cache_hit_keeps_file_signals_but_not_the_earlier_requests_input(self):
        media = self._media(filename="mine.jpg")
        with patch("services.verify.jobs.claims_mod.write_texts", return_value={"summary": "New."}):
            result, decision = jobs.result_from_cache(self.CACHED, media, "en")
        self.assertEqual(result["media"]["filename"], "mine.jpg")
        self.assertIsNone(result["origin"])
        self.assertNotIn("alice", json.dumps(result))
        self.assertEqual(result["previous_checks"], [])  # recomputed for this requester
        self.assertEqual(decision["verdict"], "likely_authentic")
        self.assertEqual(self.CACHED["result"]["origin"]["author"], "alice")

    def test_a_cache_hit_recomputes_the_reuse_flag_for_this_post(self):
        media = self._media(origin={"platform": "x", "post_url": "https://x.com/bob/status/2", "posted_at": "2026-11-20"})
        with patch("services.verify.jobs.claims_mod.write_texts", return_value=None):
            result, decision = jobs.result_from_cache(self.CACHED, media, "en")
        self.assertEqual(decision["context_flag"]["type"], "older_than_post")

    def test_a_cache_hit_gives_the_quota_use_back(self):
        media = self._media()
        updates = []
        with ExitStack() as stack:
            _patch_store(stack, updates, {"user_id": 5, "media_sha256": media.sha256, "use_external_providers": False})
            stack.enter_context(patch("services.verify.jobs.verify_store.get_media_asset",
                                      return_value={"sha256": media.sha256, "mime": "image/jpeg", "media_type": "image",
                                                    "storage_path": "x.jpg", "size_bytes": 10}))
            cache = stack.enter_context(patch("services.verify.jobs.verify_store.find_cached_media_result",
                                              return_value=self.CACHED))
            stack.enter_context(patch("services.verify.jobs.verify_store.find_requests_by_phash", return_value=[]))
            release = stack.enter_context(patch("services.verify.jobs.verify_store.release_usage"))
            stack.enter_context(patch("services.verify.jobs.claims_mod.write_texts", return_value=None))
            jobs.run_media_job(9, None, "en")
        release.assert_called_once_with(9)
        self.assertFalse(cache.call_args.kwargs["external"])
        self.assertIn({"cached_from": 7}, updates)
        self.assertEqual(updates[-1]["status"], "success")

    def test_a_link_check_without_url_fetch_fails_with_a_code(self):
        updates = []
        with ExitStack() as stack:
            _external_config(stack)
            _patch_store(stack, updates, {"user_id": 5, "use_external_providers": True})
            jobs.run_media_job(4, "https://example.com/page", "en")
        self.assertEqual(updates[-1]["status"], "failed")
        self.assertEqual(updates[-1]["error_code"], "external_not_allowed")


class StorageTests(unittest.TestCase):
    def test_paths_outside_the_storage_dir_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "VERIFY_STORAGE_DIR", Path(tmp)):
            self.assertIsNone(jobs.inside_storage(Path(tmp) / ".." / "secret.txt"))
            self.assertIsNone(jobs.inside_storage("/etc/passwd"))
            self.assertIsNotNone(jobs.inside_storage(Path(tmp) / "ab" / "x.jpg"))

    def test_purge_only_deletes_inside_the_storage_dir(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            inside = Path(tmp) / "ab" / "f.jpg"
            inside.parent.mkdir()
            inside.write_bytes(b"x")
            outside = Path(other) / "keep.jpg"
            outside.write_bytes(b"x")
            with patch.object(config, "VERIFY_STORAGE_DIR", Path(tmp)), \
                    patch("services.verify.jobs.verify_store.expired_media_assets",
                          return_value=[{"sha256": "ab" * 32, "storage_path": str(inside), "thumb_path": str(outside)}]), \
                    patch("services.verify.jobs.verify_store.clear_media_paths") as clear:
                jobs.purge_expired_media()
            self.assertFalse(inside.exists())
            self.assertTrue(outside.exists())
            clear.assert_called_once()


class QuotaStoreTests(unittest.TestCase):
    """The quota counts the usage ledger, not the (deletable) history, and
    the count + insert happen in one transaction under a per-user lock."""

    def _cursor(self, used):
        cur = MagicMock()
        executed = []
        results = iter([{"total": used}, {"id": 77}])
        cur.execute.side_effect = lambda sql, params=None: executed.append(" ".join(sql.split()))
        cur.fetchone.side_effect = lambda: next(results)
        return cur, executed

    def _transaction(self, cur):
        from contextlib import contextmanager

        @contextmanager
        def transaction(**_kwargs):
            yield cur
        return transaction

    def test_at_the_limit_nothing_is_written(self):
        cur, executed = self._cursor(used=3)
        with patch.object(verify_store.db, "transaction", self._transaction(cur)):
            with self.assertRaises(verify_store.QuotaExceededError):
                verify_store.create_request(user_id=5, kind="claim", input_type="text", quota_limit=3)
        self.assertIn("pg_advisory_xact_lock", executed[0])
        self.assertFalse(any(s.startswith("insert") for s in executed))

    def test_under_the_limit_the_check_and_its_use_are_recorded_together(self):
        cur, executed = self._cursor(used=2)
        with patch.object(verify_store.db, "transaction", self._transaction(cur)):
            self.assertEqual(verify_store.create_request(user_id=5, kind="claim", input_type="text", quota_limit=3), 77)
        self.assertTrue(executed[2].startswith("insert into verification_requests"))
        self.assertTrue(executed[3].startswith("insert into verification_usage"))


# --- routes (store mocked; the real-database contract is in integration/) ---------------


USER = {"id": 5, "username": "ana", "role_id": 3, "status": "active"}


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import main
        from services.auth import auth

        def current_user(request: Request):
            request.state.session = {"csrf_token": "test-csrf"}
            return USER

        cls.main = main
        main.app.dependency_overrides[auth.get_current_user] = current_user
        cls._tmp = tempfile.TemporaryDirectory()
        cls._patchers = [
            patch.object(config, "VERIFY_STORAGE_DIR", Path(cls._tmp.name)),
            patch("services.auth.permissions_store.user_permission_keys", return_value={"verify.view", "verify.run"}),
            patch("services.auth.permissions_store.user_is_full_access", return_value=False),
            patch("services.verify.verify_api.visible_project_ids_or_none", return_value=[]),
        ]
        for patcher in cls._patchers:
            patcher.start()
        cls.client = TestClient(main.app, headers={"X-CSRF-Token": "test-csrf"})

    @classmethod
    def tearDownClass(cls):
        from services.auth import auth
        cls.main.app.dependency_overrides.pop(auth.get_current_user, None)
        for patcher in cls._patchers:
            patcher.stop()
        cls._tmp.cleanup()

    def code(self, res):
        return (res.json().get("error") or {}).get("code")

    def test_claim_too_short_has_a_code(self):
        res = self.client.post("/api/verify/claim", json={"text": "hi"})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self.code(res), "verify.claim_too_short")

    def test_claim_is_queued_local_only_by_default(self):
        with patch("services.verify.verify_api.verify_store.count_recent_for_user", return_value=0), \
                patch("services.verify.verify_api.verify_store.create_request", return_value=42) as create, \
                patch("services.verify.verify_api.jobs.run_claim_job") as job:
            res = self.client.post("/api/verify/claim", json={"text": "The bridge opened on Monday", "source_url": "https://a.com/x"},
                                   headers={"Accept-Language": "ar"})
        self.assertEqual(res.status_code, 202)
        self.assertEqual(res.json(), {"id": 42, "status": "queued", "external_providers": []})
        self.assertEqual(create.call_args.kwargs["input_type"], "article")
        self.assertFalse(create.call_args.kwargs["use_external_providers"])
        job.assert_called_once_with(42, "The bridge opened on Monday", "ar", None)

    def test_opting_in_when_no_provider_applies_is_refused(self):
        with patch.object(config, "VERIFY_EXTERNAL_PROVIDERS_ENABLED", False), \
                patch("services.verify.verify_api.verify_store.create_request") as create:
            res = self.client.post("/api/verify/claim", json={"text": "The bridge opened on Monday",
                                                              "use_external_providers": True})
        self.assertEqual(res.status_code, 409)
        self.assertEqual(self.code(res), "verify.external_unavailable")
        create.assert_not_called()

    def test_a_link_needs_the_opt_in_and_the_fetch_setting(self):
        res = self.client.post("/api/verify/media", data={"url": "https://a.com/x.jpg"})
        self.assertEqual(self.code(res), "verify.url_needs_external")
        with patch.object(config, "VERIFY_EXTERNAL_PROVIDERS_ENABLED", False):
            res = self.client.post("/api/verify/media", data={"url": "https://a.com/x.jpg", "use_external_providers": "true"})
        self.assertEqual(res.status_code, 409)
        self.assertEqual(self.code(res), "verify.url_fetch_disabled")

    def test_quota(self):
        with patch("services.verify.verify_api.verify_store.count_recent_for_user", return_value=10_000):
            res = self.client.post("/api/verify/claim", json={"text": "The bridge opened on Monday"})
        self.assertEqual(res.status_code, 429)
        self.assertEqual(self.code(res), "verify.quota_exceeded")

    def test_media_needs_exactly_one_input(self):
        res = self.client.post("/api/verify/media", data={})
        self.assertEqual(self.code(res), "verify.input_required")
        res = self.client.post("/api/verify/media", data={"url": "https://a.com/x.jpg"},
                               files={"file": ("x.png", _png_bytes(), "image/png")})
        self.assertEqual(self.code(res), "verify.input_ambiguous")

    def test_upload_with_a_spoofed_extension_is_rejected(self):
        with patch("services.verify.verify_api.verify_store.count_recent_for_user", return_value=0):
            res = self.client.post("/api/verify/media", files={"file": ("x.jpg", b"<html></html>", "image/jpeg")})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self.code(res), "verify.unsupported_type")

    def test_someone_elses_unshared_check_is_a_404(self):
        row = {"id": 1, "user_id": 99, "project_id": None, "kind": "claim", "status": "success", "confidence": None}
        with patch("services.verify.verify_api.verify_store.get_request", return_value=row):
            for res in (self.client.get("/api/verify/1"), self.client.get("/api/verify/1/thumbnail"),
                        self.client.post("/api/verify/1/translations", json={"language": "ar"}),
                        self.client.delete("/api/verify/1")):
                self.assertEqual(res.status_code, 404)
                self.assertEqual(self.code(res), "verify.not_found")

    def test_translation_is_written_once_and_stored(self):
        row = {"id": 1, "user_id": USER["id"], "project_id": None, "kind": "media", "status": "success",
               "confidence": None, "language": "en", "result": {"summary": "English.", "translations": {"en": {"summary": "English."}}}}
        stored = dict(row, result=dict(row["result"], translations={"en": {"summary": "English."}, "ar": {"summary": "x"}}))
        with patch("services.verify.verify_api.verify_store.get_request", side_effect=[row, stored]), \
                patch("services.verify.verify_api.verify_store.review_history", return_value=[]), \
                patch("services.verify.verify_api.jobs.localize_texts", return_value={"summary": "x"}) as localize, \
                patch("services.verify.verify_api.verify_store.set_translation") as save:
            res = self.client.post("/api/verify/1/translations", json={"language": "ar"})
        self.assertEqual(res.status_code, 200)
        localize.assert_called_once_with(row["result"], "media", "ar")
        save.assert_called_once_with(1, "ar", {"summary": "x"})

    def test_review_needs_the_review_permission(self):
        res = self.client.post("/api/verify/1/review", json={"verdict": "refuted"})
        self.assertEqual(res.status_code, 403)

    def test_capabilities_report_local_signals_and_no_external_providers_by_default(self):
        with patch.object(config, "VERIFY_EXTERNAL_PROVIDERS_ENABLED", False), \
                patch("services.verify.verify_api.verify_store.count_recent_for_user", return_value=2):
            res = self.client.get("/api/verify/capabilities")
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertFalse(body["external_enabled"])
        self.assertFalse(any(body["providers"].values()))
        self.assertEqual(body["planned"], {"media_upload": [], "media_url": [], "claim": []})
        self.assertTrue(body["local"]["forensics"])
        self.assertEqual(body["limits"]["used_today"], 2)
