/**
 * Evidence links: every dashboard/report number or chart selection opens the
 * Articles page on the articles it counted, with the project and the scope
 * it was counted in (a date period, or one analysis run) carried along.
 *
 * The backend resolves these params with the same rows and bucketing the
 * dashboard aggregates over (backend/services/intelligence/evidence_links.py),
 * so the Articles total matches the number that was clicked.
 */

// Chart dimensions a selection can carry, beyond the Articles page's own
// sentiment filter. Order is the order their chips show in.
export const EVIDENCE_DIMENSIONS = ['category', 'platform', 'language', 'region', 'gender', 'age_range', 'segment', 'trust', 'emotion', 'event_type', 'date', 'place', 'alignment', 'actor', 'theme', 'has', 'wording', 'wording_term', 'incident', 'sentiment_view'];
export const EVIDENCE_SCOPE_KEYS = ['period', 'run_id'];
// Ride along with `place` (a news-map point) and go when it goes:
// `place_roles` is which mention roles the map counted (sent to the API),
// `place_label` is the point's readable name for the chip (display only -
// `place` itself is a gazetteer key like "geonames:71137"), `place_scope`
// "within" means the place or anywhere under it (the Articles page's own
// place picker) rather than exactly that map point, and `place_precision`
// "exact" leaves out articles only placed there approximately (the map's
// "Only exact matches").
export const PLACE_COMPANION_KEYS = ['place_roles', 'place_label', 'place_scope', 'place_precision'];
// Readable names for buckets whose value is a key (an alignment key like
// "iran-aligned", a concept key like "victims||killed", an incident key like
// "inc-12" - backend services/incidents/) - display only.
export const LABEL_COMPANION_KEYS = {
  alignment: 'alignment_label', wording: 'wording_label', incident: 'incident_label',
  actor: 'actor_label', theme: 'theme_label', sentiment_view: 'sentiment_view_label',
};
const DISPLAY_ONLY_KEYS = ['place_label', ...Object.values(LABEL_COMPANION_KEYS)];
export const EVIDENCE_PERIODS = ['7d', '30d', 'all'];

// What the `has` filter can ask about (backend evidence_links.HAS_FLAGS);
// each part of the comma-separated value is a flag, "-flag" for "doesn't".
export const HAS_FLAGS = ['event', 'casualties', 'incident', 'located', 'market_report'];

/** `has` value -> { flag: true | false } (unknown parts dropped). */
export function parseHas(value) {
  const parsed = {};
  String(value || '').split(',').forEach((part) => {
    const text = part.trim().toLowerCase();
    const flag = text.replace(/^-/, '');
    if (HAS_FLAGS.includes(flag)) parsed[flag] = !text.startsWith('-');
  });
  return parsed;
}

/** { flag: true | false } -> `has` value ('' when nothing is asked). */
export function formatHas(parsed) {
  return HAS_FLAGS.filter((flag) => typeof parsed[flag] === 'boolean')
    .map((flag) => (parsed[flag] ? flag : `-${flag}`))
    .join(',');
}

// An open end of a published-date range (the `date` bucket needs both).
export const OPEN_DATE_START = '0001-01-01';
export const OPEN_DATE_END = '9999-12-31';

/** The `date` bucket for a published-date range; '' when both ends are open. */
export function publishedDateBucket(from, to) {
  if (!from && !to) return '';
  return `${from || OPEN_DATE_START}..${to || OPEN_DATE_END}`;
}

/** `date` bucket -> { from, to } with open ends as ''. */
export function readPublishedDate(value) {
  const [start = '', end] = String(value || '').split('..');
  const to = end === undefined ? start : end;
  return {
    from: start === OPEN_DATE_START ? '' : start,
    to: to === OPEN_DATE_END ? '' : to,
  };
}

/**
 * `/articles?...` for one selection. `runId` wins over `period`, same as the
 * dashboard's own scope (its run tab replaces the date tabs). `filters` keys
 * are EVIDENCE_DIMENSIONS plus `sentiment`; blank values are dropped.
 */
export function articlesEvidencePath({ projectId, period, runId, filters = {} } = {}) {
  const params = new URLSearchParams();
  if (projectId != null && projectId !== '') params.set('project_id', String(projectId));
  if (runId) params.set('run_id', String(runId));
  else if (period) params.set('period', String(period));
  Object.entries(filters).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') params.set(key, String(value));
  });
  const query = params.toString();
  return query ? `/articles?${query}` : '/articles';
}

/** `/articles?...` for one news-map point - see backend/services/geo/map_data.py. */
export function placeEvidencePath({ projectId, period, runId, filters = {}, placeKey, roles, label } = {}) {
  return articlesEvidencePath({
    projectId,
    period,
    runId,
    filters: { ...filters, place: placeKey, place_roles: roles, place_label: label },
  });
}

/**
 * `/articles?...` for one incident: exactly its own articles (GET
 * /api/articles?incident=), with no period/run scope - an incident is
 * already one bounded set.
 */
export function incidentEvidencePath({ projectId, incidentKey, label } = {}) {
  return articlesEvidencePath({ projectId, filters: { incident: incidentKey, incident_label: label } });
}

/** The evidence scope + dimensions present in a URLSearchParams, as a plain object. */
export function readEvidenceParams(searchParams) {
  const evidence = {};
  [...EVIDENCE_SCOPE_KEYS, ...EVIDENCE_DIMENSIONS].forEach((key) => {
    const value = (searchParams.get(key) || '').trim();
    if (value) evidence[key] = value;
  });
  if (evidence.place) {
    PLACE_COMPANION_KEYS.forEach((key) => {
      const value = (searchParams.get(key) || '').trim();
      if (value) evidence[key] = value;
    });
  }
  Object.entries(LABEL_COMPANION_KEYS).forEach(([key, companion]) => {
    const value = (searchParams.get(companion) || '').trim();
    if (evidence[key] && value) evidence[companion] = value;
  });
  // A term only means something inside its wording concept.
  if (evidence.wording_term && !evidence.wording) delete evidence.wording_term;
  if (evidence.period && !EVIDENCE_PERIODS.includes(evidence.period)) delete evidence.period;
  // A run scope replaces the period rather than narrowing it.
  if (evidence.run_id) delete evidence.period;
  return evidence;
}

/** `evidence` without `key` - and without its companions, when `key` is `place`. */
export function removeEvidenceKey(evidence, key) {
  const next = { ...evidence };
  delete next[key];
  if (key === 'place') PLACE_COMPANION_KEYS.forEach((companion) => delete next[companion]);
  if (LABEL_COMPANION_KEYS[key]) delete next[LABEL_COMPANION_KEYS[key]];
  if (key === 'wording') delete next.wording_term;
  return next;
}

/** The evidence params the API takes - `evidence` minus display-only keys. */
export function evidenceApiParams(evidence) {
  const params = { ...evidence };
  DISPLAY_ONLY_KEYS.forEach((key) => delete params[key]);
  return params;
}

/** Recharts slice/legend "other" folds the long tail together - there is no single bucket to open. */
export function isLinkableBucket(value) {
  return value !== undefined && value !== null && value !== '' && value !== 'other';
}
