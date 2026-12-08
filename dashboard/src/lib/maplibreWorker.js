// MapLibre's web worker, as an entry Vite bundles on its own (imported with
// `?worker&url` in components/map/NewsMapCanvas.jsx and handed to
// maplibregl.setWorkerUrl()). MapLibre otherwise locates its worker next to
// its own module file - maplibre-gl-worker.mjs, which imports
// maplibre-gl-shared.mjs - and neither Vite's dev pre-bundling nor the
// production build keeps that pair beside it, so the map silently never
// draws its sources.
import MapLibreWorker from 'maplibre-gl/dist/maplibre-gl-worker.mjs';

// Referenced, not just imported: maplibre-gl's package.json declares its
// dist files side-effect free, so a bare `import '...'` is tree-shaken away
// along with the worker's own startup code (`self.worker = new Worker(self)`).
self.MapLibreWorker = MapLibreWorker;
