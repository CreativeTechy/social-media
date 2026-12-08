import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  AlertTriangle, ArrowLeft, CalendarDays, ChevronLeft, ChevronRight, FileDown, Loader2, MapPin, RefreshCw, Search, Siren,
} from 'lucide-react';
import { useAuth } from '../auth/useAuth.js';
import {
  downloadIncidentsExport, getIncidentsExport, listProjectIncidents, recomputeProjectIncidents, startIncidentsExport,
} from '../api/incidentsApi.js';
import { useTranslatedLabels } from '../i18n/useTranslatedLabels.js';
import CertaintyBadge from './articles/CertaintyBadge.jsx';
import { formatDate, formatNumber } from '../lib/i18nFormat.js';
import { incidentDateRange, incidentPath, placeLabel } from '../lib/incidents.js';
import {
  INCIDENT_PERIODS, periodLabel, resolvePeriod, shiftPeriod, today,
} from '../lib/incidentPeriods.js';
import { getPageNumbers } from '../lib/articleHelpers.jsx';
import { eventTypeLabel, useEventTypes } from '../lib/eventTypes.js';
import '../styles/IntelligenceDashboard.css';
import '../styles/Articles.css';
import '../styles/Incidents.css';

const EMPTY_LIST = [];
// Incidents per page. Paging, the conflicts filter and the search all run on
// the server, so every incident in the project is reachable.
export const INCIDENTS_PAGE_SIZE = 25;
// Typing settles this long before the search is sent.
const SEARCH_DEBOUNCE_MS = 300;
// How often a running PDF export is asked how far it got.
export const EXPORT_POLL_INTERVAL_MS = 1000;
const wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

/**
 * A project's incidents (backend services/incidents/): one real event, every
 * outlet that reported it collapsed into independent sources. Busiest first,
 * as the API returns them. A global page with a project picker, like Actors.
 */
export default function IncidentsPage({ projectId = null, projects = [] }) {
  const { t, i18n } = useTranslation(['incidents', 'articles', 'common']);
  const { types: eventTypes, custom: customEventTypes } = useEventTypes();
  const locale = i18n.language === 'ar' ? 'ar' : 'en';
  const [searchParams, setSearchParams] = useSearchParams();
  const pickedProjectId = searchParams.get('project_id')
    || (projectId != null ? String(projectId?.id ?? projectId) : '');
  const selectedProjectId = projects.some((item) => String(item.id) === String(pickedProjectId))
    ? String(pickedProjectId)
    : (projects[0] ? String(projects[0].id) : '');
  const project = projects.find((item) => String(item.id) === selectedProjectId) || null;

  // The time filter lives in the URL (`period`, `from`, `to`) so a filtered
  // view survives a reload and can be shared.
  const timeFilter = resolvePeriod(searchParams.get('period'), searchParams.get('from'), searchParams.get('to'));
  const { from: dateFrom, to: dateTo } = timeFilter;

  const [query, setQuery] = useState('');
  const [searched, setSearched] = useState('');
  const [conflictsOnly, setConflictsOnly] = useState(false);
  const [page, setPage] = useState(1);
  const listTopRef = useRef(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [recomputing, setRecomputing] = useState(false);
  // null, or the running export's { stage, done, total } for the button.
  const [exportProgress, setExportProgress] = useState(null);
  const exporting = exportProgress !== null;
  const unmountedRef = useRef(false);
  useEffect(() => () => { unmountedRef.current = true; }, []);
  const [actionError, setActionError] = useState('');
  const { hasPermission } = useAuth();
  const canRecompute = hasPermission('pipeline.run');

  // The search goes to the server once typing settles; a new search starts
  // from the first page.
  useEffect(() => {
    const needle = query.trim();
    if (needle === searched) return undefined;
    const timer = setTimeout(() => {
      setSearched(needle);
      setPage(1);
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [query, searched]);
  // Event types are searched by their label in the interface language, which
  // only the dashboard knows - it sends the keys whose label matches.
  const matchingEventTypes = useMemo(() => {
    const needle = searched.toLocaleLowerCase();
    // Archived custom types too: their incidents still carry them.
    const keys = [...eventTypes, ...customEventTypes.filter((item) => item.archived).map((item) => item.key)];
    return needle ? keys.filter((key) => eventTypeLabel(t, key).toLocaleLowerCase().includes(needle)) : [];
  }, [searched, t, eventTypes, customEventTypes]);

  // Same "loading = result for another request" pattern as ActorsPage, so a
  // regroup or a page change keeps the current list on screen until the new
  // one lands.
  const requestKey = selectedProjectId
    ? JSON.stringify([selectedProjectId, conflictsOnly, searched, dateFrom, dateTo, page, reloadToken])
    : '';
  const [result, setResult] = useState({ key: '', projectId: '', incidents: [], total: 0, counts: null, error: '' });
  useEffect(() => {
    if (!requestKey) return undefined;
    const controller = new AbortController();
    const requestedProjectId = selectedProjectId;
    const offset = (page - 1) * INCIDENTS_PAGE_SIZE;
    listProjectIncidents(requestedProjectId, {
      limit: INCIDENTS_PAGE_SIZE, offset, conflictsOnly, q: searched, eventTypes: matchingEventTypes, dateFrom, dateTo,
    }, controller.signal)
      .then((payload) => {
        const incidents = Array.isArray(payload?.incidents) ? payload.incidents : [];
        const total = Number.isFinite(Number(payload?.total)) ? Number(payload.total) : offset + incidents.length;
        // A regroup can leave fewer pages than the one being shown: go to
        // the last page that still exists.
        if (!incidents.length && offset > 0 && total > 0) {
          setPage(Math.max(1, Math.ceil(total / INCIDENTS_PAGE_SIZE)));
          return;
        }
        setResult({
          key: requestKey, projectId: requestedProjectId, incidents, total, counts: payload?.counts || null, error: '',
        });
      })
      .catch((err) => {
        if (err?.name === 'AbortError') return;
        setResult({
          key: requestKey, projectId: requestedProjectId, incidents: [], total: 0, counts: null,
          error: err?.message || t('incidents:empty.loadError'),
        });
      });
    return () => controller.abort();
  }, [requestKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const current = result.projectId === selectedProjectId ? result : null;
  const loading = Boolean(requestKey) && result.key !== requestKey;
  const incidents = current?.incidents || EMPTY_LIST;
  const error = current?.error || '';
  const total = current?.total || 0;
  // No incidents at all, as opposed to none matching the filter or search.
  const projectHasNone = current?.counts
    ? (Number(current.counts.total) || 0) === 0
    : !conflictsOnly && !searched && timeFilter.period === 'all' && incidents.length === 0;

  const totalPages = Math.max(1, Math.ceil(total / INCIDENTS_PAGE_SIZE));
  const pageStart = (page - 1) * INCIDENTS_PAGE_SIZE;
  const pageNumbers = useMemo(() => getPageNumbers(page, totalPages), [page, totalPages]);
  const goToPage = (next) => {
    setPage(Math.min(Math.max(1, next), totalPages));
    listTopRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
  };

  const pickProject = (value) => {
    setPage(1);
    const next = new URLSearchParams(searchParams);
    if (value) next.set('project_id', value);
    else next.delete('project_id');
    setSearchParams(next, { replace: true });
  };

  // A new period starts from the first page. Week/month keep their start
  // day in `from`; switching to them starts on the current week/month, and
  // switching to a custom range starts from the period that was showing.
  const setTimeFilter = (period, from = '', to = '') => {
    setPage(1);
    const next = new URLSearchParams(searchParams);
    next.delete('from');
    next.delete('to');
    if (period === 'all') next.delete('period');
    else next.set('period', period);
    if (from) next.set('from', from);
    if (period === 'custom' && to) next.set('to', to);
    setSearchParams(next, { replace: true });
  };
  const pickPeriod = (period) => {
    if (period === 'week' || period === 'month') setTimeFilter(period, resolvePeriod(period, today()).from);
    else if (period === 'custom') setTimeFilter('custom', dateFrom, dateTo);
    else setTimeFilter('all');
  };
  const stepPeriod = (step) => setTimeFilter(timeFilter.period, shiftPeriod(timeFilter.period, dateFrom, step).from);

  const recompute = async () => {
    setRecomputing(true);
    setActionError('');
    try {
      await recomputeProjectIncidents(selectedProjectId);
      setReloadToken((token) => token + 1);
    } catch {
      setActionError(t('incidents:toolbar.recomputeFailed'));
    } finally {
      setRecomputing(false);
    }
  };

  // The PDF covers exactly what the list shows - every filter, every page
  // (up to the backend's cap) - in the interface language: titles and
  // names are translated server-side first, which with a local model can
  // take a while, so it runs as a job the button reports on.
  const exportPdf = async () => {
    setExportProgress({ stage: 'collecting' });
    setActionError('');
    try {
      const keys = [...eventTypes, ...customEventTypes.map((item) => item.key)];
      const eventTypeLabels = Object.fromEntries(keys.map((key) => [key, eventTypeLabel(t, key)]));
      const projectForExport = selectedProjectId;
      let job = await startIncidentsExport(projectForExport, {
        conflictsOnly, q: searched, eventTypes: matchingEventTypes, dateFrom, dateTo, locale, eventTypeLabels,
      });
      while (job.status === 'running') {
        if (unmountedRef.current) return;
        setExportProgress({ stage: job.stage, done: job.done, total: job.total });
        await wait(EXPORT_POLL_INTERVAL_MS);
        job = await getIncidentsExport(projectForExport, job.export_id);
      }
      if (job.status !== 'done') throw new Error(job.error || 'Export failed');
      const blob = await downloadIncidentsExport(projectForExport, job.export_id);
      if (unmountedRef.current) return;
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = job.filename || `incidents-${projectForExport}.pdf`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch {
      if (!unmountedRef.current) setActionError(t('incidents:toolbar.exportFailed'));
    } finally {
      if (!unmountedRef.current) setExportProgress(null);
    }
  };
  const exportLabel = !exportProgress ? t('incidents:toolbar.export')
    : exportProgress.total ? t(`incidents:export.stages.${exportProgress.stage}`, {
      defaultValue: t('incidents:toolbar.exporting'),
    }) + ` ${formatNumber(exportProgress.done || 0, locale)}/${formatNumber(exportProgress.total, locale)}`
      : t(`incidents:export.stages.${exportProgress.stage}`, { defaultValue: t('incidents:toolbar.exporting') });

  // Titles are written however the first report wrote them; shown in the
  // interface language once translated (cached server-side per project).
  const titleFor = useTranslatedLabels(incidents.map((incident) => incident.title), {
    projectId: selectedProjectId || undefined,
  });

  const fmt = (value) => formatNumber(value, locale);

  return (
    <div className="admin-page-shell articles-page-shell">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker"><Siren size={14} /> {t('incidents:page.kicker')}</div>
          <h1 className="admin-page-title">{t('incidents:page.title')}</h1>
          <p className="admin-page-subtitle">
            {project ? <span dir="auto">{project.display_name || project.name}</span> : null}
            {project ? ' — ' : ''}
            {t('incidents:page.subtitle')}
          </p>
        </div>
        <div className="admin-page-toolbar">
          <Link to="/dashboard" className="btn-secondary" style={{ textDecoration: 'none' }}>
            <ArrowLeft size={16} className="rtl-mirror" /> {t('incidents:page.backToDashboard')}
          </Link>
        </div>
      </div>

      <div className="glass-card incidents-toolbar">
        <label htmlFor="incidents-project-select" className="incidents-toolbar-label">
          {t('incidents:toolbar.projectLabel')}
        </label>
        <select
          id="incidents-project-select"
          value={selectedProjectId}
          onChange={(event) => pickProject(event.target.value)}
          className="filter-select"
          style={{ maxWidth: 320 }}
        >
          {projects.length === 0 && <option value="">{t('incidents:toolbar.noProjectsYet')}</option>}
          {projects.map((item) => (
            <option key={item.id} value={item.id} dir="auto">{item.display_name || item.name}</option>
          ))}
        </select>
        <label className="incidents-toolbar-check">
          <input type="checkbox" checked={conflictsOnly} onChange={(event) => { setConflictsOnly(event.target.checked); setPage(1); }} />
          {t('incidents:toolbar.conflictsOnly')}
        </label>
        <div className="incidents-toolbar-period">
          <CalendarDays size={14} style={{ opacity: 0.6 }} aria-hidden="true" />
          <select
            value={timeFilter.period}
            onChange={(event) => pickPeriod(event.target.value)}
            className="filter-select"
            aria-label={t('incidents:period.label')}
          >
            {INCIDENT_PERIODS.map((value) => (
              <option key={value} value={value}>{t(`incidents:period.options.${value}`)}</option>
            ))}
          </select>
          {timeFilter.period === 'week' || timeFilter.period === 'month' ? (
            <>
              <button
                type="button"
                className="btn-secondary incidents-period-step"
                onClick={() => stepPeriod(-1)}
                aria-label={t(`incidents:period.previous.${timeFilter.period}`)}
                title={t(`incidents:period.previous.${timeFilter.period}`)}
              >
                <ChevronLeft size={14} className="rtl-mirror" />
              </button>
              <span className="incidents-period-label">{periodLabel(timeFilter, formatDate, locale)}</span>
              <button
                type="button"
                className="btn-secondary incidents-period-step"
                onClick={() => stepPeriod(1)}
                aria-label={t(`incidents:period.next.${timeFilter.period}`)}
                title={t(`incidents:period.next.${timeFilter.period}`)}
              >
                <ChevronRight size={14} className="rtl-mirror" />
              </button>
            </>
          ) : null}
          {timeFilter.period === 'custom' ? (
            <>
              <label className="incidents-period-date">
                <span>{t('incidents:period.from')}</span>
                <input
                  type="date"
                  className="filter-select"
                  value={dateFrom}
                  max={dateTo || undefined}
                  onChange={(event) => setTimeFilter('custom', event.target.value, dateTo)}
                />
              </label>
              <label className="incidents-period-date">
                <span>{t('incidents:period.to')}</span>
                <input
                  type="date"
                  className="filter-select"
                  value={dateTo}
                  min={dateFrom || undefined}
                  onChange={(event) => setTimeFilter('custom', dateFrom, event.target.value)}
                />
              </label>
            </>
          ) : null}
        </div>
        <label className="incidents-toolbar-search">
          <Search size={14} style={{ opacity: 0.6 }} />
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t('incidents:toolbar.searchPlaceholder')}
            aria-label={t('incidents:toolbar.searchPlaceholder')}
            className="filter-select"
          />
        </label>
        {selectedProjectId ? (
          <button
            type="button"
            className="btn-secondary"
            onClick={exportPdf}
            disabled={exporting}
            title={t('incidents:toolbar.exportHint')}
          >
            {exporting ? <Loader2 size={14} className="spin" /> : <FileDown size={14} />}
            <span aria-live="polite">{exportLabel}</span>
          </button>
        ) : null}
        {canRecompute && selectedProjectId ? (
          <button
            type="button"
            className="btn-secondary"
            onClick={recompute}
            disabled={recomputing}
            title={t('incidents:toolbar.recomputeHint')}
          >
            {recomputing ? <Loader2 size={14} className="spin" /> : <RefreshCw size={14} />}
            {recomputing ? t('incidents:toolbar.recomputing') : t('incidents:toolbar.recompute')}
          </button>
        ) : null}
      </div>
      {actionError ? <p role="alert" className="incidents-error">{actionError}</p> : null}

      {!selectedProjectId ? (
        <div className="glass-card admin-empty-state">
          <div className="admin-empty-state-icon"><Siren size={18} /></div>
          <strong>{t('incidents:empty.pickProjectTitle')}</strong>
        </div>
      ) : loading && !incidents.length ? (
        <div className="glass-card run-detail-fallback"><Loader2 size={14} className="spin" /> {t('incidents:empty.loading')}</div>
      ) : error ? (
        <div className="glass-card admin-empty-state">
          <div className="admin-empty-state-icon"><AlertTriangle size={18} /></div>
          <strong>{t('incidents:empty.loadErrorTitle')}</strong>
          <span dir="auto">{error}</span>
        </div>
      ) : incidents.length === 0 && projectHasNone ? (
        <div className="glass-card admin-empty-state">
          <div className="admin-empty-state-icon"><Siren size={18} /></div>
          <strong>{t('incidents:empty.noIncidentsTitle')}</strong>
          <span>{t('incidents:empty.noIncidentsBody')}</span>
        </div>
      ) : (
        <>
          <p className="incidents-count" ref={listTopRef}>
            {totalPages > 1
              ? t('incidents:summary.range', {
                count: total, first: fmt(pageStart + 1), last: fmt(pageStart + incidents.length), formatted: fmt(total),
              })
              : t('incidents:summary.count', { count: total, formatted: fmt(total) })}
            {loading ? <Loader2 size={12} className="spin incidents-count-spinner" aria-label={t('incidents:empty.loading')} /> : null}
          </p>
          {incidents.length === 0 ? (
            <div className="glass-card run-detail-fallback">{t('incidents:empty.noMatches')}</div>
          ) : (
            <ul className="incidents-list" aria-busy={loading}>
              {incidents.map((incident) => (
                <li key={incident.incident_key}>
                  <IncidentRow
                    incident={incident}
                    title={titleFor(incident.title)}
                    projectId={selectedProjectId}
                    locale={locale}
                    fmt={fmt}
                    t={t}
                  />
                </li>
              ))}
            </ul>
          )}
          {totalPages > 1 ? (
            <nav className="articles-pagination" aria-label={t('incidents:pagination.ariaLabel')}>
              <button type="button" className="btn-secondary" onClick={() => goToPage(page - 1)} disabled={page === 1 || loading}>
                <ChevronLeft size={16} className="rtl-mirror" /> {t('common:actions.previous')}
              </button>
              {pageNumbers.map((number, index) => (number === '...' ? (
                <span key={`ellipsis-${index}`} className="articles-page-ellipsis">&hellip;</span>
              ) : (
                <button
                  key={number}
                  type="button"
                  className={`articles-page-btn ${number === page ? 'active' : ''}`}
                  onClick={() => goToPage(number)}
                  disabled={loading}
                  aria-current={number === page ? 'page' : undefined}
                >
                  {fmt(number)}
                </button>
              )))}
              <button type="button" className="btn-secondary" onClick={() => goToPage(page + 1)} disabled={page >= totalPages || loading}>
                {t('common:actions.next')} <ChevronRight size={16} className="rtl-mirror" />
              </button>
            </nav>
          ) : null}
        </>
      )}
    </div>
  );
}

/** `title`, when given, is the incident's title in the interface language;
 * the original stays on hover. */
export function IncidentRow({ incident, title = null, projectId, locale, fmt, t }) {
  const place = placeLabel(incident.place, locale);
  const dates = incidentDateRange(incident, formatDate, locale);
  return (
    <Link className="glass-card incident-row" to={incidentPath(projectId, incident.incident_key)}>
      <div className="incident-row-head">
        <strong className="incident-row-title" dir="auto" title={title ? incident.title : undefined}>
          {title || incident.title || t('incidents:row.untitled')}
        </strong>
        {incident.event_type ? <span className="panel-chip muted incident-type-chip">{eventTypeLabel(t, incident.event_type)}</span> : null}
        <CertaintyBadge certainty={incident.certainty} />
        {incident.has_conflicts ? (
          <span className="panel-chip warning incident-conflict-chip" title={t('incidents:row.conflictsHint')}>
            <AlertTriangle size={12} aria-hidden="true" /> {t('incidents:row.conflicts')}
          </span>
        ) : null}
      </div>
      <div className="incident-row-meta">
        <span><MapPin size={12} aria-hidden="true" /> <span dir="auto">{place || t('incidents:row.noPlace')}</span></span>
        {dates ? <span><CalendarDays size={12} aria-hidden="true" /> {dates}</span> : null}
        <span>{t('incidents:row.articles', { count: incident.article_count, formatted: fmt(incident.article_count) })}</span>
        <span>{t('incidents:row.sources', { count: incident.independent_sources, formatted: fmt(incident.independent_sources) })}</span>
      </div>
    </Link>
  );
}
