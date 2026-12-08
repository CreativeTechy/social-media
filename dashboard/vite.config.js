import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// Backend (FastAPI / main.py) base URL. Defaults to the local uvicorn server.
// In production set VITE_API_TARGET (or deploy the backend and proxy at the edge).
const API_TARGET = process.env.VITE_API_TARGET || 'http://localhost:8000'

const MAP_TILES_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../storage/map-tiles')

// Dev-server twin of nginx/default.conf's /map-tiles/ location: serves the
// operator's offline .pmtiles basemap (and glyphs) from storage/map-tiles,
// honoring the HTTP range requests the pmtiles reader is built on. A missing
// file is a plain 404, which the news map treats as "no tiles installed".
function mapTilesDevServer() {
  return {
    name: 'map-tiles-dev-server',
    configureServer(server) {
      server.middlewares.use('/map-tiles', (req, res, next) => {
        const relative = decodeURIComponent((req.url || '/').split('?')[0]).replace(/^\/+/, '')
        const file = path.resolve(MAP_TILES_DIR, relative)
        if (!file.startsWith(MAP_TILES_DIR + path.sep)) return next()
        let stat
        try {
          stat = fs.statSync(file)
        } catch {
          res.statusCode = 404
          return res.end()
        }
        if (!stat.isFile()) {
          res.statusCode = 404
          return res.end()
        }
        res.setHeader('Accept-Ranges', 'bytes')
        res.setHeader('Content-Type', file.endsWith('.pbf') ? 'application/x-protobuf' : 'application/octet-stream')
        const match = /^bytes=(\d*)-(\d*)$/.exec(req.headers.range || '')
        if (!match) {
          res.setHeader('Content-Length', stat.size)
          return fs.createReadStream(file).pipe(res)
        }
        const start = match[1] === '' ? Math.max(0, stat.size - Number(match[2])) : Number(match[1])
        const end = match[1] !== '' && match[2] !== '' ? Math.min(Number(match[2]), stat.size - 1) : stat.size - 1
        if (start > end || start >= stat.size) {
          res.statusCode = 416
          res.setHeader('Content-Range', `bytes */${stat.size}`)
          return res.end()
        }
        res.statusCode = 206
        res.setHeader('Content-Range', `bytes ${start}-${end}/${stat.size}`)
        res.setHeader('Content-Length', end - start + 1)
        return fs.createReadStream(file, { start, end }).pipe(res)
      })
    },
  }
}

// https://vite.dev/config/ / https://vitest.dev/config/
export default defineConfig({
  plugins: [react(), mapTilesDevServer()],
  // ES-module workers: MapLibre starts any worker URL not ending in .cjs as
  // `type: 'module'` (see src/lib/maplibreWorker.js).
  worker: { format: 'es' },
  server: {
    proxy: {
      '/scrape': { target: API_TARGET, changeOrigin: true },
      '/api': { target: API_TARGET, changeOrigin: true },
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: './src/test/setup.js',
    globals: true,
  },
})
