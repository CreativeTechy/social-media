/**
 * Client for user/role/permission administration.
 *
 * Same request() shape as competitorApi.js/projectDocumentsApi.js - see those
 * for the shared `{ error, detail }` failure convention. The pages this
 * replaces previously wrote their own per-call fallback message text (e.g.
 * "Failed to load users (404)"); that text only ever surfaced when the
 * backend response carried neither `error` nor `detail`, which none of these
 * routes' error paths do - main.py's exception handlers always set one.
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
    payload = null; // empty or non-JSON body (e.g. 204, or an HTML error page)
  }

  if (!response.ok) {
    const error = apiErrorFromPayload(payload, `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return payload ?? {};
}

// --- users -------------------------------------------------------------
/** Roster used by the project<->user linkage UI (App.jsx) - every user
 *  annotated with the project ids they're already linked to. */
export const listLinkableUsers = () => request('/users/linkable');
export const listUsers = () => request('/users');
export const createUser = (body) => request('/users', { method: 'POST', body });
export const updateUser = (userId, body) => request(`/users/${userId}`, { method: 'PATCH', body });
export const deleteUser = (userId) => request(`/users/${userId}`, { method: 'DELETE' });

// --- roles & permissions -------------------------------------------------
export const listPermissions = () => request('/permissions');
export const listRoles = () => request('/roles');
export const createRole = (body) => request('/roles', { method: 'POST', body });
export const updateRole = (roleId, body) => request(`/roles/${roleId}`, { method: 'PATCH', body });
export const deleteRole = (roleId) => request(`/roles/${roleId}`, { method: 'DELETE' });

// --- runtime settings ------------------------------------------------------
export const listRuntimeSettings = () => request('/settings');
export const updateRuntimeSetting = (key, value) => request(`/settings/${key}`, { method: 'PATCH', body: { value } });
export const resetRuntimeSetting = (key) => request(`/settings/${key}`, { method: 'DELETE' });

// Which optional pages the sidebar shows (Settings page, "Pages" group) -
// readable by any signed-in user.
export const getPageVisibility = () => request('/ui/page-visibility');
