/**
 * The news map's pure parts - basemap detection, the MapLibre style, the
 * points' GeoJSON and layer definitions - kept out of the component so they
 * can be tested without WebGL.
 *
 * Offline by design, like the rest of the app (CLAUDE.md): the basemap is
 * either an operator-installed Protomaps .pmtiles extract served from
 * /map-tiles/ (nginx in the compose stack, vite.config.js's dev middleware locally), or
 * - with nothing installed - the bundled Natural Earth country outlines in
 * public/map/. Nothing is ever fetched from a tile CDN.
 *
 * Point labels are deliberately HTML (tooltips, the side panel), never
 * MapLibre symbol layers: those need glyph files and, for Arabic, the RTL
 * text plugin, while the browser already shapes Arabic in the DOM.
 */
import { layers as protomapsLayers, namedFlavor } from '@protomaps/basemaps';

// One palette with the dashboard's sentiment charts (DashboardOverview.jsx),
// so a negative point is the same red as a negative slice.
export const SENTIMENT_COLORS = { positive: '#16a34a', neutral: '#64748b', negative: '#e11d48', mixed: '#f59e0b' };
export const SENTIMENT_KEYS = ['positive', 'negative', 'neutral', 'mixed'];

// Density is magnitude, not sentiment: one hue, light to dark.
export const HEAT_RAMP = ['rgba(37,99,235,0)', '#bfdbfe', '#60a5fa', '#2563eb', '#1e3a8a'];

export const MAP_TILES_URL = import.meta.env?.VITE_MAP_TILES_URL || '/map-tiles/middle-east.pmtiles';
export const MAP_GLYPHS_URL = import.meta.env?.VITE_MAP_GLYPHS_URL || '/map-tiles/fonts/{fontstack}/{range}.pbf';
export const MAP_RTL_PLUGIN_URL = import.meta.env?.VITE_MAP_RTL_PLUGIN_URL || '/map-tiles/mapbox-gl-rtl-text.js';
export const COUNTRY_OUTLINES_URL = '/map/middle-east-countries.geojson';

// [[west, south], [east, north]] - where the map opens before any point loads.
export const MIDDLE_EAST_BOUNDS = [[24, 10], [64, 42]];

// Countries whose names the outline basemap writes on the map; the
// neighbors are drawn for context but left unlabeled.
export const LABELED_COUNTRIES = new Set([
  'YE', 'SA', 'AE', 'OM', 'QA', 'BH', 'KW', 'IQ', 'SY', 'LB', 'JO', 'PS', 'IL', 'EG', 'IR', 'TR',
]);

// The Protomaps style's country-name layer, replaced by DOM labels.
export const COUNTRY_SYMBOL_LAYER = 'places_country';
// Its city/town-name layer. Protomaps marks each town with a sprite icon;
// this offline setup ships no sprite, so the icon becomes a circle layer.
export const CITY_SYMBOL_LAYER = 'places_locality';
export const CITY_DOT_LAYER = 'places_locality_dot';
// Protomaps stops drawing the town icon, and centers the name, from z8.
const CITY_DOT_MAX_ZOOM = 8;

function withoutIcon(layer) {
  const layout = Object.fromEntries(Object.entries(layer.layout).filter(([key]) => !key.startsWith('icon-')));
  return { ...layer, layout };
}

function cityDotLayer(cityLayer) {
  return {
    id: CITY_DOT_LAYER,
    type: 'circle',
    source: cityLayer.source,
    'source-layer': cityLayer['source-layer'],
    filter: cityLayer.filter,
    maxzoom: CITY_DOT_MAX_ZOOM,
    paint: {
      'circle-radius': ['case', ['==', ['get', 'capital'], 'yes'], 3, 2.2],
      'circle-color': cityLayer.paint?.['text-color'] || '#5c5c5c',
      'circle-stroke-color': '#ffffff',
      'circle-stroke-width': 1,
    },
  };
}

const PMTILES_MAGIC = 'PMTiles';

async function probe(url, { range = false, signal } = {}) {
  try {
    const response = await fetch(url, {
      method: 'GET',
      headers: range ? { Range: 'bytes=0-6' } : undefined,
      credentials: 'same-origin',
      signal,
    });
    if (!response.ok) return null;
    return response;
  } catch {
    return null;
  }
}

/**
 * What basemap is installed: `{ kind: 'pmtiles', url, glyphs, rtlPlugin }`
 * when a real .pmtiles archive answers at MAP_TILES_URL (checked by its magic
 * bytes, so an SPA fallback page served for a missing file doesn't count),
 * otherwise `{ kind: 'outline' }`.
 */
export async function detectBasemap({ signal } = {}) {
  const response = await probe(MAP_TILES_URL, { range: true, signal });
  if (!response) return { kind: 'outline' };
  let magic;
  try {
    magic = new TextDecoder().decode((await response.arrayBuffer()).slice(0, 7));
  } catch {
    return { kind: 'outline' };
  }
  if (magic !== PMTILES_MAGIC) return { kind: 'outline' };
  const glyphProbe = MAP_GLYPHS_URL.replace('{fontstack}', 'Noto Sans Regular').replace('{range}', '0-255');
  const [glyphs, rtlPlugin] = await Promise.all([
    probe(encodeURI(glyphProbe), { signal }).then(Boolean),
    probe(MAP_RTL_PLUGIN_URL, { signal }).then(Boolean),
  ]);
  return { kind: 'pmtiles', url: MAP_TILES_URL, glyphs, rtlPlugin };
}

function absoluteUrl(url) {
  try {
    return new URL(url, window.location.origin).toString();
  } catch {
    return url;
  }
}

/** The MapLibre style for a detected basemap. `locale` picks the label language of a tiled basemap. */
export function buildBaseStyle(basemap, { locale = 'en' } = {}) {
  if (basemap?.kind === 'pmtiles') {
    let baseLayers = protomapsLayers('protomaps', namedFlavor('light'), { lang: locale === 'ar' ? 'ar' : 'en' });
    // No glyphs installed: no text layers at all, rather than a map full of
    // failed glyph requests. Icons need a sprite this offline setup doesn't
    // ship either - except the city names, which keep their text with a
    // circle standing in for the icon.
    baseLayers = baseLayers.flatMap((layer) => {
      if (layer.id === CITY_SYMBOL_LAYER && basemap.glyphs) return [cityDotLayer(layer), withoutIcon(layer)];
      return (basemap.glyphs ? !layer.layout?.['icon-image'] : layer.type !== 'symbol') ? [layer] : [];
    });
    // Country names are DOM labels on both basemaps (see planCountryLabels):
    // a symbol layer's collision detection doesn't know about the news
    // points, so "Yemen" would sit on top of Marib.
    baseLayers = baseLayers.filter((layer) => layer.id !== COUNTRY_SYMBOL_LAYER);
    return {
      version: 8,
      ...(basemap.glyphs ? { glyphs: absoluteUrl(MAP_GLYPHS_URL).replace(/%7B/g, '{').replace(/%7D/g, '}') } : {}),
      sources: {
        protomaps: {
          type: 'vector',
          url: `pmtiles://${absoluteUrl(basemap.url)}`,
          attribution: '© OpenStreetMap contributors, Protomaps',
        },
      },
      layers: baseLayers,
    };
  }
  return {
    version: 8,
    sources: {
      countries: {
        type: 'geojson',
        // Absolute: MapLibre fetches GeoJSON from a web worker, where a
        // relative URL has no page to resolve against.
        data: absoluteUrl(COUNTRY_OUTLINES_URL),
        attribution: 'Natural Earth',
      },
    },
    layers: [
      { id: 'sea', type: 'background', paint: { 'background-color': '#e6eef6' } },
      { id: 'countries-fill', type: 'fill', source: 'countries', paint: { 'fill-color': '#f8fafc' } },
      { id: 'countries-line', type: 'line', source: 'countries', paint: { 'line-color': '#cbd5e1', 'line-width': 0.8 } },
    ],
  };
}

/** Map points (GET .../map's `points`) as a GeoJSON FeatureCollection. */
export function pointsToGeoJSON(points = []) {
  return {
    type: 'FeatureCollection',
    features: points
      .filter((point) => Number.isFinite(Number(point.lat)) && Number.isFinite(Number(point.lon)))
      .map((point) => ({
        type: 'Feature',
        id: point.place_key,
        geometry: { type: 'Point', coordinates: [Number(point.lon), Number(point.lat)] },
        properties: {
          place_key: point.place_key,
          label: point.label,
          name: point.name || point.label,
          article_count: Number(point.article_count) || 0,
          dominant_sentiment: point.dominant_sentiment || 'neutral',
          // The event type most of its articles report - the icon drawn on
          // the point (planOverlays' `icons`); '' when none reports one.
          event_type: point.dominant_event_type || '',
          approximate: Boolean(point.approximate),
          // How much of the point only reached it by falling back from a
          // neighborhood the gazetteer doesn't know - drives the halo.
          approximate_share: Number(point.article_count) > 0
            ? Math.min(1, (Number(point.approximate_count) || 0) / Number(point.article_count))
            : 0,
          ...Object.fromEntries(SENTIMENT_KEYS.map((key) => [key, Number(point.sentiment?.[key]) || 0])),
        },
      })),
  };
}

/** [[west, south], [east, north]] around the points, or null with none. */
export function pointsBounds(points = []) {
  const valid = points.filter((point) => Number.isFinite(Number(point.lat)) && Number.isFinite(Number(point.lon)));
  if (!valid.length) return null;
  const lons = valid.map((point) => Number(point.lon));
  const lats = valid.map((point) => Number(point.lat));
  return [[Math.min(...lons), Math.min(...lats)], [Math.max(...lons), Math.max(...lats)]];
}

const sentimentColor = (property) => [
  'match', ['get', property],
  ...SENTIMENT_KEYS.flatMap((key) => [key, SENTIMENT_COLORS[key]]),
  SENTIMENT_COLORS.neutral,
];

// A cluster's color is the sentiment most of its articles carry, from the
// per-sentiment sums the source aggregates (CLUSTER_PROPERTIES).
const clusterDominantColor = [
  'case',
  ['all', ['>=', ['get', 'negative'], ['get', 'positive']], ['>=', ['get', 'negative'], ['get', 'neutral']], ['>=', ['get', 'negative'], ['get', 'mixed']]], SENTIMENT_COLORS.negative,
  ['all', ['>=', ['get', 'positive'], ['get', 'neutral']], ['>=', ['get', 'positive'], ['get', 'mixed']]], SENTIMENT_COLORS.positive,
  ['>=', ['get', 'mixed'], ['get', 'neutral']], SENTIMENT_COLORS.mixed,
  SENTIMENT_COLORS.neutral,
];

// Point area tracks article count (radius on a square-root scale), from a
// marker that stays clickable at 1 article to one that doesn't swallow its
// neighbors at hundreds.
const RADIUS_STOPS = [[1, 7], [5, 14], [15, 26]];
// `scale` shrinks the whole scale for a printed map (mapSnapshots.js).
const radiusFor = (property, scale = 1) => [
  'interpolate', ['linear'], ['sqrt', ['get', property]],
  ...RADIUS_STOPS.flatMap(([count, radius]) => [count, radius * scale]),
];

/** The pixel radius radiusFor() draws for `count` - what the DOM overlays lay out around. */
export function circleRadius(count, scale = 1) {
  const root = Math.sqrt(Math.max(0, Number(count) || 0));
  if (root <= RADIUS_STOPS[0][0]) return RADIUS_STOPS[0][1] * scale;
  for (let index = 1; index < RADIUS_STOPS.length; index += 1) {
    const [x1, y1] = RADIUS_STOPS[index];
    if (root <= x1) {
      const [x0, y0] = RADIUS_STOPS[index - 1];
      return (y0 + ((root - x0) / (x1 - x0)) * (y1 - y0)) * scale;
    }
  }
  return RADIUS_STOPS[RADIUS_STOPS.length - 1][1] * scale;
}

export const CLUSTER_PROPERTIES = {
  article_count: ['+', ['get', 'article_count']],
  ...Object.fromEntries(SENTIMENT_KEYS.map((key) => [key, ['+', ['get', key]]])),
};

export const POINTS_SOURCE = 'news-points';
// Clusters only form at country/region zoom: from CLUSTER_MAX_ZOOM + 1 on,
// every place - down to one neighborhood of a city - is its own point.
export const CLUSTER_RADIUS = 24;
export const CLUSTER_MAX_ZOOM = 9;
// Where selecting a place zooms to, if the view is further out: the first
// zoom with no clusters, so the selected ring is actually visible.
export const SELECTED_MIN_ZOOM = CLUSTER_MAX_ZOOM + 1;
// In heatmap mode the circles (and so their counts and names) only appear
// from this zoom on, as the heat fades out.
export const HEATMAP_POINTS_MIN_ZOOM = 9;
export const LAYER_IDS = {
  heat: 'news-heat',
  clusters: 'news-clusters',
  approximate: 'news-approximate-halo',
  points: 'news-points',
  selected: 'news-selected',
};

/**
 * The points source (clustered) and its layers, for `mode` 'points' or
 * 'heatmap'. `radiusScale` shrinks the point circles (see radiusFor()).
 */
export function pointLayers(mode = 'points', { radiusScale = 1 } = {}) {
  const heatmap = mode === 'heatmap';
  return [
    {
      id: LAYER_IDS.heat,
      type: 'heatmap',
      source: POINTS_SOURCE,
      layout: { visibility: heatmap ? 'visible' : 'none' },
      paint: {
        // Lifts small places off the floor: on a linear ramp a city with a
        // handful of articles all but vanishes next to the capital.
        'heatmap-weight': ['interpolate', ['linear'], ['get', 'article_count'], 0, 0, 1, 0.35, 10, 0.75, 30, 1],
        'heatmap-intensity': ['interpolate', ['linear'], ['zoom'], 3, 1, 10, 3],
        'heatmap-radius': ['interpolate', ['linear'], ['zoom'], 3, 18, 10, 40],
        'heatmap-color': [
          'interpolate', ['linear'], ['heatmap-density'],
          0, HEAT_RAMP[0], 0.2, HEAT_RAMP[1], 0.45, HEAT_RAMP[2], 0.7, HEAT_RAMP[3], 1, HEAT_RAMP[4],
        ],
        // Hands over to the points as the view closes in on a city.
        'heatmap-opacity': ['interpolate', ['linear'], ['zoom'], 9, 0.85, 11, 0],
      },
    },
    {
      id: LAYER_IDS.clusters,
      type: 'circle',
      source: POINTS_SOURCE,
      filter: ['has', 'point_count'],
      ...(heatmap ? { minzoom: HEATMAP_POINTS_MIN_ZOOM } : {}),
      paint: {
        'circle-color': clusterDominantColor,
        'circle-radius': radiusFor('article_count'),
        'circle-opacity': 0.85,
        'circle-stroke-color': '#ffffff',
        'circle-stroke-width': 2,
      },
    },
    {
      // "Somewhere around here": a soft halo in the point's sentiment color
      // behind any point with approximately placed articles, strongest when
      // all of them are - so approximate places read at a glance, not only
      // by their hollow ring. Not in the printed maps (mapSnapshots.js
      // takes only the points layer).
      id: LAYER_IDS.approximate,
      type: 'circle',
      source: POINTS_SOURCE,
      filter: ['all', ['!', ['has', 'point_count']], ['>', ['get', 'approximate_share'], 0]],
      ...(heatmap ? { minzoom: HEATMAP_POINTS_MIN_ZOOM } : {}),
      paint: {
        'circle-color': sentimentColor('dominant_sentiment'),
        'circle-radius': ['+', ['*', radiusFor('article_count', radiusScale), 1.9], 6],
        'circle-opacity': ['interpolate', ['linear'], ['get', 'approximate_share'], 0, 0.08, 1, 0.26],
        'circle-blur': 0.45,
        'circle-stroke-color': sentimentColor('dominant_sentiment'),
        'circle-stroke-width': 1,
        'circle-stroke-opacity': ['interpolate', ['linear'], ['get', 'approximate_share'], 0, 0.2, 1, 0.6],
      },
    },
    {
      id: LAYER_IDS.points,
      type: 'circle',
      source: POINTS_SOURCE,
      filter: ['!', ['has', 'point_count']],
      ...(heatmap ? { minzoom: HEATMAP_POINTS_MIN_ZOOM } : {}),
      paint: {
        'circle-color': ['case', ['get', 'approximate'], '#ffffff', sentimentColor('dominant_sentiment')],
        'circle-radius': radiusFor('article_count', radiusScale),
        // An approximate point - only placed at its city because the exact
        // neighborhood isn't in the gazetteer - is a hollow ring in its
        // sentiment color; a precise one is solid with a surface ring.
        'circle-stroke-color': ['case', ['get', 'approximate'], sentimentColor('dominant_sentiment'), '#ffffff'],
        'circle-stroke-width': ['case', ['get', 'approximate'], 3, 2],
        'circle-opacity': 0.9,
      },
    },
    {
      id: LAYER_IDS.selected,
      type: 'circle',
      source: POINTS_SOURCE,
      filter: ['==', ['get', 'place_key'], ''],
      paint: {
        'circle-color': 'rgba(0,0,0,0)',
        'circle-radius': ['+', radiusFor('article_count'), 4],
        'circle-stroke-color': '#0f172a',
        'circle-stroke-width': 2.5,
      },
    },
  ];
}

/** The country name for an outline-basemap label, in the interface locale. */
export function countryLabel(iso, locale = 'en') {
  if (!iso) return '';
  try {
    return new Intl.DisplayNames([locale], { type: 'region' }).of(iso) || iso;
  } catch {
    return iso;
  }
}

// --- DOM overlays: counts, place names, country names -----------------
//
// All map text is DOM (see the header), so it is laid out here, in screen
// pixels, rather than by MapLibre's symbol collision. Pure functions over
// already-projected positions, so the layout is testable without WebGL.

// A point shows its count inside the circle from this many articles on -
// below it the circle is too small for the number and its size says enough.
export const COUNT_LABEL_MIN_ARTICLES = 3;
// How many of the busiest visible places get their name written beside them.
export const TOP_PLACE_LABELS = 8;
// Country names go once the view is down to a few governorates, where the
// news points are what the eye should land on.
export const COUNTRY_LABEL_MAX_ZOOM = 6;

// The event-type badge sitting on top of a point's circle: its diameter, and
// how far it dips into the circle so it reads as attached to it.
export const EVENT_ICON_SIZE = 18;
export const EVENT_ICON_OVERLAP = 5;

const LABEL_GAP = 4;
const LABEL_HEIGHT = 18;
const LABEL_CHAR_WIDTH = 7;

/** Rough rendered width of a label - close enough to keep labels apart. */
export function estimateTextWidth(text, charWidth = LABEL_CHAR_WIDTH) {
  return String(text || '').length * charWidth + 8;
}

const overlaps = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;

function circleBox(item, radiusScale = 1) {
  const radius = circleRadius(item.count, radiusScale);
  return { left: item.x - radius, right: item.x + radius, top: item.y - radius, bottom: item.y + radius };
}

/**
 * Which counts and which place names to draw, given the clusters/points
 * currently on screen as `{ key, cluster, count, name, x, y }` (x/y in
 * canvas pixels).
 *
 * - Every cluster shows its article count; a point does from
 *   COUNT_LABEL_MIN_ARTICLES on.
 * - The `topPlaces` busiest points get "<name> <count>" beside the circle -
 *   on the reading side first (`rtl` flips it), else the other side - and
 *   are skipped when neither side is free of other circles and names. A
 *   named point's count is in its name, not repeated inside the circle.
 * - `radiusScale` matches pointLayers()' option; `minCountRadius` keeps a
 *   count out of a circle drawn too small to hold it.
 *
 * - A point whose item carries an `eventType` gets that type's icon badge
 *   centered above its circle (`offset`: pixels from the point's center to
 *   the badge's bottom edge). Clusters get none - they mix places.
 *
 * Returns `{ counts: [{ key, x, y, count }], names: [{ key, x, y, name,
 * count, side, offset }], icons: [{ key, x, y, eventType, offset }],
 * obstacles }`, obstacles being every drawn box - what planCountryLabels()
 * keeps country names off.
 */
export function planOverlays(items = [], {
  topPlaces = TOP_PLACE_LABELS, rtl = false, formatCount = String, radiusScale = 1, minCountRadius = 0,
} = {}) {
  const circles = items.map((item) => ({ item, box: circleBox(item, radiusScale) }));
  const ranked = items
    .filter((item) => !item.cluster && item.name)
    .sort((a, b) => (b.count - a.count) || String(a.name).localeCompare(String(b.name)));
  const names = [];
  const nameBoxes = [];
  for (const item of ranked) {
    if (names.length >= topPlaces) break;
    const radius = circleRadius(item.count, radiusScale);
    const width = estimateTextWidth(`${item.name} ${formatCount(item.count)}`);
    for (const side of rtl ? ['left', 'right'] : ['right', 'left']) {
      const start = side === 'right' ? item.x + radius + LABEL_GAP : item.x - radius - LABEL_GAP - width;
      const box = { left: start, right: start + width, top: item.y - LABEL_HEIGHT / 2, bottom: item.y + LABEL_HEIGHT / 2 };
      const blocked = circles.some((circle) => circle.item.key !== item.key && overlaps(box, circle.box))
        || nameBoxes.some((other) => overlaps(box, other));
      if (blocked) continue;
      names.push({
        key: item.key, x: item.x, y: item.y, name: item.name, count: item.count, side, offset: radius + LABEL_GAP,
      });
      nameBoxes.push(box);
      break;
    }
  }
  const named = new Set(names.map((entry) => entry.key));
  const counts = items
    .filter((item) => !named.has(item.key) && (item.cluster || (
      item.count >= COUNT_LABEL_MIN_ARTICLES && circleRadius(item.count, radiusScale) >= minCountRadius
    )))
    .map(({ key, x, y, count }) => ({ key, x, y, count }));
  const icons = [];
  const iconBoxes = [];
  items.forEach((item) => {
    if (item.cluster || !item.eventType) return;
    const offset = Math.max(0, circleRadius(item.count, radiusScale) - EVENT_ICON_OVERLAP);
    icons.push({ key: item.key, x: item.x, y: item.y, eventType: item.eventType, offset });
    const bottom = item.y - offset;
    iconBoxes.push({
      left: item.x - EVENT_ICON_SIZE / 2, right: item.x + EVENT_ICON_SIZE / 2, top: bottom - EVENT_ICON_SIZE, bottom,
    });
  });
  return { counts, names, icons, obstacles: [...circles.map((circle) => circle.box), ...nameBoxes, ...iconBoxes] };
}

/**
 * Each country name's state: 'hidden' past COUNTRY_LABEL_MAX_ZOOM,
 * 'faded' where it would overlap a news point or a place name, else
 * 'visible'. `labels` are `{ key, text, x, y }`, centered on x/y.
 */
export function planCountryLabels(labels = [], { zoom = 0, obstacles = [] } = {}) {
  return labels.map((label) => {
    if (zoom > COUNTRY_LABEL_MAX_ZOOM) return { key: label.key, state: 'hidden' };
    const width = estimateTextWidth(label.text, 6.5);
    const box = {
      left: label.x - width / 2, right: label.x + width / 2, top: label.y - LABEL_HEIGHT / 2, bottom: label.y + LABEL_HEIGHT / 2,
    };
    return { key: label.key, state: obstacles.some((obstacle) => overlaps(box, obstacle)) ? 'faded' : 'visible' };
  });
}

// --- Places list and search -------------------------------------------

/**
 * Text folded for place search: case, Latin diacritics, apostrophes and
 * dashes ("Shu'ub" = "Shuub", "Ḥadda" = "Hadda"), and the Arabic spelling
 * noise of harakat, tatweel, hamza'd alefs, alef maqsura and ta marbuta
 * ("صنعاء" = "صنعا").
 */
export function foldSearchText(text) {
  return String(text || '')
    .normalize('NFKD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase()
    .replace(/[ً-ٰٟـ]/g, '')
    .replace(/[أإآٱ]/g, 'ا')
    .replace(/ى/g, 'ي')
    .replace(/ة/g, 'ه')
    .replace(/ء(?=\s|$)/g, '')
    .replace(/['’ʼ`ʿʾ\-‐_.]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/**
 * The map's places matching `query`, best first: a name that starts with it,
 * then one with a word that does, then one containing it anywhere (its own
 * name before its "Hadda, Sanaa" label); busier places first within each.
 */
export function searchPlaces(points = [], query = '', limit = 8) {
  const wanted = foldSearchText(query);
  if (!wanted) return [];
  const rank = (point) => {
    const name = foldSearchText(point.name || point.label);
    const label = foldSearchText(point.label);
    if (name.startsWith(wanted)) return 0;
    if (name.split(' ').some((word) => word.startsWith(wanted))) return 1;
    if (name.includes(wanted)) return 2;
    if (label.includes(wanted)) return 3;
    return -1;
  };
  return points
    .map((point) => ({ point, score: rank(point) }))
    .filter((entry) => entry.score >= 0)
    .sort((a, b) => (a.score - b.score)
      || ((Number(b.point.article_count) || 0) - (Number(a.point.article_count) || 0))
      || String(a.point.label).localeCompare(String(b.point.label)))
    .slice(0, limit)
    .map((entry) => entry.point);
}

const articleTotal = (points) => points.reduce((sum, point) => sum + (Number(point.article_count) || 0), 0);
const byArticles = (a, b) => ((Number(b.article_count) || 0) - (Number(a.article_count) || 0))
  || String(a.label).localeCompare(String(b.label));

/**
 * The places list as country -> city -> neighborhoods, from the points'
 * `country_code` / `city_key` / `city_label` (services/geo/map_data.py):
 *
 *   [{ code, points, entries: [
 *     { type: 'city', key, label, point, children, points },  // Sanaa ▸ Hadda, Shu'ub
 *     { type: 'place', key, point },                          // a city with nothing under it, a village, a governorate
 *   ] }]
 *
 * A city group's `point` is the city's own point, or null when only places
 * inside it have articles. `points` on a country/city is everything under it
 * (what zoom-to-fit frames). Busiest first throughout - by summed article
 * counts, an ordering only (an article naming two places counts twice);
 * places with no country go last.
 */
export function groupPlaces(points = []) {
  const countries = new Map();
  points.forEach((point) => {
    const code = point.country_code || '';
    if (!countries.has(code)) countries.set(code, []);
    countries.get(code).push(point);
  });
  const groups = [...countries.entries()].map(([code, countryPoints]) => {
    const cities = new Map();
    const loose = [];
    countryPoints.forEach((point) => {
      if (!point.city_key) {
        loose.push(point);
        return;
      }
      if (!cities.has(point.city_key)) cities.set(point.city_key, { key: point.city_key, label: point.city_label, point: null, children: [] });
      const city = cities.get(point.city_key);
      if (point.place_key === point.city_key) city.point = point;
      else city.children.push(point);
      if (!city.label) city.label = point.city_label || (point.place_key === point.city_key ? point.name : '');
    });
    const entries = [
      ...[...cities.values()].map((city) => {
        if (!city.children.length) return { type: 'place', key: city.point.place_key, point: city.point };
        const cityPoints = city.point ? [city.point, ...city.children] : city.children;
        return {
          type: 'city',
          key: city.key,
          label: city.label || city.point?.name || city.key,
          point: city.point,
          children: [...city.children].sort(byArticles),
          points: cityPoints,
        };
      }),
      ...loose.map((point) => ({ type: 'place', key: point.place_key, point })),
    ];
    const weight = (entry) => (entry.type === 'city' ? articleTotal(entry.points) : Number(entry.point.article_count) || 0);
    entries.sort((a, b) => (weight(b) - weight(a))
      || String(a.label || a.point.label).localeCompare(String(b.label || b.point.label)));
    return { code, points: countryPoints, entries };
  });
  return groups.sort((a, b) => (Boolean(b.code) - Boolean(a.code))
    || (articleTotal(b.points) - articleTotal(a.points))
    || a.code.localeCompare(b.code));
}
