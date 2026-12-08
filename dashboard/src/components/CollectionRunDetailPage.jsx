import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../auth/useAuth.js';
import {
  ACTIVE_COLLECTION_STATUSES,
  getCollectionRun,
  listCollectionRunArticles,
  listCollectionRunScreenings,
  RETRYABLE_COLLECTION_STATUSES,
  retryCollectionRun,
  stopCollectionRun,
} from '../api/collectionApi.js';
import { formatDateTime, formatNumber } from '../lib/i18nFormat.js';
import CollectionStatusBadge from './collection/CollectionStatusBadge.jsx';
import '../styles/Collection.css';

const POLL_MS = 3000;

/**
 * One collection run: its per-source outcomes and the articles it observed.
 * A different record from an analysis run (/pipeline-runs/:runId) even when
 * the two ids happen to match.
 */
export default function CollectionRunDetailPage() {
  const { runId } = useParams();
  const { t, i18n } = useTranslation('collection');
  const locale = i18n.language;
  const { hasPermission } = useAuth();
  const [run, setRun] = useState(null);
  const [sources, setSources] = useState([]);
  const [articles, setArticles] = useState([]);
  const [screenings, setScreenings] = useState([]);
  const navigate = useNavigate();
  const [error, setError] = useState('');
  const [notFound, setNotFound] = useState(false);

  const fetchState = useCallback(
    () => Promise.all([
      getCollectionRun(runId),
      listCollectionRunArticles(runId),
      listCollectionRunScreenings(runId).catch(() => []),
    ]),
    [runId],
  );

  const apply = useCallback(([detail, nextArticles, nextScreenings]) => {
    setRun(detail.run);
    setSources(detail.sources || []);
    setArticles(nextArticles);
    setScreenings(nextScreenings || []);
  }, []);

  const fail = useCallback((err) => {
    if (err.status === 404) setNotFound(true);
    else setError(err.message || t('errors.load'));
  }, [t]);

  const load = useCallback(() => fetchState().then(apply).catch(fail), [fetchState, apply, fail]);

  useEffect(() => {
    let cancelled = false;
    fetchState()
      .then((result) => { if (!cancelled) apply(result); })
      .catch((err) => { if (!cancelled) fail(err); });
    return () => { cancelled = true; };
  }, [fetchState, apply, fail]);

  const active = run && ACTIVE_COLLECTION_STATUSES.has(run.status);
  useEffect(() => {
    if (!active) return undefined;
    const timer = window.setInterval(load, POLL_MS);
    return () => window.clearInterval(timer);
  }, [active, load]);

  const stop = async () => {
    try {
      setRun(await stopCollectionRun(runId));
    } catch (err) {
      setError(err.message);
    }
  };

  const retry = async () => {
    setError('');
    try {
      const result = await retryCollectionRun(runId);
      if (result?.run?.id) navigate(`/collection-runs/${result.run.id}`);
    } catch (err) {
      setError(t(`errors.${err.detail}`, { defaultValue: err.message || t('errors.start') }));
    }
  };

  if (notFound) {
    return <section className="collection-page"><p className="collection-empty">{t('run.notFound')}</p></section>;
  }
  if (!run) {
    return <section className="collection-page"><p className="collection-muted">{error || t('loading')}</p></section>;
  }

  return (
    <section className="collection-page" aria-labelledby="collection-run-title">
      <p className="collection-breadcrumb">
        <Link to={`/collection?project_id=${run.project_id ?? ''}`}>{t('run.back')}</Link>
      </p>
      <header className="collection-header">
        <div>
          <h1 id="collection-run-title">{t('run.title')}</h1>
          <p className="collection-subtitle">
            {run.project_name} · <CollectionStatusBadge status={run.status} /> · {formatDateTime(run.started_at || run.created_at, locale)}
          </p>
          <p className="collection-muted" dir="ltr"><code>{run.id}</code></p>
        </div>
        {active && hasPermission('collection.stop') && (
          <button type="button" onClick={stop}>{t('run.stop')}</button>
        )}
        {!active && RETRYABLE_COLLECTION_STATUSES.has(run.status) && hasPermission('collection.run') && (
          <button type="button" onClick={retry}>{t('run.retry')}</button>
        )}
      </header>
      {error && <p className="collection-error" role="alert">{error}</p>}
      {run.message && <p className="collection-muted">{run.message}</p>}
      {active && run.stage && (
        <p className="collection-muted">{t(`run.stages.${run.stage}`, { defaultValue: run.stage })}</p>
      )}
      {run.retry_of && (
        <p className="collection-muted">
          <Link to={`/collection-runs/${run.retry_of}`}>{t('run.retryOf')}</Link>
        </p>
      )}

      <dl className="collection-stats">
        {['items_seen', 'articles_new', 'articles_existing', 'articles_linked', 'observations'].map((key) => (
          <div key={key}>
            <dt>{t(`run.counts.${key}`)}</dt>
            <dd>{formatNumber(run[key], locale)}</dd>
          </div>
        ))}
      </dl>

      <section className="collection-card" aria-labelledby="collection-run-sources">
        <h2 id="collection-run-sources">{t('run.sources')}</h2>
        <table className="collection-table">
          <thead>
            <tr>
              <th scope="col">{t('run.source')}</th>
              <th scope="col">{t('runs.status')}</th>
              <th scope="col">{t('run.counts.articles_new')}</th>
              <th scope="col">{t('run.counts.articles_existing')}</th>
              <th scope="col">{t('run.filtered')}</th>
              <th scope="col">{t('run.note')}</th>
            </tr>
          </thead>
          <tbody>
            {sources.map((source) => (
              <tr key={source.source_key}>
                <td><span dir="ltr">{source.source_name || source.source_url}</span></td>
                <td><CollectionStatusBadge status={source.status} /></td>
                <td>{formatNumber(source.articles_new, locale)}</td>
                <td>{formatNumber(source.articles_existing, locale)}</td>
                <td>{formatNumber((source.content_filtered || 0) + (source.duplicate || 0), locale)}</td>
                <td>
                  {source.http_status ? `HTTP ${source.http_status}` : ''}
                  {source.fetch_note || source.error ? ` ${source.fetch_note || source.error}` : ''}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="collection-card" aria-labelledby="collection-run-articles">
        <h2 id="collection-run-articles">{t('run.articles')}</h2>
        {!articles.length && <p className="collection-empty">{t('run.noArticles')}</p>}
        <ul className="collection-article-list">
          {articles.map((article) => (
            <li key={article.id}>
              <Link to={`/articles/${article.id}`}>{article.title || article.url}</Link>
              <span className="collection-muted">
                {t(`analysisStatus.${article.analysis_status}`, { defaultValue: article.analysis_status })}
                {article.content_changed ? ` · ${t('run.contentChanged')}` : ''}
              </span>
            </li>
          ))}
        </ul>
        {articles.length > 0 && run.project_id != null && (
          <p className="collection-muted">
            <Link to={`/pipeline-runs?project_id=${run.project_id}`}>{t('run.analyzeHint')}</Link>
          </p>
        )}
      </section>

      {screenings.length > 0 && (
        <section className="collection-card" aria-labelledby="collection-run-screening">
          <h2 id="collection-run-screening">{t('run.screening')}</h2>
          <p className="collection-muted">
            {t('run.screeningSummary', {
              screened: run.articles_screened, excluded: run.articles_excluded, review: run.articles_needs_review,
            })}
          </p>
          <table className="collection-table">
            <thead>
              <tr>
                <th scope="col">{t('run.article')}</th>
                <th scope="col">{t('run.decision')}</th>
                <th scope="col">{t('run.action')}</th>
                <th scope="col">{t('run.note')}</th>
              </tr>
            </thead>
            <tbody>
              {screenings.map((item) => (
                <tr key={item.id}>
                  <td>
                    {item.article_id && item.action !== 'unlinked'
                      ? <Link to={`/articles/${item.article_id}`}>{item.title || item.url}</Link>
                      : <span dir="ltr">{item.title || item.url}</span>}
                  </td>
                  <td>{t(`run.decisions.${item.decision}`, { defaultValue: item.decision })}</td>
                  <td>{t(`run.actions.${item.action}`, { defaultValue: item.action })}</td>
                  <td>{item.explanation}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </section>
  );
}
