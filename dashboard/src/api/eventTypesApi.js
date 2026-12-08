/**
 * Event types (backend services/events/event_types.py): the built-in
 * taxonomy plus operator-added custom types. Same request() shape and
 * `{ error, detail }` failure convention as adminApi.js.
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

export const listEventTypes = () => request('/event-types');
export const listEventTypesForAdmin = () => request('/admin/event-types');
export const createEventType = (body) => request('/event-types', { method: 'POST', body });
export const updateEventType = (key, body) => request(`/event-types/${encodeURIComponent(key)}`, { method: 'PATCH', body });
export const archiveEventType = (key) => request(`/event-types/${encodeURIComponent(key)}`, { method: 'DELETE' });
export const restoreEventType = (key) => request(`/event-types/${encodeURIComponent(key)}/restore`, { method: 'POST' });
