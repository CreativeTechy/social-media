/**
 * Client for the Newspaper page (backend services/reports/newspaper.py).
 *
 * Same request() shape and `{ error, detail }` failure convention as
 * eventsApi.js. The GET is read-only - the day's latest saved edition, its
 * freshness and any generation in flight - and never starts a generation or
 * a translation; writing an edition is an explicit POST that runs in the
 * background and is polled by id.
 */

import { apiErrorFromPayload } from '../lib/apiError.js';

const BASE = '/api/projects';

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

function query(params) {
  const search = new URLSearchParams();
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') search.set(key, value);
  });
  const text = search.toString();
  return text ? `?${text}` : '';
}

/** `{ period, edition_date, edition_end, default_date, today, nation, edition, freshness, generation, last_failure }`.
 *  `period` is `day` (default) or `week`; `date` is YYYY-MM-DD - the day, or
 *  any day of the Monday-Sunday week (unset = yesterday / the last complete
 *  week in the server's REPORT_TIMEZONE). */
export const getNewspaper = (projectId, { date, locale, period } = {}, signal) =>
  request(`/${projectId}/newspaper${query({ date, locale, period })}`, { signal });

/** Starts writing the day's or week's edition; resolves `{ generation, deduplicated }`. */
export const startNewspaper = (projectId, { date, locale, period } = {}) =>
  request(`/${projectId}/newspaper${query({ date, locale, period })}`, { method: 'POST' });

export const getNewspaperGeneration = (projectId, generationId, signal) =>
  request(`/${projectId}/newspaper/generations/${encodeURIComponent(generationId)}`, { signal });

/** Days (or weeks, by `period`) with a saved edition, newest first:
 *  `{ editions: [{ id, edition_date, period, generated_at }] }`. */
export const listNewspaperEditions = (projectId, period, signal) =>
  request(`/${projectId}/newspaper/editions${query({ period })}`, { signal });

/** Starts (or joins) rendering one saved edition into `locale` in the
 *  background - the same edition, never a new one. Resolves
 *  `{ edition_id, output, translation: { status } }`: `output` is set once
 *  `status` is `translated`; `running` means poll getNewspaperTranslation. */
export const translateNewspaper = (projectId, editionId, locale, signal) =>
  request(`/${projectId}/newspaper/${encodeURIComponent(editionId)}/translations${query({ locale })}`, {
    method: 'POST', signal,
  });

/** The translation's state without starting one (same shape as above). */
export const getNewspaperTranslation = (projectId, editionId, locale, signal) =>
  request(`/${projectId}/newspaper/${encodeURIComponent(editionId)}/translations${query({ locale })}`, { signal });

/** `{ nation: { name_en, name_ar, country, aliases, configured } }`. */
export const getNewspaperSettings = (projectId, signal) =>
  request(`/${projectId}/newspaper/settings`, { signal });

export const saveNewspaperSettings = (projectId, nation) =>
  request(`/${projectId}/newspaper/settings`, { method: 'PUT', body: { nation } });

/** Starts the PDF export of one saved edition; resolves the export job. */
export const startNewspaperExport = (projectId, editionId, locale) =>
  request(`/${projectId}/newspaper/exports${query({ edition_id: editionId, locale })}`, { method: 'POST' });

export const getNewspaperExport = (projectId, exportId) =>
  request(`/${projectId}/newspaper/exports/${encodeURIComponent(exportId)}`);

/** A finished export's PDF as a Blob. */
export async function downloadNewspaperExport(projectId, exportId) {
  const response = await fetch(`${BASE}/${projectId}/newspaper/exports/${encodeURIComponent(exportId)}/file`, {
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
