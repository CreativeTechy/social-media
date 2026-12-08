import * as maplibregl from 'maplibre-gl';
import { Protocol } from 'pmtiles';
import maplibreWorkerUrl from './maplibreWorker.js?worker&url';
import { MAP_RTL_PLUGIN_URL } from './newsMap.js';

// Registered once per page load: MapLibre keeps its worker URL, protocols
// and the RTL plugin globally, and registering a protocol or the plugin
// twice throws. Shared by the news map page and the report's map snapshots
// (mapSnapshots.js), which can both run in one page load.
let pmtilesRegistered = false;
let rtlPluginRequested = false;

export function ensureMapGlobals(basemap) {
  if (!pmtilesRegistered) {
    maplibregl.setWorkerUrl(maplibreWorkerUrl);
    maplibregl.addProtocol('pmtiles', new Protocol().tile);
    pmtilesRegistered = true;
  }
  if (basemap?.rtlPlugin && !rtlPluginRequested) {
    rtlPluginRequested = true;
    maplibregl.setRTLTextPlugin(MAP_RTL_PLUGIN_URL, true).catch(() => {});
  }
}
