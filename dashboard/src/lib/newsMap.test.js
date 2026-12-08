import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  CITY_SYMBOL_LAYER, COUNTRY_LABEL_MAX_ZOOM, COUNTRY_SYMBOL_LAYER, EVENT_ICON_OVERLAP, EVENT_ICON_SIZE, LAYER_IDS, SENTIMENT_COLORS, buildBaseStyle, circleRadius, countryLabel,
  detectBasemap, foldSearchText, groupPlaces, planCountryLabels, planOverlays, pointLayers, pointsBounds, pointsToGeoJSON,
  searchPlaces,
} from './newsMap.js';

const POINTS = [
  { place_key: 'geonames:71137', label: 'Sanaa', lat: 15.35, lon: 44.2, article_count: 4, dominant_sentiment: 'negative',
    approximate: false, sentiment: { positive: 1, negative: 2, neutral: 0, mixed: 1 }, dominant_event_type: 'protest' },
  { place_key: 'osm:n1', label: 'Crater, Aden', lat: 12.77, lon: 45.04, article_count: 1, dominant_sentiment: null,
    approximate: true, sentiment: {} },
  { place_key: 'bad', label: 'No coordinates', lat: null, lon: undefined, article_count: 3 },
];

describe('pointsToGeoJSON', () => {
  it('makes one lon/lat feature per point with flat sentiment counts', () => {
    const { features } = pointsToGeoJSON(POINTS);
    expect(features).toHaveLength(2);
    expect(features[0].geometry.coordinates).toEqual([44.2, 15.35]);
    expect(features[0].properties).toMatchObject({ place_key: 'geonames:71137', article_count: 4, negative: 2, mixed: 1 });
  });

  it('defaults a point with no counted sentiment to neutral', () => {
    const crater = pointsToGeoJSON(POINTS).features[1].properties;
    expect(crater.dominant_sentiment).toBe('neutral');
    expect(crater.approximate).toBe(true);
    expect(crater.positive).toBe(0);
  });

  it('carries the busiest event type for the point icon', () => {
    const [sanaa, crater] = pointsToGeoJSON(POINTS).features.map((feature) => feature.properties);
    expect(sanaa.event_type).toBe('protest');
    expect(crater.event_type).toBe('');
  });
});

describe('pointsBounds', () => {
  it('spans the points that have coordinates', () => {
    expect(pointsBounds(POINTS)).toEqual([[44.2, 12.77], [45.04, 15.35]]);
    expect(pointsBounds([])).toBeNull();
  });
});

describe('pointLayers', () => {
  it('hides the heatmap in points mode and shows it in heatmap mode', () => {
    const heat = (mode) => pointLayers(mode).find((layer) => layer.id === LAYER_IDS.heat);
    expect(heat('points').layout.visibility).toBe('none');
    expect(heat('heatmap').layout.visibility).toBe('visible');
  });

  it('keeps points and clusters for close zooms in heatmap mode only', () => {
    const points = (mode) => pointLayers(mode).find((layer) => layer.id === LAYER_IDS.points);
    expect(points('points').minzoom).toBeUndefined();
    expect(points('heatmap').minzoom).toBe(9);
  });

  it('colors points with the dashboard sentiment palette', () => {
    const color = JSON.stringify(pointLayers().find((layer) => layer.id === LAYER_IDS.points).paint['circle-stroke-color']);
    Object.values(SENTIMENT_COLORS).forEach((hex) => expect(color).toContain(hex));
  });
});

describe('approximate halo', () => {
  it('sits right under the points and only behind points with approximate articles', () => {
    const ids = pointLayers().map((layer) => layer.id);
    expect(ids.indexOf(LAYER_IDS.approximate)).toBe(ids.indexOf(LAYER_IDS.points) - 1);
    const halo = pointLayers('heatmap').find((layer) => layer.id === LAYER_IDS.approximate);
    expect(JSON.stringify(halo.filter)).toContain('approximate_share');
    expect(halo.minzoom).toBe(9);
  });

  it('carries the approximate share of each point', () => {
    const [sanaa, crater] = pointsToGeoJSON([
      { ...POINTS[0], approximate_count: 1 },
      { ...POINTS[1], approximate_count: 1 },
    ]).features;
    expect(sanaa.properties.approximate_share).toBe(0.25);
    expect(crater.properties.approximate_share).toBe(1);
    expect(pointsToGeoJSON([POINTS[0]]).features[0].properties.approximate_share).toBe(0);
  });
});

describe('buildBaseStyle', () => {
  it('falls back to the bundled country outlines', () => {
    const style = buildBaseStyle({ kind: 'outline' });
    // Absolute - MapLibre's worker has no page URL to resolve a relative one against.
    expect(style.sources.countries.data).toMatch(/^http.*\/map\/middle-east-countries\.geojson$/);
    expect(style.glyphs).toBeUndefined();
    expect(style.layers.every((layer) => layer.type !== 'symbol')).toBe(true);
  });

  it('drops every text layer from tiles when no glyphs are installed', () => {
    const style = buildBaseStyle({ kind: 'pmtiles', url: '/map-tiles/middle-east.pmtiles', glyphs: false });
    expect(style.sources.protomaps.url).toMatch(/^pmtiles:\/\/http.*\/map-tiles\/middle-east\.pmtiles$/);
    expect(style.glyphs).toBeUndefined();
    expect(style.layers.some((layer) => layer.type === 'symbol')).toBe(false);
    expect(style.layers.length).toBeGreaterThan(10);
  });

  it('keeps labels, minus icon layers, when glyphs are installed', () => {
    const style = buildBaseStyle({ kind: 'pmtiles', url: '/map-tiles/middle-east.pmtiles', glyphs: true }, { locale: 'ar' });
    expect(style.glyphs).toContain('{fontstack}/{range}.pbf');
    expect(style.layers.some((layer) => layer.type === 'symbol')).toBe(true);
    expect(style.layers.some((layer) => layer.layout?.['icon-image'])).toBe(false);
  });

  it('keeps city names, with a dot in place of the sprite icon', () => {
    const style = buildBaseStyle({ kind: 'pmtiles', url: '/map-tiles/middle-east.pmtiles', glyphs: true });
    const index = style.layers.findIndex((layer) => layer.id === CITY_SYMBOL_LAYER);
    expect(index).toBeGreaterThan(0);
    expect(style.layers[index].layout['text-field']).toBeTruthy();
    expect(Object.keys(style.layers[index].layout).some((key) => key.startsWith('icon-'))).toBe(false);
    expect(style.layers[index - 1]).toMatchObject({ type: 'circle', filter: style.layers[index].filter });
  });

  it('has no city names without glyphs', () => {
    const style = buildBaseStyle({ kind: 'pmtiles', url: '/map-tiles/middle-east.pmtiles', glyphs: false });
    expect(style.layers.some((layer) => layer.id.startsWith(CITY_SYMBOL_LAYER))).toBe(false);
  });

  it('leaves country names to the DOM labels', () => {
    const style = buildBaseStyle({ kind: 'pmtiles', url: '/map-tiles/middle-east.pmtiles', glyphs: true });
    expect(style.layers.some((layer) => layer.id === COUNTRY_SYMBOL_LAYER)).toBe(false);
  });
});

describe('circleRadius', () => {
  it('follows the circle layers\' square-root scale', () => {
    expect(circleRadius(1)).toBe(7);
    expect(circleRadius(25)).toBe(14);
    expect(circleRadius(225)).toBe(26);
    expect(circleRadius(10000)).toBe(26);
    expect(circleRadius(9)).toBeCloseTo(10.5);
  });

  it('scales with the points layer', () => {
    expect(circleRadius(25, 0.5)).toBe(7);
    const layer = pointLayers('points', { radiusScale: 0.5 }).find((entry) => entry.id === LAYER_IDS.points);
    expect(layer.paint['circle-radius'].slice(3)).toEqual([1, 3.5, 5, 7, 15, 13]);
  });
});

describe('planOverlays', () => {
  const point = (key, count, x, y, extra = {}) => ({ key, cluster: false, count, name: key, x, y, ...extra });

  it('puts an event-type badge on top of points that report one, never on clusters', () => {
    const { icons, obstacles } = planOverlays([
      { key: 'cluster:1', cluster: true, count: 37, x: 0, y: 0, eventType: 'protest' },
      point('Sanaa', 1, 300, 100, { eventType: 'airstrike_shelling' }),
      point('Aden', 4, 600, 100),
    ], { topPlaces: 0 });
    const offset = circleRadius(1) - EVENT_ICON_OVERLAP;
    expect(icons).toEqual([{ key: 'Sanaa', x: 300, y: 100, eventType: 'airstrike_shelling', offset }]);
    // The badge's box keeps country names off it like a circle's.
    expect(obstacles).toContainEqual({
      left: 300 - EVENT_ICON_SIZE / 2, right: 300 + EVENT_ICON_SIZE / 2, top: 100 - offset - EVENT_ICON_SIZE, bottom: 100 - offset,
    });
  });

  it('counts every cluster and only the bigger points', () => {
    const { counts } = planOverlays([
      { key: 'cluster:1', cluster: true, count: 37, x: 0, y: 0 },
      point('Small', 2, 300, 0),
      point('Big', 12, 600, 0),
    ], { topPlaces: 0 });
    expect(counts.map((entry) => [entry.key, entry.count])).toEqual([['cluster:1', 37], ['Big', 12]]);
  });

  it('keeps counts out of circles drawn too small to hold them', () => {
    const items = [point('Mid', 12, 300, 0), point('Big', 100, 600, 0)];
    const { counts } = planOverlays(items, { topPlaces: 0, radiusScale: 0.5, minCountRadius: 7 });
    expect(counts.map((entry) => entry.key)).toEqual(['Big']);
  });

  it('names the busiest places with their count, and does not repeat it in the circle', () => {
    const items = [point('Sanaa', 24, 100, 100), point('Crater', 9, 100, 300), point('Taiz', 4, 100, 500)];
    const { names, counts } = planOverlays(items, { topPlaces: 2 });
    expect(names.map((entry) => [entry.name, entry.count, entry.side])).toEqual([['Sanaa', 24, 'right'], ['Crater', 9, 'right']]);
    expect(counts.map((entry) => entry.key)).toEqual(['Taiz']);
  });

  it('moves a name to the other side when a neighbor is in the way, and drops it when both are', () => {
    const { names } = planOverlays([
      point('Sanaa', 24, 100, 100),
      point('Neighbor', 1, 150, 100),
    ], { topPlaces: 1 });
    expect(names[0]).toMatchObject({ key: 'Sanaa', side: 'left' });

    const boxedIn = planOverlays([
      point('Sanaa', 24, 100, 100),
      point('East', 1, 150, 100),
      point('West', 1, 50, 100),
    ], { topPlaces: 1 });
    // Sanaa has no room on either side; its slot goes to the next place that does.
    expect(boxedIn.names.map((entry) => entry.key)).not.toContain('Sanaa');
    expect(boxedIn.counts.map((entry) => entry.key)).toContain('Sanaa');
  });

  it('starts on the left in an RTL interface', () => {
    const { names } = planOverlays([point('صنعاء', 5, 400, 100)], { rtl: true });
    expect(names[0].side).toBe('left');
  });

  it('keeps two names from overlapping', () => {
    const near = planOverlays([point('Sanaa', 24, 100, 100), point('Hadda', 20, 100, 105)], { topPlaces: 5 });
    expect(near.names.map((entry) => [entry.key, entry.side])).toEqual([['Sanaa', 'right'], ['Hadda', 'left']]);

    const stacked = planOverlays([
      point('Sanaa', 24, 100, 100), point('Hadda', 20, 100, 105), point('Shu\'ub', 18, 100, 110),
    ], { topPlaces: 5 });
    expect(stacked.names.map((entry) => entry.key)).toEqual(['Sanaa', 'Hadda']);
  });
});

describe('planCountryLabels', () => {
  const yemen = { key: 'YE', text: 'Yemen', x: 200, y: 200 };

  it('fades a country name that would cover a point', () => {
    const { obstacles } = planOverlays([{ key: 'Marib', cluster: false, count: 6, name: 'Marib', x: 205, y: 202 }]);
    expect(planCountryLabels([yemen], { zoom: 4, obstacles })).toEqual([{ key: 'YE', state: 'faded' }]);
    expect(planCountryLabels([yemen], { zoom: 4, obstacles: [] })).toEqual([{ key: 'YE', state: 'visible' }]);
  });

  it('hides country names once zoomed in', () => {
    expect(planCountryLabels([yemen], { zoom: COUNTRY_LABEL_MAX_ZOOM + 0.5 })).toEqual([{ key: 'YE', state: 'hidden' }]);
  });
});

describe('detectBasemap', () => {
  afterEach(() => vi.unstubAllGlobals());

  const bytes = (text) => ({ ok: true, arrayBuffer: async () => new TextEncoder().encode(text).buffer });

  it('uses tiles only when the file really is a PMTiles archive', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url) => (String(url).endsWith('.pmtiles') ? bytes('PMTiles\u0003') : { ok: false })));
    expect(await detectBasemap()).toEqual({ kind: 'pmtiles', url: '/map-tiles/middle-east.pmtiles', glyphs: false, rtlPlugin: false });
  });

  it('treats an HTML fallback page as no tiles', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => bytes('<!doctype html>')));
    expect(await detectBasemap()).toEqual({ kind: 'outline' });
  });

  it('treats a missing file or a network error as no tiles', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false })));
    expect(await detectBasemap()).toEqual({ kind: 'outline' });
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline'); }));
    expect(await detectBasemap()).toEqual({ kind: 'outline' });
  });
});

describe('countryLabel', () => {
  it('names a country in the interface language', () => {
    expect(countryLabel('YE', 'en')).toBe('Yemen');
    expect(countryLabel('YE', 'ar')).toBe('اليمن');
    expect(countryLabel(null)).toBe('');
  });
});

describe('foldSearchText', () => {
  it('ignores case, diacritics, apostrophes and Arabic spelling noise', () => {
    expect(foldSearchText("Shu'ub")).toBe('shuub');
    expect(foldSearchText('Ḥaddah')).toBe('haddah');
    expect(foldSearchText('صنعاء')).toBe(foldSearchText('صنعا'));
    expect(foldSearchText('إب')).toBe(foldSearchText('اب'));
    expect(foldSearchText('مدينةُ')).toBe('مدينه');
  });
});

const PLACES = [
  { place_key: 'geonames:71137', label: 'Sanaa', name: 'Sanaa', level: 'city', country_code: 'YE',
    city_key: 'geonames:71137', city_label: 'Sanaa', lat: 15.35, lon: 44.2, article_count: 4 },
  { place_key: 'osm:n200', label: 'Haddah, Sanaa', name: 'Haddah', level: 'neighborhood', country_code: 'YE',
    city_key: 'geonames:71137', city_label: 'Sanaa', lat: 15.31, lon: 44.18, article_count: 2 },
  { place_key: 'osm:n201', label: "Shu'ub, Sanaa", name: "Shu'ub", level: 'neighborhood', country_code: 'YE',
    city_key: 'geonames:71137', city_label: 'Sanaa', lat: 15.37, lon: 44.22, article_count: 3 },
  { place_key: 'osm:n300', label: 'Crater, Aden', name: 'Crater', level: 'neighborhood', country_code: 'YE',
    city_key: 'geonames:415189', city_label: 'Aden', lat: 12.77, lon: 45.04, article_count: 1 },
  { place_key: 'geonames:1', label: 'Marib', name: 'Marib', level: 'governorate', country_code: 'YE',
    city_key: null, city_label: null, lat: 15.5, lon: 45.3, article_count: 5 },
  { place_key: 'geonames:108410', label: 'Riyadh', name: 'Riyadh', level: 'city', country_code: 'SA',
    city_key: 'geonames:108410', city_label: 'Riyadh', lat: 24.7, lon: 46.7, article_count: 1 },
  { place_key: 'x:1', label: 'Somewhere', name: 'Somewhere', level: 'village', country_code: '', lat: 1, lon: 1, article_count: 9 },
];

describe('searchPlaces', () => {
  it('ranks a name that starts with the query first, busier places first', () => {
    expect(searchPlaces(PLACES, 'hadda').map((point) => point.place_key)).toEqual(['osm:n200']);
    expect(searchPlaces(PLACES, 'shuub').map((point) => point.place_key)).toEqual(['osm:n201']);
    // "Sanaa" itself, then the places whose label names it.
    expect(searchPlaces(PLACES, 'sanaa').map((point) => point.place_key)).toEqual(['geonames:71137', 'osm:n201', 'osm:n200']);
  });

  it('finds nothing for a blank query and caps the list', () => {
    expect(searchPlaces(PLACES, '  ')).toEqual([]);
    expect(searchPlaces(PLACES, 'a', 2)).toHaveLength(2);
  });
});

describe('groupPlaces', () => {
  it('nests neighborhoods under their city within each country, busiest first', () => {
    const groups = groupPlaces(PLACES);
    expect(groups.map((group) => group.code)).toEqual(['YE', 'SA', '']);
    const yemen = groups[0];
    expect(yemen.points).toHaveLength(5);
    expect(yemen.entries.map((entry) => [entry.type, entry.key])).toEqual([
      ['city', 'geonames:71137'], ['place', 'geonames:1'], ['city', 'geonames:415189'],
    ]);
    const sanaa = yemen.entries[0];
    expect(sanaa.point.place_key).toBe('geonames:71137');
    expect(sanaa.children.map((point) => point.place_key)).toEqual(['osm:n201', 'osm:n200']);
    expect(sanaa.points).toHaveLength(3);
    // A city only its neighborhoods have articles about still groups them.
    const aden = yemen.entries[2];
    expect([aden.label, aden.point, aden.children.length]).toEqual(['Aden', null, 1]);
  });

  it('lists a city with nothing under it as a plain place', () => {
    expect(groupPlaces(PLACES)[1].entries).toEqual([{ type: 'place', key: 'geonames:108410', point: PLACES[5] }]);
  });
});
