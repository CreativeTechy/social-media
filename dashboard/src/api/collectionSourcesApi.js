/**
 * Client for collection source management and project discovery (integration
 * phase 04): every source (/api/sources), its diagnostics and last outcome,
 * the default source pack (/api/projects/{id}/collection-sources/defaults) and
 * discovery (/api/projects/{id}/discovery/...). Errors come back as
 * `{"error": <detail>}`; `error.detail` keeps the stable code (for example
 * `collection_disabled`) and `error.status` the HTTP status.
 */

import { apiErrorFromPayload } from '../lib/apiError.js';

const BASE = '/api';

async function request(path, { method = 'GET', body, locale } = {}) {
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (locale) headers['Accept-Language'] = locale;
  const response = await fetch(`${BASE}${path}`, {
    method,
    credentials: 'include',
    headers: Object.keys(headers).length ? headers : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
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
    error.detail = payload?.error ?? payload?.detail;
    throw error;
  }
  return payload ?? {};
}

// --- Sources ------------------------------------------------------------------

export const listSources = () => request('/sources').then((p) => p.sources || []);

export const createSource = (source) => request('/sources', { method: 'POST', body: source }).then((p) => p.source);

export const updateSource = (sourceId, changes) =>
  request(`/sources/${sourceId}`, { method: 'PUT', body: changes }).then((p) => p.source);

export const deleteSource = (sourceId) => request(`/sources/${sourceId}`, { method: 'DELETE' });

export const linkSource = (projectId, sourceId) =>
  request(`/projects/${projectId}/collection-sources/${sourceId}`, { method: 'POST' }).then((p) => p.sources || []);

export const unlinkSource = (projectId, sourceId) =>
  request(`/projects/${projectId}/collection-sources/${sourceId}`, { method: 'DELETE' }).then((p) => p.sources || []);

export const getSourceDiagnostics = (sourceId, { limit = 20 } = {}) =>
  request(`/sources/${sourceId}/diagnostics?limit=${limit}`);

export const listLastOutcomes = () => request('/sources/last-outcomes').then((p) => p.outcomes || {});

// --- Default source pack ---------------------------------------------------------

/** The shipped default source pack itself (name/url/type per source). */
export const listDefaultSources = () => request('/sources/defaults').then((p) => p.sources || []);

export const getDefaultSourcesStatus =(projectId) => request(`/projects/${projectId}/collection-sources/defaults`);

export const applyDefaultSources = (projectId) =>
  request(`/projects/${projectId}/collection-sources/defaults`, { method: 'POST' });

// --- Discovery ------------------------------------------------------------------

export const suggestMetadata = (projectId, { locale } = {}) =>
  request(`/projects/${projectId}/discovery/metadata`, { method: 'POST', body: { locale }, locale })
    .then((p) => p.suggestions);

export const discoverSources = (projectId, { locale } = {}) =>
  request(`/projects/${projectId}/discovery/sources`, { method: 'POST', body: { locale }, locale })
    .then((p) => p.discovery);

export const acceptSuggestions = (projectId, accepted) =>
  request(`/projects/${projectId}/discovery/accept`, { method: 'POST', body: accepted });

/** Every source type the backend stores, in the order the form offers them. */
export const SOURCE_TYPES = [
  'rss', 'web', 'keyword', 'hashtag', 'username', 'tweet', 'reddit', 'telegram',
  'facebook', 'instagram', 'linkedin', 'threads', 'social',
];

/**
 * strata-scraper's provider-specific optional settings, stored in
 * `sources.settings`. Each is optional; an unset kind means the provider's
 * default reading of the URL.
 */
export const PROVIDER_KINDS = {
  reddit: { key: 'reddit_kind', options: ['subreddit', 'user', 'search', 'subreddit_search'] },
  linkedin: { key: 'linkedin_kind', options: ['company', 'profile', 'search'] },
  threads: { key: 'threads_kind', options: ['profile', 'search'] },
  facebook: { key: 'facebook_kind', options: ['page', 'group', 'profile', 'search'] },
  instagram: { key: 'instagram_kind', options: ['profile', 'hashtag', 'search'] },
};
