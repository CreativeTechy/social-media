import { useCallback, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../auth/useAuth.js';
import {
  getNewsCollectorRun,
  getNewsCollectorSettings,
  listNewsCollectorRuns,
  saveNewsCollectorSettings,
} from '../api/newsCollectorApi.js';
import { formatDate, formatDateTime, formatNumber } from '../lib/i18nFormat.js';
import '../styles/Collection.css';

const PAGE_SIZE = 20;
const POLL_MS = 5000;

function resolveProjectId(searchParams, projectId, projects) {
  const fromUrl = Number(searchParams.get('project_id'));
  if (Number.isFinite(fromUrl) && fromUrl > 0) return fromUrl;
  const fromProp = Number(projectId?.id ?? projectId);
  if (Number.isFinite(fromProp) && fromProp > 0) return fromProp;
  return projects[0]?.id ?? null;
}

function StatusBadge({ status }) {
  const { t } = useTranslation('newsCollector');
  const key = status || 'unknown';
  return (
    <span className={`collection-status collection-status--${key}`}>
      {t(`status.${key}`, { defaultValue: key })}
    </span>
  );
}

function ReasonText({ reason }) {
  const { t } = useTranslation('newsCollector');
  if (!reason) return null;
  return <span className="collection-muted">{t(`reason.${reason}`, { defaultValue: reason })}</span>;
}

/** Settings form: language, count, optional fixed day, time zone, topics. */
function SettingsCard({ projectId, canEdit }) {
  const { t } = useTranslation('newsCollector');
  const [data, setData] = useState(null);
  const [form, setForm] = useState(null);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const applyPayload = useCallback((payload) => {
    const settings = payload.settings || {};
    setData(payload);
    setForm({
      enabled: Boolean(settings.news_collector_enabled),
      language: settings.news_collector_language || payload.defaults?.language || 'ar',
      count: String(settings.news_collector_count ?? payload.defaults?.count ?? ''),
      date: settings.news_collector_date || '',
      timezone: settings.news_collector_timezone || payload.defaults?.timezone || '',
      topics: settings.news_collector_topics ? JSON.stringify(settings.news_collector_topics, null, 2) : '',
    });
  }, []);

  useEffect(() => {
    let cancelled = false;
    getNewsCollectorSettings(projectId)
      .then((payload) => { if (!cancelled) { applyPayload(payload); setError(''); setMessage(''); } })
      .catch((err) => { if (!cancelled) setError(err.message || t('errors.load')); });
    return () => { cancelled = true; };
  }, [projectId, applyPayload, t]);

  const update = (key) => (event) => {
    const value = event.target.type === 'checkbox' ? event.target.checked : event.target.value;
    setForm((current) => ({ ...current, [key]: value }));
  };

  const save = async (event) => {
    event.preventDefault();
    setMessage('');
    setError('');
    let topics = null;
    if (form.topics.trim()) {
      try {
        topics = JSON.parse(form.topics);
      } catch {
        setError(t('settings.invalidJson'));
        return;
      }
    }
    setBusy(true);
    try {
      const payload = await saveNewsCollectorSettings(projectId, {
        news_collector_enabled: form.enabled,
        news_collector_language: form.language,
        news_collector_count: Number(form.count),
        news_collector_date: form.date || null,
        news_collector_timezone: form.timezone || null,
        news_collector_topics: topics,
      });
      applyPayload(payload);
      setMessage(t('settings.saved'));
    } catch (err) {
      const code = typeof err.detail === 'string' ? err.detail : '';
      setError(code ? t(`errors.${code}`, { defaultValue: err.message }) : err.message || t('errors.save'));
    } finally {
      setBusy(false);
    }
  };

  const defaults = data?.defaults || {};
  return (
    <section className="collection-card" aria-labelledby="news-collector-settings">
      <h2 id="news-collector-settings">{t('settings.title')}</h2>
      {data && defaults.collection_enabled === false && (
        <p className="collection-muted" role="status">{t('collectionOff')}</p>
      )}
      {form && !form.enabled && defaults.collection_enabled !== false && (
        <p className="collection-muted">{t('projectOff')}</p>
      )}
      {!canEdit && form && <p className="collection-muted">{t('settings.readOnly')}</p>}
      {error && <p className="collection-error" role="alert">{error}</p>}
      {message && <p className="collection-muted" role="status">{message}</p>}
      {!form && !error && <p className="collection-muted">{t('loading')}</p>}
      {form && (
        <form className="news-collector-settings" onSubmit={save}>
          <fieldset disabled={!canEdit || busy}>
            <label className="news-collector-check">
              <input type="checkbox" checked={form.enabled} onChange={update('enabled')} />
              <span>{t('settings.enabled')}</span>
            </label>
            <label>
              <span>{t('settings.language')}</span>
              <select value={form.language} onChange={update('language')}>
                {['ar', 'en'].map((code) => (
                  <option key={code} value={code}>{t(`languages.${code}`)}</option>
                ))}
              </select>
            </label>
            <label>
              <span>{t('settings.count')}</span>
              <input type="number" min="1" max={defaults.max_count || 100} value={form.count} onChange={update('count')} />
            </label>
            <label>
              <span>{t('settings.date')}</span>
              <input type="date" value={form.date} onChange={update('date')} />
              <small className="collection-muted">{t('settings.dateHint')}</small>
            </label>
            <label>
              <span>{t('settings.timezone')}</span>
              <input type="text" dir="ltr" value={form.timezone} onChange={update('timezone')} placeholder={defaults.timezone} />
            </label>
            <label>
              <span>{t('settings.topics')}</span>
              <textarea
                dir="ltr"
                rows={6}
                value={form.topics}
                onChange={update('topics')}
                placeholder={defaults.topics ? JSON.stringify(defaults.topics, null, 2) : ''}
              />
              <small className="collection-muted">{t('settings.topicsHint')}</small>
            </label>
            {canEdit && <button type="submit">{t('settings.save')}</button>}
          </fieldset>
        </form>
      )}
    </section>
  );
}

function decisionLabel(t, decision) {
  if (!decision) return '—';
  return t(`decisions.${decision}`, { defaultValue: decision });
}

/** One briefing: summary counters, steps, saved articles, candidates, screening. */
function BriefingDetail({ briefingId, onBack }) {
  const { t, i18n } = useTranslation('newsCollector');
  const locale = i18n.language;
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState('');
  const [notFound, setNotFound] = useState(false);

  const fetchDetail = useCallback(() => getNewsCollectorRun(briefingId), [briefingId]);

  useEffect(() => {
    let cancelled = false;
    fetchDetail()
      .then((payload) => { if (!cancelled) { setDetail(payload); setError(''); setNotFound(false); } })
      .catch((err) => {
        if (cancelled) return;
        if (err.status === 404) setNotFound(true);
        else setError(err.message || t('errors.load'));
      });
    return () => { cancelled = true; };
  }, [fetchDetail, t]);

  const running = detail?.run?.status === 'running';
  useEffect(() => {
    if (!running) return undefined;
    const timer = window.setInterval(() => {
      fetchDetail().then(setDetail).catch(() => {});
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [running, fetchDetail]);

  const back = (
    <p className="collection-breadcrumb">
      <button type="button" className="collection-link-button" onClick={onBack}>{t('detail.back')}</button>
    </p>
  );

  if (notFound) {
    return <div>{back}<p className="collection-empty" role="alert">{t('detail.notFound')}</p></div>;
  }
  if (error) return <div>{back}<p className="collection-error" role="alert">{error}</p></div>;
  if (!detail) return <div>{back}<p className="collection-muted">{t('loading')}</p></div>;

  const { run, collection_run: collectionRun, steps = [], items = [], candidates = [], screenings = [] } = detail;
  const stats = [
    ['requested', run.requested_count],
    ['saved', run.items_saved],
    ['new', run.articles_new],
    ['existing', run.articles_existing],
    ['candidates', run.candidates_found],
    ['screened', run.candidates_screened],
    ['dropped', run.candidates_dropped],
    ['llmCalls', run.llm_calls],
    ['searchCalls', run.search_calls],
  ];

  return (
    <div className="news-collector-detail">
      {back}
      <section className="collection-card" aria-labelledby="news-collector-summary">
        <div className="collection-card-head">
          <h2 id="news-collector-summary">
            {t('detail.summary')}: {run.target_date ? formatDate(run.target_date, locale) : '—'}
          </h2>
          <StatusBadge status={run.status} />
        </div>
        {run.reason && <p><ReasonText reason={run.reason} /></p>}
        <dl className="collection-stats">
          {stats.map(([key, value]) => (
            <div key={key}>
              <dt>{t(`detail.${key}`)}</dt>
              <dd>{formatNumber(value ?? 0, locale)}</dd>
            </div>
          ))}
        </dl>
        {collectionRun && (
          <p className="collection-muted">
            {t('detail.collectionRun')}: <Link to={`/collection-runs/${collectionRun.id}`}>{collectionRun.id}</Link>
          </p>
        )}
        {run.note && <p className="collection-muted">{t('detail.note')}: {run.note}</p>}
        {run.error && <p className="collection-error">{t('detail.error')}: {run.error}</p>}
      </section>

      <section className="collection-card" aria-labelledby="news-collector-steps">
        <h2 id="news-collector-steps">{t('detail.steps')}</h2>
        {!steps.length && <p className="collection-empty">{t('detail.noSteps')}</p>}
        {steps.length > 0 && (
          <ol className="collection-feed-list">
            {steps.map((step) => (
              <li key={step.step}>
                <strong>{t(`steps.${step.step}`, { defaultValue: step.step })}</strong>
                <span>
                  <StatusBadge status={step.status} />
                  {step.error && <span className="collection-error"> {step.error}</span>}
                </span>
              </li>
            ))}
          </ol>
        )}
      </section>

      <section className="collection-card" aria-labelledby="news-collector-articles">
        <h2 id="news-collector-articles">{t('detail.articles')}</h2>
        {!items.length && <p className="collection-empty">{t('detail.noArticles')}</p>}
        {items.length > 0 && (
          <ol className="collection-article-list">
            {items.map((item) => (
              <li key={item.article_id ?? `${item.rank}-${item.source_url}`}>
                <div>
                  {item.article_id
                    ? <Link to={`/articles/${item.article_id}`}>{item.title || item.url}</Link>
                    : <span>{item.title || item.url}</span>}
                  <div className="collection-muted">
                    {t(`kinds.${item.kind}`, { defaultValue: item.kind })}
                    {item.topic ? ` · ${item.topic}` : ''}
                    {item.published_date ? ` · ${formatDate(item.published_date, locale)}` : ''}
                  </div>
                </div>
                <span className="collection-muted">
                  {item.outcome === 'new' ? t('detail.new') : t('detail.existing')}
                </span>
              </li>
            ))}
          </ol>
        )}
      </section>

      <section className="collection-card" aria-labelledby="news-collector-candidates">
        <h2 id="news-collector-candidates">{t('detail.candidatesTitle')}</h2>
        {!candidates.length && <p className="collection-empty">{t('detail.noCandidates')}</p>}
        {candidates.length > 0 && (
          <table className="collection-table">
            <thead>
              <tr>
                <th scope="col">{t('detail.candidates')}</th>
                <th scope="col">{t('detail.topic')}</th>
                <th scope="col">{t('detail.screening')}</th>
                <th scope="col">{t('detail.selected')}</th>
              </tr>
            </thead>
            <tbody>
              {candidates.map((candidate) => (
                <tr key={candidate.candidate_id}>
                  <td>
                    <a href={candidate.url} target="_blank" rel="noreferrer noopener">{candidate.title || candidate.url}</a>
                    {candidate.publisher && <div className="collection-muted">{candidate.publisher}</div>}
                  </td>
                  <td>{candidate.topic}</td>
                  <td>{decisionLabel(t, candidate.screening_decision)}</td>
                  <td>{candidate.selected ? t('detail.yes') : t('detail.no')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="collection-card" aria-labelledby="news-collector-screening">
        <h2 id="news-collector-screening">{t('detail.screeningTitle')}</h2>
        {!screenings.length && <p className="collection-empty">{t('detail.noScreenings')}</p>}
        {screenings.length > 0 && (
          <table className="collection-table">
            <thead>
              <tr>
                <th scope="col">{t('detail.candidates')}</th>
                <th scope="col">{t('detail.screening')}</th>
                <th scope="col">{t('detail.similarity')}</th>
                <th scope="col">{t('detail.action')}</th>
              </tr>
            </thead>
            <tbody>
              {screenings.map((row) => (
                <tr key={row.id}>
                  <td>{row.title || row.url}</td>
                  <td>{decisionLabel(t, row.decision)}</td>
                  <td>{row.similarity_score == null ? '—' : formatNumber(row.similarity_score, locale, { maximumFractionDigits: 2 })}</td>
                  <td>{row.action || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}

/** A project's briefing history, paged. */
function HistoryCard({ projectId, onOpen }) {
  const { t, i18n } = useTranslation('newsCollector');
  const locale = i18n.language;
  const [state, setState] = useState({ runs: [], total: 0, loadedFor: null });
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    listNewsCollectorRuns(projectId, { limit: PAGE_SIZE })
      .then(({ runs, total }) => { if (!cancelled) { setState({ runs, total, loadedFor: projectId }); setError(''); } })
      .catch((err) => { if (!cancelled) setError(err.message || t('errors.load')); });
    return () => { cancelled = true; };
  }, [projectId, t]);

  const loadMore = () => {
    listNewsCollectorRuns(projectId, { limit: PAGE_SIZE, offset: state.runs.length })
      .then(({ runs, total }) => setState((current) => ({ ...current, runs: [...current.runs, ...runs], total })))
      .catch((err) => setError(err.message || t('errors.load')));
  };

  const loaded = state.loadedFor === projectId;
  return (
    <section className="collection-card" aria-labelledby="news-collector-history">
      <h2 id="news-collector-history">{t('history.title')}</h2>
      {error && <p className="collection-error" role="alert">{error}</p>}
      {loaded && !state.runs.length && <p className="collection-empty">{t('history.empty')}</p>}
      {loaded && state.runs.length > 0 && (
        <table className="collection-table">
          <thead>
            <tr>
              <th scope="col">{t('history.date')}</th>
              <th scope="col">{t('history.language')}</th>
              <th scope="col">{t('history.status')}</th>
              <th scope="col">{t('history.saved')}</th>
              <th scope="col">{t('history.candidates')}</th>
              <th scope="col">{t('history.started')}</th>
            </tr>
          </thead>
          <tbody>
            {state.runs.map((run) => (
              <tr key={run.id}>
                <td>
                  <button type="button" className="collection-link-button" onClick={() => onOpen(run.id)}>
                    {run.target_date ? formatDate(run.target_date, locale) : t('history.open')}
                  </button>
                </td>
                <td>{run.language ? t(`languages.${run.language}`, { defaultValue: run.language }) : '—'}</td>
                <td>
                  <StatusBadge status={run.status} />{' '}
                  <ReasonText reason={run.reason} />
                </td>
                <td>{formatNumber(run.items_saved ?? 0, locale)}</td>
                <td>{formatNumber(run.candidates_found ?? 0, locale)}</td>
                <td>{run.started_at ? formatDateTime(run.started_at, locale) : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {loaded && state.runs.length < state.total && (
        <button type="button" onClick={loadMore}>{t('history.more')}</button>
      )}
    </section>
  );
}

/**
 * The AI News Collector for one project: its briefing history, one
 * briefing's detail (`?briefing=<id>`) and the project's settings. Briefings
 * are written inside collection runs; this page never starts one.
 */
export default function NewsCollectorPage({ projectId = null, projects = [] }) {
  const { t } = useTranslation('newsCollector');
  const { hasPermission } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedId = resolveProjectId(searchParams, projectId, projects);
  const briefingId = searchParams.get('briefing');
  const canEdit = hasPermission('projects.update');

  const openBriefing = (id) => setSearchParams({ project_id: String(selectedId), briefing: String(id) });
  const closeBriefing = () => setSearchParams({ project_id: String(selectedId) });

  if (!projects.length) {
    return <section className="collection-page"><p className="collection-empty">{t('noProjects')}</p></section>;
  }

  return (
    <section className="collection-page" aria-labelledby="news-collector-title">
      <header className="collection-header">
        <div>
          <h1 id="news-collector-title">{t('title')}</h1>
          <p className="collection-subtitle">{t('subtitle')}</p>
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

      {briefingId ? (
        <BriefingDetail key={briefingId} briefingId={briefingId} onBack={closeBriefing} />
      ) : (
        selectedId && (
          <div className="collection-grid">
            <HistoryCard key={`history-${selectedId}`} projectId={selectedId} onOpen={openBriefing} />
            <SettingsCard key={`settings-${selectedId}`} projectId={selectedId} canEdit={canEdit} />
          </div>
        )
      )}
    </section>
  );
}
