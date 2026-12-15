/**
 * Client for the competitor-study API.
 *
 * One place that knows the endpoint shapes and how this backend reports errors:
 * failures come back as `{ error, detail }` with a non-2xx status, so every call
 * funnels through `request()` and throws an Error carrying the server's message.
 * Components then only handle `try/catch`, never response plumbing.
 */

import { apiErrorFromPayload } from '../lib/apiError.js';
import i18n from '../i18n/index.js';

const BASE = '/api/competitor';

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
    payload = null;   // empty or non-JSON body (e.g. 204, or an HTML error page)
  }

  if (!response.ok) {
    const error = apiErrorFromPayload(payload, `Request failed (${response.status})`);
    error.status = response.status;
    // The raw code (`collection_disabled`, `profile_required`, ...) for callers
    // that branch on it.
    error.detail = payload?.error ?? payload?.detail;
    throw error;
  }
  return payload ?? {};
}

/** Same error/response shape as request(), but for a FormData body — request()
 *  always JSON-encodes, which would mangle a multipart upload and also fights
 *  the browser's auto-generated Content-Type boundary if set manually. */
async function requestForm(path, formData) {
  const response = await fetch(`${BASE}${path}`, {
    method: 'POST',
    credentials: 'include',
    body: formData,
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

// --- studies ---------------------------------------------------------------
// `locale` makes the backend add a translated `display_name` to each study.
export const listStudies = () => request(`/studies?locale=${encodeURIComponent(i18n.language)}`);
export const createStudy = (body) => request('/studies', { method: 'POST', body });
export const getStudy = (id) => request(`/studies/${id}?locale=${encodeURIComponent(i18n.language)}`);
export const updateStudy = (id, body) => request(`/studies/${id}`, { method: 'PUT', body });
export const deleteStudy = (id) => request(`/studies/${id}`, { method: 'DELETE' });
/** Paginated findings for one study, highest impact first — powers the Dashboard/Reports pulse card.
 *  `locale` adds a translated `competitor_display_name` to each finding. */
export const listStudyFindings = (id, { limit = 10, offset = 0 } = {}) =>
  request(`/studies/${id}/findings/recent?limit=${limit}&offset=${offset}&locale=${encodeURIComponent(i18n.language)}`);

// --- business profile ------------------------------------------------------
export const getProfile = (id) => request(`/studies/${id}/profile`);
/** Derives the market context from what was typed (name/description) - no
 *  network. The website read is `scrapeProfile` below, online only. */
export const buildProfile = (id, body) => request(`/studies/${id}/profile`, { method: 'POST', body });
export const saveProfile = (id, body) => request(`/studies/${id}/profile`, { method: 'PUT', body });

// --- documents (offline studies) --------------------------------------------
/** `status` moves uploaded -> processing -> processed/failed as chunked
 *  extraction (per page/sheet, text-library or OCR, decided server-side) runs
 *  in the background — see pollDocumentExtraction below. `total_chunks`/
 *  `processed_chunks` are progress while active. `extraction_error` is a
 *  summary of every chunk that failed and is set whenever any did, even if
 *  status ends up 'processed' from the chunks that succeeded — always show it,
 *  a partial failure shouldn't hide behind a plain success pill. */
export const listDocuments = (id) => request(`/studies/${id}/documents`);
export const uploadDocuments = (id, files) => {
  const formData = new FormData();
  for (const file of files) formData.append('files', file);
  return requestForm(`/studies/${id}/documents`, formData);
};
export const deleteDocument = (documentId) => request(`/documents/${documentId}`, { method: 'DELETE' });

// --- document articles (candidates split out of extracted text) -----------
/** A document's extracted text is split into one or more candidate "articles"
 *  in the background — `articles_status` on the document (pending ->
 *  generating -> ready/failed/skipped) tracks that, same polling shape as
 *  extraction. Each candidate starts 'pending'; approving materializes it
 *  into a real article (usable by the existing analysis pipeline), rejecting
 *  just marks it — see pollArticleCandidates below. */
export const listDocumentArticles = (id) => request(`/studies/${id}/document-articles`);
export const setDocumentArticleStatus = (candidateId, status) =>
  request(`/document-articles/${candidateId}/status`, { method: 'POST', body: { status } });
export const approveAllDocumentArticles = (id) =>
  request(`/studies/${id}/document-articles/approve-all`, { method: 'POST' });

// --- competitors -----------------------------------------------------------
/** Competitors are named by the backend from a study's approved document
 *  articles; these cover reviewing and correcting that set by hand. `locale`
 *  (the interface language unless given) adds a translated `display_name` to
 *  each competitor - show that, but edit and match on `name`. `force` asks
 *  for missing names to be translated now, even right after a provider
 *  failure - the competitors card's own language switch. `includeAccounts`
 *  attaches each competitor's channels (`accounts`). */
export const listCompetitors = (id, { locale = i18n.language, force = false, includeAccounts = false } = {}) =>
  request(`/studies/${id}/competitors?locale=${encodeURIComponent(locale)}${force ? '&force=true' : ''}${
    includeAccounts ? '&include_accounts=true' : ''}`);
export const addCompetitor = (id, body) => request(`/studies/${id}/competitors`, { method: 'POST', body });
export const setCompetitorStatus = (competitorId, status) =>
  request(`/competitors/${competitorId}/status`, { method: 'POST', body: { status } });
/** Edits a competitor in place, by id: only the fields sent (name, website,
 *  description, country, aliases, operates_in_countries) change. Fails with
 *  detail `competitor_duplicate` (409) when the edit matches another
 *  competitor of the study, `competitor_name_required`/`country_invalid` (400). */
export const updateCompetitor = (competitorId, body) =>
  request(`/competitors/${competitorId}`, { method: 'PUT', body });
export const deleteCompetitor = (competitorId) =>
  request(`/competitors/${competitorId}`, { method: 'DELETE' });
/** Imports the tracked-competitors JSONL produced by the scraper app's
 *  `GET /api/competitors/export` (a companion to that app's article export)
 *  so a competitor list already confirmed there doesn't have to be re-typed
 *  by hand. Runs synchronously — a study's tracked-competitor list is at
 *  most a few dozen rows. */
export const importCompetitors = (id, file) => {
  const formData = new FormData();
  formData.append('file', file);
  return requestForm(`/studies/${id}/competitors/import`, formData);
};

// --- analysis --------------------------------------------------------------
/** Queues analysis as a background job; returns { run_id, status } immediately.
 *  Poll pollAnalysisRun() until it reaches a terminal status - one LLM call per
 *  competitor runs for minutes against a local model. */
export const analyze = (id, body) => request(`/studies/${id}/analyze`, { method: 'POST', body });
/** `locale` adds translated competitor names to the terminal poll's
 *  findings (`competitor_display_name`) and skipped entries (`display_name`). */
export const getAnalysisStatus = (id, runId) =>
  request(`/studies/${id}/analyze/${runId}?locale=${encodeURIComponent(i18n.language)}`);
/** This study's documents annotated with approved-article counts and whether
 *  a completed run already analyzed each - what the run-analysis dialog's
 *  scope choices (and its hand-pick checklist) render from. */
export const getAnalysisScope = (id) => request(`/studies/${id}/analysis-scope`);
/** This study's analysis-run history, newest first - the "Analysis run"
 *  filter's source, and what "Analysis #N" is numbered from. */
export const listAnalysisRuns = (id) => request(`/studies/${id}/analysis-runs`);
export const listFindings = (id, params = {}) => {
  const query = new URLSearchParams(
    Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  ).toString();
  return request(`/studies/${id}/findings${query ? `?${query}` : ''}`);
};
export const getFinding = (findingId, params = {}) => {
  const query = new URLSearchParams(
    Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  ).toString();
  return request(`/findings/${findingId}${query ? `?${query}` : ''}`);
};
export const validateFinding = (findingId, status, notes = '') =>
  request(`/findings/${findingId}/validate`, { method: 'POST', body: { status, notes } });

/** Competitor Report page's "Export report (PDF)" button. Like
 *  downloadReportSummaryExport() in projectsApi.js, this streams a Blob (the PDF
 *  itself) rather than a parsed JSON body on success - a non-ok response is
 *  still plain JSON, so that branch mirrors this module's request(). */
export async function exportFindingReportPdf(findingId) {
  const response = await fetch(`${BASE}/findings/${findingId}/report.pdf`, {
    method: 'POST',
    credentials: 'include',
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = new Error(data?.detail || data?.error || `Failed to export the report (${response.status})`);
    error.detail = data?.detail || data?.error || null;
    throw error;
  }
  return response.blob();
}

/** Competitor Workspace's "Export consolidated report (PDF)" button - every
 *  finding from one analysis run combined into a single PDF. Same Blob
 *  contract as exportFindingReportPdf() above. */
export async function exportAnalysisRunReportPdf(studyId, runId) {
  const response = await fetch(`${BASE}/studies/${studyId}/analysis-runs/${runId}/report.pdf`, {
    method: 'POST',
    credentials: 'include',
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = new Error(data?.detail || data?.error || `Failed to export the consolidated report (${response.status})`);
    error.detail = data?.detail || data?.error || null;
    throw error;
  }
  return response.blob();
}

// --- shared presentation helpers ------------------------------------------
export const SIZE_TIER_LABELS = {
  enterprise: 'Enterprise',
  mid_market: 'Mid-market',
  smb: 'SMB',
  startup: 'Startup',
  unknown: 'Unknown size',
};

// --- source (channel) editor options ----------------------------------------
// No "Social" option - see backend/services/competitors/competitors_store.py's
// PLATFORM_SOURCE_TYPE comment. "tweet" (a single tracked post) is a real URL
// like reddit/telegram below, not a term - it falls to SourceRowFields' URL
// branch in CompetitorSourceEditor.jsx automatically.
export const SOURCE_KIND_OPTIONS = [
  { value: 'rss', label: 'RSS' },
  { value: 'web', label: 'Web' },
  { value: 'hashtag', label: 'Hashtag' },
  { value: 'keyword', label: 'Keyword' },
  { value: 'username', label: 'X Account' },
  { value: 'tweet', label: 'Single Post' },
  { value: 'reddit', label: 'Reddit' },
  { value: 'telegram', label: 'Telegram' },
  { value: 'linkedin', label: 'LinkedIn' },
  { value: 'threads', label: 'Threads' },
  { value: 'facebook', label: 'Facebook' },
  { value: 'instagram', label: 'Instagram' },
];

/** Platforms whose bare-term entry is ambiguous without a "kind" to
 *  disambiguate it - mirrors the Sources page / project wizard's
 *  reddit_kind/linkedin_kind/threads_kind/facebook_kind/instagram_kind
 *  selectors (SourcesPage.jsx/ProjectsPage.jsx) and the backend's
 *  KIND_PLATFORMS (services/competitors/competitors_store.py). Only matters
 *  for a bare handle/slug typed in - kind is ignored once a full URL is
 *  pasted instead, same as those pages. */
export const KIND_SOURCE_TYPES = new Set(['reddit', 'linkedin', 'threads', 'facebook', 'instagram']);

export const SOURCE_KIND_SUB_OPTIONS = {
  reddit: [
    { value: 'subreddit', label: 'Subreddit' },
    { value: 'user', label: 'User / profile' },
    { value: 'search', label: 'Keyword / search' },
  ],
  linkedin: [
    { value: 'company', label: 'Company page' },
    { value: 'profile', label: 'Personal profile' },
    { value: 'search', label: 'Keyword / hashtag search' },
  ],
  threads: [
    { value: 'profile', label: 'Profile' },
    { value: 'search', label: 'Keyword / search' },
  ],
  facebook: [
    { value: 'page', label: 'Page' },
    { value: 'group', label: 'Group' },
    { value: 'profile', label: 'Personal profile' },
    { value: 'search', label: 'Keyword / search' },
  ],
  instagram: [
    { value: 'profile', label: 'Profile' },
    { value: 'hashtag', label: 'Hashtag' },
    { value: 'search', label: 'Keyword / search' },
  ],
};

export const SOURCE_KIND_DEFAULTS = {
  reddit: 'subreddit',
  linkedin: 'company',
  threads: 'profile',
  facebook: 'page',
  instagram: 'profile',
};

/** These take a bare name/term instead of a URL — the source row hides its
 *  URL field and derives the real URL server-side. */
export const TERM_SOURCE_TYPES = new Set(['hashtag', 'keyword', 'username']);

export const TERM_SOURCE_PLACEHOLDERS = {
  hashtag: 'Hashtag, without # (e.g. EVSummit)',
  username: 'X account, without @ (e.g. elonmusk)',
  keyword: 'Keyword or phrase (e.g. electric vehicles)',
};

// Same copy as the Sources page's URL_FIELD_PLACEHOLDERS (SourcesPage.jsx) -
// these platforms' URL field doubles as a bare-term input, disambiguated by
// the kind selector above, not just a paste-a-URL field.
export const URL_FIELD_PLACEHOLDERS = {
  reddit: 'r/subreddit, u/username, a search term, or a reddit.com URL',
  telegram: '@channelname, channelname, or https://t.me/channelname',
  linkedin: 'Company/profile slug, a search phrase, or a linkedin.com URL',
  tweet: 'Full tweet URL (e.g. https://x.com/elonmusk/status/1234567890)',
  threads: 'Handle (without @), a search phrase, or a threads.com URL',
  facebook: 'Page/group/profile slug, a search phrase, or a facebook.com URL',
  instagram: 'Handle (without @), a hashtag, a search phrase, or an instagram.com URL',
};

export const PLATFORM_LABELS = Object.fromEntries(
  SOURCE_KIND_OPTIONS.map((option) => [option.value, option.label]),
);

/** Shape-only check mirroring the backend's normalize_source_url — enough to
 *  catch an obviously-broken entry before it round-trips to the server. */
export function isPlausibleUrl(value) {
  const text = String(value || '').trim();
  if (!text) return false;
  const withScheme = /^https?:\/\//i.test(text) ? text : `https://${text}`;
  try {
    const { hostname } = new URL(withScheme);
    return hostname.includes('.');
  } catch {
    return false;
  }
}

export const IMPACT_LABELS = { high: 'High impact', medium: 'Medium impact', low: 'Low impact' };

export const URGENCY_LABELS = { now: 'Now', this_quarter: 'This quarter', watch: 'Watch' };

export const EFFORT_LABELS = { low: 'Low effort', medium: 'Medium effort', high: 'High effort' };

const RUN_POLL_MS = 2500;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** The analysis job is one LLM call per competitor - minutes of work against a
 *  local model - so it's queued rather than awaited. `onUpdate` fires on every
 *  poll so the caller can render `run.logs` live; the terminal run carries
 *  `findings`, so no refetch is needed after it resolves. */
export async function pollAnalysisRun(studyId, runId, onUpdate) {
  for (;;) {
    const { run } = await getAnalysisStatus(studyId, runId);
    if (onUpdate) onUpdate(run);
    if (run.status === 'success' || run.status === 'failed' || run.status === 'cancelled') return run;
    await sleep(RUN_POLL_MS);
  }
}

const DOCUMENT_ACTIVE_STATUSES = new Set(['uploaded', 'processing']);

/** Extraction has no separate run object — the document row's own `status` is
 *  the only progress signal, so this just re-lists until
 *  none of the given document ids are still uploaded/processing.
 *  `onUpdate` is called with the full current list on every poll. */
export async function pollDocumentExtraction(studyId, documentIds, onUpdate) {
  const pending = new Set(documentIds);
  for (;;) {
    const { documents } = await listDocuments(studyId);
    if (onUpdate) onUpdate(documents);
    const stillActive = documents.some(
      (document) => pending.has(document.id) && DOCUMENT_ACTIVE_STATUSES.has(document.status),
    );
    if (!stillActive) return documents;
    await sleep(RUN_POLL_MS);
  }
}

const ARTICLES_ACTIVE_STATUSES = new Set(['pending', 'generating']);

/** Candidate-article generation chains after extraction in the same
 *  background task, so it can still be running after pollDocumentExtraction
 *  above has already returned (extraction's own status left 'processing').
 *  Polls a document's `articles_status` instead — same shape, different
 *  field. Terminal values are 'ready'/'failed'/'skipped', so this always
 *  converges even for documents whose extraction failed outright. */
export async function pollArticleCandidates(studyId, documentIds, onUpdate) {
  const pending = new Set(documentIds);
  for (;;) {
    const { documents } = await listDocuments(studyId);
    if (onUpdate) onUpdate(documents);
    const stillActive = documents.some(
      (document) => pending.has(document.id) && ARTICLES_ACTIVE_STATUSES.has(document.articles_status),
    );
    if (!stillActive) return documents;
    await sleep(RUN_POLL_MS);
  }
}

/** Initials for a competitor avatar, e.g. "Blue Yonder" -> "BY". */
export function initials(name) {
  const words = String(name || '')
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (!words.length) return '?';
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return (words[0][0] + words[1][0]).toUpperCase();
}

/** Stable per-competitor avatar colour, so a company looks the same everywhere. */
export function avatarGradient(name) {
  const palette = [
    ['#6366f1', '#4338ca'],
    ['#0ea5e9', '#0369a1'],
    ['#14b8a6', '#0f766e'],
    ['#f59e0b', '#b45309'],
    ['#ec4899', '#be185d'],
    ['#8b5cf6', '#6d28d9'],
  ];
  let hash = 0;
  const text = String(name || '');
  for (let i = 0; i < text.length; i += 1) {
    hash = (hash * 31 + text.charCodeAt(i)) % 997;
  }
  const [from, to] = palette[hash % palette.length];
  return `linear-gradient(135deg, ${from}, ${to})`;
}

export function relativeTime(value) {
  if (!value) return null;
  const diff = Date.now() - new Date(value).getTime();
  if (!Number.isFinite(diff)) return null;
  if (diff < 60_000) return 'just now';
  const minutes = Math.floor(diff / 60_000);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  return new Date(value).toLocaleDateString();
}

export function formatDate(value) {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

// --- online workflow (phase 05) -------------------------------------------
// Discovery, the website scrape and channel finding answer 409
// `collection_disabled` (error.detail) when online collection is off; the
// accounts list, cultural analysis and the schedule work either way.
const lang = () => encodeURIComponent(i18n.language);

export const scrapeProfile = (id, body) => request(`/studies/${id}/profile/scrape`, { method: 'POST', body });
export const startDiscovery = (id, body = {}) =>
  request(`/studies/${id}/discover?locale=${lang()}`, { method: 'POST', body });
export const getLatestDiscovery = (id) => request(`/studies/${id}/discover`);
export const getDiscoveryRun = (id, runId) => request(`/studies/${id}/discover/${encodeURIComponent(runId)}`);
export const startAccountsDiscovery = (id) =>
  request(`/studies/${id}/discover-accounts?locale=${lang()}`, { method: 'POST', body: {} });
export const discoverCompetitorAccounts = (competitorId) =>
  request(`/competitors/${competitorId}/accounts/discover?locale=${lang()}`, { method: 'POST', body: {} });

export const listAccounts = (competitorId) => request(`/competitors/${competitorId}/accounts`);
export const addAccount = (competitorId, body) =>
  request(`/competitors/${competitorId}/accounts`, { method: 'POST', body });
export const setAccountValidation = (accountId, status, reason = '') =>
  request(`/accounts/${accountId}/validate`, { method: 'POST', body: { status, reason } });
/** Edits a channel's platform and its URL or handle (send one; it replaces
 *  the other). Keeps its validation status. Fails with detail
 *  `account_duplicate` (409), `account_url_invalid`/`account_platform_invalid` (400). */
export const updateAccount = (accountId, body) => request(`/accounts/${accountId}`, { method: 'PUT', body });
export const deleteAccount = (accountId) => request(`/accounts/${accountId}`, { method: 'DELETE' });
export const addCompetitorManual = (id, body) =>
  request(`/studies/${id}/competitors/manual`, { method: 'POST', body });

export const getCulturalAnalysis = (id) => request(`/studies/${id}/cultural-analysis`);
export const runCulturalAnalysis = (id) =>
  request(`/studies/${id}/cultural-analysis?locale=${lang()}`, { method: 'POST', body: {} });

export const getStudySchedule = (id) => request(`/studies/${id}/schedule`);
export const saveStudySchedule = (id, body) => request(`/studies/${id}/schedule`, { method: 'PUT', body });

/** Poll a discovery job until it leaves queued/running. */
export async function pollDiscoveryRun(studyId, runId, onUpdate, { intervalMs = 2000 } = {}) {
  for (;;) {
    const { run } = await getDiscoveryRun(studyId, runId);
    onUpdate?.(run);
    if (!run || !['queued', 'running'].includes(run.status)) return run;
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}
