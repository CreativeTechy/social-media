/**
 * Client for a project's incidents (backend services/incidents/): one real
 * event reported by many outlets - grouped by place, day and actors, rules
 * only, recomputed at the end of every analysis run.
 *
 * Same request() shape and `{ error, detail }` failure convention as
 * actorsApi.js.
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

/**
 * One page of incidents, busiest first: `limit` from `offset`, plus `total`
 * (how many match, to page through) and project-wide `counts`.
 * `conflictsOnly` and the search (`q` over title and place, widened by
 * `eventTypes` - the types whose label matches `q` in the interface
 * language) and the date range (`dateFrom`/`dateTo`, inclusive "YYYY-MM-DD",
 * either may be open - incidents whose event days overlap it) are applied on
 * the server, so a match is found however far down the size order it sits.
 */
export const listProjectIncidents = (projectId, {
  limit = 25, offset = 0, conflictsOnly = false, q = '', eventTypes = [], dateFrom = '', dateTo = '',
} = {}, signal) => {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (conflictsOnly) params.set('conflicts_only', 'true');
  if (dateFrom) params.set('date_from', dateFrom);
  if (dateTo) params.set('date_to', dateTo);
  if (q) params.set('q', q);
  if (q && eventTypes.length) params.set('event_types', eventTypes.join(','));
  return request(`/projects/${projectId}/incidents?${params}`, { signal });
};

export const getProjectIncident = (projectId, incidentKey, signal) =>
  request(`/projects/${projectId}/incidents/${encodeURIComponent(incidentKey)}`, { signal });

/** The incident an article is part of: `{ incident: summary | null }`. */
export const getArticleIncident = (projectId, articleId, signal) =>
  request(`/projects/${projectId}/articles/${articleId}/incident`, { signal });

/** Regroup now (rules only, no LLM call): `{ written }`. */
export const recomputeProjectIncidents = (projectId) =>
  request(`/projects/${projectId}/incidents/recompute`, { method: 'POST' });

/**
 * Starts the Incidents page's "Export PDF" as a background job: the
 * incidents the same filters list (`conflictsOnly`, `q` + `eventTypes`,
 * `dateFrom`/`dateTo`), each with its dates, certainty, places,
 * actors/people and articles, with titles and names put in `locale`
 * first. `eventTypeLabels` ({key: label}) names event types the way the
 * dashboard does - the built-in labels live only in its catalogs.
 * Resolves the job: `{ export_id, status, stage, done, total, error, filename }`.
 */
export const startIncidentsExport = (projectId, {
  conflictsOnly = false, q = '', eventTypes = [], dateFrom = '', dateTo = '', locale = 'en', eventTypeLabels = {},
} = {}) => {
  const params = new URLSearchParams({ locale });
  if (conflictsOnly) params.set('conflicts_only', 'true');
  if (q) params.set('q', q);
  if (q && eventTypes.length) params.set('event_types', eventTypes.join(','));
  if (dateFrom) params.set('date_from', dateFrom);
  if (dateTo) params.set('date_to', dateTo);
  return request(`/projects/${projectId}/incidents/exports?${params}`, {
    method: 'POST', body: { event_type_labels: eventTypeLabels },
  });
};

/** The export job's current state (same shape as startIncidentsExport). */
export const getIncidentsExport = (projectId, exportId) =>
  request(`/projects/${projectId}/incidents/exports/${encodeURIComponent(exportId)}`);

/** A finished export's PDF as a Blob. */
export async function downloadIncidentsExport(projectId, exportId) {
  const response = await fetch(`${BASE}/projects/${projectId}/incidents/exports/${encodeURIComponent(exportId)}/file`, {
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
