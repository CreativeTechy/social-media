import { useTranslation } from 'react-i18next';
import { Link, useNavigate } from 'react-router-dom';
import { Bar, BarChart, CartesianGrid, Legend, Tooltip } from 'recharts';
import { XAxis, YAxis } from './ChartAxes.jsx';
import ResponsiveContainer from './ResponsiveChartContainer.jsx';
import { eventTypeColor, eventTypeLabel, useEventTypes } from '../lib/eventTypes.js';
import { formatDate, formatNumber } from '../lib/i18nFormat.js';

function dayLabel(value, locale) {
  return formatDate(value, locale, { month: 'short', day: 'numeric' }) || value;
}

/**
 * "Events by type over time": articles per publication day, stacked by the
 * kind of event they report (intelligence.event_type_series). A bar segment
 * opens the Articles page on that day + type, a type in the list on every
 * article of that type - the backend's `date`/`event_type` evidence buckets,
 * so the count and the list it opens agree. "other" is a real type here,
 * so it is linkable too (unlike a chart's folded long tail).
 */
export default function EventsByTypeCard({ series = [], totals = [], evidencePath }) {
  const { t, i18n } = useTranslation(['dashboard', 'common']);
  useEventTypes(); // re-render once custom types' labels/colors load
  const locale = i18n.language;
  const navigate = useNavigate();
  const types = totals.map((item) => item.type);

  return (
    <article className="glass-card intelligence-card intelligence-events-card">
      <div className="intelligence-card-heading">
        <h3>{t('dashboard:eventsByType.title')}</h3>
        <span>{t('dashboard:eventsByType.subtitle')}</span>
      </div>
      {types.length ? (
        <>
          <ResponsiveContainer width="100%" height={280}>
            <BarChart data={series} className="intelligence-clickable-chart">
              <CartesianGrid strokeDasharray="3 3" stroke="rgba(15,23,42,.09)" vertical={false} />
              <XAxis dataKey="date" tickFormatter={(value) => dayLabel(value, locale)} minTickGap={24} />
              <YAxis allowDecimals={false} />
              <Tooltip
                labelFormatter={(value) => formatDate(value, locale) || value}
                formatter={(value, name) => [formatNumber(value, locale), name]}
              />
              <Legend />
              {types.map((type) => (
                <Bar
                  key={type}
                  dataKey={type}
                  stackId="events"
                  name={eventTypeLabel(t, type)}
                  fill={eventTypeColor(type)}
                  cursor="pointer"
                  onClick={(entry) => {
                    const date = entry?.payload?.date ?? entry?.date;
                    if (date) navigate(evidencePath({ date, event_type: type }));
                  }}
                />
              ))}
            </BarChart>
          </ResponsiveContainer>
          <ul className="intelligence-event-types" aria-label={t('dashboard:eventsByType.typesLabel')}>
            {totals.map((item) => (
              <li key={item.type}>
                <Link to={evidencePath({ event_type: item.type })}>
                  <i style={{ background: eventTypeColor(item.type) }} aria-hidden="true" />
                  <span>{eventTypeLabel(t, item.type)}</span>
                  <strong>{formatNumber(item.total, locale)}</strong>
                </Link>
              </li>
            ))}
          </ul>
          <p className="intelligence-chart-hint">{t('dashboard:eventsByType.hint')}</p>
        </>
      ) : (
        <p className="intelligence-empty">{t('dashboard:eventsByType.empty')}</p>
      )}
    </article>
  );
}
