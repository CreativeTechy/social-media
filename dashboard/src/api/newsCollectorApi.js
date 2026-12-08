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
