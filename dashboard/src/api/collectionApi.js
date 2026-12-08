/**
 * Client for online collection (integration phase 03): collection sources
 * (/api/sources), their project links (/api/projects/{id}/collection-sources),
 * collection runs (/api/collection-runs) and an article's collection
 * provenance. Distinct from pipelineRunsApi.js - analysis runs - and from
 * projectsApi's listProjectSources (the Sources intelligence page).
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

export const listProjectCollectionSources = (projectId) =>
  request(`/projects/${projectId}/collection-sources`).then((p) => p.sources || []);

export const createSource = (source) => request('/sources', { method: 'POST', body: source }).then((p) => p.source);

export const linkProjectSource = (projectId, sourceId) =>
  request(`/projects/${projectId}/collection-sources/${sourceId}`, { method: 'POST' }).then((p) => p.sources || []);

export const unlinkProjectSource = (projectId, sourceId) =>
  request(`/projects/${projectId}/collection-sources/${sourceId}`, { method: 'DELETE' }).then((p) => p.sources || []);

export const listCollectionRuns = ({ projectId, limit = 20 } = {}) => {
  const params = new URLSearchParams({ limit: String(limit) });
  if (projectId != null) params.set('project_id', String(projectId));
  return request(`/collection-runs?${params}`).then((p) => p.runs || []);
};

export const startCollectionRun = (projectId, { sourceIds, options } = {}) =>
  request('/collection-runs', {
    method: 'POST',
    body: { project_id: projectId, ...(sourceIds ? { source_ids: sourceIds } : {}), ...(options ? { options } : {}) },
  });

export const getCollectionRun = (runId) => request(`/collection-runs/${encodeURIComponent(runId)}`);

export const stopCollectionRun = (runId) =>
  request(`/collection-runs/${encodeURIComponent(runId)}/stop`, { method: 'POST' }).then((p) => p.run);

export const listCollectionRunArticles = (runId, { limit = 50, offset = 0 } = {}) =>
  request(`/collection-runs/${encodeURIComponent(runId)}/articles?limit=${limit}&offset=${offset}`).then((p) => p.articles || []);

export const getArticleCollectionProvenance = (articleId) =>
  request(`/articles/${articleId}/collection-provenance`);

export const ACTIVE_COLLECTION_STATUSES = new Set(['queued', 'running']);

export const retryCollectionRun = (runId) =>
  request(`/collection-runs/${encodeURIComponent(runId)}/retry`, { method: 'POST' });

export const listCollectionRunScreenings = (runId) =>
  request(`/collection-runs/${encodeURIComponent(runId)}/screenings`).then((p) => p.screenings || []);

export const getCollectionSchedule = (projectId) =>
  request(`/projects/${projectId}/collection-schedule`).then((p) => p.schedule);

export const saveCollectionSchedule = (projectId, schedule) =>
  request(`/projects/${projectId}/collection-schedule`, { method: 'PUT', body: schedule }).then((p) => p.schedule);

export const getCollectionHealth = () => request('/collection/health');

export const RETRYABLE_COLLECTION_STATUSES = new Set(['failed', 'partial', 'cancelled']);
