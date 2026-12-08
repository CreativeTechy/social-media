import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { AlertTriangle, CalendarDays, MapPin, Siren } from 'lucide-react';
import { getArticleIncident } from '../../api/incidentsApi.js';
import { useTranslatedLabels } from '../../i18n/useTranslatedLabels.js';
import CertaintyBadge from './CertaintyBadge.jsx';
import { formatDate, formatNumber } from '../../lib/i18nFormat.js';
import { incidentDateRange, incidentPath, placeLabel } from '../../lib/incidents.js';
import { eventTypeLabel, useEventTypes } from '../../lib/eventTypes.js';
import { incidentEvidencePath } from '../../lib/evidenceLinks.js';
import '../../styles/Incidents.css';

// The article page's incident card: which real event this article is one
// report of, if any. Renders nothing for an article in no incident, so most
// articles show no extra card at all.
export default function IncidentPanel({ projectId, articleId }) {
  const { t, i18n } = useTranslation(['incidents', 'articles']);
  useEventTypes(); // re-render once custom event type labels load
  const locale = i18n.language === 'ar' ? 'ar' : 'en';
  const requestKey = projectId && articleId ? `${projectId}|${articleId}` : '';
  const [result, setResult] = useState({ key: '', incident: null });

  useEffect(() => {
    if (!requestKey) return undefined;
    const controller = new AbortController();
    getArticleIncident(projectId, articleId, controller.signal)
      .then((data) => setResult({ key: requestKey, incident: data?.incident || null }))
      .catch((err) => {
        if (err?.name === 'AbortError') return;
        setResult({ key: requestKey, incident: null });
      });
    return () => controller.abort();
  }, [requestKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const incident = result.key === requestKey ? result.incident : null;
  // The title in the interface language once translated (see IncidentsPage).
  const titleFor = useTranslatedLabels(incident ? [incident.title] : [], { projectId });
  if (!incident) return null;
  const title = titleFor(incident.title) || incident.title;

  const fmt = (value) => formatNumber(value, locale);
  const place = placeLabel(incident.place, locale);
  const dates = incidentDateRange(incident, formatDate, locale);
  const sources = t('incidents:row.sources', { count: incident.independent_sources, formatted: fmt(incident.independent_sources) });

  return (
    <section className="glass-card incident-panel" aria-labelledby="incident-panel-heading">
      <header className="incident-panel-header">
        <h3 id="incident-panel-heading" className="certainty-title"><Siren size={15} aria-hidden="true" /> {t('incidents:panel.heading')}</h3>
        <CertaintyBadge certainty={incident.certainty} />
        {incident.event_type ? <span className="panel-chip muted incident-type-chip">{eventTypeLabel(t, incident.event_type)}</span> : null}
        {incident.has_conflicts ? (
          <span className="panel-chip warning incident-conflict-chip" title={t('incidents:row.conflictsHint')}>
            <AlertTriangle size={12} aria-hidden="true" /> {t('incidents:row.conflicts')}
          </span>
        ) : null}
      </header>
      <p className="incident-muted">{t('incidents:panel.partOf')}</p>
      <p className="incident-panel-title" dir="auto">{title || t('incidents:row.untitled')}</p>
      <div className="incident-row-meta">
        {place ? <span><MapPin size={12} aria-hidden="true" /> <span dir="auto">{place}</span></span> : null}
        {dates ? <span><CalendarDays size={12} aria-hidden="true" /> {dates}</span> : null}
        <span>{t('incidents:panel.otherReports', { count: incident.article_count, formatted: fmt(incident.article_count), sources })}</span>
      </div>
      <div className="incident-panel-actions">
        <Link className="btn-secondary" to={incidentPath(projectId, incident.incident_key)}>
          {t('incidents:panel.open')}
        </Link>
        <Link className="btn-secondary" to={incidentEvidencePath({ projectId, incidentKey: incident.incident_key, label: title })}>
          {t('incidents:detail.viewAll', { count: incident.article_count, formatted: fmt(incident.article_count) })}
        </Link>
      </div>
    </section>
  );
}
