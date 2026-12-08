/**
 * Client for a project's sentiment point of view (backend
 * services/projects/sentiment_pov.py): the one country or party whose
 * interests the second sentiment reading is judged from. Set on the
 * Settings page; read by the dashboard through the intelligence response.
 *
 * Same request() shape and `{ error, detail }` failure convention as
 * newspaperApi.js.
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

/** `{ point_of_view: { name_en, name_ar, country, aliases, description, configured, key, updated_at } }`. */
export const getSentimentPov = (projectId, signal) =>
  request(`/${projectId}/sentiment-point-of-view`, { signal });

/** Sets it; both names empty clears it. Resolves `{ point_of_view }`. */
export const saveSentimentPov = (projectId, pointOfView) =>
  request(`/${projectId}/sentiment-point-of-view`, { method: 'PUT', body: { point_of_view: pointOfView } });

export const clearSentimentPov = (projectId) =>
  request(`/${projectId}/sentiment-point-of-view`, { method: 'DELETE' });
