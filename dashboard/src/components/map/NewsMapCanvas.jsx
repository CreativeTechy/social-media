import { useEffect, useRef } from 'react';
import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import { ensureMapGlobals } from '../../lib/maplibreSetup.js';
import { formatNumber } from '../../lib/i18nFormat.js';
import { eventTypeColor } from '../../lib/eventTypes.js';
import { eventTypeIconSvg } from '../../lib/eventTypeIcons.js';
import {
  CLUSTER_MAX_ZOOM, CLUSTER_PROPERTIES, CLUSTER_RADIUS, COUNTRY_OUTLINES_URL, HEATMAP_POINTS_MIN_ZOOM, LABELED_COUNTRIES, LAYER_IDS,
  MIDDLE_EAST_BOUNDS, POINTS_SOURCE, SELECTED_MIN_ZOOM, buildBaseStyle, circleRadius, countryLabel, planCountryLabels,
  planOverlays, pointLayers, pointsBounds, pointsToGeoJSON,
} from '../../lib/newsMap.js';

function addPointLayers(map, mode) {
  pointLayers(mode).forEach((layer) => map.addLayer(layer));
}

function removePointLayers(map) {
  Object.values(LAYER_IDS).forEach((id) => {
    if (map.getLayer(id)) map.removeLayer(id);
  });
}

// Overlays reach past the canvas edge by this much before they are dropped,
// so a label doesn't pop out the moment its point touches the edge.
const OVERLAY_MARGIN_PX = 40;

/** The clusters and points on screen right now, deduplicated across tiles, in canvas pixels. */
function visibleItems(map) {
  const container = map.getContainer();
  const width = container.clientWidth;
  const height = container.clientHeight;
  const items = new Map();
  map.querySourceFeatures(POINTS_SOURCE).forEach((feature) => {
    const properties = feature.properties || {};
    const cluster = Boolean(properties.cluster);
    const key = cluster ? `cluster:${properties.cluster_id}` : properties.place_key;
    if (!key || items.has(key)) return;
    const lngLat = feature.geometry?.coordinates;
    if (!lngLat) return;
    const { x, y } = map.project(lngLat);
    if (x < -OVERLAY_MARGIN_PX || y < -OVERLAY_MARGIN_PX || x > width + OVERLAY_MARGIN_PX || y > height + OVERLAY_MARGIN_PX) return;
    items.set(key, {
      key, cluster, x, y, lngLat,
      count: Number(properties.article_count) || 0,
      name: cluster ? null : properties.name,
      eventType: cluster ? null : properties.event_type || null,
      approximate: properties.approximate === true || properties.approximate === 'true',
    });
  });
  return [...items.values()];
}

/**
 * Keeps one marker per key in `store` in step with `entries`: creates the
 * new ones, updates the kept ones, removes the rest. `make(entry)` returns
 * `{ marker, element, ...state }`; `update(record, entry)` returns false
 * when the marker has to be rebuilt (an anchor change).
 */
function syncMarkers(map, store, entries, make, update) {
  const keep = new Set();
  entries.forEach((entry) => {
    keep.add(entry.key);
    const record = store.get(entry.key);
    if (record && update(record, entry) !== false) return;
    record?.marker.remove();
    const created = make(entry);
    created.marker.addTo(map);
    store.set(entry.key, created);
  });
  store.forEach((record, key) => {
    if (keep.has(key)) return;
    record.marker.remove();
    store.delete(key);
  });
}

/**
 * The map itself - an imperative MapLibre instance the React tree only
 * feeds: points, the view mode, the selected and hovered place and a
 * `focus` request ({ id, bounds, maxZoom } - frame these bounds, once per
 * id) go in; a clicked or hovered place_key comes out. Recreated (keyed by
 * the parent) when the basemap or locale changes, since both are baked into
 * the style.
 *
 * The hovered place is a DOM ring rather than a layer filter, so it shows
 * at the place's real location even while the place is folded into a
 * cluster.
 *
 * Places whose count jumped on the reference day (`highlights`, from
 * lib/mapTimeline.js' placeJumps()) get a pulsing DOM ring with a small
 * badge, for the same reason - visible inside a cluster too.
 *
 * `pickActive` turns a click anywhere on the map into `onPick({ lat, lon })`
 * instead of selecting a point - the "Pick location" correction for an
 * unplaced mention - and `pickMarker` ({ lat, lon }) marks the spot clicked.
 *
 * Each point's event type (its articles' busiest, lib/eventTypeIcons.js) is
 * a DOM badge on top of its circle, laid out with the counts and names.
 *
 * Text never goes through MapLibre's own label rendering (see
 * lib/newsMap.js): the hover tooltip is a DOM popup filled with setText(),
 * and counts, place names and country names are DOM markers laid out by
 * planOverlays()/planCountryLabels().
 */
export default function NewsMapCanvas({
  basemap, points, mode, selectedKey, onSelect, hoveredKey = null, onHover, focus = null, fitKey, locale, ariaLabel,
  tooltipText, clusterTooltipText, highlights = [], highlightTitle, pickActive = false, onPick, pickMarker = null,
}) {
  const containerRef = useRef(null);
  const mapRef = useRef(null);
  const loadedRef = useRef(false);
  const fittedKeyRef = useRef(null);
  // Latest props for the map's own event handlers, which are bound once.
  const latest = useRef({ points, onSelect, onHover, tooltipText, clusterTooltipText, mode, selectedKey, fitKey, pickActive, onPick });
  latest.current = { points, onSelect, onHover, tooltipText, clusterTooltipText, mode, selectedKey, fitKey, pickActive, onPick };
  const pickMarkerRef = useRef(null);
  const hoverRingRef = useRef(null);
  // place_key -> { marker, element, badge } for the "jumped" pulses.
  const pulseMarkersRef = useRef(new Map());

  useEffect(() => {
    ensureMapGlobals(basemap);
    const map = new maplibregl.Map({
      container: containerRef.current,
      style: buildBaseStyle(basemap, { locale }),
      bounds: MIDDLE_EAST_BOUNDS,
      fitBoundsOptions: { padding: 20 },
      attributionControl: { compact: true },
      dragRotate: false,
      pitchWithRotate: false,
    });
    mapRef.current = map;
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right');
    map.touchZoomRotate.disableRotation();

    const tooltip = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 12, className: 'news-map-tooltip' });
    const countMarkers = new Map();
    const nameMarkers = new Map();
    const iconMarkers = new Map();
    const pulseMarkers = pulseMarkersRef.current;
    const countryLabels = [];
    const formatCount = (value) => formatNumber(value, locale, { notation: 'compact' });

    // Counts on clusters and big points, names beside the busiest places,
    // and country names kept off both - all DOM, re-laid out after every
    // frame MapLibre draws (coalesced to one pass per animation frame).
    let overlayFrame = 0;
    const layoutOverlays = () => {
      overlayFrame = 0;
      if (!loadedRef.current || !map.getSource(POINTS_SOURCE)) return;
      const circlesShown = latest.current.mode !== 'heatmap' || map.getZoom() >= HEATMAP_POINTS_MIN_ZOOM;
      const items = circlesShown ? visibleItems(map) : [];
      const byKey = new Map(items.map((item) => [item.key, item]));
      const plan = planOverlays(items, { rtl: locale === 'ar', formatCount });

      syncMarkers(map, countMarkers, plan.counts, (entry) => {
        const element = document.createElement('div');
        element.className = `news-map-count${byKey.get(entry.key).approximate ? ' is-hollow' : ''}`;
        element.textContent = formatCount(entry.count);
        return { element, marker: new maplibregl.Marker({ element }).setLngLat(byKey.get(entry.key).lngLat) };
      }, (record, entry) => {
        record.element.textContent = formatCount(entry.count);
        record.marker.setLngLat(byKey.get(entry.key).lngLat);
      });

      syncMarkers(map, nameMarkers, plan.names, (entry) => {
        const element = document.createElement('div');
        element.className = 'news-map-place-label';
        const name = document.createElement('span');
        name.dir = 'auto';
        name.textContent = entry.name;
        const count = document.createElement('b');
        count.textContent = formatCount(entry.count);
        element.append(name, count);
        const right = entry.side === 'right';
        const marker = new maplibregl.Marker({ element, anchor: right ? 'left' : 'right', offset: [right ? entry.offset : -entry.offset, 0] })
          .setLngLat(byKey.get(entry.key).lngLat);
        return { element, name, count, side: entry.side, marker };
      }, (record, entry) => {
        if (record.side !== entry.side) return false;
        record.name.textContent = entry.name;
        record.count.textContent = formatCount(entry.count);
        record.marker.setOffset([entry.side === 'right' ? entry.offset : -entry.offset, 0]);
        record.marker.setLngLat(byKey.get(entry.key).lngLat);
        return true;
      });

      const paintIcon = (record, entry) => {
        record.element.style.background = eventTypeColor(entry.eventType);
        if (record.eventType !== entry.eventType) {
          record.element.innerHTML = eventTypeIconSvg(entry.eventType);
          record.eventType = entry.eventType;
        }
        record.marker.setOffset([0, -entry.offset]);
        record.marker.setLngLat(byKey.get(entry.key).lngLat);
      };
      syncMarkers(map, iconMarkers, plan.icons, (entry) => {
        const element = document.createElement('div');
        element.className = 'news-map-event-icon';
        const record = { element, eventType: null, marker: new maplibregl.Marker({ element, anchor: 'bottom' }) };
        paintIcon(record, entry);
        return record;
      }, paintIcon);

      const states = planCountryLabels(
        countryLabels.map((label) => ({ key: label.iso, text: label.element.textContent, ...map.project(label.lngLat) })),
        { zoom: map.getZoom(), obstacles: plan.obstacles },
      );
      states.forEach(({ state }, index) => {
        countryLabels[index].element.dataset.state = state;
      });
    };
    const scheduleOverlays = () => {
      if (!overlayFrame) overlayFrame = requestAnimationFrame(layoutOverlays);
    };
    map.on('render', scheduleOverlays);

    map.on('load', () => {
      map.addSource(POINTS_SOURCE, {
        type: 'geojson',
        data: pointsToGeoJSON(latest.current.points),
        cluster: true,
        clusterRadius: CLUSTER_RADIUS,
        clusterMaxZoom: CLUSTER_MAX_ZOOM,
        clusterProperties: CLUSTER_PROPERTIES,
      });
      addPointLayers(map, latest.current.mode);
      map.setFilter(LAYER_IDS.selected, ['==', ['get', 'place_key'], latest.current.selectedKey || '']);
      loadedRef.current = true;
      fitToPoints(map, latest.current.points, latest.current.fitKey);

      // Country names, on either basemap, as DOM markers in the interface
      // language (Intl.DisplayNames - no glyph files needed), so the
      // overlay layout can fade or hide them where they'd cover a point.
      fetch(COUNTRY_OUTLINES_URL)
        .then((response) => (response.ok ? response.json() : null))
        .then((data) => {
          if (!data || mapRef.current !== map) return;
          data.features.forEach((feature) => {
            const { iso, label_lon: lon, label_lat: lat } = feature.properties || {};
            if (!LABELED_COUNTRIES.has(iso) || !Number.isFinite(lon) || !Number.isFinite(lat)) return;
            const element = document.createElement('div');
            element.className = 'news-map-country-label';
            element.textContent = countryLabel(iso, locale);
            const marker = new maplibregl.Marker({ element }).setLngLat([lon, lat]).addTo(map);
            countryLabels.push({ iso, element, marker, lngLat: [lon, lat] });
          });
          scheduleOverlays();
        })
        .catch(() => {});
    });

    const showTooltip = (event, text) => {
      if (latest.current.pickActive) return;
      map.getCanvas().style.cursor = 'pointer';
      tooltip.setLngLat(event.lngLat).setText(text).addTo(map);
    };
    let reportedHover = null;
    const reportHover = (key) => {
      if (key === reportedHover) return;
      reportedHover = key;
      latest.current.onHover?.(key);
    };
    const hideTooltip = () => {
      map.getCanvas().style.cursor = latest.current.pickActive ? 'crosshair' : '';
      tooltip.remove();
      reportHover(null);
    };

    map.on('mousemove', LAYER_IDS.points, (event) => {
      const feature = event.features?.[0];
      if (!feature) return;
      showTooltip(event, latest.current.tooltipText(feature.properties));
      reportHover(feature.properties?.place_key || null);
    });
    map.on('mousemove', LAYER_IDS.clusters, (event) => {
      const feature = event.features?.[0];
      if (feature) showTooltip(event, latest.current.clusterTooltipText(feature.properties));
    });
    map.on('mouseleave', LAYER_IDS.points, hideTooltip);
    map.on('mouseleave', LAYER_IDS.clusters, hideTooltip);

    // Picking a location: any click, on a point or not, is the answer.
    map.on('click', (event) => {
      if (!latest.current.pickActive) return;
      latest.current.onPick?.({ lat: event.lngLat.lat, lon: event.lngLat.lng });
    });
    map.on('click', LAYER_IDS.points, (event) => {
      if (latest.current.pickActive) return;
      const key = event.features?.[0]?.properties?.place_key;
      if (key) latest.current.onSelect(key);
    });
    map.on('click', LAYER_IDS.clusters, async (event) => {
      const feature = event.features?.[0];
      if (!feature || latest.current.pickActive) return;
      try {
        const zoom = await map.getSource(POINTS_SOURCE).getClusterExpansionZoom(feature.properties.cluster_id);
        map.easeTo({ center: feature.geometry.coordinates, zoom });
      } catch {
        map.easeTo({ center: feature.geometry.coordinates, zoom: map.getZoom() + 2 });
      }
    });

    return () => {
      loadedRef.current = false;
      fittedKeyRef.current = null;
      if (overlayFrame) cancelAnimationFrame(overlayFrame);
      [...countMarkers.values(), ...nameMarkers.values(), ...iconMarkers.values(), ...countryLabels].forEach((record) => record.marker.remove());
      tooltip.remove();
      hoverRingRef.current?.remove();
      hoverRingRef.current = null;
      pulseMarkers.forEach((record) => record.marker.remove());
      pulseMarkers.clear();
      pickMarkerRef.current?.remove();
      pickMarkerRef.current = null;
      map.remove();
      mapRef.current = null;
    };
    // The parent re-keys this component when basemap or locale change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function fitToPoints(map, currentPoints, key) {
    if (!currentPoints?.length || fittedKeyRef.current === key) return;
    const bounds = pointsBounds(currentPoints);
    if (!bounds) return;
    fittedKeyRef.current = key;
    map.fitBounds(bounds, { padding: 60, maxZoom: 9, duration: 0 });
  }

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !loadedRef.current) return;
    map.getSource(POINTS_SOURCE)?.setData(pointsToGeoJSON(points));
    fitToPoints(map, points, fitKey);
  }, [points, fitKey]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !loadedRef.current) return;
    removePointLayers(map);
    addPointLayers(map, mode);
    map.setFilter(LAYER_IDS.selected, ['==', ['get', 'place_key'], latest.current.selectedKey || '']);
  }, [mode]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !loadedRef.current) return;
    map.setFilter(LAYER_IDS.selected, ['==', ['get', 'place_key'], selectedKey || '']);
    const point = (latest.current.points || []).find((item) => item.place_key === selectedKey);
    if (point) map.easeTo({ center: [Number(point.lon), Number(point.lat)], zoom: Math.max(map.getZoom(), SELECTED_MIN_ZOOM) });
  }, [selectedKey]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !loadedRef.current || !focus?.bounds) return;
    map.fitBounds(focus.bounds, { padding: 60, maxZoom: focus.maxZoom ?? 12, duration: 900 });
    // Only a new request moves the map - not a re-render carrying the old one.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus?.id]);

  useEffect(() => {
    const map = mapRef.current;
    const point = hoveredKey ? (points || []).find((item) => item.place_key === hoveredKey) : null;
    if (!map || !point || !Number.isFinite(Number(point.lat)) || !Number.isFinite(Number(point.lon))) {
      hoverRingRef.current?.remove();
      hoverRingRef.current = null;
      return;
    }
    const size = Math.round(circleRadius(point.article_count) * 2 + 12);
    if (!hoverRingRef.current) {
      const element = document.createElement('div');
      element.className = 'news-map-hover-ring';
      hoverRingRef.current = new maplibregl.Marker({ element });
    }
    const element = hoverRingRef.current.getElement();
    element.style.width = `${size}px`;
    element.style.height = `${size}px`;
    hoverRingRef.current.setLngLat([Number(point.lon), Number(point.lat)]).addTo(map);
  }, [hoveredKey, points]);

  useEffect(() => {
    const map = mapRef.current;
    const store = pulseMarkersRef.current;
    if (!map) return;
    const keep = new Set();
    (highlights || []).forEach((entry) => {
      const lat = Number(entry.lat);
      const lon = Number(entry.lon);
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
      keep.add(entry.place_key);
      let record = store.get(entry.place_key);
      if (!record) {
        const element = document.createElement('div');
        element.className = 'news-map-pulse';
        const badge = document.createElement('b');
        element.append(badge);
        record = { element, badge, marker: new maplibregl.Marker({ element }).setLngLat([lon, lat]).addTo(map) };
        store.set(entry.place_key, record);
      }
      const size = Math.round(circleRadius(entry.count) * 2 + 10);
      record.element.style.width = `${size}px`;
      record.element.style.height = `${size}px`;
      record.element.dataset.kind = entry.kind;
      record.badge.textContent = entry.badge;
      record.badge.title = highlightTitle ? highlightTitle(entry) : '';
      record.marker.setLngLat([lon, lat]);
    });
    store.forEach((record, key) => {
      if (keep.has(key)) return;
      record.marker.remove();
      store.delete(key);
    });
  }, [highlights, highlightTitle]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    map.getCanvas().style.cursor = pickActive ? 'crosshair' : '';
    if (pickActive) map.doubleClickZoom.disable();
    else map.doubleClickZoom.enable();
  }, [pickActive]);

  useEffect(() => {
    const map = mapRef.current;
    const lat = Number(pickMarker?.lat);
    const lon = Number(pickMarker?.lon);
    if (!map || !pickMarker || !Number.isFinite(lat) || !Number.isFinite(lon)) {
      pickMarkerRef.current?.remove();
      pickMarkerRef.current = null;
      return;
    }
    if (!pickMarkerRef.current) {
      const element = document.createElement('div');
      element.className = 'news-map-pick-marker';
      pickMarkerRef.current = new maplibregl.Marker({ element });
    }
    pickMarkerRef.current.setLngLat([lon, lat]).addTo(map);
  }, [pickMarker]);

  // The canvas stays LTR in an RTL page - map coordinates don't mirror -
  // while every text it shows is DOM text with its own direction.
  return <div ref={containerRef} className="news-map-canvas" dir="ltr" role="region" aria-label={ariaLabel} />;
}
