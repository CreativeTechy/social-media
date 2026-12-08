import { useTranslation } from 'react-i18next';
import { formatDate, formatNumber } from '../../lib/i18nFormat.js';
import { eventTypeLabel, useEventTypes, figureCountLabel } from '../../lib/eventTypes.js';
import { useActorNames } from '../../lib/actorLabels.js';

// An event_date is YYYY-MM-DD or YYYY-MM (structured_extraction.py); a
// month-only date is shown as written rather than as a made-up 1st.
function eventDateLabel(value, locale) {
  if (!value) return '';
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? (formatDate(value, locale) || value) : value;
}

// The article page's news card: the event, its key figures, who was
// involved, what named sources said, and what it says is still to come. Renders nothing for an article
// with none of these (product content, or analyzed before they existed).
export default function NewsDetailsPanel({ article }) {
  const { t, i18n } = useTranslation(['articles', 'common', 'sundayReport']);
  useEventTypes(); // re-render once custom event type labels load
  const event = article?.event;
  const figures = article?.figures || [];
  const actors = article?.actors || [];
  const claims = article?.claims || [];
  const upcoming = article?.upcoming || [];
  // Hooks run before the early return below.
  const actorName = useActorNames(actors);
  if (!event && !figures.length && !actors.length && !claims.length && !upcoming.length) return null;

  return (
    <section className="glass-card news-details" aria-labelledby="news-details-heading">
      <h3 id="news-details-heading" className="news-details-title">{t('news.heading')}</h3>

      {event ? (
        <div className="news-details-block">
          <h4>{t('news.event')}</h4>
          <p dir="auto" className="news-event">{event.what}</p>
          {event.type ? (
            <p className="news-meta">
              {t('news.eventType')}: <span className="news-event-type">{eventTypeLabel(t, event.type)}</span>
            </p>
          ) : null}
          {event.event_date ? (
            <p className="news-meta">{t('news.eventDate', { date: eventDateLabel(event.event_date, i18n.language) })}</p>
          ) : null}
        </div>
      ) : null}

      {figures.length ? (
        <div className="news-details-block">
          <h4>{t('news.figures')}</h4>
          <ul className="news-figures">
            {figures.map((figure) => {
              // The number as the article wrote it stays the headline; a
              // killed/injured/displaced/arrested count also shows how it
              // was read (structured_extraction.py), so tolls compare.
              const count = figureCountLabel(figure, (value) => formatNumber(value, i18n.language));
              const kind = figure.kind && figure.kind !== 'other' ? t(`news.figureKinds.${figure.kind}`, { defaultValue: figure.kind }) : '';
              return (
                <li key={`${figure.label}-${figure.value}`}>
                  <strong dir="auto">{figure.value}</strong>
                  <span dir="auto">{figure.label}</span>
                  {count ? <span className="news-figure-count" title={kind}>{kind ? `${kind}: ` : ''}<bdi>{count}</bdi></span> : null}
                  {figure.attributed_to ? (
                    <span className="news-meta" dir="auto">{t('news.attributedTo', { source: figure.attributed_to })}</span>
                  ) : null}
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}

      {actors.length ? (
        <div className="news-details-block">
          <h4>{t('news.actors')}</h4>
          <ul className="news-actors">
            {actors.map((actor) => {
              // The canonical name (services/actors/), with the spelling the
              // article used on hover when it differs.
              const shown = actorName(actor);
              const written = actor.name && actor.name !== shown ? actor.name : undefined;
              return (
                <li key={actor.actor_key || actor.name}>
                  <span className="news-actor-name" dir="auto" title={written}>{shown}</span>
                  <span className="news-actor-type">{t(`news.actorTypes.${actor.type}`, { defaultValue: actor.type })}</span>
                  {actor.role ? <span className="news-meta" dir="auto">{actor.role}</span> : null}
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}

      {claims.length ? (
        <div className="news-details-block">
          <h4>{t('news.claims')}</h4>
          <ul className="news-claims">
            {claims.map((claim) => (
              <li key={`${claim.attributed_to}-${claim.claim}`}>
                <span dir="auto">{claim.claim}</span>
                <span className="news-meta" dir="auto">{claim.attributed_to}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {upcoming.length ? (
        <div className="news-details-block">
          <h4>{t('news.upcoming')}</h4>
          <ul className="news-claims news-upcoming">
            {upcoming.map((item) => (
              <li key={`${item.date}-${item.what}`}>
                <span dir="auto">{item.what}</span>
                <span className="news-meta">
                  <span className="news-actor-type">{t(`sundayReport:calendar.kinds.${item.kind || 'other'}`)}</span>
                  {' '}
                  <span dir="auto">
                    {[eventDateLabel(item.date, i18n.language), item.date_text, item.actor].filter(Boolean).join(' · ')}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
