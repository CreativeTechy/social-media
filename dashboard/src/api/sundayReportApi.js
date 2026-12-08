/**
 * Client for the Sunday Report page (backend services/reports/sunday_report.py).
 *
 * Same request() shape and `{ error, detail }` failure convention as
 * newspaperApi.js. The GET is read-only - the week's latest saved report,
 * its freshness, the week's daily editions as they stand and any generation
 * in flight; writing a report is an explicit POST that runs in the
 * background (writing the week's missing daily editions first) and is
 * polled by id.
 */

import { apiErrorFromPayload } from '../lib/apiError.js';

const BASE = '/api/projects';

async function request(path, { method = 'GET', signal } = {}) {
  const response = await fetch(`${BASE}${path}`, { method, credentials: 'include', signal });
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

/** `{ week_start, week_end, default_week, today, days, report, freshness, generation, last_failure }`.
 *  `week` is any YYYY-MM-DD day of the Monday-Sunday week (unset = the last
 *  complete week in the server's REPORT_TIMEZONE). */
export const getSundayReport = (projectId, { week, locale } = {}, signal) =>
  request(`/${projectId}/sunday-report${query({ week, locale })}`, { signal });

/** Starts writing the week's report; resolves `{ generation, deduplicated }`. */
export const startSundayReport = (projectId, { week, locale, fillMissing = true } = {}) =>
  request(`/${projectId}/sunday-report${query({ week, locale, fill_missing: fillMissing ? undefined : 'false' })}`, {
    method: 'POST',
  });

export const getSundayReportGeneration = (projectId, generationId, signal) =>
  request(`/${projectId}/sunday-report/generations/${encodeURIComponent(generationId)}`, { signal });

/** Weeks with a saved report, newest first: `{ reports: [{ id, week_start, generated_at }] }`. */
export const listSundayReports = (projectId, signal) =>
  request(`/${projectId}/sunday-report/reports`, { signal });

/** Starts (or joins) translating one saved report; `{ report_id, output, translation: { status } }`. */
export const translateSundayReport = (projectId, reportId, locale, signal) =>
  request(`/${projectId}/sunday-report/${encodeURIComponent(reportId)}/translations${query({ locale })}`, {
    method: 'POST', signal,
  });

export const getSundayReportTranslation = (projectId, reportId, locale, signal) =>
  request(`/${projectId}/sunday-report/${encodeURIComponent(reportId)}/translations${query({ locale })}`, { signal });

export const startSundayReportExport = (projectId, reportId, locale) =>
  request(`/${projectId}/sunday-report/exports${query({ report_id: reportId, locale })}`, { method: 'POST' });

export const getSundayReportExport = (projectId, exportId) =>
  request(`/${projectId}/sunday-report/exports/${encodeURIComponent(exportId)}`);

/** A finished export's PDF as a Blob. */
export async function downloadSundayReportExport(projectId, exportId) {
  const response = await fetch(`${BASE}/${projectId}/sunday-report/exports/${encodeURIComponent(exportId)}/file`, {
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
