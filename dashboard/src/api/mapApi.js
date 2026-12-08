/**
 * Client for the news map (backend services/geo/): the map's points for a
 * project and scope, and the locations-only backfill that fills it for
 * articles analyzed before the location stage existed.
 *
 * Same request() shape and `{ error, detail }` failure convention as
 * articlesApi.js.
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

function query(params = {}) {
  const search = new URLSearchParams(
    Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  ).toString();
  return search ? `?${search}` : '';
}

/** `params`: period | run_id, roles ("event_site" | "all" | a comma list), locale, and any chart bucket. */
export const getProjectMap = (projectId, params, signal) =>
  request(`/projects/${projectId}/map${query(params)}`, { signal });

/** Gazetteer places matching `query` (the Articles page's place filter). */
export const searchPlaces = (projectId, text, signal) =>
  request(`/projects/${projectId}/places?q=${encodeURIComponent(text)}`, { signal });
/** The gazetteer places nearest a clicked point (`lat`, `lon`), those named like `mention` first. */
export const getNearbyPlaces = (projectId, params, signal) =>
  request(`/projects/${projectId}/locations/nearby${query(params)}`, { signal });
/**
 * Correct an unplaced mention: `{ mention, parent_hint, country_hint, place_key }`,
 * `place_key: null` for "not a place". Answers `{ override_id, created, version, articles, place, reresolved }`
 * (`articles`: how many articles the correction now decides).
 */
export const setPlaceOverride = (projectId, body) =>
  request(`/projects/${projectId}/locations/overrides`, { method: 'POST', body });
/** Undo a correction this page made: `version` is the one its answer gave (409 once someone replaced it). */
export const undoPlaceOverride = (projectId, overrideId, version) =>
  request(`/projects/${projectId}/locations/overrides/${overrideId}${query({ version })}`, { method: 'DELETE' });

export const startLocationBackfill = (projectId) =>
  request(`/projects/${projectId}/locations/backfill`, { method: 'POST' });
export const getLocationBackfill = (projectId, jobId, signal) =>
  request(`/projects/${projectId}/locations/backfill/${jobId}`, { signal });
export const cancelLocationBackfill = (projectId, jobId) =>
  request(`/projects/${projectId}/locations/backfill/${jobId}/cancel`, { method: 'POST' });
