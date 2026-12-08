// Shared helpers for incident payloads (backend services/incidents/).

// figures.compare()'s statuses - bounded enum, only the label is translated.
export const FIGURE_STATUSES = ['disagree', 'changed_over_time', 'consistent'];

/** The detail page for one incident; the project rides in the query. */
export function incidentPath(projectId, incidentKey) {
  const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
  return `/incidents/${encodeURIComponent(incidentKey)}${query}`;
}

/** A `_place_view` in the interface locale (Arabic label when there is one). */
export function placeLabel(place, locale) {
  if (!place) return '';
  return (locale === 'ar' ? place.label_ar || place.label_en : place.label_en || place.label_ar) || '';
}

/** "12 Mar" or "12 – 14 Mar 2026": an incident's event days. */
export function incidentDateRange(incident, formatDate, locale) {
  const start = incident?.event_date_start;
  const end = incident?.event_date_end;
  if (!start) return '';
  if (!end || end === start) return formatDate(start, locale);
  return `${formatDate(start, locale)} – ${formatDate(end, locale)}`;
}

/**
 * The number range a figure was read as: "12", "12–15", "≥ 12" ("at least
 * 12" - figures.py leaves `high` open), "≤ 30" ("up to 30"), "~30"
 * (approximate). A figure with no number ("dozens") is its own text.
 */
export function figureValueText(value, formatNumber, locale) {
  const { low, high } = value || {};
  if (low == null && high == null) return value?.text || '';
  let range;
  if (high == null) range = `≥ ${formatNumber(low, locale)}`;
  else if (low == null) range = `≤ ${formatNumber(high, locale)}`;
  else if (low === high) range = formatNumber(low, locale);
  else range = `${formatNumber(low, locale)}–${formatNumber(high, locale)}`;
  return value.approx ? `~${range}` : range;
}

