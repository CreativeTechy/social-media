import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../auth/useAuth.js';
import {
  ACTIVE_COLLECTION_STATUSES,
  createSource,
  linkProjectSource,
  listCollectionRuns,
  listProjectCollectionSources,
  startCollectionRun,
  unlinkProjectSource,
} from '../api/collectionApi.js';
import { formatDateTime, formatNumber } from '../lib/i18nFormat.js';
import CollectionStatusBadge from './collection/CollectionStatusBadge.jsx';
import CollectionHealthBanner from './collection/CollectionHealthBanner.jsx';
import CollectionScheduleCard from './collection/CollectionScheduleCard.jsx';
import DefaultSourcesAction from './collection/DefaultSourcesAction.jsx';
import ProjectDiscoveryPanel from './collection/ProjectDiscoveryPanel.jsx';
import '../styles/Collection.css';

const POLL_MS = 4000;

function resolveProjectId(searchParams, projectId, projects) {
  const fromUrl = Number(searchParams.get('project_id'));
  if (Number.isFinite(fromUrl) && fromUrl > 0) return fromUrl;
  const fromProp = Number(projectId?.id ?? projectId);
  if (Number.isFinite(fromProp) && fromProp > 0) return fromProp;
  return projects[0]?.id ?? null;
}

/**
 * Online collection for one project: its feeds, a "Collect now" button and
 * the run history. Collection only gathers articles; analysis still starts
 * explicitly from Analysis Runs.
 */
export default function CollectionPage({ projectId = null, projects = [] }) {
  const { t, i18n } = useTranslation('collection');
  const locale = i18n.language;
  const { hasPermission } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedId = resolveProjectId(searchParams, projectId, projects);
  const [sources, setSources] = useState([]);
  const [runs, setRuns] = useState([]);
  const [feedUrl, setFeedUrl] = useState('');
  const [feedName, setFeedName] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [withNewsCollector, setWithNewsCollector] = useState(false);
  const [loadedFor, setLoadedFor] = useState(null);
  const loaded = loadedFor === selectedId;

  const canEditSources = hasPermission('sources.create') && hasPermission('sources.update');
  const canRun = hasPermission('collection.run');

  const fetchState = useCallback(
    () => Promise.all([
      listProjectCollectionSources(selectedId),
      listCollectionRuns({ projectId: selectedId }),
    ]),
    [selectedId],
  );

  const apply = useCallback(([nextSources, nextRuns]) => {
    setSources(nextSources);
    setRuns(nextRuns);
    setLoadedFor(selectedId);
    setError('');
  }, [selectedId]);

  const load = useCallback(
    () => fetchState().then(apply).catch((err) => setError(err.message || t('errors.load'))),
    [fetchState, apply, t],
  );

  useEffect(() => {
    if (!selectedId) return undefined;
    let cancelled = false;
    fetchState()
      .then((result) => { if (!cancelled) apply(result); })
      .catch((err) => { if (!cancelled) setError(err.message || t('errors.load')); });
    return () => { cancelled = true; };
  }, [selectedId, fetchState, apply, t]);

  const hasActiveRun = useMemo(() => runs.some((run) => ACTIVE_COLLECTION_STATUSES.has(run.status)), [runs]);

  useEffect(() => {
    if (!hasActiveRun) return undefined;
    const timer = window.setInterval(load, POLL_MS);
    return () => window.clearInterval(timer);
  }, [hasActiveRun, load]);

  const addFeed = async (event) => {
    event.preventDefault();
    if (!feedUrl.trim()) return;
    setBusy(true);
    setError('');
    try {
      const source = await createSource({ url: feedUrl.trim(), name: feedName.trim() || null, source_type: 'rss' });
      setSources(await linkProjectSource(selectedId, source.id));
      setFeedUrl('');
      setFeedName('');
    } catch (err) {
      setError(err.status === 409 ? t('errors.duplicateFeed') : err.message || t('errors.addFeed'));
    } finally {
      setBusy(false);
    }
  };

  const removeFeed = async (sourceId) => {
    setBusy(true);
    try {
      setSources(await unlinkProjectSource(selectedId, sourceId));
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const collect = async () => {
    setBusy(true);
    setError('');
    try {
      await startCollectionRun(selectedId, { options: { news_collector: withNewsCollector } });
      await load();
    } catch (err) {
      setError(err.detail === 'collection_disabled' ? t('errors.disabled') : err.message || t('errors.start'));
    } finally {
      setBusy(false);
    }
  };

  if (!projects.length) {
    return <section className="collection-page"><p className="collection-empty">{t('noProjects')}</p></section>;
  }

  return (
    <section className="collection-page" aria-labelledby="collection-title">
      <header className="collection-header">
        <div>
          <h1 id="collection-title">{t('title')}</h1>
          <p className="collection-subtitle">{t('subtitle')}</p>
          {hasPermission('sources.view') && (
            <p className="collection-breadcrumb"><Link to="/collection/sources">{t('collectionSources:manage')}</Link></p>
          )}
        </div>
        <label className="collection-project">
          <span>{t('project')}</span>
          <select
            value={selectedId ?? ''}
            onChange={(e) => setSearchParams({ project_id: e.target.value })}
            aria-label={t('project')}
          >
            {projects.map((project) => (
              <option key={project.id} value={project.id}>{project.name}</option>
            ))}
          </select>
        </label>
      </header>

      <CollectionHealthBanner />

      {error && <p className="collection-error" role="alert">{error}</p>}

      <div className="collection-grid">
        <section className="collection-card" aria-labelledby="collection-feeds">
          <h2 id="collection-feeds">{t('feeds.title')}</h2>
          {loaded && !sources.length && <p className="collection-empty">{t('feeds.empty')}</p>}
          <ul className="collection-feed-list">
            {sources.map((source) => (
              <li key={source.id}>
                <div>
                  <strong>{source.name || source.url}</strong>
                  <span className="collection-muted" dir="ltr">{source.url}</span>
                </div>
                {canEditSources && (
                  <button type="button" className="collection-link-button" onClick={() => removeFeed(source.id)} disabled={busy}>
                    {t('feeds.unlink')}
                  </button>
                )}
              </li>
            ))}
          </ul>
          {canEditSources && (
            <form className="collection-feed-form" onSubmit={addFeed}>
              <label>
                <span>{t('feeds.url')}</span>
                <input type="url" dir="ltr" required value={feedUrl} onChange={(e) => setFeedUrl(e.target.value)} placeholder="https://example.com/feed.xml" />
              </label>
              <label>
                <span>{t('feeds.name')}</span>
                <input type="text" value={feedName} onChange={(e) => setFeedName(e.target.value)} />
              </label>
              <button type="submit" disabled={busy}>{t('feeds.add')}</button>
            </form>
          )}
          {canEditSources && selectedId && <DefaultSourcesAction projectId={selectedId} onApplied={setSources} />}
        </section>

        <section className="collection-card" aria-labelledby="collection-runs">
          <div className="collection-card-head">
            <h2 id="collection-runs">{t('runs.title')}</h2>
            {canRun && (
              <div className="collection-run-actions">
                <label className="collection-inline">
                  <input
                    type="checkbox"
                    checked={withNewsCollector}
                    onChange={(e) => setWithNewsCollector(e.target.checked)}
                  />
                  <span>{t('runs.withNewsCollector')}</span>
                </label>
                <button
                  type="button"
                  onClick={collect}
                  disabled={busy || hasActiveRun || (!sources.length && !withNewsCollector)}
                >
                  {hasActiveRun ? t('runs.running') : t('runs.start')}
                </button>
              </div>
            )}
          </div>
          <p className="collection-muted">{t('runs.analysisNote')}</p>
          {loaded && !runs.length && <p className="collection-empty">{t('runs.empty')}</p>}
          {runs.length > 0 && (
            <table className="collection-table">
              <thead>
                <tr>
                  <th scope="col">{t('runs.started')}</th>
                  <th scope="col">{t('runs.status')}</th>
                  <th scope="col">{t('runs.new')}</th>
                  <th scope="col">{t('runs.existing')}</th>
                  <th scope="col">{t('runs.sources')}</th>
                  <th scope="col">{t('runs.trigger')}</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => (
                  <tr key={run.id}>
                    <td><Link to={`/collection-runs/${run.id}`}>{formatDateTime(run.started_at || run.created_at, locale)}</Link></td>
                    <td><CollectionStatusBadge status={run.status} /></td>
                    <td>{formatNumber(run.articles_new, locale)}</td>
                    <td>{formatNumber(run.articles_existing, locale)}</td>
                    <td>{t('runs.sourceTally', { ok: run.sources_succeeded, failed: run.sources_failed, total: run.sources_total })}</td>
                    <td>{t(`runs.triggers.${run.trigger}`, { defaultValue: run.trigger })}{run.retry_of ? ` · ${t('runs.retry')}` : ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        {selectedId && (
          <CollectionScheduleCard projectId={selectedId} canEdit={hasPermission('projects.update')} />
        )}
      </div>

      <ProjectDiscoveryPanel projectId={selectedId} onSourcesChanged={setSources} />
    </section>
  );
}
