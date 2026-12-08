import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  AlertTriangle, ArrowLeft, CalendarDays, ChevronLeft, ChevronRight, FileDown, Info, Loader2, MapPin, Search, Swords, X,
} from 'lucide-react';
import { getProjectMap } from '../api/mapApi.js';
import { listArticles } from '../api/articlesApi.js';
import {
  downloadEventsExport, getEventsExport, getProjectEventTypes, startEventsExport,
} from '../api/eventsApi.js';
import { useTranslatedLabels } from '../i18n/useTranslatedLabels.js';
import {
  eventTypeColor, eventTypeLabel, eventTypesLine, isEventTypeKey, useEventTypes,
} from '../lib/eventTypes.js';
import {
  INCIDENT_PERIODS, periodLabel, resolvePeriod, shiftPeriod, today,
} from '../lib/incidentPeriods.js';
import { getPageNumbers } from '../lib/articleHelpers.jsx';
import { formatDate, formatNumber } from '../lib/i18nFormat.js';
import { ANY_EVENT_TYPE, articleEventDate, articleEventType, eventDateBucket } from '../lib/events.js';
import { detectBasemap } from '../lib/newsMap.js';
import NewsMapCanvas from './map/NewsMapCanvas.jsx';
import { EventTypeLegend } from './map/EventTypeKey.jsx';
import '../styles/IntelligenceDashboard.css';
import '../styles/Articles.css';
import '../styles/NewsMap.css';
import '../styles/Incidents.css';
import '../styles/Events.css';

const EVENTS_PAGE_SIZE = 25;
// Only where articles say the event happened - not where a report was filed
// from or a place merely mentioned.
const ROLES = 'event_site';
const EMPTY_LIST = [];
// How often a running PDF export is asked how far it got.
const EXPORT_POLL_INTERVAL_MS = 1000;
// Typing in the list's search box settles this long before it is sent.
const SEARCH_DEBOUNCE_MS = 300;
const wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

/**
 * Events: what a project's articles report happening, on a map, with the
 * articles listed under it. One project at a time, narrowed by event type
 * and by a week / month / custom range; picking a place on the map narrows
 * the list to it, and the list's search box (`q`) narrows the list (not the
 * map). The list runs latest event first (`sort=event_date.desc`, the day the
 * event happened). Reads the same rows as the news map and the Articles page
 * (services/intelligence/evidence_links.py), so a point's count and the list
 * it narrows to agree. Every filter rides in the URL.
 */
export default function EventsPage({ projectId = null, projects = [] }) {
  const { t, i18n } = useTranslation(['events', 'incidents', 'map', 'common']);
  const { types: eventTypes, custom: customEventTypes } = useEventTypes();
  const locale = i18n.language === 'ar' ? 'ar' : 'en';
  const [searchParams, setSearchParams] = useSearchParams();
  const fmt = (value) => formatNumber(value, locale);

  const pickedProjectId = searchParams.get('project_id')
    || (projectId != null ? String(projectId?.id ?? projectId) : '');
  const selectedProjectId = projects.some((item) => String(item.id) === String(pickedProjectId))
    ? String(pickedProjectId)
    : (projects[0] ? String(projects[0].id) : '');
  const project = projects.find((item) => String(item.id) === selectedProjectId) || null;

  const rawType = searchParams.get('event_type') || '';
  const eventType = isEventTypeKey(rawType) && rawType !== ANY_EVENT_TYPE ? rawType : '';
  const timeFilter = resolvePeriod(searchParams.get('period'), searchParams.get('from'), searchParams.get('to'));
  const { from: dateFrom, to: dateTo } = timeFilter;
  const dateBucket = eventDateBucket(timeFilter);
  const placeKey = searchParams.get('place') || '';
  const searched = (searchParams.get('q') || '').trim();

  const [page, setPage] = useState(1);
  const listTopRef = useRef(null);

  // The search box is sent (and kept in the URL as `q`) once typing settles,
  // starting the list from its first page.
  const [query, setQuery] = useState(searched);
  // `q` changed from outside the box (a link or the sidebar to /events): the
  // URL wins, or the debounce below would write the old text back. The box's
  // own writes already match its trimmed text, so typing is left alone.
  const [syncedSearch, setSyncedSearch] = useState(searched);
  if (searched !== syncedSearch) {
    setSyncedSearch(searched);
    if (query.trim() !== searched) setQuery(searched);
  }
  useEffect(() => {
    const needle = query.trim();
    if (needle === searched) return undefined;
    const timer = setTimeout(() => {
      setPage(1);
      setSearchParams((current) => {
        const next = new URLSearchParams(current);
        if (needle) next.set('q', needle);
        else next.delete('q');
        return next;
      }, { replace: true });
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [query, searched, setSearchParams]);
  // The search also looks through what happened, actors, places, figures,
  // claims and translated titles (backend services/events/event_order.py);
  // event types it matches by their label in the interface language, which
  // only the dashboard knows - so it sends the keys whose label matches.
  const searchEventTypes = useMemo(() => {
    const needle = searched.toLocaleLowerCase();
    if (!needle) return '';
    const keys = [...eventTypes, ...customEventTypes.map((item) => item.key)];
    return [...new Set(keys)].filter((key) => eventTypeLabel(t, key).toLocaleLowerCase().includes(needle)).join(',');
  }, [searched, t, eventTypes, customEventTypes]);

  // Every filter change starts the list from its first page.
  const updateParams = (apply) => {
    setPage(1);
    const next = new URLSearchParams(searchParams);
    apply(next);
    setSearchParams(next, { replace: true });
  };
  const pickProject = (value) => updateParams((next) => {
    if (value) next.set('project_id', value);
    else next.delete('project_id');
    next.delete('place');
  });
  const pickEventType = (value) => updateParams((next) => {
    if (value) next.set('event_type', value);
    else next.delete('event_type');
    next.delete('place');
  });
  const setTimeFilter = (period, from = '', to = '') => updateParams((next) => {
    next.delete('from');
    next.delete('to');
    next.delete('place');
    if (period === 'all') next.delete('period');
    else next.set('period', period);
    if (from) next.set('from', from);
    if (period === 'custom' && to) next.set('to', to);
  });
  const pickPeriod = (period) => {
    if (period === 'week' || period === 'month') setTimeFilter(period, resolvePeriod(period, today()).from);
    else if (period === 'custom') setTimeFilter('custom', dateFrom, dateTo);
    else setTimeFilter('all');
  };
  const stepPeriod = (step) => setTimeFilter(timeFilter.period, shiftPeriod(timeFilter.period, dateFrom, step).from);
  const selectPlace = useCallback((key) => {
    setPage(1);
    setSearchParams((current) => {
      const next = new URLSearchParams(current);
      if (key) next.set('place', key);
      else next.delete('place');
      return next;
    }, { replace: true });
  }, [setSearchParams]);

  // The period is matched against the day each event happened (the backend's
  // `event_date` bucket - its event date, else the publish day), the way the
  // Incidents page dates incidents.
  const filters = { event_type: eventType || ANY_EVENT_TYPE, event_date: dateBucket };

  // --- the map ------------------------------------------------------------
  const [basemap, setBasemap] = useState(null);
  useEffect(() => {
    const controller = new AbortController();
    detectBasemap({ signal: controller.signal }).then((detected) => {
      if (!controller.signal.aborted) setBasemap(detected);
    });
    return () => controller.abort();
  }, []);

  // "Loading" = the finished request was for another scope, so nothing is
  // set synchronously when a filter changes and the old map stays up.
  const mapKey = selectedProjectId ? JSON.stringify([selectedProjectId, eventType, dateBucket, locale]) : '';
  const [mapResult, setMapResult] = useState({ key: '', data: null, error: '' });
  useEffect(() => {
    if (!mapKey) return undefined;
    const controller = new AbortController();
    getProjectMap(selectedProjectId, { roles: ROLES, locale, ...filters }, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setMapResult({ key: mapKey, data, error: '' });
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setMapResult({ key: mapKey, data: null, error: err?.message || t('events:map.loadError') });
        }
      });
    return () => controller.abort();
    // mapKey encodes every input of the request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mapKey]);
  const mapCurrent = mapResult.key === mapKey ? mapResult : null;
  const mapLoading = Boolean(mapKey) && !mapCurrent;
  const mapData = mapCurrent ? mapCurrent.data : mapResult.data;
  const mapError = mapCurrent?.error || '';
  const points = useMemo(() => mapData?.points || EMPTY_LIST, [mapData]);
  const selectedPoint = points.find((point) => point.place_key === placeKey) || null;
  const [hoveredKey, setHoveredKey] = useState(null);

  const tooltipText = useCallback((properties) => {
    const text = t('map:tooltip', {
      label: properties.label, count: Number(properties.article_count) || 0,
      formatted: formatNumber(Number(properties.article_count) || 0, locale),
    });
    const point = points.find((item) => item.place_key === properties.place_key);
    const events = eventTypesLine(t, point?.event_types, (value) => formatNumber(value, locale));
    return events ? `${text}\n${events}` : text;
  }, [t, locale, points]);
  const clusterTooltipText = useCallback((properties) => t('map:clusterTooltip', {
    count: Number(properties.article_count) || 0,
    formatted: formatNumber(Number(properties.article_count) || 0, locale),
  }), [t, locale]);

  // --- the article list ---------------------------------------------------
  const listKey = selectedProjectId
    ? JSON.stringify([selectedProjectId, eventType, dateBucket, placeKey, searched, searchEventTypes, locale, page])
    : '';
  const [listResult, setListResult] = useState({ key: '', articles: [], total: 0, error: '' });
  useEffect(() => {
    if (!listKey) return undefined;
    const controller = new AbortController();
    const offset = (page - 1) * EVENTS_PAGE_SIZE;
    listArticles({
      project_id: selectedProjectId,
      ...filters,
      place: placeKey,
      place_roles: placeKey ? ROLES : '',
      search: searched,
      search_event_types: searchEventTypes,
      locale,
      // Latest event first: the day it happened, else the publish day.
      sort: 'event_date.desc',
      limit: EVENTS_PAGE_SIZE,
      offset,
    }, controller.signal)
      .then((payload) => {
        if (controller.signal.aborted) return;
        const articles = Array.isArray(payload?.articles) ? payload.articles : [];
        const total = Number.isFinite(Number(payload?.total)) ? Number(payload.total) : offset + articles.length;
        setListResult({ key: listKey, articles, total, error: '' });
      })
      .catch((err) => {
        if (controller.signal.aborted || err?.name === 'AbortError') return;
        setListResult({ key: listKey, articles: [], total: 0, error: err?.message || t('events:list.loadError') });
      });
    return () => controller.abort();
    // listKey encodes every input of the request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [listKey]);
  const listCurrent = listResult.key === listKey ? listResult : null;
  const listLoading = Boolean(listKey) && !listCurrent;
  const articles = (listCurrent || listResult).articles || EMPTY_LIST;
  const total = (listCurrent || listResult).total || 0;
  const listError = listCurrent?.error || '';
  const totalPages = Math.max(1, Math.ceil(total / EVENTS_PAGE_SIZE));
  const pageStart = (page - 1) * EVENTS_PAGE_SIZE;
  const pageNumbers = useMemo(() => getPageNumbers(page, totalPages), [page, totalPages]);
  const goToPage = (next) => {
    setPage(Math.min(Math.max(1, next), totalPages));
    listTopRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
  };

  // Titles are written however the source wrote them; shown in the interface
  // language once translated (cached server-side per project - the same
  // wording the PDF export uses), with the original on hover.
  const titleFor = useTranslatedLabels(articles.map((article) => article.title), {
    projectId: selectedProjectId || undefined,
  });

  // --- the PDF export -----------------------------------------------------
  // null, or the running export's { stage, done, total } for the button.
  const [exportProgress, setExportProgress] = useState(null);
  const [exportError, setExportError] = useState('');
  const exporting = exportProgress !== null;
  const unmountedRef = useRef(false);
  useEffect(() => () => { unmountedRef.current = true; }, []);

  // The PDF covers exactly what the page shows - the map and every listed
  // article (up to the backend's cap) - in the interface language: titles,
  // "what happened" and place names are translated server-side first,
  // which with a local model can take a while, so it runs as a job the
  // button reports on.
  const exportPdf = async () => {
    const projectForExport = selectedProjectId;
    const exportFilters = {
      eventType, date: dateBucket, place: placeKey, search: searched, searchEventTypes,
    };
    setExportError('');
    setExportProgress({ stage: 'drawing_maps' });
    try {
      // The map page's own rendering, one picture per country. Optional:
      // without it (no WebGL, a tile error) the PDF draws its own maps.
      let mapImages = {};
      try {
        const { captureMapSnapshots } = await import('../lib/mapSnapshots.js');
        mapImages = await captureMapSnapshots(projectForExport, {
          roles: ROLES, event_type: eventType || ANY_EVENT_TYPE, event_date: dateBucket,
        }, { locale });
      } catch (err) {
        console.warn('Could not draw the events map pictures; the PDF will draw its own.', err);
      }
      if (unmountedRef.current) return;
      setExportProgress({ stage: 'collecting' });
      const keys = [...eventTypes, ...customEventTypes.map((item) => item.key)];
      const eventTypeLabels = Object.fromEntries(keys.map((key) => [key, eventTypeLabel(t, key)]));
      let job = await startEventsExport(projectForExport, {
        ...exportFilters, locale, eventTypeLabels, mapImages,
      });
      while (job.status === 'running') {
        if (unmountedRef.current) return;
        setExportProgress({ stage: job.stage, done: job.done, total: job.total });
        await wait(EXPORT_POLL_INTERVAL_MS);
        job = await getEventsExport(projectForExport, job.export_id);
      }
      if (job.status !== 'done') throw new Error(job.error || 'Export failed');
      const blob = await downloadEventsExport(projectForExport, job.export_id);
      if (unmountedRef.current) return;
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = job.filename || `events-${projectForExport}.pdf`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch {
      if (!unmountedRef.current) setExportError(t('events:toolbar.exportFailed'));
    } finally {
      if (!unmountedRef.current) setExportProgress(null);
    }
  };
  const exportStage = exportProgress
    ? t(`events:export.stages.${exportProgress.stage}`, { defaultValue: t('events:toolbar.exporting') })
    : '';
  const exportLabel = !exportProgress ? t('events:toolbar.export')
    : exportProgress.total ? `${exportStage} ${fmt(exportProgress.done || 0)}/${fmt(exportProgress.total)}`
      : exportStage;

  const summary = mapData?.summary || {};
  const notOnMap = Math.max(0, (summary.articles_in_scope || 0) - (summary.articles_with_points || 0));
  // The dropdown offers only the event types this project's articles report
  // in the chosen period, busiest first, each with its article count. A type
  // already picked (from the URL, or before the period changed) stays
  // offered, with no count, so it can still be seen and changed.
  const typesKey = selectedProjectId ? JSON.stringify([selectedProjectId, dateBucket]) : '';
  const [typesResult, setTypesResult] = useState({ key: '', types: EMPTY_LIST });
  useEffect(() => {
    if (!typesKey) return undefined;
    const controller = new AbortController();
    getProjectEventTypes(selectedProjectId, { date: dateBucket }, controller.signal)
      .then((payload) => {
        if (!controller.signal.aborted) {
          setTypesResult({ key: typesKey, types: Array.isArray(payload?.types) ? payload.types : EMPTY_LIST });
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setTypesResult({ key: typesKey, types: EMPTY_LIST });
      });
    return () => controller.abort();
    // typesKey encodes every input of the request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typesKey]);
  // Another project's types never show; the same project's stay up while
  // the period's own load.
  const sameProject = typesResult.key && JSON.parse(typesResult.key)[0] === selectedProjectId;
  const presentTypes = sameProject ? typesResult.types : EMPTY_LIST;
  const typeOptions = presentTypes.map((item) => ({ value: item.type, total: item.total }));
  if (eventType && !typeOptions.some((option) => option.value === eventType)) {
    typeOptions.push({ value: eventType, total: null });
  }

  return (
    <div className="admin-page-shell articles-page-shell events-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker"><Swords size={14} /> {t('events:page.kicker')}</div>
          <h1 className="admin-page-title">{t('events:page.title')}</h1>
          <p className="admin-page-subtitle">
            {project ? <span dir="auto">{project.display_name || project.name}</span> : null}
            {project ? ' — ' : ''}
            {t('events:page.subtitle')}
          </p>
        </div>
        <div className="admin-page-toolbar">
          <Link to="/dashboard" className="btn-secondary" style={{ textDecoration: 'none' }}>
            <ArrowLeft size={16} className="rtl-mirror" /> {t('events:page.backToDashboard')}
          </Link>
        </div>
      </div>

      <div className="glass-card incidents-toolbar">
        <label htmlFor="events-project-select" className="incidents-toolbar-label">{t('events:toolbar.projectLabel')}</label>
        <select
          id="events-project-select"
          value={selectedProjectId}
          onChange={(event) => pickProject(event.target.value)}
          className="filter-select"
          style={{ maxWidth: 320 }}
        >
          {projects.length === 0 && <option value="">{t('events:toolbar.noProjectsYet')}</option>}
          {projects.map((item) => <option key={item.id} value={item.id} dir="auto">{item.display_name || item.name}</option>)}
        </select>
        <label htmlFor="events-type-select" className="incidents-toolbar-label">{t('events:toolbar.eventTypeLabel')}</label>
        <select
          id="events-type-select"
          value={eventType}
          onChange={(event) => pickEventType(event.target.value)}
          className="filter-select"
        >
          <option value="">{t('events:toolbar.eventTypeAll')}</option>
          {typeOptions.map(({ value, total: typeTotal }) => (
            <option key={value} value={value}>
              {typeTotal == null ? eventTypeLabel(t, value) : `${eventTypeLabel(t, value)} (${fmt(typeTotal)})`}
            </option>
          ))}
        </select>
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
        {selectedProjectId ? (
          <button
            type="button"
            className="btn-secondary events-export"
            onClick={exportPdf}
            disabled={exporting}
            title={t('events:toolbar.exportHint')}
          >
            {exporting ? <Loader2 size={14} className="spin" /> : <FileDown size={14} />}
            <span aria-live="polite">{exportLabel}</span>
          </button>
        ) : null}
      </div>
      {exportError ? <p role="alert" className="incidents-error">{exportError}</p> : null}

      {!selectedProjectId ? (
        <div className="glass-card admin-empty-state">
          <div className="admin-empty-state-icon"><Swords size={18} /></div>
          <strong>{t('events:empty.pickProjectTitle')}</strong>
        </div>
      ) : (
        <>
          <div className="glass-card news-map-frame events-map-frame">
            <div className="news-map-stage">
              {mapError ? (
                <div className="admin-empty-state news-map-stage-message">
                  <div className="admin-empty-state-icon"><AlertTriangle size={18} /></div>
                  <strong>{t('events:map.loadErrorTitle')}</strong>
                  <span dir="auto">{mapError}</span>
                </div>
              ) : (
                <>
                  {basemap ? (
                    <NewsMapCanvas
                      key={`${basemap.kind}-${locale}`}
                      basemap={basemap}
                      points={points}
                      mode="points"
                      selectedKey={placeKey || null}
                      onSelect={selectPlace}
                      hoveredKey={hoveredKey}
                      onHover={setHoveredKey}
                      fitKey={`${selectedProjectId}|${eventType}|${dateBucket}`}
                      locale={locale}
                      ariaLabel={t('events:map.label')}
                      tooltipText={tooltipText}
                      clusterTooltipText={clusterTooltipText}
                    />
                  ) : null}
                  {basemap && !mapError ? <EventTypeLegend points={points} t={t} /> : null}
                  <div className="news-map-banners">
                    {mapLoading || !basemap ? (
                      <div className="news-map-loading"><Loader2 size={14} className="spin" /> {t('events:map.loading')}</div>
                    ) : null}
                    {mapData && mapData.gazetteer_ready === false ? (
                      <div className="news-map-banner" role="status">
                        <Info size={16} />
                        <div>
                          <strong>{t('map:gazetteer.notReadyTitle')}</strong>
                          <span className="news-map-banner-detail">{t('map:gazetteer.notReadyBody')}</span>
                        </div>
                      </div>
                    ) : null}
                    {mapData && !mapLoading && mapData.gazetteer_ready !== false && points.length === 0 ? (
                      <div className="news-map-banner" role="status">
                        <MapPin size={16} />
                        <div><strong>{t('events:map.empty')}</strong></div>
                      </div>
                    ) : null}
                  </div>
                </>
              )}
            </div>
          </div>
          {mapData ? (
            <p className="incidents-count events-map-summary">
              {t('events:map.summary', {
                count: points.length,
                places: fmt(points.length),
                onMap: fmt(summary.articles_with_points || 0),
              })}
              {notOnMap > 0 ? ` ${t('events:map.notOnMap', { count: notOnMap, formatted: fmt(notOnMap) })}` : null}
            </p>
          ) : null}

          <section className="events-list-section" aria-labelledby="events-list-heading">
            <div className="events-list-head" ref={listTopRef}>
              <h2 id="events-list-heading">{t('events:list.title')}</h2>
              {placeKey ? (
                <button type="button" className="news-map-chip active" onClick={() => selectPlace('')} title={t('events:list.clearPlace')}>
                  <MapPin size={12} aria-hidden="true" />
                  <span dir="auto">{selectedPoint?.label || placeKey}</span>
                  <X size={12} aria-hidden="true" />
                </button>
              ) : null}
              <label className="incidents-toolbar-search events-list-search">
                <Search size={14} style={{ opacity: 0.6 }} aria-hidden="true" />
                <input
                  type="search"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={t('events:list.searchPlaceholder')}
                  aria-label={t('events:list.searchPlaceholder')}
                  className="filter-select"
                  dir="auto"
                />
              </label>
              <span className="incidents-count events-list-count">
                {totalPages > 1
                  ? t('events:list.range', {
                    count: total, first: fmt(pageStart + 1), last: fmt(pageStart + articles.length), formatted: fmt(total),
                  })
                  : t('events:list.count', { count: total, formatted: fmt(total) })}
                {listLoading ? <Loader2 size={12} className="spin incidents-count-spinner" aria-label={t('events:list.loading')} /> : null}
              </span>
            </div>
            {listError ? (
              <div className="glass-card admin-empty-state">
                <div className="admin-empty-state-icon"><AlertTriangle size={18} /></div>
                <strong>{t('events:list.loadErrorTitle')}</strong>
                <span dir="auto">{listError}</span>
              </div>
            ) : listLoading && !articles.length ? (
              <div className="glass-card run-detail-fallback"><Loader2 size={14} className="spin" /> {t('events:list.loading')}</div>
            ) : !articles.length ? (
              <div className="glass-card run-detail-fallback" dir="auto">
                {searched ? t('events:list.noMatch', { query: searched }) : t('events:list.empty')}
              </div>
            ) : (
              <div className="glass-card events-table-wrap">
                <table className="events-table" aria-busy={listLoading}>
                  <thead>
                    <tr>
                      <th scope="col">{t('events:list.columns.id')}</th>
                      <th scope="col">{t('events:list.columns.title')}</th>
                      <th scope="col">{t('events:list.columns.eventType')}</th>
                      <th scope="col">{t('events:list.columns.date')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {articles.map((article) => {
                      const type = articleEventType(article);
                      return (
                        <tr key={article.id}>
                          <td className="events-id">#{article.id}</td>
                          <td>
                            <Link
                              to={`/articles/${article.id}`}
                              dir="auto"
                              title={titleFor(article.title) ? article.title : undefined}
                            >
                              {titleFor(article.title) || article.title || t('events:list.untitled')}
                            </Link>
                          </td>
                          <td>
                            {type ? (
                              <span className="events-type-chip">
                                <i style={{ background: eventTypeColor(type) }} aria-hidden="true" />
                                {eventTypeLabel(t, type)}
                              </span>
                            ) : null}
                          </td>
                          <td className="events-date" dir="auto">{articleEventDate(article, locale) || t('events:list.noDate')}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {totalPages > 1 ? (
              <nav className="articles-pagination" aria-label={t('events:list.paginationLabel')}>
                <button type="button" className="btn-secondary" onClick={() => goToPage(page - 1)} disabled={page === 1 || listLoading}>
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
                    disabled={listLoading}
                    aria-current={number === page ? 'page' : undefined}
                  >
                    {fmt(number)}
                  </button>
                )))}
                <button type="button" className="btn-secondary" onClick={() => goToPage(page + 1)} disabled={page >= totalPages || listLoading}>
                  {t('common:actions.next')} <ChevronRight size={16} className="rtl-mirror" />
                </button>
              </nav>
            ) : null}
          </section>
        </>
      )}
    </div>
  );
}
