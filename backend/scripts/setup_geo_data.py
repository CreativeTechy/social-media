#!/usr/bin/env python3
"""One-shot setup for the news map: download and import the Middle East (and Sudan)
gazetteer, and optionally the offline basemap.

Operator-run tooling, never called by the running app. Like
scripts/import_iffy_dataset.py it is a deliberate, explicit exception to
"nothing fetches from the network except the configured LLM": everything it
downloads is public reference data, fetched once and then used offline.

What it does:
  1. Gazetteer (always, unless --tiles-only): for each country, downloads
     the GeoNames dump and the Geofabrik OpenStreetMap extract (some
     countries share one extract, e.g. gcc-states), then imports them with
     scripts/import_geo_gazetteer.py - one subprocess per extract, so a big
     one (Turkey) never shares memory with the next.
  2. Basemap (--tiles / --tiles-only): extracts the region from the latest
     Protomaps build with the `pmtiles` CLI (downloaded into the cache if it
     isn't on PATH), plus the label fonts and the Arabic text plugin, into
     storage/map-tiles/ - where nginx and the dev server serve them.

Downloads are cached in storage/geo-downloads/ and reused on the next run
(--refresh fetches them again); --clean deletes them once imported.

Usage (from backend/, or `podman compose exec backend python scripts/...`):
    python scripts/setup_geo_data.py --dry-run           # what it would download
    python scripts/setup_geo_data.py                      # every country
    python scripts/setup_geo_data.py --countries YE,SA    # some countries
    python scripts/setup_geo_data.py --tiles              # + basemap
    python scripts/setup_geo_data.py --tiles-only --maxzoom 14
"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path, PurePosixPath
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile

import requests

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from prompt_loader import STORAGE_DIR  # noqa: E402 - the same storage/ the app reads prompts from

IMPORT_SCRIPT = BACKEND_DIR / "scripts" / "import_geo_gazetteer.py"
DOWNLOAD_DIR = STORAGE_DIR / "geo-downloads"
TILES_DIR = STORAGE_DIR / "map-tiles"
TILES_FILE = "middle-east.pmtiles"

GEONAMES_URL = "https://download.geonames.org/export/dump/{code}.zip"
GEOFABRIK_URL = "https://download.geofabrik.de/{path}-latest.osm.pbf"

# Country -> its Geofabrik extract. Several countries share one file
# (Geofabrik only publishes the GCC states, and Israel with Palestine,
# combined); import_geo_gazetteer.py splits a shared file by nearest
# GeoNames place.
COUNTRIES = {
    "YE": "asia/yemen",
    "SA": "asia/gcc-states", "AE": "asia/gcc-states", "OM": "asia/gcc-states",
    "QA": "asia/gcc-states", "BH": "asia/gcc-states", "KW": "asia/gcc-states",
    "IQ": "asia/iraq",
    "SY": "asia/syria",
    "LB": "asia/lebanon",
    "JO": "asia/jordan",
    "IL": "asia/israel-and-palestine", "PS": "asia/israel-and-palestine",
    "IR": "asia/iran",
    "EG": "africa/egypt",
    "SD": "africa/sudan",
    "TR": "europe/turkey",
}
# A country added here also needs to be covered by the map's country outlines
# (dashboard/public/map/ and services/geo/data/middle-east-countries.geojson)
# and, for the offline basemap, by REGION_BBOX - Sudan's populated north
# (Khartoum, Port Sudan, Darfur's cities) is; its far south is not.

# The basemap: Protomaps' daily planet builds, cut to the region.
PROTOMAPS_BUILDS_URL = "https://build-metadata.protomaps.dev/builds.json"
PROTOMAPS_BUILD_URL = "https://build.protomaps.com/{key}"
REGION_BBOX = "24,10,64,43"  # lon_min,lat_min,lon_max,lat_max - matches the map's opening view
PMTILES_RELEASE_URL = "https://api.github.com/repos/protomaps/go-pmtiles/releases/latest"
# The label fonts the Protomaps basemap style asks for.
FONTS_ARCHIVE_URL = "https://github.com/protomaps/basemaps-assets/archive/refs/heads/main.zip"
FONT_STACKS = ("Noto Sans Regular", "Noto Sans Medium", "Noto Sans Italic")
# Pinned to 0.3.0: the single-file build MapLibre's setRTLTextPlugin()
# loads. 1.x ships as an ES module plus a separate .wasm instead.
RTL_PLUGIN_URL = "https://registry.npmjs.org/@mapbox/mapbox-gl-rtl-text/-/mapbox-gl-rtl-text-0.3.0.tgz"
RTL_PLUGIN_MEMBER = "package/dist/mapbox-gl-rtl-text.js"
RTL_PLUGIN_FILE = "mapbox-gl-rtl-text.js"
# What `pmtiles extract --dry-run` reported for REGION_BBOX against the
# 2026-10-21 build - for --dry-run's estimate; real builds drift a little.
BASEMAP_SIZES = {12: "650 MB", 13: "1.3 GB", 14: "2.5 GB"}

USER_AGENT = "strata-data-analysis geo setup (+operator-run, one-time download)"
CHUNK = 1024 * 1024


def log(message: str) -> None:
    print(message, flush=True)


# --- planning ------------------------------------------------------------

def parse_countries(raw: str | None) -> list[str]:
    """`--countries` -> sorted ISO codes; every supported country when blank."""
    if not raw:
        return sorted(COUNTRIES)
    codes = sorted({code.strip().upper() for code in raw.split(",") if code.strip()})
    unknown = [code for code in codes if code not in COUNTRIES]
    if unknown:
        raise ValueError(f"Unsupported countries: {', '.join(unknown)}. Supported: {', '.join(sorted(COUNTRIES))}.")
    return codes


def plan_groups(countries: list[str]) -> dict[str, list[str]]:
    """{geofabrik path: the requested countries it covers} - one download
    and one import per extract, however many countries share it."""
    groups: dict[str, list[str]] = {}
    for code in countries:
        groups.setdefault(COUNTRIES[code], []).append(code)
    return {path: sorted(codes) for path, codes in sorted(groups.items())}


# --- downloading ---------------------------------------------------------

def _session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    return session


def remote_size(session: requests.Session, url: str) -> int | None:
    try:
        response = session.head(url, allow_redirects=True, timeout=30)
        response.raise_for_status()
        return int(response.headers.get("Content-Length") or 0) or None
    except (requests.RequestException, ValueError):
        return None


def download(session: requests.Session, url: str, dest: Path, *, refresh: bool = False) -> Path:
    """Stream `url` to `dest` via a .part file, so an interrupted download
    never leaves a truncated file that a later run would trust. An existing
    `dest` is reused unless `refresh`."""
    if dest.exists() and not refresh:
        log(f"  cached   {dest.name}")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")
    with session.get(url, stream=True, timeout=60) as response:
        response.raise_for_status()
        total = int(response.headers.get("Content-Length") or 0)
        done, next_report = 0, 0.1
        with partial.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=CHUNK):
                handle.write(chunk)
                done += len(chunk)
                if total and done / total >= next_report:
                    log(f"  {dest.name}: {done * 100 // total}% of {_size(total)}")
                    next_report += 0.1
    if total and partial.stat().st_size != total:
        partial.unlink(missing_ok=True)
        raise IOError(f"{url} ended early ({partial.stat().st_size if partial.exists() else 0} of {total} bytes).")
    partial.replace(dest)
    log(f"  saved    {dest.name} ({_size(dest.stat().st_size)})")
    return dest


def _size(n: int | None) -> str:
    if not n:
        return "unknown size"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


# --- archive extraction (only named members, never a path from the archive) --

def _safe_relative(name: str) -> PurePosixPath | None:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        return None
    return path


def extract_fonts(archive_bytes: bytes, dest: Path, stacks=FONT_STACKS) -> int:
    """Copy `<repo>/fonts/<stack>/*.pbf` for each wanted stack into
    dest/<stack>/. Members are matched by name and written under a path
    built here - a crafted archive entry can't write outside `dest`."""
    written = 0
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        for name in archive.namelist():
            path = _safe_relative(name)
            if path is None or len(path.parts) != 4 or path.parts[1] != "fonts":
                continue
            stack, filename = path.parts[2], path.parts[3]
            if stack not in stacks or not filename.endswith(".pbf"):
                continue
            target = dest / stack / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(name))
            written += 1
    return written


def extract_rtl_plugin(tarball_bytes: bytes, dest: Path) -> Path:
    with tarfile.open(fileobj=io.BytesIO(tarball_bytes), mode="r:gz") as archive:
        member = archive.getmember(RTL_PLUGIN_MEMBER)
        handle = archive.extractfile(member)
        if handle is None:
            raise IOError(f"{RTL_PLUGIN_MEMBER} is not a file in the plugin package.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(handle.read())
    return dest


# --- pmtiles CLI ---------------------------------------------------------

def pmtiles_asset_name(assets: list[str], system: str | None = None, machine: str | None = None) -> str | None:
    """The go-pmtiles release asset for this platform, e.g.
    go-pmtiles_1.31.2_Linux_x86_64.tar.gz."""
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    os_name = {"windows": "windows", "linux": "linux", "darwin": "darwin"}.get(system)
    arch = "arm64" if machine in ("arm64", "aarch64") else "x86_64" if machine in ("x86_64", "amd64") else None
    if not os_name or not arch:
        return None
    for asset in assets:
        lowered = asset.lower()
        if f"_{os_name}_{arch}." in lowered:
            return asset
    return None


def ensure_pmtiles(session: requests.Session, *, refresh: bool = False) -> Path:
    found = shutil.which("pmtiles")
    if found and not refresh:
        return Path(found)
    bin_dir = DOWNLOAD_DIR / "bin"
    executable = bin_dir / ("pmtiles.exe" if platform.system() == "Windows" else "pmtiles")
    if executable.exists() and not refresh:
        return executable
    release = session.get(PMTILES_RELEASE_URL, timeout=30)
    release.raise_for_status()
    assets = {asset["name"]: asset["browser_download_url"] for asset in release.json().get("assets", [])}
    name = pmtiles_asset_name(list(assets))
    if not name:
        raise RuntimeError(f"No go-pmtiles build for {platform.system()} {platform.machine()} - install `pmtiles` on PATH.")
    log(f"  downloading the pmtiles CLI ({name})")
    archive_bytes = session.get(assets[name], timeout=120).content
    bin_dir.mkdir(parents=True, exist_ok=True)
    wanted = executable.name
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            member = next(item for item in archive.namelist() if PurePosixPath(item).name == wanted)
            executable.write_bytes(archive.read(member))
    else:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
            member = next(item for item in archive.getmembers() if PurePosixPath(item.name).name == wanted)
            executable.write_bytes(archive.extractfile(member).read())
    executable.chmod(0o755)
    return executable


def latest_protomaps_build(session: requests.Session) -> str:
    response = session.get(PROTOMAPS_BUILDS_URL, timeout=30)
    response.raise_for_status()
    builds = [build for build in response.json() if str(build.get("key", "")).endswith(".pmtiles")]
    if not builds:
        raise RuntimeError("The Protomaps build list is empty.")
    return builds[-1]["key"]


# --- the two halves --------------------------------------------------------

def setup_gazetteer(session, countries: list[str], *, refresh: bool, clean: bool) -> None:
    groups = plan_groups(countries)
    for path, codes in groups.items():
        log(f"\n== {', '.join(codes)} ({path})")
        geonames = [download(session, GEONAMES_URL.format(code=code), DOWNLOAD_DIR / f"{code}.zip", refresh=refresh)
                    for code in codes]
        osm = download(session, GEOFABRIK_URL.format(path=path), DOWNLOAD_DIR / f"{path.split('/')[-1]}-latest.osm.pbf",
                       refresh=refresh)
        command = [sys.executable, str(IMPORT_SCRIPT)]
        for code in codes:
            command += ["--country", code]
        for file in geonames:
            command += ["--geonames", str(file)]
        command += ["--osm", str(osm)]
        log("  importing…")
        subprocess.run(command, check=True)
        if clean:
            for file in [*geonames, osm]:
                file.unlink(missing_ok=True)


def setup_tiles(session, *, maxzoom: int, refresh: bool) -> None:
    log("\n== basemap")
    TILES_DIR.mkdir(parents=True, exist_ok=True)
    target = TILES_DIR / TILES_FILE
    if target.exists() and not refresh:
        log(f"  cached   {target.name}")
    else:
        pmtiles = ensure_pmtiles(session, refresh=refresh)
        build = latest_protomaps_build(session)
        partial = target.with_name(target.name + ".part")
        log(f"  extracting {REGION_BBOX} up to zoom {maxzoom} from Protomaps build {build}…")
        subprocess.run([str(pmtiles), "extract", PROTOMAPS_BUILD_URL.format(key=build), str(partial),
                        f"--bbox={REGION_BBOX}", f"--maxzoom={maxzoom}"], check=True)
        partial.replace(target)
        log(f"  saved    {target.name} ({_size(target.stat().st_size)})")

    fonts_dir = TILES_DIR / "fonts"
    if all((fonts_dir / stack / "0-255.pbf").exists() for stack in FONT_STACKS) and not refresh:
        log("  cached   fonts")
    else:
        log("  downloading label fonts…")
        archive = session.get(FONTS_ARCHIVE_URL, timeout=300)
        archive.raise_for_status()
        log(f"  saved    {extract_fonts(archive.content, fonts_dir)} font ranges")

    plugin = TILES_DIR / RTL_PLUGIN_FILE
    if plugin.exists() and not refresh:
        log(f"  cached   {plugin.name}")
    else:
        tarball = session.get(RTL_PLUGIN_URL, timeout=120)
        tarball.raise_for_status()
        extract_rtl_plugin(tarball.content, plugin)
        log(f"  saved    {plugin.name}")


def print_plan(session, countries: list[str], *, tiles: bool, tiles_only: bool, maxzoom: int) -> None:
    total = 0
    if not tiles_only:
        for path, codes in plan_groups(countries).items():
            urls = [GEONAMES_URL.format(code=code) for code in codes] + [GEOFABRIK_URL.format(path=path)]
            sizes = [remote_size(session, url) for url in urls]
            total += sum(size or 0 for size in sizes)
            log(f"{', '.join(codes):24} {_size(sum(size or 0 for size in sizes)):>10}  {path}")
        log(f"{'gazetteer downloads':24} {_size(total):>10}  -> {DOWNLOAD_DIR}")
    if tiles or tiles_only:
        log(f"basemap: region {REGION_BBOX} up to zoom {maxzoom} from the latest Protomaps build -> {TILES_DIR / TILES_FILE}")
        log(f"         about {BASEMAP_SIZES.get(maxzoom, 'an unmeasured size')} at zoom {maxzoom}, plus fonts and the Arabic plugin")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Download and install the news map's offline data.")
    parser.add_argument("--countries", help=f"Comma-separated ISO codes (default: all - {','.join(sorted(COUNTRIES))}).")
    parser.add_argument("--tiles", action="store_true", help="Also install the offline basemap, fonts and Arabic plugin.")
    parser.add_argument("--tiles-only", action="store_true", help="Only the basemap; skip the gazetteer.")
    parser.add_argument("--maxzoom", type=int, default=13, help="Basemap detail: 12 ≈ main roads (~650 MB), 13 (~1.3 GB, default), 14 ≈ every street (~2.5 GB).")
    parser.add_argument("--refresh", action="store_true", help="Download again even if cached.")
    parser.add_argument("--clean", action="store_true", help="Delete the gazetteer downloads after importing them.")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be downloaded, and stop.")
    args = parser.parse_args(argv)

    try:
        countries = parse_countries(args.countries)
    except ValueError as exc:
        parser.error(str(exc))
    if not 6 <= args.maxzoom <= 15:
        parser.error("--maxzoom must be between 6 and 15.")

    session = _session()
    if args.dry_run:
        print_plan(session, countries, tiles=args.tiles, tiles_only=args.tiles_only, maxzoom=args.maxzoom)
        return 0
    if not args.tiles_only:
        setup_gazetteer(session, countries, refresh=args.refresh, clean=args.clean)
    if args.tiles or args.tiles_only:
        setup_tiles(session, maxzoom=args.maxzoom, refresh=args.refresh)
    log("\nDone. Open the News map and use \"Locate articles\" for articles analyzed before this setup.")
    log("Attribution: GeoNames (CC BY 4.0), OpenStreetMap contributors (ODbL), Protomaps.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
