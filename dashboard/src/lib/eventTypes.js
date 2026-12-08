import { useEffect, useSyncExternalStore } from 'react';
import i18n from '../i18n/index.js';
import { listEventTypes } from '../api/eventTypesApi.js';

/**
 * The event taxonomy structured extraction classifies a news article's main
 * event into: the built-in types (backend analysis/labels.py
 * VALID_EVENT_TYPES, ACLED-style conflict types plus everyday news), labelled
 * from common.json's `eventTypes.*`, plus the custom types an operator adds
 * on the Event types admin page (backend services/events/event_types.py,
 * GET /api/event-types), which carry their own English/Arabic labels and
 * color. Every chart, filter and chip names a type through here.
 */
export const BUILTIN_EVENT_TYPES = [
  'airstrike_shelling', 'armed_clash', 'explosion_ied', 'protest', 'arrest_detention',
  'displacement', 'ceasefire_negotiation', 'humanitarian_aid', 'economic_measure',
  'political_decision', 'diplomacy', 'election', 'legal_court', 'crime', 'health',
  'natural_disaster', 'infrastructure_accident', 'other',
];
// Kept for callers that only need the built-ins; filters should use
// useEventTypes().types, which adds the active custom ones.
export const EVENT_TYPES = BUILTIN_EVENT_TYPES;

// Violence in warm hues, de-escalation/aid in greens, economy/politics in
// blues, "other" in the dashboard's neutral slate - built from the same
// CVD-checked palette as the language/keyword charts. The non-conflict types
// added later (diplomacy .. infrastructure_accident) extend it with distinct
// hues; with 18 types some pairs are necessarily close. A custom type
// brings its own color.
export const EVENT_TYPE_COLORS = {
  airstrike_shelling: '#e34948',
  armed_clash: '#eb6834',
  explosion_ied: '#eda100',
  protest: '#4a3aa7',
  arrest_detention: '#e87ba4',
  displacement: '#8a6d3b',
  ceasefire_negotiation: '#1baf7a',
  humanitarian_aid: '#008300',
  economic_measure: '#2a78d6',
  political_decision: '#0e7490',
  diplomacy: '#5ab4e0',
  election: '#9b51e0',
  legal_court: '#3d4f99',
  crime: '#9f1239',
  health: '#0fa3a3',
  natural_disaster: '#b06d00',
  infrastructure_accident: '#6d597a',
  other: '#64748b',
};

// --- custom types: one shared store, loaded once per page load -----------

function buildSnapshot(custom, loaded) {
  const byKey = new Map(custom.map((item) => [item.key, item]));
  const withoutOther = BUILTIN_EVENT_TYPES.filter((key) => key !== 'other');
  const active = custom.filter((item) => !item.archived && !BUILTIN_EVENT_TYPES.includes(item.key));
  return {
    loaded,
    custom,
    byKey,
    // What a filter offers: built-ins, then active custom types, "other" last.
    types: [...withoutOther, ...active.map((item) => item.key), 'other'],
  };
}

let snapshot = buildSnapshot([], false);
let inflight = null;
const listeners = new Set();

function publish(custom) {
  snapshot = buildSnapshot(Array.isArray(custom) ? custom : [], true);
  listeners.forEach((listener) => listener());
}

function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Fetch the custom types (once, unless `force`); never throws - without
 *  them the dashboard still names every built-in type. */
export function loadEventTypes({ force = false } = {}) {
  if (snapshot.loaded && !force) return Promise.resolve(snapshot);
  if (inflight && !force) return inflight;
  inflight = listEventTypes()
    .then((data) => publish(data?.custom))
    .catch(() => publish(snapshot.custom))
    .finally(() => { inflight = null; })
    .then(() => snapshot);
  return inflight;
}

/** The admin page hands its fresh list over after an edit, so every open
 *  chart and filter updates without another request. */
export function setCustomEventTypes(custom) {
  publish(custom);
}

/** `{ types, custom, byKey, loaded }`, re-rendering when custom types load
 *  or change. Call it in any component that names or lists event types. */
export function useEventTypes() {
  const current = useSyncExternalStore(subscribe, () => snapshot, () => snapshot);
  useEffect(() => {
    if (!snapshot.loaded) loadEventTypes();
  }, []);
  return current;
}

/** True for a value that can be an event type key (URL params are checked
 *  with this, since custom types may not have loaded yet). */
export function isEventTypeKey(value) {
  return typeof value === 'string' && /^[a-z][a-z0-9_]{1,39}$/.test(value);
}

export function eventTypeLabel(t, type) {
  const custom = snapshot.byKey.get(type);
  if (custom && !BUILTIN_EVENT_TYPES.includes(type)) {
    const arabic = String(i18n.language || '').startsWith('ar');
    return (arabic && custom.label_ar) || custom.label_en || type;
  }
  return t(`common:eventTypes.${type}`, { defaultValue: type });
}

export function eventTypeColor(type) {
  return EVENT_TYPE_COLORS[type] || snapshot.byKey.get(type)?.color || EVENT_TYPE_COLORS.other;
}

/**
 * A map point's event types for its tooltip, busiest first:
 * "Protest 2 · Airstrike 1" (`counts` = the point's `event_types`). '' with
 * none; past `limit` types the rest are summed as "+N".
 */
export function eventTypesLine(t, counts, formatCount = String, limit = 3) {
  const ranked = Object.entries(counts || {})
    .map(([type, value]) => [type, Number(value) || 0])
    .filter(([, value]) => value > 0)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  if (!ranked.length) return '';
  const parts = ranked.slice(0, limit).map(([type, value]) => `${eventTypeLabel(t, type)} ${formatCount(value)}`);
  const rest = ranked.slice(limit).reduce((sum, [, value]) => sum + value, 0);
  if (rest) parts.push(`+${formatCount(rest)}`);
  return parts.join(' · ');
}

/**
 * The figure counts structured extraction parses (killed / injured /
 * displaced / arrested): "11", "10–15", "≥ 30", "≤ 50", with "~" when the
 * article's own wording was approximate. '' when the figure isn't one of
 * those or its text stated no number.
 */
export function figureCountLabel(figure, formatNumber) {
  if (!figure || !figure.kind || figure.kind === 'other') return '';
  const { min, max, approximate } = figure;
  const fmt = (value) => (formatNumber ? formatNumber(value) : String(value));
  const prefix = approximate ? '~' : '';
  if (min != null && max != null) return min === max ? `${prefix}${fmt(min)}` : `${prefix}${fmt(min)}–${fmt(max)}`;
  if (min != null) return `≥ ${fmt(min)}`;
  if (max != null) return `≤ ${fmt(max)}`;
  return '';
}
