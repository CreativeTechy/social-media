import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Rss } from 'lucide-react';
import { getCollectionHealth } from '../../api/collectionApi.js';
import { listRuns } from '../../api/runsApi.js';
import { listArticles } from '../../api/articlesApi.js';
import { useAuth } from '../../auth/useAuth.js';
import { formatDateTime, formatNumber } from '../../lib/i18nFormat.js';
import CollectionStatusBadge from './CollectionStatusBadge.jsx';

/**
 * strata-scraper's dashboard summary (its /api/dashboard/summary counts), as
 * one panel on the analysis dashboard: is online collection on, the
 * project's latest collection run, and how many of its articles were
 * collected rather than uploaded. Hidden for a user without collection.view,
 * and in a document-only deployment (collection off, never run here), so
 * the offline default shows no online feature at all.
 */
export default function DashboardCollectionPanel({ projectId }) {
  const { t, i18n } = useTranslation('dashboard');
  const { hasPermission } = useAuth();
  const canView = hasPermission('collection.view');
  const [state, setState] = useState({ projectId: null, health: null, lastRun: null, collected: null });

  useEffect(() => {
    if (!canView || projectId == null) return undefined;
    let cancelled = false;
    Promise.all([
      getCollectionHealth().catch(() => null),
      listRuns({ projectId, kind: 'collection', limit: 1 }).then((b) => b.runs?.[0] || null).catch(() => null),
      listArticles({ project_id: projectId, origin: 'collected', limit: 1 }).then((b) => Number(b?.total) || 0).catch(() => null),
    ]).then(([health, lastRun, collected]) => {
      if (!cancelled) setState({ projectId, health, lastRun, collected });
    });
    return () => { cancelled = true; };
  }, [canView, projectId]);

  if (!canView || state.projectId !== projectId) return null;
  const enabled = Boolean(state.health?.collection_enabled);
  if (!enabled && !state.lastRun) return null;
  const locale = i18n.language;
  const run = state.lastRun;

  return (
    <section className="glass-card dashboard-collection-panel" aria-labelledby="dashboard-collection-title" style={{ padding: 16, marginBottom: 16 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <Rss size={18} aria-hidden="true" />
        <h2 id="dashboard-collection-title" style={{ margin: 0, fontSize: '1rem' }}>{t('collectionPanel.title')}</h2>
        <span className="panel-chip">{t(`collectionPanel.health.${state.health?.status || 'unknown'}`, { defaultValue: state.health?.status || '' })}</span>
      </div>
      <div style={{ display: 'flex', gap: 24, flexWrap: 'wrap', marginTop: 10 }}>
        <div>
          <div className="subtitle">{t('collectionPanel.lastRun')}</div>
          {run ? (
            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <CollectionStatusBadge status={run.status} />
              <Link to={run.detail_path}>{formatDateTime(run.created_at, locale)}</Link>
            </div>
          ) : <div>{t('collectionPanel.noRuns')}</div>}
        </div>
        <div>
          <div className="subtitle">{t('collectionPanel.collectedArticles')}</div>
          {state.collected != null ? (
            <Link to={`/articles?project_id=${projectId}&origin=collected`}>{formatNumber(state.collected, locale)}</Link>
          ) : '—'}
        </div>
        <div style={{ marginInlineStart: 'auto', display: 'flex', gap: 8, alignItems: 'end' }}>
          <Link to="/collection" className="btn-secondary">{t('collectionPanel.open')}</Link>
          <Link to={`/runs?project_id=${projectId}`} className="btn-secondary btn-ghost">{t('collectionPanel.allRuns')}</Link>
        </div>
      </div>
    </section>
  );
}
