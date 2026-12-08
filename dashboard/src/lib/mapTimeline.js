/**
 * The news map's time slider and "new since yesterday" highlight - pure
 * helpers over GET .../map's per-point `daily` counts and its `timeline`
 * (backend services/geo/map_data.py).
 *
 * A day is the `date` evidence bucket's own day (the article's published
 * date, else when it was added), so a window drawn here, the map asked for
 * that window (`date=<start>..<end>`) and the Articles page it opens on all
 * count the same articles. An article sits on exactly one day, so a window's
 * count is the sum of its days.
 */
import { SENTIMENT_KEYS } from './newsMap.js';

export const WINDOW_OPTIONS = [1, 3, 7];
// Milliseconds per day of playback at 1x.
export const PLAYBACK_STEP_MS = 900;
export const PLAYBACK_SPEEDS = [1, 2, 4];
// The longest run of calendar days the slider walks (about ten years) - a
// guard against a stray far-off date stretching it into millions of steps.
// The newest days are the ones kept: a stray *old* date must not cut off the
// recent coverage (the timeline's `end`, which "new since yesterday" reads).
export const MAX_DAYS = 3660;

// A place "jumped" on a day when it had nothing the day before ("new"), or
// at least this many more articles and at least JUMP_RATIO times as many.
export const JUMP_MIN_INCREASE = 2;
export const JUMP_RATIO = 2;

const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;

/** "2026-11-04" + n days, in UTC so no daylight-saving shift moves it. */
export function addDays(day, count) {
  if (!ISO_DAY.test(String(day || ''))) return null;
  const date = new Date(`${day}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + count);
  return date.toISOString().slice(0, 10);
}

/**
 * Every calendar day from start to end inclusive, empty days included -
 * playback is real time. Over MAX_DAYS, only the last MAX_DAYS up to `end`.
 */
export function timelineDays(start, end) {
  if (!ISO_DAY.test(String(start || '')) || !ISO_DAY.test(String(end || '')) || start > end) return [];
  const earliest = addDays(end, -(MAX_DAYS - 1));
  const days = [];
  for (let day = start > earliest ? start : earliest; day && day <= end; day = addDays(day, 1)) days.push(day);
  return days;
}

/** `day` pulled inside `days` (sorted); '' when there is no day or no timeline. */
export function clampDay(day, days = []) {
  if (!day || !days.length) return '';
  if (day < days[0]) return days[0];
  if (day > days[days.length - 1]) return days[days.length - 1];
  return day;
}

/** [first day, last day] of a trailing window ending on `day`. */
export function windowRange(day, windowDays = 1) {
  const span = Math.max(1, Math.round(Number(windowDays) || 1));
  return [addDays(day, -(span - 1)), day];
}

/** The `date` bucket value for a window: one day, or "start..end". */
export function dateBucket(start, end) {
  if (!start || !end) return '';
  return start === end ? start : `${start}..${end}`;
}

/** Ties go to the earlier key in SENTIMENT_KEYS, as on the backend; null with nothing counted. */
function dominantSentiment(sentiment) {
  let best = null;
  SENTIMENT_KEYS.forEach((key) => {
    if ((sentiment[key] || 0) > 0 && (best === null || sentiment[key] > sentiment[best])) best = key;
  });
  return best;
}

/** The busiest event type; ties go to the alphabetically first key, as on
 *  the backend (map_data.dominant_event_type); null with nothing counted. */
export function dominantEventType(counts = {}) {
  let best = null;
  Object.entries(counts || {}).forEach(([key, value]) => {
    const count = Number(value) || 0;
    if (count <= 0) return;
    if (best === null || count > best[1] || (count === best[1] && key < best[0])) best = [key, count];
  });
  return best ? best[0] : null;
}

/**
 * The map's points as they stood in [start, end]: each point's count,
 * sentiment mix, dominant sentiment, event types (so its icon) and
 * approximate flag recomputed from its `daily` entries; points with nothing
 * in the window are left out.
 */
export function pointsInWindow(points = [], start, end) {
  if (!start || !end) return points;
  const result = [];
  points.forEach((point) => {
    let count = 0;
    let approximate = 0;
    const sentiment = Object.fromEntries(SENTIMENT_KEYS.map((key) => [key, 0]));
    const names = new Map();
    const eventTypes = {};
    Object.entries(point.daily || {}).forEach(([day, entry]) => {
      if (day < start || day > end) return;
      count += Number(entry?.count) || 0;
      approximate += Number(entry?.approximate) || 0;
      Object.entries(entry?.approximate_names || {}).forEach(([name, n]) => {
        names.set(name, (names.get(name) || 0) + (Number(n) || 0));
      });
      SENTIMENT_KEYS.forEach((key) => { sentiment[key] += Number(entry?.sentiment?.[key]) || 0; });
      Object.entries(entry?.event_types || {}).forEach(([type, n]) => {
        eventTypes[type] = (eventTypes[type] || 0) + (Number(n) || 0);
      });
    });
    if (!count) return;
    result.push({
      ...point,
      article_count: count,
      approximate_count: approximate,
      approximate: approximate === count,
      approximate_names: [...names]
        .map(([name, n]) => ({ name, article_count: n }))
        .sort((a, b) => b.article_count - a.article_count || a.name.localeCompare(b.name)),
      sentiment,
      dominant_sentiment: dominantSentiment(sentiment),
      event_types: eventTypes,
      dominant_event_type: dominantEventType(eventTypes),
      top_articles: (point.top_articles || []).filter((article) => article.day && article.day >= start && article.day <= end),
    });
  });
  return result.sort((a, b) => b.article_count - a.article_count || String(a.label).localeCompare(String(b.label)));
}

/**
 * The open place's panel data. Showing all dates (`windowPoints` null) it
 * is the full-period point. In a window it is the window's own map point
 * once fetched (`detailPoints`), else the point summed from `daily` without
 * its incidents (the full-period ones aren't this window's) - and a place
 * with nothing in the window stays open at zero, rather than closing and
 * reopening under the pointer as playback passes its quiet days.
 */
export function selectedInWindow({ key, basePoints = [], windowPoints = null, detailPoints = null }) {
  const basePoint = key ? basePoints.find((point) => point.place_key === key) : null;
  if (!basePoint) return null;
  if (!windowPoints) return basePoint;
  const detailPoint = detailPoints?.find((point) => point.place_key === key);
  if (detailPoint) return detailPoint;
  const windowPoint = windowPoints.find((point) => point.place_key === key);
  if (windowPoint) return { ...windowPoint, incidents: [] };
  return {
    ...basePoint, article_count: 0, approximate_count: 0, sentiment: {}, dominant_sentiment: null,
    event_types: {}, dominant_event_type: null, top_articles: [], incidents: [],
  };
}

/** Placed articles per day in [start, end], from the timeline's `days`. */
export function windowTotal(timelineCounts = {}, start, end) {
  return Object.entries(timelineCounts || {})
    .reduce((sum, [day, count]) => (day >= start && day <= end ? sum + (Number(count) || 0) : sum), 0);
}

/**
 * Places whose count jumped on `day` compared with the day before:
 * Map(place_key -> { kind: 'new' | 'jump', today, yesterday }).
 */
export function placeJumps(points = [], day) {
  const jumps = new Map();
  const previous = addDays(day, -1);
  if (!previous) return jumps;
  points.forEach((point) => {
    const today = Number(point.daily?.[day]?.count) || 0;
    const yesterday = Number(point.daily?.[previous]?.count) || 0;
    if (!today) return;
    if (!yesterday) {
      jumps.set(point.place_key, { kind: 'new', today, yesterday });
    } else if (today - yesterday >= JUMP_MIN_INCREASE && today >= yesterday * JUMP_RATIO) {
      jumps.set(point.place_key, { kind: 'jump', today, yesterday });
    }
  });
  return jumps;
}
