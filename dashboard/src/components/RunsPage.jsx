import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Database, RefreshCw, Rss } from 'lucide-react';
import { listRuns, stopRun } from '../api/runsApi.js';
import { useAuth } from '../auth/useAuth.js';
import { translateApiError } from '../lib/apiError.js';
import { formatDateTime, formatNumber } from '../lib/i18nFormat.js';
import { formatStoredMessage } from '../lib/storedMessage.js';

const POLL_INTERVAL_MS = 5000;
const KINDS = ['analysis', 'collection'];
const ACTIVE = new Set(['queued', 'running']);

/** One line of counts, worded for the run's own kind. */
function countsLine(t, run, locale) {
  const n = (value) => formatNumber(Number(value) || 0, locale);
  const c = run.counts || {};
  if (run.kind === 'collection') {
    return t('unifiedRuns.counts.collection', {
      sources: n(c.sources), failed: n(c.sources_failed), created: n(c.articles_new), linked: n(c.articles_linked),
    });
  }
  return t('unifiedRuns.counts.analysis', { selected: n(c.selected), analyzed: n(c.analyzed), failed: n(c.failed) });
}

export function RunKindBadge({ kind }) {
  const { t } = useTranslation('analysis');
  const Icon = kind === 'collection' ? Rss : Database;
  return (
    <span className={`panel-chip run-kind run-kind-${kind}`}>
      <Icon size={12} aria-hidden="true" /> {t(`unifiedRuns.kinds.${kind}`)}
    </span>
  );
}

/**
 * Every run the user may see, analysis and collection together (phase 06).
 * Each row says which kind it is and opens that kind's own detail page, so a
 * collection run and an analysis run that share an id never open each
 * other. Starting runs stays where it was: Analysis Runs for analysis, the
 * Collection page for collection.
 */
export default function RunsPage({ projects = [] }) {
  const { t, i18n } = useTranslation(['analysis', 'common']);
  const { t: tErrors } = useTranslation('errors');
  const { hasPermission } = useAuth();
  const locale = i18n.language;
  const [searchParams, setSearchParams] = useSearchParams();
  const kind = KINDS.includes(searchParams.get('kind')) ? searchParams.get('kind') : '';
  const projectId = searchParams.get('project_id') || '';
  const [data, setData] = useState({ runs: [], kinds: [] });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [stopping, setStopping] = useState(null);

  const projectsById = useMemo(() => new Map(projects.map((p) => [Number(p.id), p])), [projects]);

  // Bumped to refetch: the Refresh button, the poll while a run is active,
  // and after a stop.
  const [reloadToken, setReloadToken] = useState(0);
  const reload = () => setReloadToken((n) => n + 1);

  useEffect(() => {
    let cancelled = false;
    listRuns({ projectId: projectId || undefined, kind: kind || undefined })
      .then((body) => {
        if (cancelled) return;
        setData({ runs: Array.isArray(body.runs) ? body.runs : [], kinds: body.kinds || [] });
        setError('');
      })
      .catch((err) => {
        if (!cancelled) setError(err?.code ? translateApiError(tErrors, err) : (err?.message || t('unifiedRuns.loadFailed')));
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [projectId, kind, reloadToken, t, tErrors]);

  const anyActive = data.runs.some((run) => ACTIVE.has(run.status));
  useEffect(() => {
    if (!anyActive) return undefined;
    const timer = setInterval(reload, POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [anyActive]);

  const setParam = (key, value) => {
    const next = new URLSearchParams(searchParams);
    if (value) next.set(key, value); else next.delete(key);
    setSearchParams(next, { replace: true });
  };

  const handleStop = async (run) => {
    setStopping(`${run.kind}:${run.id}`);
    try {
      await stopRun(run);
      reload();
    } catch (err) {
      setError(err?.code ? translateApiError(tErrors, err) : (err?.message || t('unifiedRuns.stopFailed')));
    } finally {
      setStopping(null);
    }
  };

  const projectName = (run) => {
    const project = projectsById.get(Number(run.project_id));
    return project?.display_name || project?.name || run.project_name
      || (run.project_id != null ? t('shared.projectFallback', { id: run.project_id }) : t('shared.projectUnassigned'));
  };

  return (
    <div className="admin-page-shell">
      <div className="admin-page-header">
        <div>
          <h1 className="admin-page-title">{t('unifiedRuns.title')}</h1>
          <p className="admin-page-subtitle">{t('unifiedRuns.subtitle')}</p>
        </div>
        <div className="admin-page-toolbar">
          <button type="button" className="btn-secondary" onClick={reload} disabled={loading}>
            <RefreshCw size={16} aria-hidden="true" /> {t('common:actions.refresh')}
          </button>
          {hasPermission('pipeline.view') ? (
            <Link to="/pipeline-runs" className="btn-secondary btn-ghost">{t('unifiedRuns.startAnalysis')}</Link>
          ) : null}
          {hasPermission('collection.view') ? (
            <Link to="/collection" className="btn-secondary btn-ghost">{t('unifiedRuns.startCollection')}</Link>
          ) : null}
        </div>
      </div>

      {error ? <div className="inline-alert inline-alert-error" role="alert" dir="auto">{error}</div> : null}

      <section className="glass-card runs-ledger" aria-busy={loading}>
        <div className="runs-ledger-toolbar">
          <select
            className="filter-select"
            value={kind}
            onChange={(e) => setParam('kind', e.target.value)}
            aria-label={t('unifiedRuns.kindFilter')}
          >
            <option value="">{t('unifiedRuns.allKinds')}</option>
            {KINDS.filter((k) => data.kinds.length === 0 || data.kinds.includes(k)).map((k) => (
              <option key={k} value={k}>{t(`unifiedRuns.kinds.${k}`)}</option>
            ))}
          </select>
          <select
            className="filter-select"
            value={projectId}
            onChange={(e) => setParam('project_id', e.target.value)}
            aria-label={t('unifiedRuns.projectFilter')}
          >
            <option value="">{t('unifiedRuns.allProjects')}</option>
            {projects.map((p) => (
              <option key={p.id} value={String(p.id)}>{p.display_name || p.name}</option>
            ))}
          </select>
        </div>

        {!loading && data.runs.length === 0 ? (
          <div className="admin-empty-state">
            <strong>{t('unifiedRuns.empty')}</strong>
          </div>
        ) : (
          <ol className="runs-ledger-list">
            {data.runs.map((run) => {
              const key = `${run.kind}:${run.id}`;
              return (
                <li key={key} className="runs-ledger-row" data-kind={run.kind}>
                  <span className={`run-status run-status-${run.status}`}>
                    <span className="run-status-dot" aria-hidden="true" />
                    {t(`unifiedRuns.status.${run.status}`, { defaultValue: run.status })}
                  </span>
                  <div className="runs-ledger-main">
                    <div className="runs-ledger-title">
                      <RunKindBadge kind={run.kind} />
                      <Link to={run.detail_path} dir="auto">{projectName(run)}</Link>
                      {run.pipeline === 'competitor-analysis' ? (
                        <span className="panel-chip">{t('runsList.competitorAnalysisChip')}</span>
                      ) : null}
                      {run.kind === 'collection' && run.trigger === 'schedule' ? (
                        <span className="panel-chip muted">{t('unifiedRuns.scheduled')}</span>
                      ) : null}
                    </div>
                    <p className="runs-ledger-message" dir="auto">
                      {formatStoredMessage(tErrors, run.message, { language: locale }) || t('runsList.noMessage')}
                    </p>
                    <p className="runs-ledger-message">{countsLine(t, run, locale)}</p>
                  </div>
                  <div className="runs-ledger-time">
                    {run.created_at ? <span>{t('runsList.createdAt', { datetime: formatDateTime(run.created_at, locale) })}</span> : null}
                    {run.finished_at ? <span>{t('runsList.finishedAt', { datetime: formatDateTime(run.finished_at, locale) })}</span> : null}
                    <span className="run-id" dir="ltr" title={run.id}>{t('unifiedRuns.runId', { id: String(run.id).slice(0, 12) })}</span>
                  </div>
                  <div className="runs-ledger-actions">
                    <Link to={run.detail_path} className="btn-secondary">{t('common:actions.view')}</Link>
                    {run.can_stop ? (
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => handleStop(run)}
                        disabled={stopping === key}
                        aria-label={t('unifiedRuns.stopAria', { kind: t(`unifiedRuns.kinds.${run.kind}`), project: projectName(run) })}
                      >
                        {stopping === key ? t('runsList.stopping') : t('runsList.stop')}
                      </button>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ol>
        )}
      </section>
    </div>
  );
}
