import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  AlertCircle, AlertTriangle, ArrowDownRight, ArrowUpRight, CalendarDays, Check, ChevronLeft, ChevronRight,
  ClipboardList, FileDown, Languages, Loader2, Minus, RefreshCw, Sparkles,
} from 'lucide-react';
import {
  downloadSundayReportExport, getSundayReport, getSundayReportExport, getSundayReportGeneration,
  getSundayReportTranslation, listSundayReports, startSundayReport, startSundayReportExport, translateSundayReport,
} from '../api/sundayReportApi.js';
import { formatDate, formatDateTime, formatNumber } from '../lib/i18nFormat.js';
import { pointCertainty } from '../lib/newspaper.js';
import CertaintyBadge from './articles/CertaintyBadge.jsx';
import '../styles/IntelligenceDashboard.css';
import '../styles/Incidents.css';
import '../styles/Newspaper.css';
import '../styles/SundayReport.css';

const POLL_INTERVAL_MS = 2000;
const TRANSLATION_POLL_MS = 4000;
const PENDING_TRANSLATION = new Set(['missing', 'running', 'failed']);
const DEFAULT_STEPS = ['collecting', 'writing_summary', 'writing_changes', 'judging_scenarios', 'writing_calendar'];
const SHORT_DAY = { month: 'short', day: 'numeric', timeZone: 'UTC' };
const SHORT_DATE = { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' };
const WEEKDAY = { weekday: 'short', day: 'numeric', timeZone: 'UTC' };
const wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

function plainDay(value, locale, options = SHORT_DATE) {
  return value ? formatDate(`${String(value).slice(0, 10)}T00:00:00Z`, locale, options) || value : '';
}

function shiftDay(value, days) {
  if (!value) return '';
  const moved = new Date(`${value}T00:00:00Z`);
  moved.setUTCDate(moved.getUTCDate() + days);
  return moved.toISOString().slice(0, 10);
}

/** The saved report with a translation's text laid over it - numbers, ids,
 *  verdicts and statuses always come from the report itself. */
function shownReport(report, translated) {
  if (!report || !translated || translated.reportId !== report.id || !translated.output) return report;
  const out = translated.output;
  return {
    ...report,
    summary: out.summary || report.summary,
    changes: out.changes || report.changes,
    scenario_review: out.scenario_review || report.scenario_review,
    calendar: out.calendar || report.calendar,
    // Translated titles/summaries; the certainty label is read at view time
    // and only rides on the report itself.
    articles: out.articles
      ? Object.fromEntries(Object.entries(report.articles || {}).map(([key, item]) => (
        [key, { ...item, ...(out.articles[key] || {}), certainty: item?.certainty ?? null }])))
      : report.articles,
  };
}

/**
 * Sunday Report: a weekly assessment read from a Monday-Sunday week's daily
 * newspaper editions (backend services/reports/sunday_report.py) - summary,
 * what changed, indicators counted in code, the editions' scenarios judged
 * against what happened, the coming calendar and the forecasts' misses.
 * Never written on page load: "Write report" starts a background generation
 * (the week's missing daily editions first) that is polled. The project and
 * week ride in the URL (`project_id`, `week`).
 */
export default function SundayReportPage({ projectId = null, projects = [] }) {
  const { t, i18n } = useTranslation(['sundayReport', 'common']);
  const locale = i18n.language === 'ar' ? 'ar' : 'en';
  const [searchParams, setSearchParams] = useSearchParams();
  const pickedProjectId = searchParams.get('project_id')
    || (projectId != null ? String(projectId?.id ?? projectId) : '');
  const selectedProjectId = projects.some((item) => String(item.id) === String(pickedProjectId))
    ? String(pickedProjectId)
    : (projects[0] ? String(projects[0].id) : '');
  const requestedWeek = searchParams.get('week') || '';

  const [viewResult, setViewResult] = useState({ key: '', data: null, error: '' });
  const [generation, setGeneration] = useState(null);
  const [actionError, setActionError] = useState('');
  const [translated, setTranslated] = useState(null);
  const [reports, setReports] = useState([]);
  const [exportProgress, setExportProgress] = useState(null);
  const [fillMissing, setFillMissing] = useState(true);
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

  const viewKey = selectedProjectId ? JSON.stringify([selectedProjectId, requestedWeek, locale, reloadKey]) : '';
  useEffect(() => {
    if (!viewKey) return undefined;
    const controller = new AbortController();
    getSundayReport(selectedProjectId, { week: requestedWeek, locale }, controller.signal)
      .then((data) => {
        setViewResult({ key: viewKey, data, error: '' });
        setGeneration(data.generation || null);
      })
      .catch((err) => {
        if (err.name !== 'AbortError') {
          setViewResult((current) => ({ key: viewKey, data: current.data, error: err.message || t('sundayReport:errors.load') }));
        }
      });
    return () => controller.abort();
  }, [viewKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const view = viewResult.data;
  const loading = viewResult.key !== viewKey;
  const loadError = loading ? '' : viewResult.error;

  useEffect(() => {
    if (!selectedProjectId) return undefined;
    const controller = new AbortController();
    listSundayReports(selectedProjectId, controller.signal)
      .then((data) => setReports(data.reports || []))
      .catch(() => {});
    return () => controller.abort();
  }, [selectedProjectId, reloadKey]);

  const generationId = generation?.status === 'running' ? generation.id : null;
  useEffect(() => {
    if (!generationId || !selectedProjectId) return undefined;
    let cancelled = false;
    let timer;
    const poll = async () => {
      try {
        const next = await getSundayReportGeneration(selectedProjectId, generationId);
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

  const report = view?.report || null;
  const translationKey = report && PENDING_TRANSLATION.has(report.translation?.status) && selectedProjectId
    ? `${selectedProjectId}:${report.id}:${locale}` : '';
  useEffect(() => {
    if (!translationKey) return undefined;
    const [projectForTranslation, reportId, translationLocale] = translationKey.split(':');
    const controller = new AbortController();
    let timer;
    const settle = (data) => {
      const status = data.translation?.status;
      if (status === 'running') {
        timer = setTimeout(poll, TRANSLATION_POLL_MS);
        return;
      }
      setTranslated({
        key: translationKey, reportId: data.report_id ?? Number(reportId),
        output: status === 'translated' ? data.output : null,
        translation: status === 'translated' ? data.translation : { status: 'fallback' },
      });
    };
    function poll() {
      getSundayReportTranslation(projectForTranslation, reportId, translationLocale, controller.signal)
        .then(settle)
        .catch((err) => { if (err.name !== 'AbortError') timer = setTimeout(poll, TRANSLATION_POLL_MS * 2); });
    }
    translateSundayReport(projectForTranslation, reportId, translationLocale, controller.signal)
      .then(settle)
      .catch((err) => {
        if (err.name !== 'AbortError') {
          setTranslated({ key: translationKey, reportId: Number(reportId), output: null, translation: { status: 'fallback' } });
        }
      });
    return () => { controller.abort(); clearTimeout(timer); };
  }, [translationKey]);
  const translating = !!translationKey && translated?.key !== translationKey;

  const weekStart = (!loading && view?.week_start) || requestedWeek;
  const weekEnd = view?.week_end || (weekStart ? shiftDay(weekStart, 6) : '');
  const missingCount = (view?.days || []).filter((day) => day.status === 'missing').length;

  const generate = async () => {
    setActionError('');
    try {
      const result = await startSundayReport(selectedProjectId, { week: weekStart, locale, fillMissing });
      setGeneration(result.generation);
    } catch (err) {
      setActionError(err.message || t('sundayReport:errors.generate'));
    }
  };

  const exportPdf = async () => {
    if (!report) return;
    const project = selectedProjectId;
    setActionError('');
    setExportProgress({ stage: 'translating' });
    try {
      let job = await startSundayReportExport(project, report.id, locale);
      while (job.status === 'running') {
        if (unmountedRef.current) return;
        setExportProgress({ stage: job.stage });
        await wait(POLL_INTERVAL_MS / 2);
        job = await getSundayReportExport(project, job.export_id);
      }
      if (job.status !== 'done') throw new Error(job.error || 'Export failed');
      const blob = await downloadSundayReportExport(project, job.export_id);
      if (unmountedRef.current) return;
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = job.filename || `sunday-report-${report.week_start}.pdf`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch {
      if (!unmountedRef.current) setActionError(t('sundayReport:errors.export'));
    } finally {
      if (!unmountedRef.current) setExportProgress(null);
    }
  };

  const running = generation?.status === 'running';
  const activeTranslation = report && translated?.key?.endsWith(`:${report.id}:${locale}`) ? translated : null;
  const shown = shownReport(report, activeTranslation);

  if (!projects.length) {
    return (
      <div className="admin-page-shell newspaper-page sunday-page">
        <div className="glass-card admin-empty-state">
          <div className="admin-empty-state-icon"><ClipboardList size={18} /></div>
          <p>{t('sundayReport:empty.noProjects')}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="admin-page-shell newspaper-page sunday-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker"><ClipboardList size={14} /> {t('sundayReport:page.kicker')}</div>
          <h1 className="admin-page-title">{t('sundayReport:page.title')}</h1>
          <p className="admin-page-subtitle">{t('sundayReport:page.subtitle')}</p>
        </div>
      </div>

      <div className="glass-card incidents-toolbar newspaper-toolbar">
        <label htmlFor="sunday-project" className="incidents-toolbar-label">{t('sundayReport:toolbar.project')}</label>
        <select id="sunday-project" className="filter-select" value={selectedProjectId}
          onChange={(event) => updateParams({ project_id: event.target.value })}>
          {projects.map((item) => <option key={item.id} value={item.id} dir="auto">{item.display_name || item.name}</option>)}
        </select>
        <label htmlFor="sunday-week" className="incidents-toolbar-label">{t('sundayReport:toolbar.week')}</label>
        <div className="newspaper-date-stepper">
          <button type="button" className="newspaper-date-step" disabled={!weekStart}
            aria-label={t('sundayReport:toolbar.previousWeek')} title={t('sundayReport:toolbar.previousWeek')}
            onClick={() => updateParams({ week: shiftDay(weekStart, -7) })}>
            <ChevronLeft size={16} className="newspaper-flip" aria-hidden="true" />
          </button>
          <input id="sunday-week" type="date" className="newspaper-date-input" value={weekStart || ''}
            max={view?.today || undefined} onChange={(event) => updateParams({ week: event.target.value })} />
          <button type="button" className="newspaper-date-step"
            disabled={!weekStart || (view?.today ? shiftDay(weekStart, 7) > view.today : false)}
            aria-label={t('sundayReport:toolbar.nextWeek')} title={t('sundayReport:toolbar.nextWeek')}
            onClick={() => updateParams({ week: shiftDay(weekStart, 7) })}>
            <ChevronRight size={16} className="newspaper-flip" aria-hidden="true" />
          </button>
        </div>
        {weekStart ? (
          <span className="newspaper-date-range">
            {t('sundayReport:week.range', { start: plainDay(weekStart, locale, SHORT_DAY), end: plainDay(weekEnd, locale) })}
          </span>
        ) : null}
        <div className="newspaper-toolbar-actions">
          <button type="button" className="btn-secondary" onClick={exportPdf} disabled={!report || !!exportProgress || running}>
            {exportProgress ? <Loader2 size={14} className="spin" /> : <FileDown size={14} />}
            {exportProgress
              ? t(`sundayReport:export.stages.${exportProgress.stage}`, { defaultValue: t('sundayReport:export.working') })
              : t('sundayReport:toolbar.export')}
          </button>
          <button type="button" className="btn-primary" onClick={generate} disabled={running || loading || !weekStart}>
            {running ? <Loader2 size={14} className="spin" /> : report ? <RefreshCw size={14} /> : <Sparkles size={14} />}
            {report ? t('sundayReport:toolbar.regenerate') : t('sundayReport:toolbar.generate')}
          </button>
        </div>
      </div>

      {view?.days?.length ? (
        <WeekDays days={view.days} projectId={selectedProjectId} locale={locale} missingCount={missingCount}
          fillMissing={fillMissing} onFillMissing={setFillMissing} />
      ) : null}

      {reports.length ? (
        <nav className="sunday-reports" aria-label={t('sundayReport:reports.label')}>
          <span className="sunday-reports-label">{t('sundayReport:reports.label')}</span>
          <ul>
            {reports.slice(0, 12).map((item, index) => (
              <li key={item.week_start}>
                <button type="button" className={`sunday-report-chip${item.week_start === weekStart ? ' is-active' : ''}`}
                  aria-current={item.week_start === weekStart ? 'date' : undefined}
                  onClick={() => updateParams({ week: item.week_start })}>
                  {t('sundayReport:week.range', {
                    start: plainDay(item.week_start, locale, SHORT_DAY), end: plainDay(shiftDay(item.week_start, 6), locale),
                  })}
                  {index === 0 ? <span className="sunday-report-chip-latest">{t('sundayReport:reports.latest')}</span> : null}
                </button>
              </li>
            ))}
          </ul>
        </nav>
      ) : null}

      {actionError ? <p role="alert" className="incidents-error">{actionError}</p> : null}
      {loadError ? <p role="alert" className="incidents-error">{loadError}</p> : null}
      {running ? <GenerationProgress generation={generation} hasPrevious={!!report} /> : null}
      {!running && view?.last_failure ? (
        <div className="newspaper-notice is-error" role="status">
          <AlertCircle size={16} />
          <span>
            {t('sundayReport:notices.failed')}
            {view.last_failure.error ? <span className="newspaper-notice-detail"> {view.last_failure.error}</span> : null}
          </span>
        </div>
      ) : null}

      {loading && !view ? (
        <div className="glass-card admin-empty-state"><Loader2 size={18} className="spin" /> {t('sundayReport:loading')}</div>
      ) : shown ? (
        <Report report={shown} freshness={view?.freshness} locale={locale} projectId={selectedProjectId}
          translating={translating} translationStatus={(activeTranslation?.translation || report.translation)?.status} />
      ) : view && !running ? (
        <div className="glass-card admin-empty-state newspaper-empty">
          <div className="admin-empty-state-icon"><ClipboardList size={18} /></div>
          <p><strong>{t('sundayReport:empty.title', { start: plainDay(weekStart, locale), end: plainDay(weekEnd, locale) })}</strong></p>
          <p className="muted">{t('sundayReport:empty.body')}</p>
        </div>
      ) : null}
    </div>
  );
}

/** The week's seven days and whether each has a daily edition (linked). */
function WeekDays({ days, projectId, locale, missingCount, fillMissing, onFillMissing }) {
  const { t } = useTranslation('sundayReport');
  const present = days.filter((day) => day.status === 'present').length;
  return (
    <section className="glass-card sunday-days" aria-labelledby="sunday-days-label">
      <div className="sunday-days-head">
        <h2 id="sunday-days-label"><CalendarDays size={14} aria-hidden="true" /> {t('week.label')}</h2>
        <span className="sunday-days-count">{t('week.summary', { count: present })}</span>
      </div>
      <ol className="sunday-days-list">
        {days.map((day) => {
          const label = `${plainDay(day.date, locale, WEEKDAY)} · ${t(`week.${day.status}`)}`;
          const body = (
            <>
              <span className="sunday-day-name">{plainDay(day.date, locale, WEEKDAY)}</span>
              <span className="sunday-day-status">
                {day.status === 'present' ? <Check size={12} aria-hidden="true" />
                  : day.status === 'missing' ? <AlertTriangle size={12} aria-hidden="true" /> : <Minus size={12} aria-hidden="true" />}
                {t(`week.${day.status}`)}
              </span>
            </>
          );
          return (
            <li key={day.date} className={`sunday-day is-${day.status}`}>
              {day.status === 'present' ? (
                <Link to={`/newspaper?project_id=${projectId}&date=${day.date}`} aria-label={label}>{body}</Link>
              ) : <span aria-label={label}>{body}</span>}
            </li>
          );
        })}
      </ol>
      {missingCount ? (
        <label className="sunday-fill">
          <input type="checkbox" checked={fillMissing} onChange={(event) => onFillMissing(event.target.checked)} />
          <span>
            <strong>{t('toolbar.fillMissing')}</strong>
            <small>{fillMissing ? t('week.missingHint', { count: missingCount }) : t('toolbar.fillMissingHint')}</small>
          </span>
        </label>
      ) : null}
    </section>
  );
}

function GenerationProgress({ generation, hasPrevious }) {
  const { t, i18n } = useTranslation('sundayReport');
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
              <span className={`report-predictions-step-bar${state === 'current' && !counted ? ' is-indeterminate' : ''}`} aria-hidden="true">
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

function Report({ report, freshness, locale, projectId, translating, translationStatus }) {
  const { t } = useTranslation('sundayReport');
  const articles = report.articles || {};
  const count = report.articles_in_week || 0;
  const editions = (report.days || []).filter((day) => day.status === 'present').length;
  return (
    <article className="newspaper-edition sunday-report" aria-labelledby="sunday-masthead">
      <header className="glass-card newspaper-masthead">
        <p className="newspaper-masthead-kicker">{t('masthead.kicker')}</p>
        <h2 id="sunday-masthead" className="newspaper-masthead-date">
          {t('week.range', { start: plainDay(report.week_start, locale, SHORT_DAY), end: plainDay(report.week_end, locale) })}
        </h2>
        <p className="newspaper-masthead-meta">
          {t('masthead.meta', { count, value: formatNumber(count, locale) })}
          {` · ${t('masthead.editions', { count: editions })}`}
          {report.generated_at ? ` · ${t('masthead.generated', { when: formatDateTime(report.generated_at, locale) })}` : ''}
          {report.trigger === 'schedule' ? ` · ${t('masthead.scheduled')}` : ''}
        </p>
        {report.missing_days?.length ? (
          <p className="newspaper-notice is-warning">
            <AlertTriangle size={14} />
            <span>{t('notices.missingDays', { days: report.missing_days.map((day) => plainDay(day, locale, WEEKDAY)).join(locale === 'ar' ? '، ' : ', ') })}</span>
          </p>
        ) : null}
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
        <p className="newspaper-disclaimer">{t('masthead.disclaimer')}</p>
      </header>

      <Section number={1} title={t('sections.summary')}>
        <Summary section={report.summary} articles={articles} />
      </Section>
      <Section number={2} title={t('sections.changes')}>
        <Changes section={report.changes} articles={articles} projectId={projectId} />
      </Section>
      <Section number={3} title={t('sections.indicators')}>
        <Indicators indicators={report.indicators || {}} articles={articles} locale={locale} />
      </Section>
      <Section number={4} title={t('sections.scenarios')}>
        <ScenarioReview review={report.scenario_review} articles={articles} locale={locale} />
      </Section>
      <Section number={5} title={t('sections.calendar')}>
        <Calendar section={report.calendar} articles={articles} locale={locale} />
      </Section>
      <Section number={6} title={t('sections.misses')}>
        <Misses misses={report.misses} review={report.scenario_review} articles={articles} locale={locale} />
      </Section>
      <UsedArticles articles={articles} locale={locale} />
    </article>
  );
}

function Section({ number, title, children }) {
  const { i18n } = useTranslation();
  return (
    <section className="glass-card newspaper-section" aria-labelledby={`sunday-section-${number}`}>
      <h3 id={`sunday-section-${number}`} className="newspaper-section-title">
        <span className="newspaper-section-number" aria-hidden="true">{formatNumber(number, i18n.language)}</span>
        <span dir="auto">{title}</span>
      </h3>
      {children}
    </section>
  );
}

function StatusNote({ status }) {
  const { t } = useTranslation('sundayReport');
  return <p className={`newspaper-status is-${status}`}>{t(`status.${status}`, { defaultValue: t('status.no_coverage') })}</p>;
}

function Citations({ ids, articles }) {
  const { t } = useTranslation('sundayReport');
  if (!ids?.length) return null;
  return (
    <span className="newspaper-citations" aria-label={t('citations.label')}>
      {ids.map((id) => (
        <Link key={id} to={`/articles/${id}`} className="newspaper-citation" title={articles[String(id)]?.title || ''}>#{id}</Link>
      ))}
    </span>
  );
}

function Paragraphs({ text }) {
  if (!text) return null;
  return text.split(/\n{2,}/).map((paragraph, index) => <p key={index} dir="auto">{paragraph}</p>);
}

function Summary({ section, articles }) {
  const { t } = useTranslation('newspaper');
  if (!section || section.status !== 'written') return <StatusNote status={section?.status || 'no_coverage'} />;
  return (
    <div className="newspaper-section-body">
      {section.headline ? <p className="newspaper-headline" dir="auto">{section.headline}</p> : null}
      <div className="newspaper-summary"><Paragraphs text={section.summary} /></div>
      {section.points?.length ? (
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
      ) : null}
    </div>
  );
}

function Changes({ section, articles, projectId }) {
  const { t } = useTranslation('sundayReport');
  if (!section || section.status !== 'written') return <StatusNote status={section?.status || 'no_coverage'} />;
  return (
    <ol className="sunday-changes">
      {(section.items || []).map((change, index) => (
        <li key={index} className={`sunday-change is-${change.significance}`}>
          <div className="sunday-change-head">
            <span className="sunday-change-rank" aria-hidden="true">{index + 1}</span>
            <h4 dir="auto">{change.title}</h4>
            <span className={`sunday-significance is-${change.significance}`}>{t(`changes.significance.${change.significance}`)}</span>
            <CertaintyBadge certainty={{ level: pointCertainty(change.evidence_ids, articles) }} />
          </div>
          <div className="newspaper-summary"><Paragraphs text={change.what_changed} /></div>
          {change.why_it_matters ? (
            <p className="sunday-why"><strong>{t('changes.why')}: </strong><span dir="auto">{change.why_it_matters}</span></p>
          ) : null}
          <div className="sunday-change-foot">
            <Citations ids={change.evidence_ids} articles={articles} />
            {(change.incident_keys || []).map((key) => (
              <Link key={key} className="sunday-incident-link" to={`/incidents/${encodeURIComponent(key)}?project_id=${projectId}`}>
                {t('changes.incident')} {key}
              </Link>
            ))}
          </div>
        </li>
      ))}
    </ol>
  );
}

function Change({ item, locale }) {
  const { t } = useTranslation('sundayReport');
  // A yield moves in percentage points, not percent of itself.
  const points = item.currency === '%';
  const delta = points ? item.change : item.change_pct;
  if (delta == null) return null;
  const up = delta > 0;
  const flat = delta === 0;
  const Icon = flat ? Minus : up ? ArrowUpRight : ArrowDownRight;
  const value = points
    ? t('indicators.percentPoints', { value: `${up ? '+' : ''}${formatNumber(delta, locale, { maximumFractionDigits: 2 })}` })
    : `${up ? '+' : ''}${formatNumber(delta, locale, { maximumFractionDigits: 1 })}%`;
  return (
    <span className={`sunday-tile-change${flat ? '' : up ? ' is-up' : ' is-down'}`}>
      <Icon size={13} aria-hidden="true" />
      {flat ? t('indicators.noChange') : t('indicators.change', { change: value })}
    </span>
  );
}

function marketValue(value, item, locale) {
  const text = formatNumber(value, locale, { maximumFractionDigits: item.decimals ?? 2 });
  return item.currency === '%' ? `${text}%` : text;
}

function MarketTile({ item, locale }) {
  const { t } = useTranslation('sundayReport');
  const name = t(`indicators.names.${item.key}`, { defaultValue: item.key });
  const unit = t(`indicators.units.${item.unit}`, { defaultValue: '' });
  // Index points and a yield have no currency to show beside the number.
  const currency = item.currency && item.currency !== '%' ? item.currency : '';
  return (
    <div className="sunday-tile">
      <span className="sunday-tile-name">{name}</span>
      <span className="sunday-tile-value">
        <bdi>{marketValue(item.value, item, locale)}</bdi>
        {currency ? <> <span className="sunday-tile-currency">{currency}</span></> : null}
      </span>
      <span className="sunday-tile-unit">{unit}</span>
      <Change item={item} locale={locale} />
      <span className="sunday-tile-meta">
        {item.as_of ? t('indicators.asOf', { date: plainDay(item.as_of, locale, SHORT_DAY) }) : null}
        {' · '}
        {t('indicators.mentions', { count: item.mentions })}
        {item.article_id ? <> · <Link to={`/articles/${item.article_id}`} title={item.text || ''}>#{item.article_id}</Link></> : null}
      </span>
      {!item.agree && item.low !== item.high ? (
        <span className="sunday-tile-range">
          {t('indicators.range', { low: marketValue(item.low, item, locale), high: marketValue(item.high, item, locale) })}
        </span>
      ) : null}
    </div>
  );
}

function Indicators({ indicators, articles, locale }) {
  const { t } = useTranslation('sundayReport');
  const market = indicators.market || [];
  const conflict = indicators.conflict || [];
  const incidents = !!indicators.incidents_available;
  // In the order the report lists them (reports saved before the wider set
  // have just "lebanon" and "global").
  const groups = [...new Set(market.map((item) => item.group || 'global'))];
  const listSeparator = String(locale || '').startsWith('ar') ? '، ' : ', ';
  const anyMarket = market.some((item) => item.status === 'reported');
  const number = (value) => (value == null ? '–' : formatNumber(value, locale));
  return (
    <div className="sunday-indicators">
      <h4 className="newspaper-subhead">{t('indicators.market')}</h4>
      {groups.map((group) => {
        const items = market.filter((item) => (item.group || 'global') === group);
        const reported = items.filter((item) => item.status === 'reported');
        const missing = items.filter((item) => item.status !== 'reported')
          .map((item) => t(`indicators.names.${item.key}`, { defaultValue: item.key }));
        return (
          <div key={group} className="sunday-tile-group">
            <span className="sunday-tile-group-label">{t(`indicators.groups.${group}`, { defaultValue: group })}</span>
            {reported.length ? (
              <div className="sunday-tiles">
                {reported.map((item) => <MarketTile key={item.key} item={item} locale={locale} />)}
              </div>
            ) : null}
            {missing.length ? (
              <p className="sunday-tile-missing-list">
                {t('indicators.notReportedList', { names: missing.join(listSeparator) })}
              </p>
            ) : null}
          </div>
        );
      })}
      {!anyMarket ? <p className="newspaper-omitted">{t('indicators.noMarketData')}</p> : null}

      <h4 className="newspaper-subhead">{t('indicators.conflict')}</h4>
      <div className="newspaper-used-table-wrap">
        <table className="newspaper-used-table sunday-conflict-table">
          <thead>
            <tr>
              {['area', 'articles', 'strikes', 'violent', 'incidents', 'killed', 'injured', 'highest'].map((key) => (
                <th key={key} scope="col"
                  title={key === 'killed' || key === 'injured' ? t('indicators.killedHint') : key === 'highest' ? t('indicators.highestHint') : undefined}>
                  {t(`indicators.columns.${key}`)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {conflict.map((item) => {
              const country = !!item.country;
              const highest = item.highest_killed;
              return (
                <tr key={item.key}>
                  <th scope="row">{t(`indicators.geo.${item.key}`, { defaultValue: item.key })}</th>
                  <td>{number(item.articles)}</td>
                  <td>
                    {number(item.strike_reports)}
                    {item.strike_article_ids?.length ? <> <Citations ids={item.strike_article_ids.slice(0, 3)} articles={articles} /></> : null}
                  </td>
                  <td>{number(item.violent_reports)}</td>
                  <td>{country ? number(item.incidents) : '–'}</td>
                  <td className="sunday-num-strong">{country && incidents ? number(item.killed) : '–'}</td>
                  <td>{country && incidents ? number(item.injured) : '–'}</td>
                  <td>
                    {highest ? <>{number(highest.value)} <Link to={`/articles/${highest.article_id}`}>#{highest.article_id}</Link></> : '–'}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="newspaper-omitted">{incidents ? t('indicators.killedHint') : t('indicators.noIncidents')}</p>
    </div>
  );
}

function VerdictBadge({ verdict }) {
  const { t } = useTranslation('sundayReport');
  return <span className={`sunday-verdict is-${verdict}`}>{t(`scenarios.verdicts.${verdict}`, { defaultValue: verdict })}</span>;
}

function ScenarioReview({ review, articles, locale }) {
  const { t } = useTranslation('sundayReport');
  if (!review || review.status !== 'written') return <StatusNote status={review?.status || 'no_coverage'} />;
  return (
    <div className="sunday-review">
      {(review.items || []).map((item, index) => (
        <div key={`${item.edition_id}-${index}`} className="sunday-review-item">
          <div className="sunday-review-head">
            <strong>{t('scenarios.edition', { date: plainDay(item.edition_date, locale, WEEKDAY) })}</strong>
            <span>{t('scenarios.window', { start: plainDay(item.window_start, locale, SHORT_DAY), end: plainDay(item.window_end, locale, SHORT_DAY) })}</span>
            {item.carried ? <span className="sunday-tag">{t('scenarios.carried')}</span> : null}
          </div>
          {item.status === 'pending' ? <p className="newspaper-omitted">{t('scenarios.pending')}</p> : null}
          {item.status === 'no_articles' ? <p className="newspaper-omitted">{t('scenarios.noArticles')}</p> : null}
          {item.status === 'failed' ? <p className="newspaper-status is-failed">{t('scenarios.failed')}</p> : null}
          <div className="newspaper-scenario-grid">
            {(item.scenarios || []).map((scenario) => (
              <div key={scenario.kind} className={`newspaper-scenario is-${scenario.kind}`}>
                <p className="newspaper-scenario-kind">{t(`scenarios.kinds.${scenario.kind}`)}</p>
                <h4 className="newspaper-scenario-title" dir="auto">{scenario.title}</h4>
                <p className={`newspaper-likelihood is-${scenario.likelihood}`}>{t(`scenarios.support.${scenario.likelihood}`, { defaultValue: '' })}</p>
                <VerdictBadge verdict={scenario.verdict} />
                {scenario.explanation ? <p dir="auto">{scenario.explanation}</p> : null}
                <Citations ids={scenario.evidence_ids} articles={articles} />
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

const CALENDAR_DAY = { weekday: 'short', month: 'short', day: 'numeric', timeZone: 'UTC' };
const CHECK_VERDICTS = ['happened', 'postponed', 'cancelled', 'did_not_happen', 'cannot_tell'];

function CalendarMeta({ event }) {
  const { t } = useTranslation('sundayReport');
  return (
    <p className="sunday-calendar-meta">
      <span className="sunday-tag">{t(`calendar.kinds.${event.kind}`, { defaultValue: event.kind })}</span>
      {event.status ? (
        <span className={`sunday-calendar-status is-${event.status}`}>
          {t(`calendar.status.${event.status}`, { defaultValue: event.status })}
        </span>
      ) : null}
      {/* A registry/gazetteer name, with what the articles wrote on hover. */}
      {event.actor ? <span dir="auto" title={event.actor_written || undefined}>{event.actor}</span> : null}
      {event.where ? <span dir="auto" title={event.where_written || undefined}>{event.where}</span> : null}
    </p>
  );
}

function Calendar({ section, articles, locale }) {
  const { t } = useTranslation('sundayReport');
  const events = section?.events || [];
  const check = section?.check_back;
  return (
    <>
      {/* A failed call still lists last week's events that are still to come. */}
      {!section || section.status !== 'written' || !events.length
        ? <StatusNote status={section?.status === 'failed' ? 'failed' : 'no_coverage'} /> : null}
      {events.length ? (
        <ol className="sunday-calendar">
          {events.map((event, index) => (
            <li key={index} className={`sunday-calendar-item${event.status === 'cancelled' ? ' is-cancelled' : ''}`}>
              <div className="sunday-calendar-date">
                {event.date ? plainDay(event.date, locale, CALENDAR_DAY) : t('calendar.dateUnclear')}
                {event.date_text ? <small dir="auto">{event.date_text}</small> : null}
              </div>
              <div className="sunday-calendar-body">
                <p className="sunday-calendar-title" dir="auto">{event.title}</p>
                <CalendarMeta event={event} />
                {event.condition ? (
                  <p className="sunday-calendar-condition" dir="auto">{t('calendar.condition', { condition: event.condition })}</p>
                ) : null}
                <p className="sunday-calendar-meta">
                  {event.outlets > 1 ? <span>{t('calendar.outlets', { count: event.outlets })}</span> : null}
                  {event.carried ? <span className="sunday-tag">{t('calendar.carried')}</span> : null}
                  <Citations ids={event.evidence_ids} articles={articles} />
                </p>
              </div>
            </li>
          ))}
        </ol>
      ) : null}
      {check?.items?.length ? <CalendarCheck check={check} articles={articles} locale={locale} /> : null}
    </>
  );
}

function CalendarCheck({ check, articles, locale }) {
  const { t } = useTranslation('sundayReport');
  const tally = check.tally || {};
  return (
    <div className="sunday-calendar-check">
      <h4>{t('calendar.check.title')}</h4>
      <p className="sunday-calendar-check-hint">{t('calendar.check.hint')}</p>
      {check.status === 'failed' ? <StatusNote status="failed" /> : null}
      <p className="sunday-calendar-meta">
        {CHECK_VERDICTS.filter((verdict) => tally[verdict]).map((verdict) => (
          <span key={verdict}>{t(`calendar.check.verdicts.${verdict}`)}: {tally[verdict]}</span>
        ))}
      </p>
      <ol className="sunday-calendar">
        {check.items.map((item, index) => (
          <li key={index} className="sunday-calendar-item">
            <div className="sunday-calendar-date">{plainDay(item.date, locale, CALENDAR_DAY)}</div>
            <div className="sunday-calendar-body">
              <p className="sunday-calendar-title" dir="auto">{item.title}</p>
              <CalendarMeta event={item} />
              <span className={`sunday-verdict is-${item.verdict}`}>
                {t(`calendar.check.verdicts.${item.verdict}`, { defaultValue: item.verdict })}
              </span>
              {item.explanation ? <p dir="auto">{item.explanation}</p> : null}
              <p className="sunday-calendar-meta">
                <Citations ids={item.evidence_ids} articles={articles} />
                {item.announced_ids?.length ? (
                  <span>{t('calendar.check.announced')} <Citations ids={item.announced_ids} articles={articles} /></span>
                ) : null}
              </p>
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

function Misses({ misses, review, articles, locale }) {
  const { t } = useTranslation('sundayReport');
  if (!misses || misses.status !== 'written') return <StatusNote status={misses?.status || 'no_coverage'} />;
  const items = review?.items || [];
  const card = misses.scorecard || {};
  const verdicts = ['happened', 'partly', 'did_not_happen', 'not_yet', 'cannot_tell'];
  return (
    <div className="sunday-misses">
      {(misses.items || []).length ? (
        <ul className="newspaper-points">
          {misses.items.map((ref) => {
            const item = items[ref.item];
            const scenario = item?.scenarios?.[ref.scenario];
            if (!scenario) return null;
            return (
              <li key={`${ref.item}-${ref.scenario}`} className="sunday-miss">
                <span className="newspaper-point-tags">
                  <span className="sunday-tag">{plainDay(item.edition_date, locale, WEEKDAY)}</span>
                  <span className="sunday-tag">{t(`scenarios.kinds.${scenario.kind}`)}</span>
                  <span className={`sunday-verdict is-${ref.reason === 'overstated' ? 'partly' : 'did_not_happen'}`}>
                    {ref.reason === 'overstated' ? t('misses.overstated') : t('misses.didNotHappen')}
                  </span>
                </span>
                <span dir="auto"><strong>{scenario.title}</strong>{scenario.explanation ? ` — ${scenario.explanation}` : ''}</span>
                <Citations ids={scenario.evidence_ids} articles={articles} />
              </li>
            );
          })}
        </ul>
      ) : <p className="newspaper-status">{t('misses.none')}</p>}

      <h4 className="newspaper-subhead">{t('misses.scorecard')}</h4>
      <div className="newspaper-used-table-wrap">
        <table className="newspaper-used-table sunday-scorecard">
          <thead>
            <tr>
              <th scope="col">{t('misses.kind')}</th>
              {verdicts.map((verdict) => <th key={verdict} scope="col"><VerdictBadge verdict={verdict} /></th>)}
            </tr>
          </thead>
          <tbody>
            {Object.entries(card.by_kind || {}).map(([kind, counts]) => (
              <tr key={kind}>
                <th scope="row">{t(`scenarios.kinds.${kind}`, { defaultValue: kind })}</th>
                {verdicts.map((verdict) => <td key={verdict}>{formatNumber(counts?.[verdict] || 0, locale)}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="newspaper-omitted">
        {card.score != null
          ? `${t('misses.score', { score: formatNumber(card.score * 100, locale, { maximumFractionDigits: 0 }) + '%' })} ${t('misses.scoreHint')}`
          : t('misses.notJudged')}
      </p>
    </div>
  );
}

function UsedArticles({ articles, locale }) {
  const { t } = useTranslation('sundayReport');
  const items = Object.values(articles || {})
    .filter((item) => item && item.id != null)
    .sort((a, b) => (b.published || '').localeCompare(a.published || '') || Number(a.id) - Number(b.id));
  if (!items.length) return null;
  return (
    <section className="glass-card newspaper-section" aria-labelledby="sunday-used-articles">
      <h3 id="sunday-used-articles" className="newspaper-section-title">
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
                <td className="newspaper-article-id"><Link to={`/articles/${item.id}`}>#{item.id}</Link></td>
                <td dir="auto"><Link to={`/articles/${item.id}`}>{item.title || t('usedArticles.untitled')}</Link></td>
                <td dir="auto" className="newspaper-used-summary">{item.summary || '-'}</td>
                <td className="newspaper-used-certainty">
                  {item.certainty ? <CertaintyBadge certainty={{ level: item.certainty }} /> : '-'}
                </td>
                <td className="newspaper-used-date">{item.published ? plainDay(item.published, locale) : t('usedArticles.noDate')}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
