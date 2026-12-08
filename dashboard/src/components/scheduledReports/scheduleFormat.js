/**
 * Formatting shared by the Scheduled reports page's pieces. Schedule times
 * are wall-clock times in the backend's REPORT_TIMEZONE, and a report's
 * period is a pair of plain dates, so neither may be shifted into the
 * browser's own timezone.
 */

import { formatDate, formatNumber } from '../../lib/i18nFormat.js';

// 2024-01-01 was a Monday, so ISO weekday N is January N.
export function weekdayName(weekday, locale) {
  return formatDate(Date.UTC(2024, 0, weekday), locale, { weekday: 'long', timeZone: 'UTC' });
}

export function clockTime(hhmm, locale) {
  const [hours, minutes] = String(hhmm || '00:00').split(':').map(Number);
  return formatDate(Date.UTC(2024, 0, 1, hours, minutes), locale, {
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: 'UTC',
  });
}

export function plainDay(value, locale, options = { month: 'short', day: 'numeric' }) {
  return formatDate(`${value}T00:00:00Z`, locale, { ...options, timeZone: 'UTC' });
}

export function periodText(run, locale) {
  if (!run?.period_start) return '';
  if (run.period_start === run.period_end) {
    return plainDay(run.period_start, locale, { year: 'numeric', month: 'short', day: 'numeric' });
  }
  return `${plainDay(run.period_start, locale)} – ${plainDay(run.period_end, locale, {
    year: 'numeric', month: 'short', day: 'numeric',
  })}`;
}

export function zonedDateTime(value, locale, timezone, options = {}) {
  return formatDate(value, locale, {
    weekday: 'short', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
    hourCycle: 'h23', timeZone: timezone, ...options,
  });
}

export function fileSize(bytes, locale) {
  if (bytes == null) return '';
  if (bytes < 1024 * 1024) return `${formatNumber(Math.max(1, Math.round(bytes / 1024)), locale)} KB`;
  return `${formatNumber(bytes / (1024 * 1024), locale, { maximumFractionDigits: 1 })} MB`;
}

export function durationSeconds(run) {
  if (!run?.started_at || !run?.finished_at) return null;
  const seconds = (new Date(run.finished_at) - new Date(run.started_at)) / 1000;
  return Number.isFinite(seconds) && seconds >= 0 ? Math.round(seconds) : null;
}
