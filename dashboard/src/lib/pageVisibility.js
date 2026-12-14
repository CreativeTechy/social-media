// Optional pages built around a military/political news focus - Newspaper,
// Sunday Report, Incidents, Events, Event types, Scheduled reports. Each is
// hidden from the sidebar (and from the links into it elsewhere) unless its
// SHOW_PAGE_* setting is on (backend runtime_settings.PAGE_VISIBILITY_KEYS,
// Settings page "Pages" group). Display only: a hidden page still opens at
// its address.
import { useEffect, useSyncExternalStore } from 'react';
import { getPageVisibility } from '../api/adminApi.js';

export const OPTIONAL_PAGES = ['newspaper', 'sunday_report', 'incidents', 'events', 'event_types', 'scheduled_reports'];

// Settings key -> page id, so the Settings page can refresh the store after a save.
export const PAGE_SETTING_KEYS = {
  SHOW_PAGE_NEWSPAPER: 'newspaper',
  SHOW_PAGE_SUNDAY_REPORT: 'sunday_report',
  SHOW_PAGE_INCIDENTS: 'incidents',
  SHOW_PAGE_EVENTS: 'events',
  SHOW_PAGE_EVENT_TYPES: 'event_types',
  SHOW_PAGE_SCHEDULED_REPORTS: 'scheduled_reports',
};

const HIDDEN = Object.fromEntries(OPTIONAL_PAGES.map((page) => [page, false]));

let snapshot = { loaded: false, pages: HIDDEN };
let inflight = null;
const listeners = new Set();

function publish(pages) {
  snapshot = { loaded: true, pages: { ...HIDDEN, ...(pages || {}) } };
  listeners.forEach((listener) => listener());
}

function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Fetch once (unless `force`); never throws - on failure the pages stay hidden. */
export function loadPageVisibility({ force = false } = {}) {
  if (snapshot.loaded && !force) return Promise.resolve(snapshot);
  if (inflight && !force) return inflight;
  inflight = getPageVisibility()
    .then((data) => publish(data?.pages))
    .catch(() => publish(snapshot.pages))
    .finally(() => { inflight = null; })
    .then(() => snapshot);
  return inflight;
}

/** The Settings page reports a saved value so every open sidebar follows at once. */
export function setPageVisible(page, visible) {
  if (!OPTIONAL_PAGES.includes(page)) return;
  publish({ ...snapshot.pages, [page]: Boolean(visible) });
}

/** `{ loaded, pages }` - pages[id] is true when that optional page is shown. */
export function usePageVisibility() {
  const current = useSyncExternalStore(subscribe, () => snapshot, () => snapshot);
  useEffect(() => {
    if (!snapshot.loaded) loadPageVisibility();
  }, []);
  return current;
}

/** True when `page` is shown; a page that is not optional is always shown. */
export function isPageShown(pages, page) {
  return !page || pages[page] === true;
}
