/**
 * Client for Under Scope (backend/services/verify/verify_api.py, phase 05):
 * media and claim verification. A new check's summary is written in the
 * request's Accept-Language; another language is filled in on first view
 * through translateCheck().
 *
 * External providers are never used unless the caller passes
 * `useExternalProviders: true` - the UI only does so after the user ticks the
 * explicit opt-in that lists which providers would receive material.
 */

import { apiErrorFromPayload } from '../lib/apiError.js';

async function request(path, { method = 'GET', body, form } = {}) {
  const response = await fetch(`/api${path}`, {
    method,
    credentials: 'include',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: form || (body ? JSON.stringify(body) : undefined),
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
  return payload;
}

export const ACTIVE_STATUSES = new Set(['queued', 'running']);

export function fetchCapabilities() {
  return request('/verify/capabilities');
}

export function startMediaCheck({ file, url, projectId, useExternalProviders = false }) {
  const form = new FormData();
  if (file) form.append('file', file);
  if (url) form.append('url', url);
  if (projectId) form.append('project_id', String(projectId));
  form.append('use_external_providers', useExternalProviders ? 'true' : 'false');
  return request('/verify/media', { method: 'POST', form });
}

export function startClaimCheck({ text, projectId, articleId, sourceUrl, useExternalProviders = false }) {
  return request('/verify/claim', {
    method: 'POST',
    body: {
      text,
      project_id: projectId ? Number(projectId) : null,
      article_id: articleId ? Number(articleId) : null,
      source_url: sourceUrl || null,
      use_external_providers: Boolean(useExternalProviders),
    },
  });
}

export function listChecks({ kind, search, articleId, limit = 15, offset = 0 } = {}) {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (kind) params.set('kind', kind);
  if (search) params.set('search', search);
  if (articleId) params.set('article_id', String(articleId));
  return request(`/verify?${params.toString()}`);
}

export function fetchCheck(id) {
  return request(`/verify/${encodeURIComponent(id)}`);
}

export function reviewCheck(id, { verdict, note }) {
  return request(`/verify/${encodeURIComponent(id)}/review`, {
    method: 'POST',
    body: { verdict: verdict || null, note: note || null },
  });
}

export function translateCheck(id, language) {
  return request(`/verify/${encodeURIComponent(id)}/translations`, { method: 'POST', body: { language } });
}

export function deleteCheck(id) {
  return request(`/verify/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export function thumbnailUrl(id) {
  return `/api/verify/${encodeURIComponent(id)}/thumbnail`;
}
