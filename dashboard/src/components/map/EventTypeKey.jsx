import { createElement, useMemo, useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { eventTypeColor, eventTypeLabel, useEventTypes } from '../../lib/eventTypes.js';
import { eventTypeIcon } from '../../lib/eventTypeIcons.js';

/** The event types the map's points show as icons, busiest first. */
function shownTypes(points) {
  const counts = new Map();
  (points || []).forEach((point) => {
    const type = point.dominant_event_type;
    if (type) counts.set(type, (counts.get(type) || 0) + (Number(point.article_count) || 0));
  });
  return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([type]) => type);
}

/** One event type's map badge, as drawn on the points. */
export function EventTypeBadge({ type }) {
  const Icon = eventTypeIcon(type);
  if (!Icon) return null;
  return (
    <i className="news-map-event-icon" style={{ background: eventTypeColor(type) }} aria-hidden="true">
      {createElement(Icon, { size: 11, strokeWidth: 2.4 })}
    </i>
  );
}

/**
 * The key to the points' event-type icons: only the types on the map right
 * now. Renders nothing when no point reports an event.
 */
export default function EventTypeKey({ points, t }) {
  useEventTypes();
  const types = useMemo(() => shownTypes(points), [points]);
  if (!types.length) return null;
  return (
    <div className="news-map-legend-row">
      <span>{t('map:legend.eventType')}</span>
      <span className="news-map-legend-event-types">
        {types.map((type) => (
          <span key={type}><EventTypeBadge type={type} />{eventTypeLabel(t, type)}</span>
        ))}
      </span>
    </div>
  );
}

const OPEN_KEY = 'eventsMap.legendOpen';

function readOpen() {
  try {
    return window.localStorage.getItem(OPEN_KEY) === '1';
  } catch {
    return false;
  }
}

/** The Events page's legend card: the same corner card as the news map's,
 *  holding only the event-type key. */
export function EventTypeLegend({ points, t }) {
  const [open, setOpen] = useState(readOpen);
  if (!shownTypes(points).length) return null;
  const toggle = () => setOpen((value) => {
    try {
      window.localStorage.setItem(OPEN_KEY, value ? '0' : '1');
    } catch {
      // Remembering is only a convenience.
    }
    return !value;
  });
  return (
    <div className={`news-map-legend${open ? ' is-open' : ''}`}>
      <button type="button" className="news-map-legend-toggle" aria-expanded={open} onClick={toggle}>
        {t('map:legend.title')}
        <ChevronDown size={14} />
      </button>
      {open ? (
        <div className="news-map-legend-body" aria-label={t('map:legend.title')}>
          <EventTypeKey points={points} t={t} />
        </div>
      ) : null}
    </div>
  );
}
