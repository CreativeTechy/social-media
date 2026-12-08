import { useCallback, useEffect, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, ArrowLeft, CalendarDays, Info, List, Loader2, MapPin, Siren } from 'lucide-react';
import { getProjectIncident } from '../api/incidentsApi.js';
import CertaintyBadge from './articles/CertaintyBadge.jsx';
import { useActorNames } from '../lib/actorLabels.js';
import { useTranslatedLabels } from '../i18n/useTranslatedLabels.js';
import { formatDate, formatDateTime, formatNumber } from '../lib/i18nFormat.js';
import { figureValueText, incidentDateRange, placeLabel } from '../lib/incidents.js';
import { eventTypeLabel, useEventTypes } from '../lib/eventTypes.js';
import { incidentEvidencePath } from '../lib/evidenceLinks.js';
import '../styles/IntelligenceDashboard.css';
import '../styles/Articles.css';
import '../styles/Incidents.css';

const EMPTY_LIST = [];

/**
 * One incident (GET .../incidents/{key}): the first report, where and who,
 * the figures each outlet gave and whether they agree, every outlet's
 * version, and how coverage grew day by day. `?project_id=` names the
 * project; the dashboard's selected project is the fallback.
 */
export default function IncidentDetailPage({ projectId = null }) {
  const { t, i18n } = useTranslation(['incidents', 'articles', 'sources', 'common']);
  useEventTypes(); // re-render once custom event type labels load
  const locale = i18n.language === 'ar' ? 'ar' : 'en';
  const { incidentKey } = useParams();
  const [searchParams] = useSearchParams();
  const effectiveProjectId = searchParams.get('project_id')
    || (projectId != null ? String(projectId?.id ?? projectId) : '');

  const requestKey = effectiveProjectId && incidentKey ? `${effectiveProjectId}|${incidentKey}` : '';
  const [result, setResult] = useState({ key: '', incident: null, error: '', notFound: false });
  useEffect(() => {
    if (!requestKey) return undefined;
    const controller = new AbortController();
    getProjectIncident(effectiveProjectId, incidentKey, controller.signal)
      .then((payload) => setResult({ key: requestKey, incident: payload?.incident || null, error: '', notFound: false }))
      .catch((err) => {
        if (err?.name === 'AbortError') return;
        setResult({
          key: requestKey, incident: null, notFound: err?.status === 404,
          error: err?.message || t('incidents:empty.loadError'),
        });
      });
    return () => controller.abort();
  }, [requestKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const loading = Boolean(requestKey) && result.key !== requestKey;
  const incident = result.key === requestKey ? result.incident : null;
  const nameFor = useActorNames(incident?.actors || EMPTY_LIST, { projectId: effectiveProjectId || undefined });
  // Titles and "what happened" are written however each outlet wrote them;
  // shown in the interface language once translated (same server-side
  // cache the Incidents list and PDF use), the original until then.
  const translatedFor = useTranslatedLabels(incident ? [
    incident.title, incident.first_report?.title, incident.first_report?.what,
    ...(incident.outlets || []).flatMap((outlet) => (outlet.articles || []).flatMap((article) => [article.title, article.what])),
  ] : EMPTY_LIST, { projectId: effectiveProjectId || undefined });
  const shown = useCallback((value) => translatedFor(value) || value, [translatedFor]);
  const fmt = (value) => formatNumber(value, locale);
  const backPath = effectiveProjectId ? `/incidents?project_id=${encodeURIComponent(effectiveProjectId)}` : '/incidents';

  let body;
  if (loading) {
    body = <div className="glass-card run-detail-fallback"><Loader2 size={14} className="spin" /> {t('incidents:empty.loading')}</div>;
  } else if (result.notFound) {
    body = (
      <div className="glass-card admin-empty-state">
        <div className="admin-empty-state-icon"><Siren size={18} /></div>
        <strong>{t('incidents:empty.notFoundTitle')}</strong>
        <span>{t('incidents:empty.notFoundBody')}</span>
      </div>
    );
  } else if (result.error) {
    body = (
      <div className="glass-card admin-empty-state">
        <div className="admin-empty-state-icon"><AlertTriangle size={18} /></div>
        <strong>{t('incidents:empty.loadErrorTitle')}</strong>
        <span dir="auto">{result.error}</span>
      </div>
    );
  } else if (incident) {
    body = <IncidentBody incident={incident} locale={locale} fmt={fmt} nameFor={nameFor} shown={shown} t={t} />;
  } else {
    body = null;
  }

  return (
    <div className="admin-page-shell articles-page-shell">
      <div className="admin-page-header">
        <div style={{ minWidth: 0 }}>
          <div className="admin-page-kicker"><Siren size={14} /> {t('incidents:page.kicker')}</div>
          <h1 className="admin-page-title" dir="auto">{incident ? shown(incident.title) || t('incidents:row.untitled') : t('incidents:page.title')}</h1>
          {incident ? (
            <div className="incident-header-meta">
              <CertaintyBadge certainty={incident.certainty} size="large" />
              {incident.event_type ? <span className="panel-chip muted incident-type-chip">{eventTypeLabel(t, incident.event_type)}</span> : null}
              {incident.has_conflicts ? (
                <span className="panel-chip warning incident-conflict-chip" title={t('incidents:row.conflictsHint')}>
                  <AlertTriangle size={12} aria-hidden="true" /> {t('incidents:row.conflicts')}
                </span>
              ) : null}
              <span className="incident-header-reason">{certaintyReason(t, incident.certainty)}</span>
            </div>
          ) : null}
        </div>
        <div className="admin-page-toolbar">
          <Link to={backPath} className="btn-secondary" style={{ textDecoration: 'none' }}>
            <ArrowLeft size={16} className="rtl-mirror" /> {t('incidents:page.backToIncidents')}
          </Link>
          {incident && effectiveProjectId ? (
            <Link
              to={incidentEvidencePath({ projectId: effectiveProjectId, incidentKey: incident.incident_key, label: shown(incident.title) })}
              className="btn-primary"
              style={{ textDecoration: 'none' }}
            >
              <List size={16} /> {t('incidents:detail.viewAll', { count: incident.article_count, formatted: fmt(incident.article_count) })}
            </Link>
          ) : null}
        </div>
      </div>
      {body}
    </div>
  );
}

function certaintyReason(t, certainty) {
  const reason = (certainty?.reasons || [])[0];
  return reason ? t(`incidents:certaintyReasons.${reason}`, { defaultValue: '' }) : '';
}

function IncidentBody({ incident, locale, fmt, nameFor, shown, t }) {
  const first = incident.first_report;
  const dates = incidentDateRange(incident, formatDate, locale);
  return (
    <div className="incident-detail">
      <section className="glass-card incident-overview" aria-label={t('incidents:detail.where')}>
        <div className="incident-row-meta">
          <span><MapPin size={12} aria-hidden="true" /> <span dir="auto">{placeLabel(incident.place, locale) || t('incidents:row.noPlace')}</span></span>
          {dates ? <span><CalendarDays size={12} aria-hidden="true" /> {dates}</span> : null}
          <span>{t('incidents:row.articles', { count: incident.article_count, formatted: fmt(incident.article_count) })}</span>
          <span>{t('incidents:row.sources', { count: incident.independent_sources, formatted: fmt(incident.independent_sources) })}</span>
        </div>
        <p className="incident-disclaimer">
          <Info size={13} aria-hidden="true" /> {t('incidents:detail.disclaimer')}
          {incident.computed_at ? ` · ${t('incidents:detail.computedAt', { date: formatDateTime(incident.computed_at, locale) })}` : ''}
        </p>
      </section>

      {first ? (
        <section className="glass-card" aria-labelledby="incident-first-report">
          <h3 id="incident-first-report" className="run-detail-section-title">{t('incidents:detail.firstReport')}</h3>
          <Link to={`/articles/${first.article_id}`} className="incident-first-title" dir="auto">{shown(first.title) || t('incidents:row.untitled')}</Link>
          {first.what ? <p className="incident-what" dir="auto">{shown(first.what)}</p> : null}
          <p className="incident-muted">
            <span className={`certainty-tier-dot ${first.tier}`} aria-hidden="true" />{' '}
            <span dir="auto">{t('incidents:detail.firstReportBy', {
              source: first.source || '',
              date: first.published ? formatDateTime(first.published, locale) : '',
            })}</span>
          </p>
        </section>
      ) : null}

      {(incident.sites?.length || incident.actors?.length) ? (
        <section className="glass-card incident-where-who">
          {incident.sites?.length ? (
            <div>
              <h3 className="run-detail-section-title">{t('incidents:detail.where')}</h3>
              <div className="incident-chips">
                {incident.sites.map((site) => (
                  <span key={site.place_key} className="certainty-source">
                    <MapPin size={12} aria-hidden="true" /> <span dir="auto">{placeLabel(site, locale)}</span>
                    <span className="certainty-source-count">×{fmt(site.articles)}</span>
                  </span>
                ))}
              </div>
            </div>
          ) : null}
          {incident.actors?.length ? (
            <div>
              <h3 className="run-detail-section-title">{t('incidents:detail.actors')}</h3>
              <div className="incident-chips">
                {incident.actors.map((actor) => (
                  <span key={actor.actor_key} className="certainty-source">
                    <span dir="auto">{nameFor(actor)}</span>
                    <span className="certainty-source-count">×{fmt(actor.articles)}</span>
                  </span>
                ))}
              </div>
            </div>
          ) : null}
        </section>
      ) : null}

      <FiguresSection figures={incident.figures || EMPTY_LIST} locale={locale} t={t} />
      <OutletsSection outlets={incident.outlets || EMPTY_LIST} locale={locale} shown={shown} t={t} />
      <TimelineSection timeline={incident.timeline || EMPTY_LIST} undated={incident.undated_articles || 0} locale={locale} fmt={fmt} t={t} />
    </div>
  );
}

function figureName(t, figure) {
  return figure.kind ? t(`incidents:figureKinds.${figure.kind}`, { defaultValue: figure.label || figure.kind }) : (figure.label || figure.key);
}

function FiguresSection({ figures, locale, t }) {
  return (
    <section className="glass-card" aria-labelledby="incident-figures">
      <h3 id="incident-figures" className="run-detail-section-title">{t('incidents:detail.figures')}</h3>
      {figures.length === 0 ? (
        <p className="incident-muted">{t('incidents:detail.figuresEmpty')}</p>
      ) : (
        <>
          <ul className="incident-figures">
            {figures.map((figure) => (
              <li key={figure.key} className={`incident-figure ${figure.status}`}>
                <div className="incident-figure-head">
                  <strong dir="auto">{figureName(t, figure)}</strong>
                  <span className={`incident-figure-status ${figure.status}`} title={t(`incidents:figureStatusHints.${figure.status}`, { defaultValue: '' })}>
                    {t(`incidents:figureStatus.${figure.status}`, { defaultValue: figure.status })}
                  </span>
                  <span className="incident-muted">{t('incidents:detail.reportsCount', { count: figure.reports })}</span>
                </div>
                <ul className="incident-figure-values">
                  {(figure.values || []).map((value, index) => (
                    <li key={`${value.article_id}-${index}`}>
                      <Link to={`/articles/${value.article_id}`} className="incident-figure-number" title={value.text} dir="auto">
                        {figureValueText(value, formatNumber, locale)}
                      </Link>
                      <span dir="auto">{value.source}</span>
                      {value.published ? <small className="incident-muted">{formatDateTime(value.published, locale)}</small> : null}
                      {value.text ? <q className="incident-figure-quote" dir="auto">{value.text}</q> : null}
                    </li>
                  ))}
                </ul>
              </li>
            ))}
          </ul>
          <p className="incident-muted incident-footnote">{t('incidents:detail.figuresDisclaimer')}</p>
        </>
      )}
    </section>
  );
}

function OutletsSection({ outlets, locale, shown, t }) {
  if (!outlets.length) return null;
  return (
    <section className="glass-card" aria-labelledby="incident-outlets">
      <h3 id="incident-outlets" className="run-detail-section-title">{t('incidents:detail.outlets')}</h3>
      <ul className="incident-outlets">
        {outlets.map((outlet, index) => (
          <li key={`${outlet.label}-${index}`} className="incident-outlet">
            <div className="incident-outlet-head">
              <span className={`certainty-tier-dot ${outlet.tier}`} aria-hidden="true" />
              <strong dir="auto">{outlet.label}</strong>
              <span className="incident-muted">{t(`sources:trustTier.${outlet.tier}`, { defaultValue: outlet.tier })}</span>
              <span className="incident-muted">· {t('incidents:detail.outletArticles', { count: outlet.articles?.length || 0 })}</span>
            </div>
            <ul className="incident-outlet-articles">
              {(outlet.articles || []).map((article) => (
                <li key={article.id}>
                  <Link to={`/articles/${article.id}`} dir="auto">{shown(article.title) || t('incidents:row.untitled')}</Link>
                  {article.what ? <span className="incident-what" dir="auto">{shown(article.what)}</span> : null}
                  <small className="incident-muted">
                    {article.published ? formatDateTime(article.published, locale) : null}
                    {article.hedged ? <span className="panel-chip muted incident-hedged">{t('incidents:detail.hedged')}</span> : null}
                  </small>
                  {article.figures?.length ? (
                    <span className="incident-outlet-figures" dir="auto">
                      {article.figures.map((figure) => [figure.value, figure.label].filter(Boolean).join(' ')).join(' · ')}
                    </span>
                  ) : null}
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
    </section>
  );
}

function TimelineSection({ timeline, undated, locale, fmt, t }) {
  if (!timeline.length && !undated) return null;
  const peak = Math.max(1, ...timeline.map((day) => day.articles || 0));
  return (
    <section className="glass-card" aria-labelledby="incident-timeline">
      <h3 id="incident-timeline" className="run-detail-section-title">{t('incidents:detail.timeline')}</h3>
      {timeline.length ? (
        <table className="incident-timeline">
          <thead>
            <tr>
              <th scope="col"><span className="sr-only">{t('incidents:detail.timeline')}</span></th>
              <th scope="col">{t('incidents:detail.timelineArticles')}</th>
              <th scope="col">{t('incidents:detail.timelineNewSources')}</th>
            </tr>
          </thead>
          <tbody>
            {timeline.map((day) => (
              <tr key={day.date}>
                <th scope="row">{formatDate(day.date, locale)}</th>
                <td>
                  <span className="incident-timeline-bar">
                    <span style={{ inlineSize: `${Math.round((day.articles / peak) * 100)}%` }} />
                  </span>
                  <span className="incident-timeline-value">{fmt(day.articles)}</span>
                </td>
                <td className="incident-timeline-value">{day.new_sources ? `+${fmt(day.new_sources)}` : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {undated ? <p className="incident-muted incident-footnote">{t('incidents:detail.undated', { count: undated })}</p> : null}
    </section>
  );
}
