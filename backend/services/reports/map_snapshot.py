"""A static picture of the news map for the Export Summary PDF: the same
points GET /api/projects/{id}/map returns (services/geo/map_data.py), drawn
over the bundled Natural Earth country outlines and rasterized to a PNG the
PDF's Story layout embeds as an image.

Mirrors the dashboard's map (dashboard/src/lib/newsMap.js) so the two read
the same way: circle area tracks article count on the same square-root
scale, color is the dominant sentiment, a hollow ring is a place only
approximately located, counts sit inside the bigger circles, and the
busiest places get "<name> <count>" beside them where there is room. There
is no clustering - a snapshot can't be zoomed into - so every place keeps
its own circle: the view is fitted tightly to the points, and circles that
would still overlap are pushed apart with a line back to their place.

Offline like the rest of the app: the outlines are a copy of the
dashboard's own public/map/middle-east-countries.geojson (the backend image
only contains backend/), and nothing here touches the network or the
database. Text with any Arabic in it goes through page.insert_htmlbox -
MuPDF's Story engine, which shapes Arabic - never page.insert_text, which
doesn't (see pdf_renderer.py's module docstring); insert_text is only used
for counts, which are plain digits.
"""
from __future__ import annotations

from functools import lru_cache
import html
import json
import logging
import math
from pathlib import Path

import fitz

from services.competitors.country_names_ar import ARABIC_COUNTRY_NAMES

logger = logging.getLogger(__name__)

COUNTRY_OUTLINES_PATH = Path(__file__).resolve().parent.parent / "geo" / "data" / "middle-east-countries.geojson"

# The PDF's content width (A4 minus pdf_renderer's margins) at a 16:9-ish
# height, rendered at print resolution.
WIDTH_PT = 523
HEIGHT_PT = 300
RENDER_DPI = 200

# newsMap.js' circle radius stops ([sqrt(count), px]) scaled from screen
# pixels to this smaller printed map.
_RADIUS_STOPS = ((1, 7), (5, 14), (15, 26))
_RADIUS_SCALE = 0.35
# Same thresholds as newsMap.js, plus: a count only goes inside a circle
# big enough to hold it - the smaller ones say it in their name label.
COUNT_LABEL_MIN_ARTICLES = 3
COUNT_LABEL_MIN_RADIUS = 4.5
TOP_PLACE_LABELS = 8

# Each map is fitted to its own points, but never zoomed in further than
# this many degrees - a city and its surroundings - so a single point still
# has some coastline or border around it. Country
# names are left off below COUNTRY_LABEL_MIN_SPAN, where they'd mostly
# name the one country the whole picture is inside.
_MIN_SPAN_DEG = 0.5
_PADDING = 0.12
COUNTRY_LABEL_MIN_SPAN = 6.0

_SEA = (0.902, 0.933, 0.965)
_LAND = (0.973, 0.980, 0.988)
_BORDER = (0.796, 0.835, 0.882)
_MUTED = (0.392, 0.455, 0.545)

_LABEL_FONT_SIZE = 7.5
_LABEL_HEIGHT = 11
_LABEL_GAP = 3


def circle_radius(count) -> float:
    """newsMap.js' circleRadius(), scaled to the printed map."""
    root = math.sqrt(max(0.0, float(count or 0)))
    radius = _RADIUS_STOPS[-1][1]
    if root <= _RADIUS_STOPS[0][0]:
        radius = _RADIUS_STOPS[0][1]
    else:
        for (x0, y0), (x1, y1) in zip(_RADIUS_STOPS, _RADIUS_STOPS[1:]):
            if root <= x1:
                radius = y0 + (root - x0) / (x1 - x0) * (y1 - y0)
                break
    return radius * _RADIUS_SCALE


def _mercator_y(lat: float) -> float:
    lat = max(-85.0, min(85.0, lat))
    return math.degrees(math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)))


class _View:
    """Web Mercator (the dashboard map's projection) fitted to the points."""

    def __init__(self, points: list[dict]):
        xs = [float(point["lon"]) for point in points]
        ys = [_mercator_y(float(point["lat"])) for point in points]
        min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)
        span_x = max(max_x - min_x, _MIN_SPAN_DEG) * (1 + 2 * _PADDING)
        span_y = max(max_y - min_y, _MIN_SPAN_DEG) * (1 + 2 * _PADDING)
        # Grow the shorter side so the picture keeps the page's aspect.
        aspect = WIDTH_PT / HEIGHT_PT
        if span_x / span_y < aspect:
            span_x = span_y * aspect
        else:
            span_y = span_x / aspect
        self.center_x = (min_x + max_x) / 2
        self.center_y = (min_y + max_y) / 2
        self.span_x = span_x
        self.scale = WIDTH_PT / span_x
        self.west = self.center_x - span_x / 2
        self.east = self.center_x + span_x / 2
        self.north = self.center_y + span_y / 2
        self.south = self.center_y - span_y / 2

    def project(self, lon: float, lat: float) -> tuple[float, float]:
        return ((lon - self.west) * self.scale, (self.north - _mercator_y(lat)) * self.scale)

    def overlaps(self, bbox: tuple[float, float, float, float]) -> bool:
        west, south, east, north = bbox
        return not (east < self.west or west > self.east or _mercator_y(north) < self.south or _mercator_y(south) > self.north)


@lru_cache(maxsize=1)
def _country_outlines() -> tuple[dict, ...]:
    """[{iso, name, label: (lon, lat) | None, bbox, polygons: [[ring, ...], ...]}]."""
    try:
        data = json.loads(COUNTRY_OUTLINES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("Country outlines for the PDF map could not be read; drawing points only.", exc_info=True)
        return ()
    countries = []
    for feature in data.get("features") or []:
        geometry = feature.get("geometry") or {}
        if geometry.get("type") == "Polygon":
            polygons = [geometry.get("coordinates") or []]
        elif geometry.get("type") == "MultiPolygon":
            polygons = geometry.get("coordinates") or []
        else:
            continue
        coords = [point for polygon in polygons for ring in polygon for point in ring]
        if not coords:
            continue
        properties = feature.get("properties") or {}
        label_lon, label_lat = properties.get("label_lon"), properties.get("label_lat")
        countries.append({
            "iso": properties.get("iso"),
            "name": properties.get("name"),
            "label": (label_lon, label_lat) if isinstance(label_lon, (int, float)) and isinstance(label_lat, (int, float)) else None,
            "bbox": (min(p[0] for p in coords), min(p[1] for p in coords), max(p[0] for p in coords), max(p[1] for p in coords)),
            "polygons": polygons,
        })
    return tuple(countries)


def country_name(iso: str | None, locale: str = "en") -> str | None:
    """A country's display name for an ISO 3166-1 alpha-2 code: the Arabic
    name in the Arabic report, else the bundled outlines' English name, else
    the code itself. None for no code."""
    iso = str(iso or "").strip().upper()
    if not iso:
        return None
    if locale == "ar" and ARABIC_COUNTRY_NAMES.get(iso):
        return ARABIC_COUNTRY_NAMES[iso]
    return next((country["name"] for country in _country_outlines() if country["iso"] == iso and country["name"]), iso)


# The report's optional detailed maps split a country into areas: places
# chained together within this many kilometres of one another.
# mapSnapshots.js' AREA_RADIUS_KM has to agree, so the dashboard's pictures
# land on the same areas the PDF lists.
AREA_RADIUS_KM = 25.0
_EARTH_RADIUS_KM = 6371.0088


def _has_coordinates(point: dict) -> bool:
    return isinstance(point.get("lat"), (int, float)) and isinstance(point.get("lon"), (int, float))


def _distance_km(a: dict, b: dict) -> float:
    lat1, lon1, lat2, lon2 = (math.radians(float(value)) for value in (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * _EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(h)))


def _place_rank(point: dict) -> tuple:
    return (-int(point.get("article_count") or 0), str(point.get("place_key") or ""))


def area_groups(points: list[dict], radius_km: float = AREA_RADIUS_KM) -> list[list[dict]]:
    """One country's places split into areas: groups where each place is
    within `radius_km` of another in the group (single linkage, so the split
    doesn't depend on the points' order). Each area lists its busiest place
    first, and the busiest areas come first. A place without coordinates is
    an area of its own."""
    located = [point for point in points or [] if _has_coordinates(point)]
    parent = list(range(len(located)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for i in range(len(located)):
        for j in range(i + 1, len(located)):
            if _distance_km(located[i], located[j]) <= radius_km:
                parent[root(i)] = root(j)
    grouped: dict[int, list[dict]] = {}
    for index, point in enumerate(located):
        grouped.setdefault(root(index), []).append(point)
    areas = [sorted(group, key=_place_rank) for group in grouped.values()]
    areas += [[point] for point in points or [] if not _has_coordinates(point)]
    areas.sort(key=lambda area: (-sum(int(point.get("article_count") or 0) for point in area), _place_rank(area[0])))
    return areas


def area_key(region_key: str, area: list[dict]) -> str:
    """An area's picture key, the same in mapSnapshots.js: its country's
    region key and its busiest place."""
    return f"{region_key}~{area[0].get('place_key')}"


def _hex_rgb(color: str) -> tuple[float, float, float]:
    color = color.lstrip("#")
    return tuple(int(color[index:index + 2], 16) / 255 for index in (0, 2, 4))


def _label_html(text: str, *, rtl: bool = False, color: str = "#1e293b", bold: bool = True) -> str:
    # Centered in a box measured to the text's own width (_text_width), so
    # where the label sits never depends on text-align - which the Story
    # engine mirrors for Arabic content even inside a dir="ltr" box.
    weight = "bold" if bold else "normal"
    return (
        f'<div style="text-align:center;font-family:sans-serif;font-size:{_LABEL_FONT_SIZE}px;'
        f'font-weight:{weight};color:{color};line-height:{_LABEL_HEIGHT}px">'
        f'<span dir="{"rtl" if rtl else "auto"}">{html.escape(text)}</span></div>'
    )


@lru_cache(maxsize=512)
def _text_width(text: str, rtl: bool = False, bold: bool = True) -> float:
    """The width a label actually lays out at - measured by laying it out
    on a scratch page with the same engine, since Arabic goes through a
    fallback font no metrics table here knows. Plus the label's padding."""
    doc = fitz.open()
    try:
        page = doc.new_page(width=2000, height=50)
        page.insert_htmlbox(fitz.Rect(0, 0, 2000, 50), _label_html(text, rtl=rtl, bold=bold))
        spans = [
            span["bbox"] for block in page.get_text("dict")["blocks"]
            for line in block.get("lines", []) for span in line["spans"]
        ]
        width = (max(box[2] for box in spans) - min(box[0] for box in spans)) if spans else len(text) * _LABEL_FONT_SIZE * 0.55
    finally:
        doc.close()
    return width + 6


def _overlaps(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def plan_labels(items: list[dict], *, rtl: bool = False, top_places: int = TOP_PLACE_LABELS) -> dict:
    """newsMap.js' planOverlays(), over `{key, count, name, x, y}` points
    in map coordinates: which points get a name beside them and on which
    side, and which show their count inside the circle instead. Returns
    {"names": [{key, text, box, side}], "counts": [key, ...], "obstacles": [box, ...]}."""
    circles = [
        (item["key"], (item["x"] - circle_radius(item["count"]), item["y"] - circle_radius(item["count"]),
                       item["x"] + circle_radius(item["count"]), item["y"] + circle_radius(item["count"])))
        for item in items
    ]
    ranked = sorted((item for item in items if item.get("name")), key=lambda item: (-item["count"], str(item["name"])))
    names, boxes = [], []
    for item in ranked:
        if len(names) >= top_places:
            break
        text = f"{item['name']} {item['count']}"
        width = _text_width(text, rtl)
        radius = circle_radius(item["count"])
        for side in (("left", "right") if rtl else ("right", "left")):
            start = item["x"] + radius + _LABEL_GAP if side == "right" else item["x"] - radius - _LABEL_GAP - width
            box = (start, item["y"] - _LABEL_HEIGHT / 2, start + width, item["y"] + _LABEL_HEIGHT / 2)
            if box[0] < 0 or box[2] > WIDTH_PT or box[1] < 0 or box[3] > HEIGHT_PT:
                continue
            if any(key != item["key"] and _overlaps(box, circle) for key, circle in circles) or any(_overlaps(box, other) for other in boxes):
                continue
            names.append({"key": item["key"], "text": text, "box": box, "side": side})
            boxes.append(box)
            break
    named = {entry["key"] for entry in names}
    counts = [
        item["key"] for item in items
        if item["key"] not in named and item["count"] >= COUNT_LABEL_MIN_ARTICLES
        and circle_radius(item["count"]) >= COUNT_LABEL_MIN_RADIUS
    ]
    return {"names": names, "counts": counts, "obstacles": [circle for _, circle in circles] + boxes}


def _draw_label(page, box, text: str, *, rtl: bool = False, color: str = "#1e293b",
                bold: bool = True, background: bool = True) -> None:
    rect = fitz.Rect(box)
    if background:
        shape = page.new_shape()
        shape.draw_rect(rect)
        shape.finish(fill=(1, 1, 1), color=None, fill_opacity=0.85)
        shape.commit()
    # Inside the box's padding, with a point to spare each side so a
    # rounding difference can't wrap the label onto a second, clipped line.
    page.insert_htmlbox(rect + (2, 0, -2, 0), _label_html(text, rtl=rtl, color=color, bold=bold))


_SENTIMENTS = ("positive", "negative", "neutral", "mixed")
# spread_overlapping(): white space kept between two circles, and how many
# relaxation passes it gets to find room for everything.
_SPREAD_GAP = 1.5
_SPREAD_ITERATIONS = 300


def spread_overlapping(points: list[dict], view) -> list[dict]:
    """The points as drawn, one circle per place: a snapshot can't be zoomed
    into, so circles that would overlap (Hadda next to Sanaa) are pushed
    apart until each stands on its own, and the drawing links a moved circle
    back to its true location (`anchor_x`/`anchor_y`) with a thin line.
    Bigger circles move less than smaller ones, and every circle stays inside
    the picture. Returns [{key, name, count, x, y, anchor_x, anchor_y,
    approximate, dominant_sentiment}], biggest first."""
    items = []
    for point in sorted(points, key=lambda point: (-int(point.get("article_count") or 0), str(point.get("place_key")))):
        x, y = view.project(float(point["lon"]), float(point["lat"]))
        sentiment = point.get("sentiment") or {}
        dominant = point.get("dominant_sentiment")
        if any(int(sentiment.get(key) or 0) for key in _SENTIMENTS):
            # Ties go to the earlier bucket, as in map_data.build_map().
            dominant = max(_SENTIMENTS, key=lambda name: (int(sentiment.get(name) or 0), -_SENTIMENTS.index(name)))
        items.append({
            "key": point.get("place_key"), "name": point.get("name") or point.get("label"),
            "count": int(point.get("article_count") or 0), "x": x, "y": y, "anchor_x": x, "anchor_y": y,
            "approximate": bool(point.get("approximate")),
            "dominant_sentiment": dominant if dominant in _SENTIMENTS else None,
        })

    radii = [circle_radius(item["count"]) for item in items]
    for _ in range(_SPREAD_ITERATIONS):
        moved = False
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i], items[j]
                dx, dy = b["x"] - a["x"], b["y"] - a["y"]
                distance = math.hypot(dx, dy)
                needed = radii[i] + radii[j] + _SPREAD_GAP
                if distance >= needed:
                    continue
                if distance < 1e-6:
                    # Same spot: separate along a fixed, per-pair angle so
                    # the result doesn't depend on floating-point noise.
                    angle = (j * 2.399963) % (2 * math.pi)
                    dx, dy, distance = math.cos(angle), math.sin(angle), 1.0
                push = needed - distance
                # Each moves in inverse proportion to its size.
                share_a = radii[j] / (radii[i] + radii[j])
                a["x"] -= dx / distance * push * share_a
                a["y"] -= dy / distance * push * share_a
                b["x"] += dx / distance * push * (1 - share_a)
                b["y"] += dy / distance * push * (1 - share_a)
                moved = True
        for item, radius in zip(items, radii):
            item["x"] = min(max(item["x"], radius + 1), WIDTH_PT - radius - 1)
            item["y"] = min(max(item["y"], radius + 1), HEIGHT_PT - radius - 1)
        if not moved:
            break
    return items


def prepare_map_image(png: bytes) -> bytes:
    """A picture drawn elsewhere (the dashboard's own map renderer,
    lib/mapSnapshots.js), made ready for the PDF: alpha flattened and its
    resolution set so it prints WIDTH_PT wide, like render_map_png()'s own -
    Story sizes an image from its pixel count and dpi, and a browser canvas
    PNG carries no dpi at all. Raises on anything that isn't a decodable
    image."""
    pix = fitz.Pixmap(png)
    if pix.alpha:
        pix = fitz.Pixmap(pix, 0)
    dpi = max(1, round(pix.width * 72 / WIDTH_PT))
    pix.set_dpi(dpi, dpi)
    return pix.tobytes("png")


def render_map_png(points: list[dict], *, sentiment_colors: dict[str, str], locale: str = "en") -> bytes | None:
    """The map as PNG bytes, or None when no point has coordinates."""
    points = [
        point for point in points or []
        if isinstance(point.get("lat"), (int, float)) and isinstance(point.get("lon"), (int, float))
    ]
    if not points:
        return None
    rtl = locale == "ar"
    view = _View(points)
    doc = fitz.open()
    try:
        page = doc.new_page(width=WIDTH_PT, height=HEIGHT_PT)

        shape = page.new_shape()
        shape.draw_rect(page.rect)
        shape.finish(fill=_SEA, color=None)
        for country in _country_outlines():
            if not view.overlaps(country["bbox"]):
                continue
            for polygon in country["polygons"]:
                for ring in polygon[:1]:  # outer ring; the outlines carry no holes worth drawing
                    if len(ring) >= 3:
                        shape.draw_polyline([view.project(lon, lat) for lon, lat in ring])
                shape.finish(fill=_LAND, color=_BORDER, width=0.6, closePath=True)
        shape.commit()

        items = [
            {**item, "color": _hex_rgb(sentiment_colors.get(item["dominant_sentiment"] or "neutral", "#757575"))}
            for item in spread_overlapping(points, view)
        ]
        # No place names beside the circles: the table under the picture
        # lists every place (mapSnapshots.js draws them the same way).
        plan = plan_labels(items, rtl=rtl, top_places=0)

        if view.span_x >= COUNTRY_LABEL_MIN_SPAN:
            for country in _country_outlines():
                if not country["label"] or not country["iso"]:
                    continue
                name = ARABIC_COUNTRY_NAMES.get(country["iso"]) if rtl else country["name"]
                if not name:
                    continue
                x, y = view.project(*country["label"])
                width = _text_width(name, rtl, False)
                box = (x - width / 2, y - _LABEL_HEIGHT / 2, x + width / 2, y + _LABEL_HEIGHT / 2)
                if box[0] < 0 or box[2] > WIDTH_PT or box[1] < 0 or box[3] > HEIGHT_PT:
                    continue
                if any(_overlaps(box, obstacle) for obstacle in plan["obstacles"]):
                    continue
                _draw_label(page, box, name, rtl=rtl, color="#94a3b8", bold=False, background=False)

        # A circle pushed off its place points back to it: a line from the
        # circle's center (hidden under the circle) to a dot on the place.
        shape = page.new_shape()
        for item in items:
            if math.hypot(item["x"] - item["anchor_x"], item["y"] - item["anchor_y"]) < 0.5:
                continue
            shape.draw_line((item["anchor_x"], item["anchor_y"]), (item["x"], item["y"]))
            shape.finish(color=_MUTED, width=0.6)
            shape.draw_circle((item["anchor_x"], item["anchor_y"]), 1.3)
            shape.finish(fill=_MUTED, color=None)
        shape.commit()

        # Biggest first; spread_overlapping() already keeps them apart.
        shape = page.new_shape()
        for item in sorted(items, key=lambda item: -item["count"]):
            radius = circle_radius(item["count"])
            shape.draw_circle((item["x"], item["y"]), radius)
            if item["approximate"]:
                shape.finish(fill=(1, 1, 1), color=item["color"], width=1.2)
            else:
                # Opaque, so the leader lines underneath don't show through.
                shape.finish(fill=item["color"], color=(1, 1, 1), width=0.8)
        shape.commit()

        by_key = {item["key"]: item for item in items}
        for key in plan["counts"]:
            item = by_key[key]
            text = str(item["count"])
            size = 6 if item["count"] < 100 else 5
            width = fitz.get_text_length(text, fontname="hebo", fontsize=size)
            page.insert_text(
                (item["x"] - width / 2, item["y"] + size * 0.36), text, fontname="hebo", fontsize=size,
                color=item["color"] if item["approximate"] else (1, 1, 1),
            )
        for entry in plan["names"]:
            _draw_label(page, entry["box"], entry["text"], rtl=rtl)

        page.insert_text((WIDTH_PT - 62, HEIGHT_PT - 4), "Natural Earth", fontname="helv", fontsize=5.5, color=_MUTED)
        return page.get_pixmap(dpi=RENDER_DPI).tobytes("png")
    finally:
        doc.close()
