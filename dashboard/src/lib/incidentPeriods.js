// The Incidents page's time filter: all time, one calendar week, one
// calendar month, or a custom range. Everything here works on plain
// "YYYY-MM-DD" day strings in local time - the same inclusive
// `date_from`/`date_to` the incidents API takes - so no timezone shift can
// move a day across a boundary.

export const INCIDENT_PERIODS = ['all', 'week', 'month', 'custom'];

const DAY_RE = /^(\d{4})-(\d{2})-(\d{2})$/;

/** A "YYYY-MM-DD" string as a local Date at noon (DST-safe), or null. */
export function parseDay(value) {
  const match = DAY_RE.exec(String(value || ''));
  if (!match) return null;
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]), 12);
  // Rejects 2026-02-31 and friends, which Date would roll over.
  return date.getDate() === Number(match[3]) && date.getMonth() === Number(match[2]) - 1 ? date : null;
}

/** A Date as its local "YYYY-MM-DD". */
export function toDay(date) {
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

export function today() {
  return toDay(new Date());
}

/** Monday..Sunday (ISO week) around `day`. */
export function weekRange(day) {
  const date = parseDay(day) || parseDay(today());
  const start = new Date(date);
  start.setDate(date.getDate() - ((date.getDay() + 6) % 7));
  const end = new Date(start);
  end.setDate(start.getDate() + 6);
  return { from: toDay(start), to: toDay(end) };
}

/** The first..last day of the calendar month around `day`. */
export function monthRange(day) {
  const date = parseDay(day) || parseDay(today());
  return {
    from: toDay(new Date(date.getFullYear(), date.getMonth(), 1, 12)),
    to: toDay(new Date(date.getFullYear(), date.getMonth() + 1, 0, 12)),
  };
}

/** The week/month `step` periods away from the one around `day`. */
export function shiftPeriod(period, day, step) {
  const date = parseDay(day) || parseDay(today());
  if (period === 'week') {
    date.setDate(date.getDate() + 7 * step);
    return weekRange(toDay(date));
  }
  if (period === 'month') {
    return monthRange(toDay(new Date(date.getFullYear(), date.getMonth() + step, 1, 12)));
  }
  return { from: day, to: day };
}

/**
 * The `{ period, from, to }` the page filters on, read from its URL
 * (`period`, `from`, `to`). A week/month is snapped to the calendar period
 * around `from` (this one when missing); a custom range keeps whichever
 * valid bounds it has (either may be open) and is put in order. Anything
 * unrecognised is all time.
 */
export function resolvePeriod(period, from, to) {
  if (period === 'week') return { period, ...weekRange(from) };
  if (period === 'month') return { period, ...monthRange(from) };
  if (period === 'custom') {
    let start = parseDay(from) ? from : '';
    let end = parseDay(to) ? to : '';
    if (start && end && start > end) [start, end] = [end, start];
    return { period, from: start, to: end };
  }
  return { period: 'all', from: '', to: '' };
}

/** "3 – 9 Nov 2026" / "November 2026" / "From 3 Nov 2026" … for display. */
export function periodLabel({ period, from, to }, formatDate, locale) {
  const start = parseDay(from);
  const end = parseDay(to);
  if (period === 'month' && start) return formatDate(start, locale, { year: 'numeric', month: 'long' });
  if (start && end) return `${formatDate(start, locale)} – ${formatDate(end, locale)}`;
  return '';
}
