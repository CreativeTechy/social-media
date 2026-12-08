/**
 * The report's news map pictures, drawn by the same MapLibre style the
 * /map page uses - Protomaps tiles with their colors and place names (or
 * the Natural Earth outlines when no tiles are installed), the same circle
 * paint, and the same count / place-name / country-name labels - so the PDF
 * shows exactly what the map page does. One picture per country with
 * located articles, keyed like the backend groups the report's per-country
 * article tables (pdf_renderer.map_regions()): the ISO country code, or
 * "other" for places with none - and, for an export with detailed maps,
 * one per area of nearby places in a country ("YE~geonames:71137"). The
 * PDF falls back to its own drawing (services/reports/map_snapshot.py) for
 * any picture missing here.
 *
 * Unlike the map page there is no clustering: a printed map can't be
 * zoomed into, so every place keeps its own circle - circles that would
 * overlap are pushed apart (spreadCircles) with a thin line back to their
 * real location, the same rule the backend's fallback drawing follows.
 *
 * The map's own labels are DOM on the page (see newsMap.js); here they are
 * painted onto the captured canvas with the same layout functions and
 * styles, since a DOM marker isn't part of the WebGL canvas.
 */
import * as maplibregl from 'maplibre-gl';
import { getProjectMap } from '../api/mapApi.js';
import { formatNumber } from './i18nFormat.js';
import { ensureMapGlobals } from './maplibreSetup.js';
import {
  CITY_DOT_LAYER, CITY_SYMBOL_LAYER, COUNTRY_OUTLINES_URL, LABELED_COUNTRIES, LAYER_IDS, MIDDLE_EAST_BOUNDS, POINTS_SOURCE, buildBaseStyle, circleRadius,
  countryLabel, detectBasemap, planCountryLabels, planOverlays, pointLayers, pointsBounds, pointsToGeoJSON,
} from './newsMap.js';

// CSS pixels, at the PDF picture's aspect (map_snapshot.WIDTH_PT x
// HEIGHT_PT, 523 x 300) and 1.5x its size, so the map page's 12px labels
// print at about 8pt; PIXEL_RATIO 2 puts the picture at ~215 dpi.
export const SNAPSHOT_WIDTH = 785;
export const SNAPSHOT_HEIGHT = 450;
const PIXEL_RATIO = 2;
// Room around the points for their circles and names, and how far in a
// single place or a tight group may be zoomed (a city's streets).
const FIT_PADDING = 70;
const FIT_MAX_ZOOM = 12;
const SPREAD_GAP = 2;
// The /map page's circles are sized to be clicked; on paper they would
// cover the towns around them, so the report draws them at half size, with
// a count inside only where the circle can hold one.
export const RADIUS_SCALE = 0.5;
const MIN_COUNT_RADIUS = 7;
// An invisible icon over each circle (see addCircleBlockers()), scaled to
// the circle's size plus its ring.
const BLOCKER_IMAGE = 'snapshot-circle-blocker';
const BLOCKER_RING = 1.5;
// How far a town name steps aside from a circle on its town, in its own
// font size - so the bigger names of bigger cities step further.
const CITY_NAME_OFFSET_EM = 0.8;
const SPREAD_ITERATIONS = 300;
// How long one map may take to load its tiles before it is given up on
// (that country then gets the backend's own drawing).
const IDLE_TIMEOUT_MS = 20000;

const LEADERS_SOURCE = 'snapshot-leaders';
const FONT_STACK = getComputedFontStack();
const TEXT_DARK = '#0f172a';
const TEXT_LIGHT = '#475569';

function getComputedFontStack() {
  try {
    const value = getComputedStyle(document.documentElement).getPropertyValue('--font-sans').trim();
    return value || 'system-ui, sans-serif';
  } catch {
    return 'system-ui, sans-serif';
  }
}

/** The region a map point belongs to - pdf_renderer.map_regions()' key. */
export function regionKey(point) {
  return String(point?.country_code || '').trim().toUpperCase() || 'other';
}

/** Points grouped by regionKey(), each group in its original order. */
export function groupByRegion(points = []) {
  const groups = new Map();
  points.forEach((point) => {
    const key = regionKey(point);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(point);
  });
  return groups;
}

// A detailed export's areas: places chained together within this many
// kilometres of one another - map_snapshot.py's AREA_RADIUS_KM, which has
// to agree so these pictures land on the areas the PDF lists.
export const AREA_RADIUS_KM = 25;
const EARTH_RADIUS_KM = 6371.0088;
// Pictures one export sends at most (countries first, then the busiest
// areas); the PDF draws its own for any area past this.
const MAX_SNAPSHOTS = 40;

const hasCoordinates = (point) => typeof point.lat === 'number' && typeof point.lon === 'number';
const articleCount = (point) => Number(point.article_count) || 0;

function distanceKm(a, b) {
  const rad = (value) => (Number(value) * Math.PI) / 180;
  const h = Math.sin((rad(b.lat) - rad(a.lat)) / 2) ** 2
    + Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.sin((rad(b.lon) - rad(a.lon)) / 2) ** 2;
  return 2 * EARTH_RADIUS_KM * Math.asin(Math.min(1, Math.sqrt(h)));
}

// Busiest first, then by place key - map_snapshot._place_rank().
function comparePlaces(a, b) {
  const byCount = articleCount(b) - articleCount(a);
  if (byCount) return byCount;
  const keyA = String(a.place_key ?? '');
  const keyB = String(b.place_key ?? '');
  return keyA < keyB ? -1 : keyA > keyB ? 1 : 0;
}

/**
 * One country's places split into areas - map_snapshot.area_groups():
 * groups where each place is within `radiusKm` of another in the group, so
 * the split doesn't depend on the points' order. Each area lists its
 * busiest place first, busiest areas first; a place without coordinates is
 * an area of its own.
 */
export function areaGroups(points = [], radiusKm = AREA_RADIUS_KM) {
  const located = points.filter(hasCoordinates);
  const parent = located.map((_, index) => index);
  const root = (index) => {
    let current = index;
    while (parent[current] !== current) {
      parent[current] = parent[parent[current]];
      current = parent[current];
    }
    return current;
  };
  for (let i = 0; i < located.length; i += 1) {
    for (let j = i + 1; j < located.length; j += 1) {
      if (distanceKm(located[i], located[j]) <= radiusKm) parent[root(i)] = root(j);
    }
  }
  const grouped = new Map();
  located.forEach((point, index) => {
    const key = root(index);
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key).push(point);
  });
  const areas = [...grouped.values()].map((group) => [...group].sort(comparePlaces));
  points.filter((point) => !hasCoordinates(point)).forEach((point) => areas.push([point]));
  const total = (area) => area.reduce((sum, point) => sum + articleCount(point), 0);
  return areas.sort((a, b) => (total(b) - total(a)) || comparePlaces(a[0], b[0]));
}

/** An area's picture key - map_snapshot.area_key(). */
export function areaKey(region, area) {
  return `${region}~${area[0].place_key}`;
}

/**
 * Pushes overlapping circles apart, in place - map_snapshot.py's
 * spread_overlapping() in screen pixels. `items` are `{ count, x, y }`; a
 * bigger circle moves less than a smaller one, and every circle stays
 * inside `width` x `height`. Returns the items.
 */
export function spreadCircles(items, { width = SNAPSHOT_WIDTH, height = SNAPSHOT_HEIGHT, gap = SPREAD_GAP } = {}) {
  const radii = items.map((item) => circleRadius(item.count, RADIUS_SCALE));
  for (let pass = 0; pass < SPREAD_ITERATIONS; pass += 1) {
    let moved = false;
    for (let i = 0; i < items.length; i += 1) {
      for (let j = i + 1; j < items.length; j += 1) {
        const a = items[i];
        const b = items[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let distance = Math.hypot(dx, dy);
        const needed = radii[i] + radii[j] + gap;
        if (distance >= needed) continue;
        if (distance < 1e-6) {
          // Same spot: a fixed per-pair angle, so the result is stable.
          const angle = (j * 2.399963) % (2 * Math.PI);
          dx = Math.cos(angle);
          dy = Math.sin(angle);
          distance = 1;
        }
        const push = needed - distance;
        const shareA = radii[j] / (radii[i] + radii[j]);
        a.x -= (dx / distance) * push * shareA;
        a.y -= (dy / distance) * push * shareA;
        b.x += (dx / distance) * push * (1 - shareA);
        b.y += (dy / distance) * push * (1 - shareA);
        moved = true;
      }
    }
    items.forEach((item, index) => {
      item.x = Math.min(Math.max(item.x, radii[index] + 1), width - radii[index] - 1);
      item.y = Math.min(Math.max(item.y, radii[index] + 1), height - radii[index] - 1);
    });
    if (!moved) break;
  }
  return items;
}

function waitFor(map, event) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`Map did not reach "${event}" in time`)), IDLE_TIMEOUT_MS);
    map.once(event, () => {
      clearTimeout(timer);
      resolve();
    });
    if (event === 'idle') map.triggerRepaint();
  });
}

async function loadCountryLabels(locale) {
  try {
    const response = await fetch(COUNTRY_OUTLINES_URL);
    if (!response.ok) return [];
    const data = await response.json();
    return (data.features || []).flatMap((feature) => {
      const { iso, label_lon: lon, label_lat: lat } = feature.properties || {};
      if (!LABELED_COUNTRIES.has(iso) || !Number.isFinite(lon) || !Number.isFinite(lat)) return [];
      return [{ key: iso, text: countryLabel(iso, locale), lngLat: [lon, lat] }];
    });
  } catch {
    return [];
  }
}

/** NewsMap.css' .news-map-country-label, painted. */
function paintCountryLabel(ctx, label, state, rtl) {
  if (state === 'hidden') return;
  ctx.save();
  ctx.globalAlpha = state === 'faded' ? 0.2 : 1;
  ctx.font = `600 11.5px ${FONT_STACK}`;
  ctx.direction = rtl ? 'rtl' : 'ltr';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.lineJoin = 'round';
  ctx.strokeStyle = '#ffffff';
  ctx.lineWidth = 3;
  ctx.strokeText(label.text, label.x, label.y);
  ctx.fillStyle = '#94a3b8';
  ctx.fillText(label.text, label.x, label.y);
  ctx.restore();
}

/** NewsMap.css' .news-map-count, painted - smaller, for the half-size circles. */
function paintCount(ctx, entry, approximate, text) {
  ctx.save();
  ctx.font = `700 ${text.length > 2 ? 8.5 : 10}px ${FONT_STACK}`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  if (approximate) {
    ctx.fillStyle = TEXT_DARK;
  } else {
    ctx.fillStyle = '#ffffff';
    ctx.shadowColor = 'rgba(15, 23, 42, 0.55)';
    ctx.shadowBlur = 2;
  }
  ctx.fillText(text, entry.x, entry.y + 0.5);
  ctx.restore();
}

function paintAttribution(ctx, text) {
  ctx.save();
  ctx.font = `400 9px ${FONT_STACK}`;
  ctx.textAlign = 'right';
  ctx.textBaseline = 'bottom';
  const width = ctx.measureText(text).width;
  ctx.fillStyle = 'rgba(255, 255, 255, 0.7)';
  ctx.fillRect(SNAPSHOT_WIDTH - width - 8, SNAPSHOT_HEIGHT - 14, width + 8, 14);
  ctx.fillStyle = TEXT_LIGHT;
  ctx.direction = 'ltr';
  ctx.fillText(text, SNAPSHOT_WIDTH - 4, SNAPSHOT_HEIGHT - 2);
  ctx.restore();
}

/**
 * An invisible, always-placed icon the size of each news circle. MapLibre
 * places symbols top layer first, so the basemap's town names (which try
 * several anchors around their town) then settle beside a circle rather
 * than under it, or drop out where there is no room.
 */
function addCircleBlockers(map, radius) {
  map.addImage(BLOCKER_IMAGE, { width: 1, height: 1, data: new Uint8Array(4) });
  map.addLayer({
    id: 'snapshot-circle-blockers',
    type: 'symbol',
    source: POINTS_SOURCE,
    layout: {
      'icon-image': BLOCKER_IMAGE,
      'icon-size': ['*', 2, ['+', radius, BLOCKER_RING]],
      'icon-allow-overlap': true,
      'icon-ignore-placement': false,
    },
  });
}

/** One country's picture on an already-loaded snapshot map, as base64 PNG. */
async function captureRegion(map, regionPoints, { locale, countryLabels, attribution }) {
  const rtl = locale === 'ar';
  const formatCount = (value) => formatNumber(value, locale, { notation: 'compact' });
  const valid = regionPoints.filter((point) => Number.isFinite(Number(point.lat)) && Number.isFinite(Number(point.lon)));
  if (!valid.length) return null;

  map.fitBounds(pointsBounds(valid), { padding: FIT_PADDING, maxZoom: FIT_MAX_ZOOM, duration: 0 });
  const items = spreadCircles(valid.map((point) => {
    const { x, y } = map.project([Number(point.lon), Number(point.lat)]);
    return {
      point, key: point.place_key, cluster: false, x, y, anchorX: x, anchorY: y,
      count: Number(point.article_count) || 0, name: point.name || point.label, approximate: Boolean(point.approximate),
    };
  }));

  // The circles go where spreadCircles() put them; a moved one gets a line
  // back to a dot on its real location.
  const placed = items.map((item) => {
    const lngLat = map.unproject([item.x, item.y]);
    return { ...item.point, lon: lngLat.lng, lat: lngLat.lat };
  });
  const leaders = items
    .filter((item) => Math.hypot(item.x - item.anchorX, item.y - item.anchorY) >= 0.5)
    .flatMap((item) => {
      const from = map.unproject([item.anchorX, item.anchorY]).toArray();
      const to = map.unproject([item.x, item.y]).toArray();
      return [
        { type: 'Feature', geometry: { type: 'LineString', coordinates: [from, to] }, properties: {} },
        { type: 'Feature', geometry: { type: 'Point', coordinates: from }, properties: {} },
      ];
    });
  map.getSource(POINTS_SOURCE).setData(pointsToGeoJSON(placed));
  map.getSource(LEADERS_SOURCE).setData({ type: 'FeatureCollection', features: leaders });
  // No place names beside the circles - the table under the picture lists
  // every place; the basemap's own town names give the circles their bearings.
  const plan = planOverlays(items, {
    topPlaces: 0, formatCount, radiusScale: RADIUS_SCALE, minCountRadius: MIN_COUNT_RADIUS,
  });
  await waitFor(map, 'idle');

  const canvas = document.createElement('canvas');
  canvas.width = SNAPSHOT_WIDTH * PIXEL_RATIO;
  canvas.height = SNAPSHOT_HEIGHT * PIXEL_RATIO;
  const ctx = canvas.getContext('2d');
  ctx.drawImage(map.getCanvas(), 0, 0, canvas.width, canvas.height);
  ctx.scale(PIXEL_RATIO, PIXEL_RATIO);

  const states = planCountryLabels(
    countryLabels.map((label) => ({ ...label, ...map.project(label.lngLat) })),
    { zoom: map.getZoom(), obstacles: plan.obstacles },
  );
  countryLabels.forEach((label, index) => {
    const { x, y } = map.project(label.lngLat);
    if (x < 0 || y < 0 || x > SNAPSHOT_WIDTH || y > SNAPSHOT_HEIGHT) return;
    paintCountryLabel(ctx, { ...label, x, y }, states[index].state, rtl);
  });
  const byKey = new Map(items.map((item) => [item.key, item]));
  plan.counts.forEach((entry) => paintCount(ctx, entry, byKey.get(entry.key)?.approximate, formatCount(entry.count)));
  paintAttribution(ctx, attribution);

  return canvas.toDataURL('image/png').replace(/^data:image\/png;base64,/, '');
}

/**
 * The PDF's map pictures for one export scope: `{ <region key>: <base64
 * PNG> }`. `params` are the export's own scope (`period` or `run_id`), so
 * the points are the ones the backend lists under each picture. `detailed`
 * adds a closer picture per area of a country spread over more than one
 * (areaGroups(), keyed by areaKey()), up to MAX_SNAPSHOTS pictures in all.
 * Never throws - a country or area it couldn't draw is just left out.
 */
export async function captureMapSnapshots(projectId, params, { locale = 'en', signal, detailed = false } = {}) {
  // The locale names the places ("صنعاء", not "Sanaa") - the backend picks
  // each place's Arabic name from the gazetteer.
  const data = await getProjectMap(projectId, { ...params, locale }, signal);
  if (!data?.gazetteer_ready || !data.points?.length) return {};
  const basemap = await detectBasemap({ signal });
  ensureMapGlobals(basemap);

  const container = document.createElement('div');
  Object.assign(container.style, {
    position: 'fixed', left: '-10000px', top: '0', width: `${SNAPSHOT_WIDTH}px`, height: `${SNAPSHOT_HEIGHT}px`,
  });
  container.dir = 'ltr';
  document.body.appendChild(container);
  const map = new maplibregl.Map({
    container,
    style: buildBaseStyle(basemap, { locale }),
    bounds: MIDDLE_EAST_BOUNDS,
    interactive: false,
    attributionControl: false,
    fadeDuration: 0,
    pixelRatio: PIXEL_RATIO,
    canvasContextAttributes: { preserveDrawingBuffer: true },
  });
  const images = {};
  try {
    await waitFor(map, 'load');
    map.addSource(LEADERS_SOURCE, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
    map.addLayer({
      id: 'snapshot-leader-lines', type: 'line', source: LEADERS_SOURCE, filter: ['==', ['geometry-type'], 'LineString'],
      paint: { 'line-color': TEXT_LIGHT, 'line-width': 1 },
    });
    map.addLayer({
      id: 'snapshot-leader-dots', type: 'circle', source: LEADERS_SOURCE, filter: ['==', ['geometry-type'], 'Point'],
      paint: { 'circle-color': TEXT_LIGHT, 'circle-radius': 1.75 },
    });
    map.addSource(POINTS_SOURCE, { type: 'geojson', data: pointsToGeoJSON([]) });
    const pointsLayer = pointLayers('points', { radiusScale: RADIUS_SCALE }).find((layer) => layer.id === LAYER_IDS.points);
    // Opaque, so the leader lines under a moved circle don't show through;
    // thinner rings to suit the smaller circles.
    map.addLayer({
      ...pointsLayer,
      paint: {
        ...pointsLayer.paint,
        'circle-opacity': 1,
        'circle-stroke-width': ['case', ['get', 'approximate'], 2, 1.25],
      },
    });
    addCircleBlockers(map, pointsLayer.paint['circle-radius']);
    // The town names keep their text but not their dot: on paper the dot
    // reads as one more news point. With no dot, a name sits centered on its
    // town; under a circle it moves just clear of the circle instead.
    if (map.getLayer(CITY_DOT_LAYER)) map.setLayoutProperty(CITY_DOT_LAYER, 'visibility', 'none');
    if (map.getLayer(CITY_SYMBOL_LAYER)) {
      map.setLayoutProperty(CITY_SYMBOL_LAYER, 'text-variable-anchor', ['center', 'top', 'bottom', 'left', 'right']);
      map.setLayoutProperty(CITY_SYMBOL_LAYER, 'text-radial-offset', CITY_NAME_OFFSET_EM);
    }

    const countryLabels = await loadCountryLabels(locale);
    const attribution = basemap.kind === 'pmtiles' ? '© OpenStreetMap contributors, Protomaps' : 'Natural Earth';
    // Every country first, so a long list of areas can't crowd one out.
    const regions = [...groupByRegion(data.points)];
    const pictures = [...regions];
    if (detailed) {
      regions.forEach(([key, regionPoints]) => {
        const areas = areaGroups(regionPoints);
        if (areas.length > 1) areas.forEach((area) => pictures.push([areaKey(key, area), area]));
      });
    }
    for (const [key, picturePoints] of pictures.slice(0, MAX_SNAPSHOTS)) {
      if (signal?.aborted) break;
      try {
        const image = await captureRegion(map, picturePoints, { locale, countryLabels, attribution });
        if (image) images[key] = image;
      } catch (error) {
        console.warn(`Could not draw the ${key} map for the report; the PDF draws its own.`, error);
      }
    }
  } finally {
    map.remove();
    container.remove();
  }
  return images;
}
