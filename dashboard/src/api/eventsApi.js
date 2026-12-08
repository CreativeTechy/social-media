/**
 * Client for the Events page's PDF export (backend
 * services/events/events_export.py). The page's map and list themselves
 * come from mapApi.js and articlesApi.js.
 *
 * Same request() shape and `{ error, detail }` failure convention as
 * incidentsApi.js.
 */

import { apiErrorFromPayload } from '../lib/apiError.js';

const BASE = '/api';

async function request(path, { method = 'GET', body, signal } = {}) {
  const response = await fetch(`${BASE}${path}`, {
    method,
    credentials: 'include',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
    signal,
  });

  let payload;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }

  if (!response.ok) {
    const error = apiErrorFromPayload(payload, `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return payload ?? {};
}

/** The event types the project's articles report, busiest first:
 * `{ types: [{ type, total }] }`. `date` (the "from..to" bucket) narrows
 * the counts to a period. */
export const getProjectEventTypes = (projectId, { date = '' } = {}, signal) => {
  const params = new URLSearchParams();
  if (date) params.set('date', date);
  const search = params.toString();
  return request(`/projects/${projectId}/events/types${search ? `?${search}` : ''}`, { signal });
};

/**
 * Starts the Events page's "Export PDF" as a background job: the map and
 * the event articles the page's filters show (`eventType` - '' for every
 * type -, the `date` bucket, a `place` picked on the map, the list's
 * `search` - with `searchEventTypes`, the comma-separated event types whose
 * label matched it), with titles,
 * "what happened" and place names put in `locale` first. `eventTypeLabels`
 * ({key: label}) names event types the way the dashboard does; `mapImages`
 * ({region key: base64 PNG}, lib/mapSnapshots.js) are the map pictures - the
 * PDF draws its own for any country without one.
 * Resolves the job: `{ export_id, status, stage, done, total, error, filename }`.
 */
export const startEventsExport = (projectId, {
  eventType = '', date = '', place = '', search = '', searchEventTypes = '', locale = 'en',
  eventTypeLabels = {}, mapImages = {},
} = {}) => {
  const params = new URLSearchParams({ locale });
  if (search) params.set('search', search);
  if (search && searchEventTypes) params.set('search_event_types', searchEventTypes);
  if (eventType) params.set('event_type', eventType);
  if (date) params.set('date', date);
  if (place) params.set('place', place);
  return request(`/projects/${projectId}/events/exports?${params}`, {
    method: 'POST', body: { event_type_labels: eventTypeLabels, map_images: mapImages },
  });
};

/** The export job's current state (same shape as startEventsExport). */
export const getEventsExport = (projectId, exportId) =>
  request(`/projects/${projectId}/events/exports/${encodeURIComponent(exportId)}`);

/** A finished export's PDF as a Blob. */
export async function downloadEventsExport(projectId, exportId) {
  const response = await fetch(`${BASE}/projects/${projectId}/events/exports/${encodeURIComponent(exportId)}/file`, {
    credentials: 'include',
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    const error = apiErrorFromPayload(payload, `Download failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return response.blob();
}
