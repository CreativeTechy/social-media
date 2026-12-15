/**
 * Client for the AI News Collector (integration phase 04): a project's
 * briefing history, one briefing's detail (steps, candidates, screening,
 * saved articles) and the project's News Collector settings. A briefing is
 * produced inside a collection run (collectionApi.js) - there is no
 * separate start route.
 */

import { apiErrorFromPayload } from '../lib/apiError.js';

const BASE = '/api';

async function request(path, { method = 'GET', body } = {}) {
  const response = await fetch(`${BASE}${path}`, {
    method,
    credentials: 'include',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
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
    // main.py wraps HTTPException as {"error": detail}; keep the stable code.
    error.detail = payload?.error ?? payload?.detail;
    throw error;
  }
  return payload ?? {};
}

export const listNewsCollectorRuns = (projectId, { limit = 20, offset = 0 } = {}) => {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  return request(`/projects/${projectId}/news-collector/runs?${params}`)
    .then((p) => ({ runs: p.runs || [], total: p.total ?? (p.runs || []).length }));
};

export const getNewsCollectorRun = (briefingId) =>
  request(`/news-collector/runs/${encodeURIComponent(briefingId)}`);

export const getNewsCollectorSettings = (projectId) =>
  request(`/projects/${projectId}/news-collector/settings`);

export const saveNewsCollectorSettings = (projectId, settings) =>
  request(`/projects/${projectId}/news-collector/settings`, { method: 'PUT', body: settings });

/** A day's briefing (`date`/`language` optional: the server picks the newest day with items). */
export const getNewsCollectorDay = (projectId, { date, language } = {}) => {
  const params = new URLSearchParams();
  if (date) params.set('date', date);
  if (language) params.set('language', language);
  const query = params.toString();
  return request(`/projects/${projectId}/news-collector${query ? `?${query}` : ''}`);
};

/** The portable export of a day's briefing: [{title, text, published_date, source_url, topic, topic_label}]. */
export const exportNewsCollectorDay = (projectId, { date, language }) => {
  const params = new URLSearchParams({ date, language, format: 'compact' });
  return request(`/projects/${projectId}/news-collector?${params}`);
};

/** The collector's stages, prompts and settings, for a project when given. */
export const getNewsCollectorWorkflow = (projectId) =>
  request(`/news-collector/workflow${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`);
