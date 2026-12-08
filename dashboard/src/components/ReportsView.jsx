import { useEffect, useId, useRef, useState } from 'react';
import { RefreshCw, FolderKanban, CalendarClock, ChevronRight, Activity, CheckCircle2, AlertCircle, BarChart3, Download, Languages, ListChecks, Loader2, Circle } from 'lucide-react';
import { motion } from 'framer-motion';
import { useTranslation } from 'react-i18next';
import CompetitorPulseCard from './CompetitorPulseCard.jsx';
import StatsOverview from './StatsOverview';
import ConfirmModal from './ConfirmModal.jsx';
import { MetricValueSkeleton, NoProjectsState, ReportSkeleton } from './IntelligenceEmptyState.jsx';
import { downloadReportSummaryExport, getReportSummaryExport, startReportSummaryExport } from '../api/projectsApi.js';
import { isIntelligenceStale, resolveIntelligenceState } from '../lib/intelligenceState.js';
import { predictionScopeKey } from '../lib/predictions.js';
import { REPORT_PERIODS, pipelineRunNumber } from '../lib/appHelpers.js';
import { formatNumber, formatRelativeTime } from '../lib/i18nFormat.js';
import { LOCALE_NATIVE_NAMES, SUPPORTED_LOCALES, isRtlLocale } from '../i18n/locales.js';

// Sanitized the same way the backend names the file (main.py's
// export_report_summary_pdf) - not load-bearing for correctness (the
// Content-Disposition header already names it), just avoids a flash of the
// browser's default download name before that header is read.
function safeFileFragment(value) {
  return String(value || '').trim().replace(/[^A-Za-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || 'project';
}

// How often a running export is asked which step it is on.
export const EXPORT_POLL_INTERVAL_MS = 1000;

// The steps an export goes through, in order - drawing the map pictures
// here in the browser, then the backend's stage keys
// (services/reports/summary_export_jobs.py), then the final download. The
// translation steps only happen for a non-English export, and the article
// list one only when that list is included.
function exportStepsFor({ locale, includeArticles }) {
  const translating = locale !== 'en';
  return [
    'drawing_maps',
    'collecting',
    'executive_summary',
    ...(translating ? ['translating_top_articles'] : []),
    ...(translating && includeArticles ? ['translating_article_list'] : []),
    'idea_comparisons',
    ...(translating ? ['translating_idea_comparisons'] : []),
    'predictions',
    'comparison',
    'map',
    'rendering',
    'downloading',
  ];
}

const wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

// The Reports page, extracted out of App.jsx: everything here used to be a
// closure (App.jsx's renderReportsView) over App's own state - this is the
// same JSX, now driven entirely by props so it can be rendered/tested on its
// own instead of only through the full router tree.
export default function ReportsView({
  projects,
  isLoadingProjects,
  selectedProject,
  selectedProjectId,
  onSelectedProjectIdChange,
  intelligence,
  isLoadingIntelligence,
  intelligenceError,
  lastIntelligenceSyncAt,
  reportPeriod,
  onReportPeriodChange,
  reportRunId,
  onReportRunIdChange,
  projectRuns,
  onRefresh,
}) {
  const { t, i18n } = useTranslation('reports');
  const locale = i18n.language;
  const hasProjects = projects.length > 0;
  const liveReport = intelligence || {};
  const isStale = isIntelligenceStale(intelligence, selectedProjectId);
  const showLoading = !intelligenceError && selectedProjectId != null && (isLoadingIntelligence || isStale);
  const isReady = !showLoading && resolveIntelligenceState(intelligence).kind === 'ready';
  // Not-yet-analyzed articles still count toward `total` (with neutral
  // placeholder sentiment), so nothing here reads it until the scope is ready.
  const totalArticles = isReady ? Number(liveReport.total) || 0 : 0;

  const runTabLabel = (run, index) => t('runLabel', {
    number: pipelineRunNumber(run, index),
    date: run ? formatDateTimeShort(run) : '',
  });

  function formatDateTimeShort(run) {
    const value = run?.finished_at || run?.created_at;
    if (!value) return '';
    return new Intl.DateTimeFormat(locale === 'ar' ? 'ar-SA-u-nu-latn' : 'en-US', {
      month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
    }).format(new Date(value));
  }

  const [exportingSummary, setExportingSummary] = useState(false);
  const [exportError, setExportError] = useState(null);
  const [exportPreviewOpen, setExportPreviewOpen] = useState(false);
  const [exportLocale, setExportLocale] = useState(locale === 'ar' ? 'ar' : 'en');
  const [exportIncludeArticles, setExportIncludeArticles] = useState(true);
  const [exportDetailedMaps, setExportDetailedMaps] = useState(false);
  // {steps, locale, stage, done, total} while an export runs, else null.
  const [exportProgress, setExportProgress] = useState(null);
  // The saved AI Predictions version on screen ({scopeKey, versionId, stale},
  // reported by AIPredictions.jsx). The export includes exactly that version,
  // and only while it still belongs to the scope selected here.
  const [predictionSelection, setPredictionSelection] = useState(null);
  const shownPrediction = predictionSelection?.versionId
    && predictionSelection.scopeKey === predictionScopeKey(selectedProjectId, reportPeriod, reportRunId)
    ? predictionSelection
    : null;
  const unmountedRef = useRef(false);
  useEffect(() => {
    unmountedRef.current = false;
    return () => { unmountedRef.current = true; };
  }, []);

  const scopeRangeLabel = reportRunId
    ? runTabLabel(
        projectRuns.find((run) => run.id === reportRunId),
        projectRuns.findIndex((run) => run.id === reportRunId),
      )
    : t(`periods.${reportPeriod}`);

  const handleExportSummary = async () => {
    if (exportingSummary || selectedProjectId == null) return;
    const projectId = selectedProjectId;
    const predictionVersionId = shownPrediction?.versionId;
    const steps = exportStepsFor({ locale: exportLocale, includeArticles: exportIncludeArticles });
    const showStage = (stage, done = null, total = null) => {
      if (!unmountedRef.current) setExportProgress({ steps, locale: exportLocale, stage, done, total });
    };
    setExportingSummary(true);
    setExportError(null);
    showStage('drawing_maps');
    try {
      const scope = { period: reportPeriod, run_id: reportRunId || undefined };
      // The /map page's own rendering, one picture per country (and per
      // area, for detailed maps). Optional: without it (no WebGL, a tile
      // error) the PDF draws its own maps.
      let mapImages = {};
      try {
        const { captureMapSnapshots } = await import('../lib/mapSnapshots.js');
        mapImages = await captureMapSnapshots(projectId, scope, { locale: exportLocale, detailed: exportDetailedMaps });
      } catch (err) {
        console.warn('Could not draw the news map pictures; the PDF will draw its own.', err);
      }
      if (unmountedRef.current) return;
      showStage('collecting');
      let job = await startReportSummaryExport(projectId, {
        ...scope,
        locale: exportLocale,
        include_articles: exportIncludeArticles,
        ...(exportDetailedMaps ? { detailed_maps: true } : {}),
        ...(predictionVersionId ? { prediction_version_id: predictionVersionId } : {}),
      }, { mapImages });
      while (job.status === 'running') {
        showStage(job.stage, job.done, job.total);
        await wait(EXPORT_POLL_INTERVAL_MS);
        if (unmountedRef.current) return;
        job = await getReportSummaryExport(projectId, job.export_id);
      }
      if (job.status !== 'done') {
        throw Object.assign(new Error(job.error || 'Export failed'), { detail: job.error || null });
      }
      showStage('downloading');
      const blob = await downloadReportSummaryExport(projectId, job.export_id);
      if (unmountedRef.current) return;
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      const scopeFragment = reportRunId ? `run-${String(reportRunId).slice(0, 8)}` : reportPeriod;
      const dateFragment = new Date().toISOString().slice(0, 10);
      anchor.href = objectUrl;
      anchor.download = job.filename || `${safeFileFragment(selectedProject?.name)}-summary-${scopeFragment}-${dateFragment}.pdf`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (err) {
      console.error('Failed to export the report summary', err);
      if (!unmountedRef.current) setExportError({ detail: err?.detail || null });
    } finally {
      if (!unmountedRef.current) {
        setExportingSummary(false);
        setExportProgress(null);
      }
    }
  };

  let syncStatus;
  if (intelligenceError) {
    syncStatus = {
      tone: 'error',
      icon: <AlertCircle size={13} />,
      label: t('summaryChips.syncFailed'),
      detail: intelligenceError,
    };
  } else if (isLoadingIntelligence) {
    syncStatus = {
      tone: 'loading',
      icon: <RefreshCw size={13} className="spin" />,
      label: t('summaryChips.syncing'),
      detail: t('summaryChips.fetchingLatestData'),
    };
  } else {
    syncStatus = {
      tone: 'success',
      icon: <CheckCircle2 size={13} />,
      label: t('summaryChips.upToDate'),
      detail: lastIntelligenceSyncAt
        ? t('summaryChips.updatedAgo', { time: formatRelativeTime(lastIntelligenceSyncAt, locale) })
        : t('summaryChips.notSyncedYet'),
    };
  }

  const exportedSections = [
    t('dashboard:report.sections.executiveSummary'),
    !shownPrediction ? t('export.predictionsSectionAbsent')
      : shownPrediction.stale ? t('export.predictionsSectionStale') : t('export.predictionsSection'),
    t('variation.title'),
    t('dashboard:report.sections.sentimentAnalysis'),
    t('dashboard:report.sections.keywordExistence'),
    t('dashboard:report.sections.volumeTrend'),
    t('dashboard:report.sections.categorizedFeedback'),
    t('dashboard:report.sections.sentimentByDemographics'),
    ...(exportIncludeArticles ? [t('export.articlesListSection')] : []),
  ];

  return (
    <div className="content-shell">
      <header className="report-header">
        <div className="report-header-top">
          <div className="report-heading">
            <span className="report-kicker">
              <BarChart3 size={13} /> {t('header.kicker')}
            </span>
            <h2 className="report-title" dir="auto">
              {selectedProject ? (selectedProject.display_name || selectedProject.name) : t('header.selectProjectTitle')}
            </h2>
            <p className="subtitle">
              {t('header.subtitle')}
            </p>
          </div>

          <div className="report-header-actions">
            <button
              type="button"
              className="btn-secondary toolbar-button report-refresh-btn"
              onClick={onRefresh}
              disabled={isLoadingIntelligence || !hasProjects}
              aria-busy={isLoadingIntelligence}
            >
              <RefreshCw size={16} className={isLoadingIntelligence ? 'spin' : ''} />
              {isLoadingIntelligence ? t('header.refreshing') : t('header.refresh')}
            </button>

            <button
              type="button"
              className="btn-primary toolbar-button report-export-summary-btn"
              onClick={() => setExportPreviewOpen(true)}
              disabled={exportingSummary || !hasProjects || selectedProjectId == null || !totalArticles}
              aria-busy={exportingSummary}
              title={!totalArticles ? t('export.noArticlesTitle') : t('export.title')}
            >
              <Download size={16} className={exportingSummary ? 'spin' : ''} />
              {exportingSummary ? t('export.preparing') : t('export.button')}
            </button>
          </div>
        </div>

        {exportProgress ? <ExportProgress progress={exportProgress} /> : null}

        {exportError ? (
          <p className="report-export-summary-error" role="alert">
            <AlertCircle size={13} aria-hidden="true" /> {t('export.failed')}
            {exportError.detail ? <span dir="auto"> {exportError.detail}</span> : null}
          </p>
        ) : null}

        <div className="report-scope-bar">
          <div className="report-project-control">
            <label className="report-project-control-label" htmlFor="reports-project-select">
              <FolderKanban size={13} /> {t('header.projectScopeLabel')}
            </label>
            <div className="report-project-select-wrap">
              <FolderKanban size={16} aria-hidden="true" />
              <select
                id="reports-project-select"
                className="filter-select report-project-select"
                value={selectedProjectId ?? ''}
                onChange={(e) => onSelectedProjectIdChange(e.target.value ? Number(e.target.value) : null)}
                disabled={isLoadingProjects || !hasProjects}
                aria-label={t('header.projectScopeAriaLabel')}
              >
                {hasProjects ? (
                  projects.map((project) => (
                    <option key={project.id} value={project.id}>
                      {project.display_name || project.name} ({t(`projects:shared.statusLabels.${project.status || 'draft'}`, project.status || 'draft')})
                    </option>
                  ))
                ) : (
                  <option value="">{t('header.noProjectsYet')}</option>
                )}
              </select>
            </div>
          </div>

          <span className="report-scope-range" dir="auto">
            <CalendarClock size={14} aria-hidden="true" />
            {t('summaryChips.range')}: <strong>{scopeRangeLabel}</strong>
          </span>
        </div>

        <div className="report-filter-row">
          <p className="report-filter-row-note">{t('header.scopeFiltersNote')}</p>
          <div className="filter-tabs-shell">
            <div className="filter-tab-buttons filter-mode-toggle" role="tablist" aria-label={t('header.filterTypeAriaLabel')}>
              <button
                type="button"
                role="tab"
                aria-selected={!reportRunId}
                className={`source-type-tab ${!reportRunId ? 'active' : ''}`}
                onClick={() => onReportRunIdChange(null)}
              >
                {t('header.dateRangeTab')}
              </button>
              {projectRuns.length > 0 ? (
                <button
                  type="button"
                  role="tab"
                  aria-selected={!!reportRunId}
                  className={`source-type-tab ${reportRunId ? 'active' : ''}`}
                  onClick={() => onReportRunIdChange(reportRunId || projectRuns[0].id)}
                >
                  {t('header.analysisRunTab')}
                </button>
              ) : null}
            </div>

            <div className="filter-tab-divider" aria-hidden="true" />

            {reportRunId ? (
              projectRuns.length > 3 ? (
                <select
                  className="filter-select filter-run-select"
                  value={reportRunId}
                  onChange={(event) => onReportRunIdChange(event.target.value)}
                  aria-label={t('header.runFilterAriaLabel')}
                >
                  {projectRuns.map((run, index) => (
                    <option key={run.id} value={run.id}>{runTabLabel(run, index)}</option>
                  ))}
                </select>
              ) : (
                <div className="filter-tab-buttons scrollable" role="tablist" aria-label={t('header.runFilterAriaLabel')}>
                  {projectRuns.map((run, index) => (
                    <span key={run.id} className="filter-tab-run-item">
                      {index > 0 ? <ChevronRight size={14} className="filter-tab-arrow rtl-mirror" aria-hidden="true" /> : null}
                      <button
                        type="button"
                        role="tab"
                        aria-selected={reportRunId === run.id}
                        className={`source-type-tab ${reportRunId === run.id ? 'active' : ''}`}
                        onClick={() => onReportRunIdChange(run.id)}
                      >
                        {runTabLabel(run, index)}
                      </button>
                    </span>
                  ))}
                </div>
              )
            ) : (
              <div className="filter-tab-buttons" role="tablist" aria-label={t('header.dateRangeFilterAriaLabel')}>
                {REPORT_PERIODS.map((period) => (
                  <button
                    key={period.key}
                    type="button"
                    role="tab"
                    aria-selected={reportPeriod === period.key}
                    className={`source-type-tab ${reportPeriod === period.key ? 'active' : ''}`}
                    onClick={() => onReportPeriodChange(period.key)}
                  >
                    {t(`periods.${period.key}`)}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        <p className="report-scope-secondary">
          <span className="report-scope-stat">
            <Activity size={13} aria-hidden="true" />
            <strong>{showLoading ? <MetricValueSkeleton /> : formatNumber(totalArticles, locale)}</strong> {t('summaryChips.articlesAnalyzed')}
          </span>
          <span className="report-scope-divider" aria-hidden="true">·</span>
          <span
            className={`report-scope-stat report-sync-${syncStatus.tone}`}
            role="status"
            aria-live="polite"
          >
            {syncStatus.icon}
            <span>{syncStatus.label}</span>
            <span dir="auto">{syncStatus.detail}</span>
          </span>
        </p>
      </header>

      <ConfirmModal
        open={exportPreviewOpen}
        title={t('export.dialogTitle')}
        confirmLabel={t('export.confirmButton')}
        onConfirm={() => { setExportPreviewOpen(false); handleExportSummary(); }}
        onClose={() => setExportPreviewOpen(false)}
      >
        <div className="report-export-preview">
          <dl className="report-export-preview-facts">
            <div><dt>{t('export.dialogProjectLabel')}</dt><dd dir="auto">{selectedProject ? (selectedProject.display_name || selectedProject.name) : t('summaryChips.noneSelected')}</dd></div>
            <div><dt>{t('export.dialogScopeLabel')}</dt><dd>{scopeRangeLabel}</dd></div>
            <div>
              <dt><Languages size={13} aria-hidden="true" /> {t('export.dialogLanguageLabel')}</dt>
              <dd>
                <div className="language-switcher report-export-language-switcher" role="group" aria-label={t('export.dialogLanguageLabel')}>
                  {SUPPORTED_LOCALES.map((code) => (
                    <button
                      key={code}
                      type="button"
                      lang={code}
                      dir={isRtlLocale(code) ? 'rtl' : 'ltr'}
                      className={`language-switcher-option${exportLocale === code ? ' is-active' : ''}`}
                      aria-pressed={exportLocale === code}
                      onClick={() => setExportLocale(code)}
                    >
                      {LOCALE_NATIVE_NAMES[code]}
                    </button>
                  ))}
                </div>
              </dd>
            </div>
          </dl>
          <label className="report-export-articles-toggle">
            <input
              type="checkbox"
              checked={exportIncludeArticles}
              onChange={(e) => setExportIncludeArticles(e.target.checked)}
            />
            <span><strong>{t('export.includeArticlesLabel')}</strong><small>{t('export.includeArticlesHint')}</small></span>
          </label>
          <label className="report-export-articles-toggle">
            <input
              type="checkbox"
              checked={exportDetailedMaps}
              onChange={(e) => setExportDetailedMaps(e.target.checked)}
            />
            <span><strong>{t('export.detailedMapsLabel')}</strong><small>{t('export.detailedMapsHint')}</small></span>
          </label>
          <p className="report-export-preview-includes-title"><ListChecks size={14} aria-hidden="true" /> {t('export.dialogIncludesTitle')}</p>
          <ul className="report-export-preview-includes">
            {exportedSections.map((title) => <li key={title}>{title}</li>)}
          </ul>
        </div>
      </ConfirmModal>

      {selectedProject?.mode === 'competitor' ? (
        <CompetitorPulseCard studyId={selectedProject.id} backTo="/reports" backLabel={t('backToReports')} />
      ) : null}

      {!selectedProject && !isLoadingProjects && !hasProjects ? <NoProjectsState /> : !selectedProject ? <ReportSkeleton /> : (
        <motion.div initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.5 }}>
          <StatsOverview
            intelligence={liveReport}
            scopeLabel={selectedProject ? (selectedProject.display_name || selectedProject.name) : t('noProjectSelectedScope')}
            loading={showLoading}
            error={intelligenceError}
            onRetry={onRefresh}
            project={selectedProject}
            period={reportPeriod}
            runId={reportRunId}
            projectRuns={projectRuns}
            rangeLabel={t(`periods.${reportPeriod}`)}
            onShowAllTime={reportRunId || reportPeriod !== 'all' ? () => { onReportRunIdChange(null); onReportPeriodChange('all'); } : undefined}
            onAnalysisStarted={onRefresh}
            onPredictionVersionChange={setPredictionSelection}
          />
        </motion.div>
      )}
    </div>
  );
}

// Step-by-step status of a running export: finished steps ticked, the
// current one spinning (with "x of y" and a bar while translating), the rest
// still to come. A translation step the backend skipped (everything already
// cached) simply reads as finished once a later step starts.
function ExportProgress({ progress }) {
  const { t, i18n } = useTranslation('reports');
  const { steps, stage, done, total } = progress;
  const currentIndex = Math.max(0, steps.indexOf(stage === 'done' ? 'downloading' : stage));
  let language = progress.locale;
  try {
    language = new Intl.DisplayNames([i18n.language], { type: 'language' }).of(progress.locale) || progress.locale;
  } catch {
    // Intl.DisplayNames unavailable - the locale code still reads fine.
  }
  const hasCount = Number.isFinite(total) && total > 0 && Number.isFinite(done);
  const titleId = useId();

  return (
    <div className="report-export-progress" role="status" aria-live="polite" aria-labelledby={titleId}>
      <p className="report-export-progress-title" id={titleId}>{t('export.progressTitle')}</p>
      <ol className="report-export-steps">
        {steps.map((step, index) => {
          const state = index < currentIndex ? 'done' : index === currentIndex ? 'current' : 'pending';
          return (
            <li key={step} className={`report-export-step is-${state}`} aria-current={state === 'current' ? 'step' : undefined}>
              {state === 'done' ? <CheckCircle2 size={14} aria-hidden="true" />
                : state === 'current' ? <Loader2 size={14} className="spin" aria-hidden="true" />
                  : <Circle size={14} aria-hidden="true" />}
              <span className="report-export-step-label">
                {t(`export.stages.${step}`, { language })}
                {state === 'current' && hasCount ? (
                  <span className="report-export-step-count"> {t('export.stageCount', { done: formatNumber(done, i18n.language), total: formatNumber(total, i18n.language) })}</span>
                ) : null}
              </span>
              {state === 'current' && hasCount ? (
                <span className="report-export-step-bar" aria-hidden="true">
                  <span style={{ width: `${Math.min(100, Math.round((done / total) * 100))}%` }} />
                </span>
              ) : null}
            </li>
          );
        })}
      </ol>
    </div>
  );
}
