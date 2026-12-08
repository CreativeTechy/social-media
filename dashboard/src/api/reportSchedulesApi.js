/**
 * Scheduled PDF reports (backend services/reports/scheduled_reports.py):
 * the timetabled Incidents/Events exports, their run history and saved
 * files. Same request() shape and `{ error, detail }` failure convention as
 * eventTypesApi.js.
 */

import { apiErrorFromPayload } from '../lib/apiError.js';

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

export const listReportSchedules = () => request('/admin/report-schedules');
export const updateReportSchedule = (id, body) => request(`/admin/report-schedules/${id}`, { method: 'PATCH', body });
export const runReportScheduleNow = (id) => request(`/admin/report-schedules/${id}/run`, { method: 'POST' });
export const listReportScheduleRuns = (id, { limit = 10, offset = 0 } = {}) => (
  request(`/admin/report-schedules/${id}/runs?limit=${limit}&offset=${offset}`)
);
export const reportRunFileUrl = (runId) => `/api/admin/report-schedule-runs/${runId}/file`;
