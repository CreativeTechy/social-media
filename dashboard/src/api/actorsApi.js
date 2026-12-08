/**
 * Client for a project's actors (backend services/actors/): the actors its
 * articles name after resolution against the actor registry, and the
 * operator corrections - merge, unmerge, split, restore - that refine it.
 *
 * Same request() shape and `{ error, detail }` failure convention as
 * mapApi.js.
 */

import { apiErrorFromPayload } from '../lib/apiError.js';

const BASE = '/api';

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
    payload = null;
  }

  if (!response.ok) {
    const error = apiErrorFromPayload(payload, `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return payload ?? {};
}

export const listProjectActors = (projectId, signal) =>
  request(`/projects/${projectId}/actors`, { signal });

/** Count every spelling of `sourceKey` as `targetKey` from now on. */
export const mergeActor = (projectId, sourceKey, targetKey) =>
  request(`/projects/${projectId}/actors/merge`, {
    method: 'POST', body: { source_key: sourceKey, target_key: targetKey },
  });

export const unmergeActor = (projectId, sourceKey) =>
  request(`/projects/${projectId}/actors/unmerge`, { method: 'POST', body: { source_key: sourceKey } });

/** Make one spelling an actor of its own. */
export const splitActorVariant = (projectId, name) =>
  request(`/projects/${projectId}/actors/split`, { method: 'POST', body: { name } });

/** Undo a split - the spelling goes back to what the registry says. */
export const restoreActorVariant = (projectId, name) =>
  request(`/projects/${projectId}/actors/restore`, { method: 'POST', body: { name } });
