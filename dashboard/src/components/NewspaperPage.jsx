import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  AlertCircle, AlertTriangle, ArrowLeft, CalendarDays, CalendarRange, Check, ChevronLeft, ChevronRight, FileDown, Globe2, Languages, Loader2, RefreshCw, ScrollText, Settings2,
  Sparkles, X,
} from 'lucide-react';
import {
  downloadNewspaperExport, getNewspaper, getNewspaperExport, getNewspaperGeneration, listNewspaperEditions,
  getNewspaperTranslation, saveNewspaperSettings, startNewspaper, startNewspaperExport, translateNewspaper,
} from '../api/newspaperApi.js';
import { useAuth } from '../auth/useAuth.js';
import { formatDate, formatDateTime, formatNumber } from '../lib/i18nFormat.js';
import { pointCertainty } from '../lib/newspaper.js';
import CertaintyBadge from './articles/CertaintyBadge.jsx';
import '../styles/IntelligenceDashboard.css';
import '../styles/Incidents.css';
import '../styles/Newspaper.css';

// How often a running generation / PDF export is asked how far it got.
const POLL_INTERVAL_MS = 2000;
// A translation takes the local model minutes, so it is asked less often.
const TRANSLATION_POLL_MS = 4000;
// Translation statuses that mean "English shown, a translation is owed".
const PENDING_TRANSLATION = new Set(['missing', 'running', 'failed']);
// What the stepper shows before the backend has planned the steps.
// How many saved editions the strip offers (newest first).
const MAX_STRIP_EDITIONS = 60;
const DEFAULT_STEPS = ['collecting', 'writing_lebanon', 'writing_regional', 'writing_impact', 'writing_scenarios'];
const wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });
// Edition dates are plain calendar days (resolved in the report timezone
// server-side), so they're formatted in UTC - a local parse would shift them.
const DAY_OPTIONS = { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric', timeZone: 'UTC' };
const SHORT_DAY = { month: 'short', day: 'numeric', timeZone: 'UTC' };
const SHORT_DATE = { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' };

function plainDay(value, locale, options = DAY_OPTIONS) {
  return value ? formatDate(`${value}T00:00:00Z`, locale, options) || value : '';
}

/** A plain YYYY-MM-DD day moved by `days`. */
function shiftDay(value, days) {
  if (!value) return '';
  const moved = new Date(`${value}T00:00:00Z`);
  moved.setUTCDate(moved.getUTCDate() + days);
  return moved.toISOString().slice(0, 10);
}

/** The Sunday ending the Monday-Sunday week that starts on `monday`. */
function weekEnd(monday) {
  return shiftDay(monday, 6);
}

/** The saved edition with a translation's sections and article list (titles
 *  and summaries) laid over it - ids, statuses and article references always
 *  come from the edition itself. */
function shownEdition(edition, translated) {
  if (!edition) return null;
  if (!translated || translated.editionId !== edition.id || !translated.output) return edition;
  const articles = translated.output.articles
    ? Object.fromEntries(Object.entries(edition.articles || {}).map(([key, item]) => {
      const rendered = translated.output.articles[key];
      return [key, rendered ? { ...item, title: rendered.title || item.title, summary: rendered.summary || item.summary } : item];
    }))
    : edition.articles;
  return { ...edition, sections: translated.output.sections || edition.sections, articles };
}

/**
 * Newspaper: a daily edition per project, written by the local model from
 * that day's analyzed articles - the focus nation's military and political
 * situation, Lebanon, wars and regional tensions (Yemen, Saudi Arabia, Bab
 * el-Mandeb, Hormuz, the rest of the region), the effect on Lebanon, and
 * scenarios. Never written on page load: "Write edition" starts a
 * background generation that is polled. The project and day ride in the
 * URL (`project_id`, `date`).
 */
export default function NewspaperPage({ projectId = null, projects = [] }) {
  const { t, i18n } = useTranslation(['newspaper', 'common']);
  const locale = i18n.language === 'ar' ? 'ar' : 'en';
  const { hasPermission } = useAuth();
  const canConfigure = hasPermission('projects.update');
  const [searchParams, setSearchParams] = useSearchParams();

  const pickedProjectId = searchParams.get('project_id')
    || (projectId != null ? String(projectId?.id ?? projectId) : '');
  const selectedProjectId = projects.some((item) => String(item.id) === String(pickedProjectId))
    ? String(pickedProjectId)
    : (projects[0] ? String(projects[0].id) : '');
  const requestedDate = searchParams.get('date') || '';
  // Daily (default) or weekly - a week is Monday to Sunday and `date` may be
  // any day of it; the server answers with the week's Monday.
  const period = searchParams.get('period') === 'week' ? 'week' : 'day';

  // Each async result is stored with the key of the request it answers, so
  // "loading" is just "the latest result isn't for the current request".
  const [viewResult, setViewResult] = useState({ key: '', data: null, error: '' });
  const [generation, setGeneration] = useState(null);
  const [actionError, setActionError] = useState('');
  const [translated, setTranslated] = useState(null);
  const [editions, setEditions] = useState([]);
  const [showSettings, setShowSettings] = useState(false);
  const [exportProgress, setExportProgress] = useState(null);
  const [reloadKey, setReloadKey] = useState(0);
  const unmountedRef = useRef(false);
  useEffect(() => () => { unmountedRef.current = true; }, []);

  const updateParams = useCallback((changes) => {
    const next = new URLSearchParams(searchParams);
    Object.entries(changes).forEach(([key, value]) => {
      if (value) next.set(key, value); else next.delete(key);
    });
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  // The day's edition (read-only).
  const viewKey = selectedProjectId ? JSON.stringify([selectedProjectId, period, requestedDate, locale, reloadKey]) : '';
  useEffect(() => {
    if (!viewKey) return undefined;
    const controller = new AbortController();
    getNewspaper(selectedProjectId, { date: requestedDate, locale, period }, controller.signal)
      .then((data) => {
        setViewResult({ key: viewKey, data, error: '' });
        setGeneration(data.generation || null);
      })
      .catch((err) => {
        if (err.name !== 'AbortError') {
          setViewResult((current) => ({ key: viewKey, data: current.data, error: err.message || t('newspaper:errors.load') }));
        }
      });
    return () => controller.abort();
  }, [viewKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const view = viewResult.data;
  const loading = viewResult.key !== viewKey;
  const loadError = loading ? '' : viewResult.error;

  // Days with a saved edition, for the "earlier editions" strip.
  useEffect(() => {
    if (!selectedProjectId) return undefined;
    const controller = new AbortController();
    listNewspaperEditions(selectedProjectId, period, controller.signal)
      .then((data) => setEditions(data.editions || []))
      .catch(() => {});
    return () => controller.abort();
  }, [selectedProjectId, period, reloadKey]);

  // A generation in flight is polled until it finishes, then the view reloads.
  const generationId = generation?.status === 'running' ? generation.id : null;
  useEffect(() => {
    if (!generationId || !selectedProjectId) return undefined;
    let cancelled = false;
    let timer;
    const poll = async () => {
      try {
        const next = await getNewspaperGeneration(selectedProjectId, generationId);
        if (cancelled) return;
        if (next.status === 'running') {
          setGeneration(next);
          timer = setTimeout(poll, POLL_INTERVAL_MS);
        } else {
          setGeneration(null);
          setReloadKey((key) => key + 1);
        }
      } catch {
        if (!cancelled) timer = setTimeout(poll, POLL_INTERVAL_MS * 2);
      }
    };
    timer = setTimeout(poll, POLL_INTERVAL_MS);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [generationId, selectedProjectId]);

  // An edition shown in a language it has no cached translation for yet is
  // translated (the same edition, never a new one) by a background job on the
  // server - minutes on a local model - which this starts or joins once and
  // then polls until it is done.
  const edition = view?.edition || null;
  const translationKey = edition && PENDING_TRANSLATION.has(edition.translation?.status) && selectedProjectId
    ? `${selectedProjectId}:${edition.id}:${locale}` : '';
  useEffect(() => {
    if (!translationKey) return undefined;
    const [projectForTranslation, editionId, translationLocale] = translationKey.split(':');
    const controller = new AbortController();
    let timer;
    const settle = (data) => {
      const status = data.translation?.status;
      if (status === 'running') {
        timer = setTimeout(poll, TRANSLATION_POLL_MS);
        return;
      }
      setTranslated({
        key: translationKey, editionId: data.edition_id ?? Number(editionId),
        output: status === 'translated' ? data.output : null,
        translation: status === 'translated' ? data.translation : { status: 'fallback' },
      });
    };
    const fail = (err) => {
      if (err.name === 'AbortError') return;
      setTranslated({ key: translationKey, editionId: Number(editionId), output: null, translation: { status: 'fallback' } });
    };
    function poll() {
      getNewspaperTranslation(projectForTranslation, editionId, translationLocale, controller.signal)
        .then(settle)
        .catch((err) => {
          // A dropped poll isn't a failed translation; ask again a bit later.
          if (err.name !== 'AbortError') timer = setTimeout(poll, TRANSLATION_POLL_MS * 2);
        });
    }
    translateNewspaper(projectForTranslation, editionId, translationLocale, controller.signal)
      .then(settle)
      .catch(fail);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [translationKey]);
  const translating = !!translationKey && translated?.key !== translationKey;

  const generate = async () => {
    setActionError('');
    try {
      const result = await startNewspaper(selectedProjectId, { date: view?.edition_date || requestedDate, locale, period });
      setGeneration(result.generation);
    } catch (err) {
      setActionError(err.message || t('newspaper:errors.generate'));
    }
  };

  const exportPdf = async () => {
    if (!edition) return;
    const project = selectedProjectId;
    setActionError('');
    setExportProgress({ stage: 'translating' });
    try {
      let job = await startNewspaperExport(project, edition.id, locale);
      while (job.status === 'running') {
        if (unmountedRef.current) return;
        setExportProgress({ stage: job.stage });
        await wait(POLL_INTERVAL_MS / 2);
        job = await getNewspaperExport(project, job.export_id);
      }
      if (job.status !== 'done') throw new Error(job.error || 'Export failed');
      const blob = await downloadNewspaperExport(project, job.export_id);
      if (unmountedRef.current) return;
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = job.filename || `${period === 'week' ? 'weekly-newspaper' : 'newspaper'}-${edition.edition_date}.pdf`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch {
      if (!unmountedRef.current) setActionError(t('newspaper:errors.export'));
    } finally {
      if (!unmountedRef.current) setExportProgress(null);
    }
  };

  const running = generation?.status === 'running';
  // A translation only ever overlays the edition and language it was made for.
  const activeTranslation = edition && translated?.key?.endsWith(`:${edition.id}:${locale}`) ? translated : null;
  const shown = shownEdition(edition, activeTranslation);
  // The view only counts once it answers the current request (a stale one
  // may be the other period's).
  const day = (!loading && view?.edition_date) || requestedDate;
  const nation = view?.nation;

  if (!projects.length) {
    return (
      <div className="admin-page-shell newspaper-page">
        <div className="glass-card admin-empty-state">
          <div className="admin-empty-state-icon"><ScrollText size={18} /></div>
          <p>{t('newspaper:empty.noProjects')}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="admin-page-shell newspaper-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker"><ScrollText size={14} /> {t('newspaper:page.kicker')}</div>
          <h1 className="admin-page-title">{t('newspaper:page.title')}</h1>
          <p className="admin-page-subtitle">{t('newspaper:page.subtitle')}</p>
        </div>
        <div className="admin-page-toolbar">
          <Link to="/reports" className="btn-secondary" style={{ textDecoration: 'none' }}>
            <ArrowLeft size={16} className="rtl-mirror" /> {t('newspaper:page.backToReports')}
          </Link>
        </div>
      </div>

      <div className="glass-card incidents-toolbar newspaper-toolbar">
        <label htmlFor="newspaper-project" className="incidents-toolbar-label">{t('newspaper:toolbar.project')}</label>
        <select
          id="newspaper-project"
          className="filter-select"
          value={selectedProjectId}
          onChange={(event) => updateParams({ project_id: event.target.value })}
        >
          {projects.map((item) => <option key={item.id} value={item.id} dir="auto">{item.display_name || item.name}</option>)}
        </select>
        <span className="incidents-toolbar-label" id="newspaper-period-label">{t('newspaper:toolbar.edition')}</span>
        <div className="newspaper-period" role="group" aria-labelledby="newspaper-period-label" data-active={period}>
          {[
            { kind: 'day', Icon: CalendarDays, label: 'newspaper:toolbar.daily', hint: 'newspaper:toolbar.dailyHint' },
            { kind: 'week', Icon: CalendarRange, label: 'newspaper:toolbar.weekly', hint: 'newspaper:toolbar.weeklyHint' },
          ].map(({ kind, Icon, label, hint }) => (
            <button
              key={kind}
              type="button"
              className={`newspaper-period-option${period === kind ? ' is-active' : ''}`}
              aria-pressed={period === kind}
              title={t(hint)}
              onClick={() => updateParams({ period: kind === 'week' ? 'week' : '' })}
            >
              <Icon size={14} aria-hidden="true" />
              {t(label)}
            </button>
          ))}
        </div>
        <label htmlFor="newspaper-date" className="incidents-toolbar-label">
          {t(period === 'week' ? 'newspaper:toolbar.week' : 'newspaper:toolbar.date')}
        </label>
        <div className="newspaper-date-stepper">
          <button
            type="button"
            className="newspaper-date-step"
            aria-label={t(period === 'week' ? 'newspaper:toolbar.previousWeek' : 'newspaper:toolbar.previousDay')}
            title={t(period === 'week' ? 'newspaper:toolbar.previousWeek' : 'newspaper:toolbar.previousDay')}
            disabled={!day}
            onClick={() => updateParams({ date: shiftDay(day, period === 'week' ? -7 : -1) })}
          >
            <ChevronLeft size={16} className="newspaper-flip" aria-hidden="true" />
          </button>
          <input
            id="newspaper-date"
            type="date"
            className="newspaper-date-input"
            value={day || ''}
            max={view?.today || undefined}
            onChange={(event) => updateParams({ date: event.target.value })}
          />
          <button
            type="button"
            className="newspaper-date-step"
            aria-label={t(period === 'week' ? 'newspaper:toolbar.nextWeek' : 'newspaper:toolbar.nextDay')}
            title={t(period === 'week' ? 'newspaper:toolbar.nextWeek' : 'newspaper:toolbar.nextDay')}
            disabled={!day || (view?.today ? shiftDay(day, period === 'week' ? 7 : 1) > view.today : false)}
            onClick={() => updateParams({ date: shiftDay(day, period === 'week' ? 7 : 1) })}
          >
            <ChevronRight size={16} className="newspaper-flip" aria-hidden="true" />
          </button>
        </div>
        {period === 'week' && day ? (
          <span className="newspaper-date-range">
            {t('newspaper:editions.weekRange', {
              start: plainDay(day, locale, SHORT_DAY), end: plainDay(weekEnd(day), locale, SHORT_DATE),
            })}
          </span>
        ) : null}
        <div className="newspaper-toolbar-actions">
          {canConfigure ? (
            <button type="button" className="btn-secondary" onClick={() => setShowSettings((open) => !open)}
              aria-expanded={showSettings}>
              <Settings2 size={14} /> {t('newspaper:toolbar.focusNation')}
            </button>
          ) : null}
          <button type="button" className="btn-secondary" onClick={exportPdf} disabled={!edition || !!exportProgress || running}>
            {exportProgress ? <Loader2 size={14} className="spin" /> : <FileDown size={14} />}
            {exportProgress
              ? t(`newspaper:export.stages.${exportProgress.stage}`, { defaultValue: t('newspaper:export.working') })
              : t('newspaper:toolbar.export')}
          </button>
          <button type="button" className="btn-primary" onClick={generate} disabled={running || loading || !day}>
            {running ? <Loader2 size={14} className="spin" /> : edition ? <RefreshCw size={14} /> : <Sparkles size={14} />}
            {edition ? t('newspaper:toolbar.regenerate') : t('newspaper:toolbar.generate')}
          </button>
        </div>
      </div>

      <EditionStrip
        editions={editions.filter((item) => (item.period || 'day') === period).slice(0, MAX_STRIP_EDITIONS)}
        period={period}
        current={day}
        locale={locale}
        onPick={(date) => updateParams({ date })}
      />

      {showSettings && canConfigure ? (
        <NationSettings
          projectId={selectedProjectId}
          nation={nation}
          onClose={() => setShowSettings(false)}
          onSaved={() => { setShowSettings(false); setReloadKey((key) => key + 1); }}
        />
      ) : null}

      {actionError ? <p role="alert" className="incidents-error">{actionError}</p> : null}
      {loadError ? <p role="alert" className="incidents-error">{loadError}</p> : null}

      {running ? <GenerationProgress generation={generation} hasPrevious={!!edition} /> : null}

      {!running && view?.last_failure ? (
        <div className="newspaper-notice is-error" role="status">
          <AlertCircle size={16} />
          <span>
            {t('newspaper:notices.failed')}
            {view.last_failure.error ? <span className="newspaper-notice-detail"> {view.last_failure.error}</span> : null}
          </span>
        </div>
      ) : null}

      {loading && !view ? (
        <div className="glass-card admin-empty-state"><Loader2 size={18} className="spin" /> {t('newspaper:loading')}</div>
      ) : shown ? (
        <Edition
          edition={shown}
          freshness={view?.freshness}
          locale={locale}
          translating={translating}
          translationStatus={(activeTranslation?.translation || edition.translation)?.status}
        />
      ) : view && !running ? (
        <div className="glass-card admin-empty-state newspaper-empty">
          <div className="admin-empty-state-icon"><ScrollText size={18} /></div>
          {period === 'week' ? (
            <>
              <p><strong>{t('newspaper:empty.titleWeek', {
                start: plainDay(day, locale, SHORT_DATE), end: plainDay(view?.edition_end || weekEnd(day), locale, SHORT_DATE),
              })}</strong></p>
              <p className="muted">{t('newspaper:empty.bodyWeek')}</p>
            </>
          ) : (
            <>
              <p><strong>{t('newspaper:empty.title', { date: plainDay(day, locale) })}</strong></p>
              <p className="muted">{t('newspaper:empty.body')}</p>
            </>
          )}
          {!nation?.configured ? <p className="muted">{t('newspaper:empty.nationHint')}</p> : null}
        </div>
      ) : null}
    </div>
  );
}

function GenerationProgress({ generation, hasPrevious }) {
  const { t, i18n } = useTranslation('newspaper');
  const locale = i18n.language;
  const progress = generation?.progress || {};
  const steps = progress.steps?.length ? progress.steps : DEFAULT_STEPS;
  const stage = generation?.stage || 'queued';
  const currentIndex = stage === 'queued' ? -1 : stage === 'done' ? steps.length : steps.indexOf(stage);
  const counted = Number.isFinite(progress.total) && progress.total > 0;
  return (
    <div className="glass-card report-predictions-progress newspaper-progress">
      <ol className="report-predictions-steps" aria-label={t('progress.label')}>
        {steps.map((step, index) => {
          const state = index < currentIndex ? 'done' : index === currentIndex ? 'current' : 'upcoming';
          const fill = state === 'done' ? 100
            : state === 'current' && counted ? Math.round(((progress.done || 0) / progress.total) * 100) : 0;
          return (
            <li key={step} className={`report-predictions-step is-${state}`} aria-current={state === 'current' ? 'step' : undefined}>
              <span className="report-predictions-step-label">
                <span className="report-predictions-step-icon" aria-hidden="true">
                  {state === 'done' ? <Check size={11} strokeWidth={3} />
                    : state === 'current' ? <Loader2 size={11} className="spin" /> : formatNumber(index + 1, locale)}
                </span>
                {t(`progress.steps.${step}`, { defaultValue: step })}
              </span>
              <span className={`report-predictions-step-bar${state === 'current' && !counted ? ' is-indeterminate' : ''}`}
                aria-hidden="true">
                <span style={{ width: `${fill}%` }} />
              </span>
            </li>
          );
        })}
      </ol>
      <div role="status" aria-live="polite" className="report-predictions-progress-text">
        <strong>{t(`progress.steps.${stage}`, { defaultValue: t('progress.working') })}</strong>
        {progress.articles != null ? (
          <span className="report-predictions-progress-count">
            {t('progress.articles', { count: progress.articles, value: formatNumber(progress.articles, locale) })}
          </span>
        ) : null}
      </div>
      <p className="report-predictions-progress-meta">
        {t('progress.slowHint')}
        {hasPrevious ? <span> {t('progress.previousStillShown')}</span> : null}
      </p>
    </div>
  );
}

/** One saved edition as a dated stub: weekday (or "Week"), the day number
 *  (or the week's day range), the month and how many articles it read. */
function EditionStub({ item, period, active, latest, locale, onPick, buttonRef }) {
  const { t } = useTranslation(['newspaper']);
  const start = item.edition_date;
  const weekly = period === 'week';
  const end = weekly ? weekEnd(start) : start;
  const sameMonth = start.slice(0, 7) === end.slice(0, 7);
  const dayNumber = (value) => plainDay(value, locale, { day: 'numeric', timeZone: 'UTC' });
  const month = (value) => plainDay(value, locale, { month: 'short', timeZone: 'UTC' });
  const count = Number.isFinite(item.articles) ? item.articles : null;
  const label = [
    weekly
      ? t('newspaper:editions.weekRange', { start: plainDay(start, locale, SHORT_DATE), end: plainDay(end, locale, SHORT_DATE) })
      : plainDay(start, locale),
    latest ? t('newspaper:editions.latest') : null,
    count !== null ? t('newspaper:editions.articles', { count }) : null,
  ].filter(Boolean).join(' · ');
  return (
    <li>
      <button
        ref={buttonRef}
        type="button"
        className={`newspaper-edition-stub${weekly ? ' is-week' : ''}${active ? ' is-active' : ''}`}
        aria-current={active ? 'date' : undefined}
        aria-label={label}
        title={label}
        onClick={() => onPick(start)}
      >
        <span className="newspaper-stub-kicker">
          {weekly ? t('newspaper:editions.week') : plainDay(start, locale, { weekday: 'short', timeZone: 'UTC' })}
          {latest ? <span className="newspaper-stub-latest" aria-hidden="true" /> : null}
        </span>
        <span className="newspaper-stub-day">
          {weekly ? `${dayNumber(start)}–${dayNumber(end)}` : dayNumber(start)}
        </span>
        <span className="newspaper-stub-month">
          {sameMonth ? month(start) : `${month(start)} – ${month(end)}`}
        </span>
        {count !== null ? (
          <span className="newspaper-stub-count">{t('newspaper:editions.articles', { count })}</span>
        ) : null}
      </button>
    </li>
  );
}

/** The saved editions of the current kind, newest first, as a scrollable
 *  row of stubs; arrows appear only when the row overflows. */
function EditionStrip({ editions, period, current, locale, onPick }) {
  const { t } = useTranslation(['newspaper']);
  const listRef = useRef(null);
  const activeRef = useRef(null);
  const [overflow, setOverflow] = useState({ back: false, forward: false });

  const measure = useCallback(() => {
    const list = listRef.current;
    if (!list) return;
    // scrollLeft runs negative in a right-to-left row; compare magnitudes.
    const scrolled = Math.abs(list.scrollLeft);
    const room = list.scrollWidth - list.clientWidth;
    setOverflow({ back: scrolled > 2, forward: room - scrolled > 2 });
  }, []);

  useEffect(() => {
    measure();
    const list = listRef.current;
    if (!list || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(list);
    return () => observer.disconnect();
  }, [measure, editions.length]);

  // Keep the shown edition in view when it is far down the row.
  useEffect(() => {
    activeRef.current?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }, [current, editions.length]);

  if (!editions.length) return null;
  const scroll = (direction) => {
    const list = listRef.current;
    if (!list) return;
    const rtl = getComputedStyle(list).direction === 'rtl';
    list.scrollBy({ left: direction * (rtl ? -1 : 1) * list.clientWidth * 0.8, behavior: 'smooth' });
  };
  return (
    <section className="newspaper-editions" aria-labelledby="newspaper-editions-label">
      <div className="newspaper-editions-head">
        <ScrollText size={14} aria-hidden="true" />
        <h2 id="newspaper-editions-label">{t('newspaper:editions.label')}</h2>
        <span className="newspaper-editions-total">{formatNumber(editions.length, locale)}</span>
      </div>
      <div className={`newspaper-editions-row${overflow.back ? ' can-back' : ''}${overflow.forward ? ' can-forward' : ''}`}>
        {overflow.back ? (
          <button type="button" className="newspaper-editions-arrow is-back" onClick={() => scroll(-1)}
            aria-label={t('newspaper:editions.newer')}>
            <ChevronLeft size={16} className="newspaper-flip" />
          </button>
        ) : null}
        <nav aria-label={t('newspaper:editions.label')}>
          <ol className="newspaper-editions-list" ref={listRef} onScroll={measure}>
            {editions.map((item, index) => (
              <EditionStub
                key={item.edition_date}
                item={item}
                period={period}
                active={item.edition_date === current}
                latest={index === 0}
                locale={locale}
                onPick={onPick}
                buttonRef={item.edition_date === current ? activeRef : undefined}
              />
            ))}
          </ol>
        </nav>
        {overflow.forward ? (
          <button type="button" className="newspaper-editions-arrow is-forward" onClick={() => scroll(1)}
            aria-label={t('newspaper:editions.older')}>
            <ChevronRight size={16} className="newspaper-flip" />
          </button>
        ) : null}
      </div>
    </section>
  );
}

function Edition({ edition, freshness, locale, translating, translationStatus }) {
  const { t } = useTranslation('newspaper');
  const sections = edition.sections || {};
  const articles = edition.articles || {};
  const nation = edition.nation;
  const nationName = nation ? ((locale === 'ar' ? nation.name_ar || nation.name_en : nation.name_en || nation.name_ar)) : '';
  const count = edition.coverage?.day_articles || 0;
  const weekly = edition.period === 'week';
  return (
    <article className="newspaper-edition" aria-labelledby="newspaper-masthead">
      <header className="glass-card newspaper-masthead">
        <p className="newspaper-masthead-kicker">{t(weekly ? 'masthead.kickerWeek' : 'masthead.kicker')}</p>
        <h2 id="newspaper-masthead" className="newspaper-masthead-date">
          {weekly
            ? t('masthead.weekRange', {
              start: plainDay(edition.edition_date, locale, SHORT_DAY),
              end: plainDay(edition.edition_end || weekEnd(edition.edition_date), locale, SHORT_DATE),
            })
            : plainDay(edition.edition_date, locale)}
        </h2>
        <p className="newspaper-masthead-meta">
          {t(weekly ? 'masthead.articlesWeek' : 'masthead.articles', { count, value: formatNumber(count, locale) })}
          {edition.generated_at ? ` · ${t('masthead.generated', { when: formatDateTime(edition.generated_at, locale) })}` : ''}
          {edition.trigger === 'schedule' ? ` · ${t('masthead.scheduled')}` : ''}
        </p>
        {freshness?.stale ? (
          <p className="newspaper-notice is-warning">
            <AlertTriangle size={14} />
            <span>
              {t('notices.stale')}{' '}
              {freshness.reasons.map((reason) => t(`notices.staleReasons.${reason}`, { defaultValue: reason })).join(' · ')}
            </span>
          </p>
        ) : null}
        {translating ? (
          <p className="newspaper-notice"><Languages size={14} /><span>{t('notices.translating')}</span></p>
        ) : ['fallback', 'missing', 'failed', 'running'].includes(translationStatus) ? (
          <p className="newspaper-notice"><Languages size={14} /><span>{t('notices.untranslated')}</span></p>
        ) : null}
        <p className="newspaper-disclaimer">{t(weekly ? 'masthead.disclaimerWeek' : 'masthead.disclaimer')}</p>
      </header>

      <Section number={1} title={nationName ? t('sections.nation', { nation: nationName }) : t('sections.nationGeneric')}>
        <SectionBody section={sections.nation} articles={articles} />
      </Section>
      <Section number={2} title={t('sections.lebanon')}>
        <SectionBody section={sections.lebanon} articles={articles} mainNews />
      </Section>
      <Section number={3} title={t('sections.regional')}>
        {(sections.regional?.subsections || []).map((sub) => (
          <div key={sub.key} className={`newspaper-subsection is-${sub.status}`}>
            <h4 className="newspaper-subsection-title">
              {t(`subsections.${sub.key}`, { defaultValue: sub.label })}
              {sub.article_count ? <span className="newspaper-count">{formatNumber(sub.article_count, locale)}</span> : null}
            </h4>
            <SectionBody section={sub} articles={articles} compact />
          </div>
        ))}
      </Section>
      <Section number={4} title={t('sections.lebanon_impact')}>
        <SectionBody section={sections.lebanon_impact} articles={articles} />
      </Section>
      <Section number={5} title={t('sections.scenarios')}>
        <Scenarios section={sections.scenarios} articles={articles} locale={locale} />
      </Section>
      <UsedArticles articles={articles} locale={locale} />
    </article>
  );
}

/** Every article the edition was written from (cited or not), newest first:
 *  id, title, summary and date, as written - the PDF ends with the same list. */
function UsedArticles({ articles, locale }) {
  const { t } = useTranslation('newspaper');
  const items = Object.values(articles || {})
    .filter((item) => item && item.id != null)
    .sort((a, b) => (b.published || '').localeCompare(a.published || '') || Number(a.id) - Number(b.id));
  if (!items.length) return null;
  return (
    <section className="glass-card newspaper-section" aria-labelledby="newspaper-used-articles">
      <h3 id="newspaper-used-articles" className="newspaper-section-title">
        <span dir="auto">{t('usedArticles.title')}</span>
        <span className="newspaper-count">{formatNumber(items.length, locale)}</span>
      </h3>
      <div className="newspaper-used-table-wrap">
        <table className="newspaper-used-table">
          <thead>
            <tr>
              <th scope="col">{t('usedArticles.id')}</th>
              <th scope="col">{t('usedArticles.articleTitle')}</th>
              <th scope="col">{t('usedArticles.summary')}</th>
              <th scope="col">{t('usedArticles.certainty')}</th>
              <th scope="col">{t('usedArticles.date')}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.id}>
                <td className="newspaper-article-id">
                  <Link to={`/articles/${item.id}`}>#{item.id}</Link>
                </td>
                <td dir="auto">
                  <Link to={`/articles/${item.id}`}>{item.title || t('usedArticles.untitled')}</Link>
                </td>
                <td dir="auto" className="newspaper-used-summary">{item.summary || '-'}</td>
                <td className="newspaper-used-certainty">
                  {item.certainty ? <CertaintyBadge certainty={{ level: item.certainty }} /> : '-'}
                </td>
                <td className="newspaper-used-date">
                  {item.published ? plainDay(item.published.slice(0, 10), locale, SHORT_DATE) : t('usedArticles.noDate')}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Section({ number, title, children }) {
  const { i18n } = useTranslation();
  return (
    <section className="glass-card newspaper-section" aria-labelledby={`newspaper-section-${number}`}>
      <h3 id={`newspaper-section-${number}`} className="newspaper-section-title">
        <span className="newspaper-section-number" aria-hidden="true">{formatNumber(number, i18n.language)}</span>
        <span dir="auto">{title}</span>
      </h3>
      {children}
    </section>
  );
}

function StatusNote({ status }) {
  const { t } = useTranslation('newspaper');
  return <p className={`newspaper-status is-${status}`}>{t(`status.${status}`, { defaultValue: t('status.no_coverage') })}</p>;
}

function Citations({ ids, articles }) {
  const { t } = useTranslation('newspaper');
  if (!ids?.length) return null;
  return (
    <span className="newspaper-citations" aria-label={t('citations.label')}>
      {ids.map((id) => {
        const article = articles[String(id)];
        return (
          <Link key={id} to={`/articles/${id}`} className="newspaper-citation" title={article?.title || ''}>
            #{id}
          </Link>
        );
      })}
    </span>
  );
}

function ArticleList({ ids, articles }) {
  const { t } = useTranslation('newspaper');
  return (
    <ul className="newspaper-article-list">
      {(ids || []).map((id) => (
        <li key={id}>
          <Link to={`/articles/${id}`} dir="auto">{articles[String(id)]?.title || t('citations.untitled')}</Link>
          <span className="newspaper-article-id">#{id}</span>
        </li>
      ))}
    </ul>
  );
}

function SectionBody({ section, articles, mainNews = false, compact = false }) {
  const { t } = useTranslation('newspaper');
  if (!section || section.status !== 'written') {
    const status = section?.status || 'no_coverage';
    return (
      <>
        <StatusNote status={status} />
        {status === 'limited' ? <ArticleList ids={section.article_ids} articles={articles} /> : null}
      </>
    );
  }
  return (
    <div className={`newspaper-section-body${compact ? ' is-compact' : ''}`}>
      {section.headline ? <p className="newspaper-headline" dir="auto">{section.headline}</p> : null}
      {section.summary ? (
        <div className="newspaper-summary">
          {section.summary.split(/\n{2,}/).map((paragraph, index) => <p key={index} dir="auto">{paragraph}</p>)}
        </div>
      ) : null}
      {section.points?.length ? (
        <>
          {mainNews ? <h4 className="newspaper-subhead">{t('labels.mainNews')}</h4> : null}
          <ul className="newspaper-points">
            {section.points.map((point, index) => (
              <li key={index} className={`is-certainty-${pointCertainty(point.evidence_ids, articles) || 'none'}`}>
                <span className="newspaper-point-tags">
                  <span className={`newspaper-aspect is-${point.aspect}`}>{t(`aspects.${point.aspect}`, { defaultValue: point.aspect })}</span>
                  <CertaintyBadge certainty={{ level: pointCertainty(point.evidence_ids, articles) }} />
                </span>
                <span dir="auto">{point.text}</span>
                <Citations ids={point.evidence_ids} articles={articles} />
              </li>
            ))}
          </ul>
        </>
      ) : null}
      {section.security_situation ? (
        <div className="newspaper-security">
          <h4 className="newspaper-subhead">{t('labels.security')}</h4>
          <p dir="auto">{section.security_situation}</p>
        </div>
      ) : null}
      {section.batches > 1 ? (
        <p className="newspaper-omitted">{t('labels.batches', { count: section.batches, reports: section.report_count })}</p>
      ) : null}
      {section.omitted_reports ? (
        <p className="newspaper-omitted">{t('labels.omitted', { count: section.omitted_reports })}</p>
      ) : null}
    </div>
  );
}

function Scenarios({ section, articles, locale }) {
  const { t } = useTranslation('newspaper');
  if (!section || section.status !== 'written') return <StatusNote status={section?.status || 'no_coverage'} />;
  return (
    <div className="newspaper-scenarios">
      {section.window_start ? (
        <p className="newspaper-horizon">
          {t('scenarios.horizon', {
            start: plainDay(section.window_start, locale, SHORT_DAY), end: plainDay(section.window_end, locale, SHORT_DAY),
          })}
        </p>
      ) : null}
      {section.outlook ? (
        <div className="newspaper-outlook">
          <h4 className="newspaper-subhead">{t('scenarios.outlook')}</h4>
          <p dir="auto">{section.outlook}</p>
        </div>
      ) : null}
      <div className="newspaper-scenario-grid">
        {(section.scenarios || []).map((scenario) => (
          <div key={scenario.kind} className={`newspaper-scenario is-${scenario.kind}`}>
            <p className="newspaper-scenario-kind">{t(`scenarios.kinds.${scenario.kind}`)}</p>
            <h4 className="newspaper-scenario-title" dir="auto">{scenario.title}</h4>
            <p className={`newspaper-likelihood is-${scenario.likelihood}`}>
              {t('scenarios.support', { level: t(`scenarios.likelihood.${scenario.likelihood}`) })}
            </p>
            <p dir="auto">{scenario.narrative}</p>
            {['triggers', 'indicators'].map((key) => (scenario[key]?.length ? (
              <div key={key}>
                <h5 className="newspaper-scenario-list-title">{t(`scenarios.${key}`)}</h5>
                <ul>{scenario[key].map((item, index) => <li key={index} dir="auto">{item}</li>)}</ul>
              </div>
            ) : null))}
            {scenario.lebanon_implications ? (
              <div>
                <h5 className="newspaper-scenario-list-title">{t('scenarios.implications')}</h5>
                <p dir="auto">{scenario.lebanon_implications}</p>
              </div>
            ) : null}
            <Citations ids={scenario.evidence_ids} articles={articles} />
          </div>
        ))}
      </div>
      <p className="newspaper-omitted">{t('scenarios.note')}</p>
    </div>
  );
}

function NationSettings({ projectId, nation, onClose, onSaved }) {
  const { t } = useTranslation('newspaper');
  const [form, setForm] = useState(() => ({
    name_en: nation?.name_en || '',
    name_ar: nation?.name_ar || '',
    country: nation?.country || '',
    aliases: (nation?.aliases || []).join(', '),
  }));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const set = (key) => (event) => setForm((current) => ({ ...current, [key]: event.target.value }));

  const save = async (event) => {
    event.preventDefault();
    setSaving(true);
    setError('');
    try {
      await saveNewspaperSettings(projectId, {
        name_en: form.name_en.trim(),
        name_ar: form.name_ar.trim(),
        country: form.country.trim().toUpperCase(),
        aliases: form.aliases.split(/[,،\n]/).map((alias) => alias.trim()).filter(Boolean),
      });
      onSaved();
    } catch (err) {
      setError(err.message || t('settings.error'));
    } finally {
      setSaving(false);
    }
  };

  return (
    <form className="glass-card newspaper-settings" onSubmit={save} aria-labelledby="newspaper-settings-title">
      <div className="newspaper-settings-head">
        <h2 id="newspaper-settings-title"><Globe2 size={16} /> {t('settings.title')}</h2>
        <button type="button" className="btn-icon" onClick={onClose} aria-label={t('common:actions.close', { defaultValue: 'Close' })}>
          <X size={16} />
        </button>
      </div>
      <p className="newspaper-settings-hint">{t('settings.hint')}</p>
      <div className="newspaper-settings-grid">
        <label>
          <span>{t('settings.nameEn')}</span>
          <input className="filter-select" value={form.name_en} onChange={set('name_en')} maxLength={120} dir="ltr" />
        </label>
        <label>
          <span>{t('settings.nameAr')}</span>
          <input className="filter-select" value={form.name_ar} onChange={set('name_ar')} maxLength={120} dir="rtl" />
        </label>
        <div className="newspaper-field">
          <label>
            <span>{t('settings.country')}</span>
            <input className="filter-select" value={form.country} onChange={set('country')} maxLength={2}
              placeholder="SY" dir="ltr" aria-describedby="newspaper-country-hint" />
          </label>
          <small id="newspaper-country-hint">{t('settings.countryHint')}</small>
        </div>
        <div className="newspaper-field is-wide">
          <label>
            <span>{t('settings.aliases')}</span>
            <textarea className="filter-select" value={form.aliases} onChange={set('aliases')} rows={2} dir="auto"
              aria-describedby="newspaper-aliases-hint" />
          </label>
          <small id="newspaper-aliases-hint">{t('settings.aliasesHint')}</small>
        </div>
      </div>
      {error ? <p role="alert" className="incidents-error">{error}</p> : null}
      <div className="newspaper-settings-actions">
        <button type="button" className="btn-secondary" onClick={onClose}>{t('settings.cancel')}</button>
        <button type="submit" className="btn-primary" disabled={saving}>
          {saving ? <Loader2 size={14} className="spin" /> : <Check size={14} />} {t('settings.save')}
        </button>
      </div>
    </form>
  );
}
