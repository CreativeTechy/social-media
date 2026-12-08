import { formatDate } from './i18nFormat.js';

// Helpers for the Events page (components/EventsPage.jsx).

// The backend's `event_type` bucket value for "reports an event of any type"
// (evidence_links.EVENT_TYPE_ANY): the page's "All event types".
export const ANY_EVENT_TYPE = 'any';

// A custom range may leave either end open; the `event_date` bucket needs both.
const OPEN_START = '0001-01-01';
const OPEN_END = '9999-12-31';

/** The `event_date` bucket ("from..to", inclusive) for a time filter
 * (lib/incidentPeriods.js' resolvePeriod()), '' for all time. */
export function eventDateBucket({ period, from, to }) {
  if (period === 'all' || (!from && !to)) return '';
  return `${from || OPEN_START}..${to || OPEN_END}`;
}

function articleEvent(article) {
  let insight = article?.insight_json;
  if (typeof insight === 'string') {
    try {
      insight = JSON.parse(insight);
    } catch {
      return null;
    }
  }
  const event = insight?.event;
  return event && typeof event === 'object' ? event : null;
}

/** The event type an article row reports (insight_json.event.type), or ''. */
export function articleEventType(article) {
  const type = articleEvent(article)?.type;
  return typeof type === 'string' ? type : '';
}

/** The publication date for display: parsed when it can be, else as written. */
export function articleDate(article, locale) {
  return formatDate(article?.published_at || article?.published, locale) || String(article?.published || '').trim();
}

const FULL_DAY = /^\d{4}-\d{2}-\d{2}$/;

/** The day the event happened, for display: the row's `event_day` when the
 * list was sorted by it (backend evidence_links.article_event_day()), else
 * insight_json.event.event_date when it gives a full day, else the
 * publication date - the same day the page's period filters on. */
export function articleEventDate(article, locale) {
  if (FULL_DAY.test(String(article?.event_day || ''))) return formatDate(article.event_day, locale) || article.event_day;
  const eventDate = String(articleEvent(article)?.event_date || '').trim();
  if (FULL_DAY.test(eventDate)) return formatDate(eventDate, locale) || eventDate;
  return articleDate(article, locale);
}
