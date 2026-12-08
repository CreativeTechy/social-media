import { useSyncExternalStore } from 'react';

// The operator's color-theme choice. 'system' follows the OS setting through
// the stylesheet's prefers-color-scheme block; 'light'/'dark' pin it by
// setting data-theme on <html>. The same key is read by the pre-paint script
// in index.html, so a dark page never flashes white while the bundle loads -
// keep the two in sync.
export const THEME_STORAGE_KEY = 'strata.theme';
export const THEME_PREFERENCES = ['system', 'light', 'dark'];

const listeners = new Set();

export function readThemePreference() {
  try {
    const stored = window.localStorage.getItem(THEME_STORAGE_KEY);
    return THEME_PREFERENCES.includes(stored) ? stored : 'system';
  } catch {
    return 'system';
  }
}

export function applyThemePreference(preference) {
  const root = document.documentElement;
  if (preference === 'light' || preference === 'dark') {
    root.dataset.theme = preference;
  } else {
    delete root.dataset.theme;
  }
}

export function setThemePreference(preference) {
  const next = THEME_PREFERENCES.includes(preference) ? preference : 'system';
  try {
    if (next === 'system') window.localStorage.removeItem(THEME_STORAGE_KEY);
    else window.localStorage.setItem(THEME_STORAGE_KEY, next);
  } catch {
    // Storage unavailable (private mode): the choice still applies for this visit.
  }
  applyThemePreference(next);
  listeners.forEach((listener) => listener());
}

function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useThemePreference() {
  const preference = useSyncExternalStore(subscribe, readThemePreference, () => 'system');
  return [preference, setThemePreference];
}
