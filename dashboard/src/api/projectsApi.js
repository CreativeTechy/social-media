/**
 * Client for project CRUD, linkage, and intelligence-report endpoints.
 *
 * Most of these share the same request() shape as competitorApi.js/
 * projectDocumentsApi.js/adminApi.js/pipelineRunsApi.js - see those for the
 * `{ error, detail }` failure convention. getKeywordExistence() and
 * getTrendSummary() keep their own bespoke handling instead (see each) since
 * their backend routes don't follow that convention exactly.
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
    payload = null; // empty or non-JSON body (e.g. 204, or an HTML error page)
  }

  if (!response.ok) {
    const error = apiErrorFromPayload(payload, `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return payload ?? {};
}

/** Layers a client-side deadline on top of a caller's own AbortSignal (used
 *  for cancel-on-unmount/project-switch elsewhere in this file), so a stuck
 *  request - the provider hanging instead of erroring - eventually fails
 *  visibly instead of leaving the UI "loading" forever. The timeout fires as
 *  a distinct `TimeoutError`, not the generic `AbortError` a real cancel
 *  produces, so callers can tell "the user navigated away" (ignore) from
 *  "this genuinely took too long" (show a message) apart in their catch.
 *  Kept local to the two idea-comparison calls that use it below rather than
 *  folded into request() - those are the only calls here that can run an
 *  open-ended LLM batch server-side; the rest are ordinary CRUD.
 *
 *  Returns `{ signal, cancel }` rather than just the signal - the caller
 *  MUST call `cancel()` once its request settles (success or failure), or
 *  the timer keeps running for the full `ms` on every completed request
 *  instead of just the ones that actually stall. */
function withDeadline(signal, ms) {
  const controller = new AbortController();
  if (signal) {
    if (signal.aborted) controller.abort(signal.reason);
    else signal.addEventListener('abort', () => controller.abort(signal.reason), { once: true });
  }
  const timer = setTimeout(
    () => controller.abort(new DOMException('The request took too long and was stopped.', 'TimeoutError')),
    ms,
  );
  return { signal: controller.signal, cancel: () => clearTimeout(timer) };
}

// Comfortably above the backend's own IDEA_COMPARISON_REGENERATE_TIMEOUT_SECONDS
// (180s default) for the all-clusters call, so the backend's own partial-result
// response is the common outcome and this is a last-resort fallback, not the
// usual path. The single-cluster regenerate only ever spends one LLM call
// (bounded by LLM_REQUEST_TIMEOUT_SECONDS plus one retry), so it gets a
// shorter ceiling.
const IDEA_COMPARISONS_REGENERATE_TIMEOUT_MS = 220_000;
const IDEA_COMPARISON_REGENERATE_TIMEOUT_MS = 150_000;

function query(params = {}) {
  const search = new URLSearchParams(
    Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  ).toString();
  return search ? `?${search}` : '';
}

/** create/update/delete/suggest below report some failures (invalid payload,
 *  a DB connection problem, a missing project name) as a 200 response
 *  carrying `{ error, detail }` rather than an HTTPException - a plain
 *  `response.ok` check would treat those as success. This mirrors request()
 *  but also throws on a 200 that carries `error`, joining `error`/`detail`
 *  the same way App.jsx's old formatApiError() did. */
async function requestSoftError(path, { method = 'GET', body } = {}, fallback) {
  const response = await fetch(`${BASE}${path}`, {
    method,
    credentials: 'include',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data?.error) {
    throw apiErrorFromPayload(data, `${fallback} (${response.status})`);
  }
  return data;
}

// --- projects --------------------------------------------------------------
export const listProjects = (params) => request(query(params));
export const createProject = (body) => requestSoftError('', { method: 'POST', body }, 'Failed to add project');
export const updateProject = (projectId, body) =>
  requestSoftError(`/${projectId}`, { method: 'PUT', body }, 'Failed to update project');
export const deleteProject = (projectId) =>
  requestSoftError(`/${projectId}`, { method: 'DELETE' }, 'Failed to delete project');
export const setProjectUsers = (projectId, userIds) =>
  requestSoftError(`/${projectId}/users`, { method: 'POST', body: { user_ids: userIds } }, 'Failed to update linked users');
export const suggestProjectMetadata = (body) =>
  requestSoftError('/suggest', { method: 'POST', body }, 'Failed to generate suggestions');

// --- intelligence & reports --------------------------------------------------
export const getProjectIntelligence = (projectId, params) => request(`/${projectId}/intelligence${query(params)}`);
export const listIdeaClusters = (projectId, params, signal) =>
  request(`/${projectId}/idea-clusters${query(params)}`, { signal });
export const listIdeaClusterArticles = (projectId, clusterId, params) =>
  request(`/${projectId}/idea-clusters/${clusterId}/articles${query(params)}`);
export const getEvidenceWorkspace = (projectId, params, signal) =>
  request(`/${projectId}/evidence${query(params)}`, { signal });
export const getEvidenceClaim = (projectId, claimId, signal) =>
  request(`/${projectId}/evidence/claims/${claimId}`, { signal });
export const compareEvidenceRuns = (projectId, params, signal) =>
  request(`/${projectId}/evidence/compare${query(params)}`, { signal });
export const reviewEvidenceClaim = (projectId, claimId, body) =>
  request(`/${projectId}/evidence/claims/${claimId}/review`, { method: 'POST', body });
export const reviewEvidenceRelevance = (projectId, claimId, body) =>
  request(`/${projectId}/evidence/claims/${claimId}/relevance-review`, { method: 'POST', body });
export const reviewEvidenceProvenance = (projectId, articleId, body) =>
  request(`/${projectId}/evidence/articles/${articleId}/provenance-review`, { method: 'POST', body });
export const reviewEvidenceArticleScreening = (projectId, runId, articleId, body) =>
  request(`/${projectId}/evidence/runs/${runId}/articles/${articleId}/screening-review`, { method: 'POST', body });
export const retryEvidenceRun = (projectId, runId) =>
  request(`/${projectId}/evidence/runs/${runId}/retry`, { method: 'POST' });
export const updateEvidenceScope = (projectId, runId, body) =>
  request(`/${projectId}/evidence/runs/${runId}/scope`, { method: 'PUT', body });
export const listProjectSources = (projectId, { limit, offset } = {}) => (
  request(`/${projectId}/sources${query({ limit, offset })}`)
);
/** Sets one Sources-tab group's trust tier (see backend's source_trust.py).
 *  `key`/`type` are a source group's own fields, exactly as listProjectSources()
 *  returns them - there is no separate trust-management page or endpoint. */
export const setSourceTrust = (projectId, { key, type, tier, reason }) => (
  request(`/${projectId}/sources/trust`, { method: 'POST', body: { key, type, tier, reason } })
);
/** Sets one Sources-tab group's owner type / home country / alignment
 *  (backend's source_profile.py). A reason is required, like a trust change. */
export const setSourceProfile = (projectId, { key, owner_type, home_country, alignment, reason }) => (
  request(`/${projectId}/sources/profile`, { method: 'POST', body: { key, owner_type, home_country, alignment, reason } })
);

/** Cross-source idea comparison cards (see backend/services/articles/idea_comparisons.py).
 *  Like getTrendSummary(), a 200 response can still carry a soft `{ error }`
 *  (an LLM failure during `regenerate`) alongside whatever was already
 *  cached - returns { ok, data } so the caller can show both. */
export async function getIdeaComparisons(projectId, { regenerate, run_id, locale } = {}, signal) {
  const deadline = regenerate ? withDeadline(signal, IDEA_COMPARISONS_REGENERATE_TIMEOUT_MS) : null;
  try {
    const response = await fetch(`${BASE}/${projectId}/idea-comparisons${query({ regenerate, run_id, locale })}`, {
      signal: deadline ? deadline.signal : signal,
    });
    const data = await response.json().catch(() => ({}));
    return { ok: response.ok && !data?.error, data };
  } finally {
    deadline?.cancel();
  }
}

export const getIdeaComparison = (projectId, clusterId, { run_id, locale } = {}, signal) =>
  request(`/${projectId}/idea-comparisons/${clusterId}${query({ run_id, locale })}`, { signal });
export const createIdeaComparisonFact = (projectId, clusterId, body) =>
  request(`/${projectId}/idea-comparisons/${clusterId}/facts`, { method: 'POST', body });
export const updateIdeaComparisonFact = (projectId, clusterId, factId, body) =>
  request(`/${projectId}/idea-comparisons/${clusterId}/facts/${factId}`, { method: 'PUT', body });
export const deleteIdeaComparisonFact = (projectId, clusterId, factId) =>
  request(`/${projectId}/idea-comparisons/${clusterId}/facts/${factId}`, { method: 'DELETE' });
export async function regenerateIdeaComparison(projectId, clusterId, { run_id } = {}) {
  const deadline = withDeadline(undefined, IDEA_COMPARISON_REGENERATE_TIMEOUT_MS);
  try {
    return await request(`/${projectId}/idea-comparisons/${clusterId}/regenerate${query({ run_id })}`, {
      method: 'POST', signal: deadline.signal,
    });
  } finally {
    deadline.cancel();
  }
}

/** Unlike the rest of this module, a non-2xx here just means "couldn't reach
 *  the keyword-existence route at all" - the thrown message is a generic
 *  status-code string rather than anything read from the response body (this
 *  route doesn't carry a caller-facing error message the way the others do). */
export async function getKeywordExistence(projectId, params) {
  const response = await fetch(`${BASE}/${projectId}/keyword-existence${query(params)}`);
  if (!response.ok) throw new Error(`Keyword existence request failed: ${response.status}`);
  return response.json();
}

/** The backend can return this with a 200 status AND an `error` field (an
 *  LLM failure reported as a soft error, not an HTTPException) - so unlike
 *  every other export here, a successful HTTP response isn't the same thing
 *  as a successful result. Returns { ok, data } so the caller decides. */
export async function getTrendSummary(projectId, params) {
  const response = await fetch(`${BASE}/${projectId}/trend-summary${query(params)}`);
  const data = await response.json().catch(() => ({}));
  return { ok: response.ok && !data?.error, data };
}

/** Selected analysis run compared with the immediately preceding eligible
 * run. The response may be `unavailable` or `llm_failed` while still carrying
 * verified metrics, so callers inspect its status rather than treating those
 * states as transport failures. */
export const getReportVariation = (projectId, params, signal) =>
  request(`/${projectId}/reports/variation${query(params)}`, { signal });

/** AI Predictions (backend services/reports/predictions.py). The GET is
 *  read-only - the scope's latest saved version for this horizon, its
 *  freshness, and any generation in flight - and never starts a generation
 *  or a translation; generating is an explicit POST that runs in the
 *  background and is polled by id. */
export const getReportPredictions = (projectId, params, signal) =>
  request(`/${projectId}/reports/predictions${query(params)}`, { signal });
export const startReportPredictions = (projectId, params) =>
  request(`/${projectId}/reports/predictions${query(params)}`, { method: 'POST' });
export const getReportPredictionGeneration = (projectId, generationId, signal) =>
  request(`/${projectId}/reports/predictions/generations/${encodeURIComponent(generationId)}`, { signal });
/** Renders one saved version into `locale` (the same forecast, never a new one). */
export const translateReportPredictions = (projectId, versionId, locale, signal) =>
  request(`/${projectId}/reports/predictions/${encodeURIComponent(versionId)}/translations${query({ locale })}`, {
    method: 'POST', signal,
  });

/** Reports page's "Export Summary" button, as a background job so the page
 *  can show which step a slow export is on (main.py's summary-exports
 *  routes). A non-ok response is plain JSON (the usual {error, detail}
 *  shape); its server message is kept on `error.detail`, apart from the
 *  generic fallback, so the caller can show it next to a translated one. */
async function summaryExportRequest(path, { method = 'GET', as = 'json', body } = {}) {
  const response = await fetch(`${BASE}${path}`, {
    method,
    credentials: 'include',
    ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = new Error(data?.detail || data?.error || `Failed to export the report summary (${response.status})`);
    error.detail = data?.detail || data?.error || null;
    error.status = response.status;
    throw error;
  }
  return as === 'blob' ? response.blob() : response.json();
}

/** Starts an export; resolves to {export_id, status, stage, done, total}.
 *  `mapImages` ({<country code | "other">: <base64 PNG>}, from
 *  lib/mapSnapshots.js) are the news map pictures the PDF embeds; any
 *  country left out gets the backend's own drawing. */
export const startReportSummaryExport = (projectId, params, { mapImages } = {}) =>
  summaryExportRequest(`/${projectId}/reports/summary-exports${query(params)}`, {
    method: 'POST',
    body: mapImages && Object.keys(mapImages).length ? { map_images: mapImages } : undefined,
  });

/** Current step of a running export (`stage`, plus `done`/`total` while
 *  translating); `status` becomes `done` or `failed`. */
export const getReportSummaryExport = (projectId, exportId) =>
  summaryExportRequest(`/${projectId}/reports/summary-exports/${encodeURIComponent(exportId)}`);

/** The finished PDF as a Blob. */
export const downloadReportSummaryExport = (projectId, exportId) =>
  summaryExportRequest(`/${projectId}/reports/summary-exports/${encodeURIComponent(exportId)}/file`, { as: 'blob' });
