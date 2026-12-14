import { Fragment, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  ArrowLeft,
  Ban,
  Database,
  Loader2,
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  FileText,
  ListChecks,
  Rss,
  ScanSearch,
  Sparkles,
  ShieldCheck,
} from 'lucide-react';
import { getPipelineRun, setArticleRelevanceOverride, stopPipelineRun } from '../api/pipelineRunsApi.js';
import { lookupRun } from '../api/runsApi.js';
import { useAuth } from '../auth/useAuth.js';
import { translateApiError } from '../lib/apiError.js';
import { formatDateTime as formatLocaleDateTime, formatNumber } from '../lib/i18nFormat.js';
import { ACTIVE_STATUSES } from '../lib/pipelineRunStatus.js';
import Dialog from './Dialog.jsx';
import { formatStoredMessage } from '../lib/storedMessage.js';

function prettyStage(t, stage) {
  if (!stage) return t('shared.stage.queued');
  if (stage === 'done') return t('shared.stage.completed');
  if (stage === 'collect') return t('shared.stage.collecting');
  if (stage === 'prepare') return t('shared.stage.selectingArticles');
  if (stage === 'analyze') return t('shared.stage.analyzing');
  if (stage === 'no_work') return t('shared.stage.noAnalysisRequired');
  return stage;
}

function stageColor(status) {
  if (status === 'success') return '#15803d';
  if (status === 'failed') return '#be123c';
  if (status === 'running') return '#a14a06';
  if (status === 'cancelled') return '#6b717c';
  return '#6b717c';
}

function statusIcon(status) {
  if (status === 'success') return CircleCheck;
  if (status === 'failed') return CircleAlert;
  if (status === 'cancelled') return Ban;
  return CircleAlert;
}

// queued/running/success/failed/cancelled are stored run-status enum values -
// only the displayed label is translated, reusing common:status.* for the
// two that already match it exactly.
function runStatusLabel(t, status) {
  if (status === 'success') return t('common:status.success');
  if (status === 'failed') return t('common:status.failed');
  return t(`shared.runStatusLabels.${status}`, status);
}

function formatDateTime(iso, locale) {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '—';
  return formatLocaleDateTime(iso, locale) || '—';
}

function formatDuration(ms) {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return null;
  // Sub-second stages (selecting articles is a single query) are real, measured
  // durations - round-tripping through whole seconds would show "0s".
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const totalSeconds = Math.round(ms / 1000);
  if (totalSeconds < 60) return `${totalSeconds}s`;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  if (minutes < 60) return `${minutes}m ${seconds}s`;
  const hours = Math.floor(minutes / 60);
  const remMinutes = minutes % 60;
  return `${hours}h ${remMinutes}m`;
}

// Returns { text, inProgress } describing the span between two timestamps.
// Still in progress (endIso missing but startIso present) counts elapsed time against now.
function stageDuration(startIso, endIso) {
  if (!startIso) return { text: '—', inProgress: false };
  const start = new Date(startIso).getTime();
  if (!Number.isFinite(start)) return { text: '—', inProgress: false };
  const end = endIso ? new Date(endIso).getTime() : Date.now();
  const text = formatDuration(end - start);
  return { text: text || '—', inProgress: !endIso };
}

function projectNameForRun(run, projectsById, t) {
  if (!run) return '';
  const project = projectsById.get(Number(run.project_id));
  if (project?.name) return project.display_name || project.name;
  if (run.project_name) return run.project_name;
  return run.project_id != null ? t('shared.projectFallback', { id: run.project_id }) : t('shared.projectUnassigned');
}

// A run has exactly two stages: work out what to analyze, then analyze it.
// Nearly all of the wall clock is the second one - it is one model pass per
// article - so showing them separately is what tells "the query is slow" apart
// from "the model is slow".
function buildStageRows(t) {
  return [
    { key: 'prepare', label: t('runDetail.stageRows.selectingArticles'), startField: 'prepare_started_at', endField: 'prepare_finished_at', Icon: ListChecks },
    { key: 'analyze', label: t('runDetail.stageRows.analyzing'), startField: 'analysis_started_at', endField: 'analysis_finished_at', Icon: Sparkles },
  ];
}

function buildTotalStats(t) {
  return [
    { key: 'articles_selected', label: t('runDetail.stats.articlesSelected'), Icon: ListChecks, tint: 'rgba(46, 134, 222, 0.14)', color: 'var(--blue)' },
    { key: 'articles_analyzed', label: t('runDetail.stats.articlesAnalyzed'), Icon: ScanSearch, tint: 'rgba(46, 213, 115, 0.14)', color: 'var(--positive)' },
    { key: 'articles_failed', label: t('runDetail.stats.articlesFailed'), Icon: CircleAlert, tint: 'rgba(255, 71, 87, 0.14)', color: 'var(--negative)' },
  ];
}

function buildDocumentColumns(t) {
  return [
    { key: 'selected', label: t('runDetail.columns.selected') },
    { key: 'analyzed', label: t('runDetail.columns.analyzed') },
    { key: 'failed', label: t('common:status.failed') },
  ];
}

function documentStatusBadge(t, row) {
  if (row.failed) {
    return { label: t('runDetail.documentStatus.failed', { count: row.failed }), color: 'var(--negative)', tint: 'var(--negative-tint)', Icon: CircleAlert };
  }
  if (row.analyzed < row.selected) {
    return { label: t('runDetail.documentStatus.inProgress'), color: 'var(--warning)', tint: 'var(--warning-tint)', Icon: Loader2 };
  }
  return { label: t('runDetail.documentStatus.ok'), color: 'var(--positive)', tint: 'var(--positive-tint)', Icon: CircleCheck };
}

function StatusBadge({ status }) {
  const { t } = useTranslation(['analysis', 'common']);
  const color = stageColor(status);
  return (
    <span
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        padding: '4px 12px',
        borderRadius: 999,
        background: `${color}1f`,
        color,
        fontWeight: 700,
        textTransform: 'uppercase',
        fontSize: '0.75rem',
        letterSpacing: '0.03em',
      }}
    >
      {runStatusLabel(t, status)}
    </span>
  );
}

function SummaryField({ label, children }) {
  return (
    <div>
      <div style={{ fontSize: '0.7rem', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--text-light)', marginBottom: 2 }}>
        {label}
      </div>
      <div style={{ fontSize: '0.9rem', color: 'var(--text-dark)', wordBreak: 'break-word' }}>{children}</div>
    </div>
  );
}

// Asks for the reason behind a manual relevance include/exclude. Mounted only
// while a draft exists; opens on the reason field, since nothing can be saved
// without one, and stays open while the override is being saved.
function RelevanceOverrideDialog({ draft, saving, onReasonChange, onCancel, onSave }) {
  const { t } = useTranslation(['analysis', 'common']);
  const titleId = useId();
  const reasonId = useId();
  const reasonRef = useRef(null);

  return (
    <Dialog titleId={titleId} onClose={onCancel} busy={saving} initialFocusRef={reasonRef}>
      <h3 id={titleId}>{draft.decision === 'include' ? t('runDetail.relevance.overrideTitleInclude') : t('runDetail.relevance.overrideTitleExclude')}</h3>
      <p dir="auto">{draft.title || t('shared.articleFallback', { id: draft.articleId })}</p>
      <label className="run-detail-override-label" htmlFor={reasonId}>{t('runDetail.relevance.reasonLabel')}</label>
      <textarea ref={reasonRef} id={reasonId} rows={4} value={draft.reason} onChange={(event) => onReasonChange(event.target.value)} placeholder={t('runDetail.relevance.reasonPlaceholder')} dir="auto" />
      <div className="confirm-modal-actions">
        <button type="button" className="btn-secondary" disabled={saving} onClick={onCancel}>{t('runDetail.relevance.cancel')}</button>
        <button type="button" className="btn-primary" disabled={saving || !draft.reason.trim()} onClick={onSave}>
          {saving ? t('runDetail.relevance.saving') : t('runDetail.relevance.save')}
        </button>
      </div>
    </Dialog>
  );
}

/**
 * strata-scraper's /pipeline-runs/:id meant a *scrape* run; here that page is
 * an analysis run and scrape runs are collection runs. When the id in the
 * URL also names a collection run the user can see (a legacy bookmark, or two
 * runs that happen to share an id), say so and link to it instead of letting
 * the analysis page - or its "not found" - stand alone.
 */
function SameIdCollectionRunNote({ runId }) {
  const { t } = useTranslation('analysis');
  const { hasPermission } = useAuth();
  const canSeeCollection = hasPermission('collection.view');
  const [found, setFound] = useState({ runId: null, match: null });

  useEffect(() => {
    if (!canSeeCollection || !runId) return undefined;
    let cancelled = false;
    lookupRun(runId)
      .then((body) => {
        if (cancelled) return;
        const match = (body.matches || []).find((m) => m.kind === 'collection') || null;
        setFound({ runId, match });
      })
      .catch(() => { if (!cancelled) setFound({ runId, match: null }); });
    return () => { cancelled = true; };
  }, [canSeeCollection, runId]);

  if (!canSeeCollection || found.runId !== runId || !found.match) return null;
  return (
    <div className="inline-alert" role="note" style={{ marginBottom: 14 }}>
      {t('unifiedRuns.sameIdCollection')}{' '}
      <Link to={found.match.detail_path}>{t('unifiedRuns.lookup.open.collection')}</Link>
    </div>
  );
}

export default function PipelineRunDetailPage({ projects = [] }) {
  const { t, i18n } = useTranslation(['analysis', 'common']);
  const { t: tErrors } = useTranslation('errors');
  const { hasPermission } = useAuth();
  const canReview = hasPermission('projects.update');
  const locale = i18n.language;
  const { runId } = useParams();
  const [run, setRun] = useState(null);
  const [documents, setDocuments] = useState([]);
  const [screenings, setScreenings] = useState([]);
  const [collection, setCollection] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [expandedDocuments, setExpandedDocuments] = useState(() => new Set());
  const [relevanceExpanded, setRelevanceExpanded] = useState(true);
  const [overrideDraft, setOverrideDraft] = useState(null);
  const [overrideSaving, setOverrideSaving] = useState(false);
  const [overrideMessage, setOverrideMessage] = useState('');
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState('');

  const projectsById = useMemo(() => {
    const map = new Map();
    projects.forEach((project) => map.set(Number(project.id), project));
    return map;
  }, [projects]);

  useEffect(() => {
    if (!runId) return undefined;

    let cancelled = false;
    let intervalId = null;

    const load = ({ showLoading = false } = {}) => {
      if (showLoading) {
        setLoading(true);
        setError('');
      }
      return getPipelineRun(runId)
        .then((data) => {
          if (cancelled) return null;
          setRun(data?.run || null);
          setDocuments(Array.isArray(data?.documents) ? data.documents : []);
          setScreenings(Array.isArray(data?.screenings) ? data.screenings : []);
          setCollection(data?.collection || null);
          return data?.run || null;
        })
        .catch((err) => {
          if (!cancelled) setError(err?.code ? translateApiError(tErrors, err) : (err?.message || t('runDetail.loadFailed')));
          return null;
        })
        .finally(() => {
          if (!cancelled && showLoading) setLoading(false);
        });
    };

    load({ showLoading: true }).then((loadedRun) => {
      if (cancelled) return;
      const status = (loadedRun?.status || '').toLowerCase();
      if (status !== 'queued' && status !== 'running') return;
      // Per-document rows fill in live while the run is active (the pipeline
      // writes them per article) - poll until the run reaches a terminal
      // status instead of leaving this static.
      intervalId = setInterval(() => {
        load().then((polledRun) => {
          const polledStatus = (polledRun?.status || '').toLowerCase();
          if (polledRun && polledStatus !== 'queued' && polledStatus !== 'running' && intervalId) {
            clearInterval(intervalId);
            intervalId = null;
          }
        });
      }, 3000);
    });

    return () => {
      cancelled = true;
      if (intervalId) clearInterval(intervalId);
    };
  }, [runId, t, tErrors]);

  const toggleDocument = (key) => {
    setExpandedDocuments((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const total = run ? stageDuration(run.started_at, run.finished_at) : null;
  const projectName = projectNameForRun(run, projectsById, t);

  const handleStopRun = async () => {
    if (!run) return;
    setStopping(true);
    setStopError('');
    try {
      await stopPipelineRun(run.id);
      const data = await getPipelineRun(runId);
      setRun(data?.run || null);
      setDocuments(Array.isArray(data?.documents) ? data.documents : []);
      setScreenings(Array.isArray(data?.screenings) ? data.screenings : []);
      setCollection(data?.collection || null);
    } catch (err) {
      setStopError(err?.code ? translateApiError(tErrors, err) : (err?.message || t('runsList.stopRunFailed')));
    } finally {
      setStopping(false);
    }
  };

  const saveOverride = async () => {
    if (!overrideDraft || !overrideDraft.reason.trim()) return;
    setOverrideSaving(true);
    setOverrideMessage('');
    try {
      await setArticleRelevanceOverride(run.project_id, overrideDraft.articleId, {
        decision: overrideDraft.decision,
        reason: overrideDraft.reason.trim(),
      });
      setOverrideMessage(overrideDraft.decision === 'include' ? t('runDetail.relevance.savedInclude') : t('runDetail.relevance.savedExclude'));
      setOverrideDraft(null);
    } catch (err) {
      setOverrideMessage(err?.code ? translateApiError(tErrors, err) : (err?.message || t('runDetail.relevance.saveFailed')));
    } finally {
      setOverrideSaving(false);
    }
  };

  return (
    <div className="admin-page-shell">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker">
            <Database size={14} /> {t('runDetail.kicker')}
          </div>
          <h1 className="admin-page-title">{t('runDetail.title')}</h1>
          {projectName ? <p className="admin-page-subtitle" dir="auto">{projectName}</p> : null}
        </div>
        <div className="admin-page-toolbar">
          <Link to="/pipeline-runs" className="btn-secondary" style={{ textDecoration: 'none' }}>
            <ArrowLeft size={16} className="rtl-mirror" /> {t('runDetail.backLink')}
          </Link>
        </div>
      </div>

      <SameIdCollectionRunNote runId={runId} />
      {loading ? (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--text-light)', padding: '24px 0' }}>
          <Loader2 size={18} className="spin" /> {t('runDetail.loading')}
        </div>
      ) : error ? (
        <div className="glass-card" style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--negative)', borderInlineStart: '4px solid var(--negative)' }} dir="auto">
          <AlertTriangle size={18} /> {error}
        </div>
      ) : !run ? null : (
        <>
          {stopError ? (
            <div className="glass-card" style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--negative)', borderInlineStart: '4px solid var(--negative)', marginBottom: 18 }} dir="auto">
              <AlertTriangle size={18} /> {stopError}
            </div>
          ) : null}

          <div className="admin-stats-grid">
            {buildTotalStats(t).map(({ key, label, Icon, tint, color }) => (
              <div className="admin-stat-card" key={key}>
                <div className="admin-stat-icon" style={{ background: tint, color }}>
                  <Icon size={18} />
                </div>
                <div>
                  <span>{label}</span>
                  <strong>{formatNumber(run[key] || 0, locale)}</strong>
                </div>
              </div>
            ))}
            {ACTIVE_STATUSES.includes(run.status) ? (
              <div
                className="admin-stat-card"
                style={{ border: '1px solid rgba(255, 71, 87, 0.28)', background: 'rgba(255, 71, 87, 0.05)' }}
              >
                <div className="admin-stat-icon" style={{ background: 'rgba(255, 71, 87, 0.14)', color: 'var(--negative)' }}>
                  <Ban size={18} />
                </div>
                <div style={{ flex: 1 }}>
                  <span>{t('runDetail.stopRun')}</span>
                  <button
                    type="button"
                    className="btn-danger"
                    disabled={stopping}
                    onClick={handleStopRun}
                    style={{ width: '100%', padding: '7px 14px', fontSize: '0.8rem', marginTop: 2 }}
                  >
                    {stopping ? <Loader2 size={14} className="spin" /> : <Ban size={14} />}
                    {stopping ? t('runsList.stopping') : t('runsList.stop')}
                  </button>
                </div>
              </div>
            ) : (
              <div className="admin-stat-card">
                <div className="admin-stat-icon" style={{ background: `${stageColor(run.status)}1f`, color: stageColor(run.status) }}>
                  {(() => {
                    const StatusIcon = statusIcon(run.status);
                    return <StatusIcon size={18} />;
                  })()}
                </div>
                <div>
                  <span>{t('runDetail.summary.status')}</span>
                  <strong style={{ fontSize: '1rem' }}>{runStatusLabel(t, run.status)}</strong>
                </div>
              </div>
            )}
          </div>

          <div className="glass-card" style={{ marginBottom: 18 }}>
            <div className="run-detail-summary-grid">
              <SummaryField label={t('runDetail.summary.project')}><span dir="auto">{projectName}</span></SummaryField>
              <SummaryField label={t('runDetail.summary.status')}>
                <StatusBadge status={run.status} />
              </SummaryField>
              <SummaryField label={t('runDetail.summary.currentStage')}>{prettyStage(t, run.stage)}</SummaryField>
              <SummaryField label={t('runDetail.summary.dashboardDataset')}>
                {run.analytics_eligible
                  ? t('runDetail.summary.savedResults', { count: run.analysis_result_count })
                  : t('runDetail.summary.notUsedForAnalytics')}
              </SummaryField>
              <SummaryField label={t('runDetail.summary.startedAt')}>{formatDateTime(run.started_at, locale)}</SummaryField>
              <SummaryField label={t('runDetail.summary.finishedAt')}>{formatDateTime(run.finished_at, locale)}</SummaryField>
              <SummaryField label={t('runDetail.summary.totalDuration')}>
                {total.text}
                {total.inProgress ? t('runDetail.inProgressSuffix') : ''}
              </SummaryField>
            </div>

            {/* Message/error text can run long (a full sentence, or a
                provider error's raw detail) - kept in their own full-width
                containers below the small-field grid instead of as cells in
                it, so one long value can't stretch or misalign the rest. */}
            {run.message ? (
              <div className="run-detail-message-box">
                <div className="run-detail-box-label">{t('runDetail.messageLabel')}</div>
                <div className="run-detail-message-text" dir="auto">{formatStoredMessage(tErrors, run.message, { language: i18n.language })}</div>
              </div>
            ) : null}

            {run.error ? (
              <div className="run-detail-error-box">
                <div className="run-detail-box-label">
                  <AlertTriangle size={13} /> {t('common:status.error')}
                </div>
                <pre className="run-detail-error-text" dir="auto">{formatStoredMessage(tErrors, run.error, { language: i18n.language })}</pre>
              </div>
            ) : null}
          </div>

          <div className="glass-card" style={{ marginBottom: 18 }}>
            <h3 className="run-detail-section-title">{t('runDetail.timingTitle')}</h3>
            {!run.has_detail ? (
              <div className="run-detail-fallback">
                {t('runDetail.timingFallback')}
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {collection?.run ? (
                  <div
                    style={{
                      display: 'flex', justifyContent: 'space-between', alignItems: 'center',
                      padding: '10px 14px', borderRadius: 12, background: 'rgb(var(--ink-rgb) / 0.03)',
                    }}
                  >
                    <span style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.85rem', fontWeight: 600 }}>
                      <Rss size={15} style={{ color: 'var(--primary-color)' }} /> {t('runDetail.stageRows.collecting')}
                    </span>
                    <span style={{ fontSize: '0.85rem', color: 'var(--text-light)' }}>
                      {stageDuration(collection.run.started_at, collection.run.finished_at).text}
                    </span>
                  </div>
                ) : null}
                {buildStageRows(t).map(({ key, label, startField, endField, Icon }) => {
                  const duration = stageDuration(run[startField], run[endField]);
                  return (
                    <div
                      key={key}
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        padding: '10px 14px',
                        borderRadius: 12,
                        background: 'rgb(var(--ink-rgb) / 0.03)',
                      }}
                    >
                      <span style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.85rem', fontWeight: 600 }}>
                        <Icon size={15} style={{ color: 'var(--primary-color)' }} /> {label}
                      </span>
                      <span style={{ fontSize: '0.85rem', color: 'var(--text-light)', fontWeight: duration.inProgress ? 700 : 400 }}>
                        {duration.text}
                        {duration.inProgress ? t('runDetail.inProgressSuffix') : ''}
                      </span>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {collection?.run ? (
            <div className="glass-card" style={{ marginBottom: 18 }}>
              <h3 className="run-detail-section-title">{t('runDetail.collection.title')}</h3>
              <p className="runs-ledger-message">
                {t('runDetail.collection.summary', {
                  created: collection.run.articles_new || 0, existing: collection.run.articles_existing || 0,
                  failed: collection.run.sources_failed || 0,
                })}
              </p>
              {Array.isArray(collection.sources) && collection.sources.length ? (
                <div className="table-scroll">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>{t('runDetail.collection.source')}</th>
                        <th>{t('runDetail.collection.status')}</th>
                        <th>{t('runDetail.collection.new')}</th>
                        <th>{t('runDetail.collection.existing')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {collection.sources.map((source) => (
                        <tr key={source.source_key}>
                          <td dir="auto">{source.source_name || source.source_key}</td>
                          <td title={source.error || source.fetch_note || ''}>{t(`unifiedRuns.status.${source.status}`, { defaultValue: source.status })}</td>
                          <td>{source.articles_new ?? 0}</td>
                          <td>{source.articles_existing ?? 0}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : null}
            </div>
          ) : null}

          {run.articles_screened > 0 || screenings.length > 0 ? (
            <div className="glass-card" style={{ marginBottom: 18 }}>
              <button
                type="button"
                className="run-detail-relevance-header run-detail-collapsible-trigger"
                onClick={() => setRelevanceExpanded((prev) => !prev)}
                aria-expanded={relevanceExpanded}
              >
                <div>
                  <h3 className="run-detail-section-title">
                    {relevanceExpanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                    {t('runDetail.relevance.title')}
                  </h3>
                  <p className="run-detail-relevance-copy">
                    {t('runDetail.relevance.description')}
                    {run.screening_mode === 'observe' ? t('runDetail.relevance.observeNote') : ''}
                  </p>
                </div>
                <span className="run-detail-mode-badge"><ShieldCheck size={14} /> {run.screening_mode || 'off'}</span>
              </button>

              {relevanceExpanded ? (
                <>
                  <div className="run-detail-relevance-stats">
                    <SummaryField label={t('runDetail.relevance.screened')}>{formatNumber(run.articles_screened || 0, locale)}</SummaryField>
                    <SummaryField label={t('runDetail.relevance.included')}>{formatNumber(run.articles_included || 0, locale)}</SummaryField>
                    <SummaryField label={t('runDetail.relevance.excluded')}>{formatNumber(run.articles_excluded || 0, locale)}</SummaryField>
                    <SummaryField label={t('runDetail.relevance.needsReview')}>{formatNumber(run.articles_needs_review || 0, locale)}</SummaryField>
                  </div>

                  {overrideMessage ? <div className="run-detail-override-message" dir="auto">{overrideMessage}</div> : null}
                  {screenings.length ? (
                    <div className="table-scroll run-detail-screening-scroll">
                      <table className="run-detail-source-table run-detail-screening-table">
                        <thead>
                          <tr>
                            <th>{t('runDetail.relevance.columns.article')}</th>
                            <th>{t('runDetail.relevance.columns.decision')}</th>
                            <th>{t('runDetail.relevance.columns.similarity')}</th>
                            <th>{t('runDetail.relevance.columns.method')}</th>
                            <th>{t('runDetail.relevance.columns.reason')}</th>
                            {canReview ? <th>{t('runDetail.relevance.columns.override')}</th> : null}
                          </tr>
                        </thead>
                        <tbody>
                          {screenings.map((item) => (
                            <tr key={item.article_id}>
                              <td dir="auto"><strong>{item.title || t('shared.articleFallback', { id: item.article_id })}</strong><small>{item.source || ''}</small></td>
                              <td><span className={`run-detail-decision run-detail-decision-${item.decision}`}>{t(`runDetail.relevance.decisions.${item.decision}`, item.decision.replace('_', ' '))}</span></td>
                              <td>{item.similarity_score == null ? '—' : Number(item.similarity_score).toFixed(3)}</td>
                              <td>{item.decision_source || '—'}</td>
                              <td dir="auto">{item.explanation || '—'}</td>
                              {canReview ? (
                                <td>
                                  <div className="run-detail-override-actions">
                                    <button type="button" className="btn-secondary" onClick={() => setOverrideDraft({ articleId: item.article_id, title: item.title, decision: 'include', reason: '' })}>{t('runDetail.relevance.include')}</button>
                                    <button type="button" className="btn-secondary" onClick={() => setOverrideDraft({ articleId: item.article_id, title: item.title, decision: 'exclude', reason: '' })}>{t('runDetail.relevance.exclude')}</button>
                                  </div>
                                </td>
                              ) : null}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : <div className="run-detail-fallback">{t('runDetail.relevance.fallback')}</div>}
                </>
              ) : null}
            </div>
          ) : null}

          <div className="glass-card">
            <h3 className="run-detail-section-title">{t('runDetail.documentBreakdownTitle')}</h3>
            {!run.has_detail ? (
              <div className="run-detail-fallback">
                {t('runDetail.documentBreakdownFallback')}
              </div>
            ) : documents.length === 0 ? (
              <div className="run-detail-fallback">{t('runDetail.noDocumentData')}</div>
            ) : (
              <div className="table-scroll">
                <table className="run-detail-source-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.82rem' }}>
                  <thead>
                    <tr style={{ textAlign: 'left', background: 'var(--glass-bg)' }}>
                      <th style={{ padding: '8px 10px', width: 28 }} />
                      <th style={{ padding: '8px 10px' }}>{t('runDetail.columns.document')}</th>
                      <th style={{ padding: '8px 10px' }}>{t('runDetail.columns.status')}</th>
                      {buildDocumentColumns(t).map((col) => (
                        <th key={col.key} style={{ padding: '8px 10px', textAlign: 'right' }}>
                          {col.label}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {documents.map((row) => {
                      const key = row.document;
                      const isExpanded = expandedDocuments.has(key);
                      const badge = documentStatusBadge(t, row);
                      const hasDetails = Boolean(row.note);
                      return (
                        <Fragment key={key}>
                          <tr style={{ borderTop: '1px solid rgb(var(--ink-rgb) / 0.06)' }}>
                            <td style={{ padding: '8px 10px' }}>
                              {hasDetails ? (
                                <button
                                  type="button"
                                  onClick={() => toggleDocument(key)}
                                  aria-label={isExpanded ? t('runDetail.collapseDetails') : t('runDetail.expandDetails')}
                                  style={{
                                    background: 'none',
                                    border: 'none',
                                    cursor: 'pointer',
                                    padding: 0,
                                    display: 'flex',
                                    alignItems: 'center',
                                    color: 'var(--text-light)',
                                  }}
                                >
                                  {isExpanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                                </button>
                              ) : null}
                            </td>
                            <td style={{ padding: '8px 10px', wordBreak: 'break-word', maxWidth: 280 }}>
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 600 }} dir="auto">
                                <FileText size={13} style={{ flexShrink: 0, color: 'var(--text-light)' }} />
                                {row.document}
                              </span>
                            </td>
                            <td style={{ padding: '8px 10px' }}>
                              <span
                                style={{
                                  display: 'inline-flex',
                                  alignItems: 'center',
                                  gap: 4,
                                  padding: '3px 9px',
                                  borderRadius: 999,
                                  background: badge.tint,
                                  color: badge.color,
                                  fontWeight: 600,
                                  fontSize: '0.75rem',
                                  whiteSpace: 'nowrap',
                                }}
                              >
                                <badge.Icon size={13} /> {badge.label}
                              </span>
                            </td>
                            {buildDocumentColumns(t).map((col) => (
                              <td key={col.key} style={{ padding: '8px 10px', textAlign: 'right' }}>
                                {row[col.key] ?? 0}
                              </td>
                            ))}
                          </tr>
                          {isExpanded && hasDetails ? (
                            <tr style={{ background: 'rgb(var(--ink-rgb) / 0.02)' }}>
                              <td />
                              <td colSpan={buildDocumentColumns(t).length + 2} style={{ padding: '8px 10px 12px', fontSize: '0.8rem', color: 'var(--text-dark)' }} dir="auto">
                                {formatStoredMessage(tErrors, row.note, { language: i18n.language })}
                              </td>
                            </tr>
                          ) : null}
                        </Fragment>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {overrideDraft ? (
            <RelevanceOverrideDialog
              draft={overrideDraft}
              saving={overrideSaving}
              onReasonChange={(reason) => setOverrideDraft((draft) => ({ ...draft, reason }))}
              onCancel={() => setOverrideDraft(null)}
              onSave={saveOverride}
            />
          ) : null}
        </>
      )}
    </div>
  );
}
