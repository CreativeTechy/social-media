/**
 * The unified Runs view (GET /api/runs, backend services/pipeline/runs_api.py):
 * analysis and collection runs in one list. Ids of the two kinds are
 * independent, so an entry is always handled through its `kind` - its own
 * `detail_path`, and the stop route of its own kind - never by id alone.
 */
import { apiErrorFromPayload } from '../lib/apiError.js';
import { stopPipelineRun } from './pipelineRunsApi.js';
import { stopCollectionRun } from './collectionApi.js';

async function request(path, { method = 'GET', body } = {}) {
  const response = await fetch(`/api${path}`, {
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
    throw error;
  }
  return payload ?? {};
}

export function listRuns({ projectId, kind, limit = 50 } = {}) {
  const params = new URLSearchParams({ limit: String(limit) });
  if (projectId != null && projectId !== '') params.set('project_id', String(projectId));
  if (kind) params.set('kind', kind);
  return request(`/runs?${params.toString()}`);
}

/** Every visible run, of either kind, with this id: `{matches, ambiguous}`. */
export const lookupRun = (runId) => request(`/runs/lookup/${encodeURIComponent(runId)}`);

export function stopRun(entry) {
  if (entry?.kind === 'collection') return stopCollectionRun(entry.id);
  if (entry?.kind === 'analysis') return stopPipelineRun(entry.id);
  return Promise.reject(new Error(`Unknown run kind: ${entry?.kind}`));
}

/**
 * Starts a run: `mode` is 'full' (collect, screen, analyze), 'collect' or
 * 'analyze'; `scope` 'pending' or 'all' (re-analyze everything) is what the
 * analysis stage covers. Resolves `{run_id, started, detail_path, ...}`; an
 * already-active run for the project comes back with `started: false`.
 */
export const startRun = ({ projectId, mode, scope = 'pending' }) =>
  request('/runs', { method: 'POST', body: { project_id: Number(projectId), mode, scope } });
