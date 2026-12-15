import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  CalendarDays,
  Copy,
  Download,
  ExternalLink,
  Info,
  Languages,
  ListOrdered,
  Minus,
  Newspaper,
  Play,
  Plus,
  RefreshCw,
} from 'lucide-react';
import { useAuth } from '../auth/useAuth.js';
import {
  exportNewsCollectorDay,
  getNewsCollectorDay,
  getNewsCollectorSettings,
  listNewsCollectorRuns,
} from '../api/newsCollectorApi.js';
import {
  ACTIVE_COLLECTION_STATUSES,
  getCollectionRun,
  listCollectionRuns,
  startCollectionRun,
} from '../api/collectionApi.js';
import { formatDate, formatDateTime, formatLanguageName, formatNumber } from '../lib/i18nFormat.js';
import { resolveNewsCollectorProjectId } from '../lib/newsCollectorProject.js';
import NewsCollectorHeader, { NewsCollectorNoProjects } from './NewsCollectorHeader.jsx';
import '../styles/NewsCollector.css';

const LANGUAGES = ['ar', 'en'];
const COUNT_MIN = 1;
const POLL_MS = 4000;
const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;

// "Today" for a briefing is a calendar day in the project's time zone, not the
// browser's - a briefing run at 01:00 in Beirut is for the Beirut date.
function todayIn(timeZone) {
  try {
    return new Intl.DateTimeFormat('en-CA', { timeZone: timeZone || 'Asia/Beirut' }).format(new Date());
  } catch {
    return new Date().toISOString().slice(0, 10);
  }
}

function shiftDay(isoDay, days) {
  const date = new Date(`${isoDay}T12:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function hostOf(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return url;
  }
}

function errorText(t, err, fallbackKey) {
  const code = typeof err?.detail === 'string' ? err.detail : '';
  if (code) return t(`errors.${code}`, { defaultValue: err.message || t(fallbackKey) });
  return err?.message || t(fallbackKey);
}

function NewsCollectorItem({ item }) {
  const { t, i18n } = useTranslation('newsCollector');
  const locale = i18n.language;
  const discovered = String(item.origin || '').startsWith('discovery:');
  return (
    <article className="news-collector-item glass-card">
      <div className="news-collector-item-rank" aria-label={t('item.rank', { rank: item.rank })}>
        {formatNumber(item.rank, locale)}
      </div>
      <div className="news-collector-item-body">
        <div className="news-collector-item-meta">
          {item.topic ? (
            <span className="panel-chip">{t(`topics.${item.topic}`, { defaultValue: item.topic_label || item.topic })}</span>
          ) : null}
          {item.kind === 'indicator' ? <span className="panel-chip">{t('kinds.indicator')}</span> : null}
          <span className={`panel-chip ${discovered ? 'info' : 'muted'}`} title={item.origin || ''}>
            {discovered ? t('item.discovered') : t('item.retrieved')}
          </span>
          {item.published_date ? (
            <span className="news-collector-item-date">
              {item.published_date.length > 10
                ? formatDateTime(item.published_date, locale)
                : formatDate(item.published_date, locale)}
            </span>
          ) : null}
        </div>
        <h3 className="news-collector-item-title" dir="auto">
          {item.article_id ? <Link to={`/articles/${item.article_id}`}>{item.title}</Link> : item.title}
        </h3>
        <p className="news-collector-item-text" dir="auto">{item.text}</p>
        <a className="news-collector-item-source ltr-isolate" href={item.source_url} target="_blank" rel="noopener noreferrer">
          <ExternalLink size={13} aria-hidden="true" /> {hostOf(item.source_url)}
        </a>
      </div>
    </article>
  );
}

/**
 * The AI News Collector's collected news, laid out like strata-scraper's: a
 * controls bar (day with Today/Yesterday, language, article count) with
 * Refresh and "Collect with AI", the briefing's run summary with a JSON export
 * (copy or download, the portable format strata-scraper's export used), and
 * the day's items in rank order.
 *
 * "Collect with AI" queues a collection run that does only the News Collector
 * step (no sources, `options.news_collector` with this day/language/count and
 * `force`), the same route the Collection page uses, and polls it until it
 * ends. `?date=`/`?language=` in the URL open a given day.
 */
export default function NewsCollectorPage({ projectId = null, projects = [] }) {
  const { t, i18n } = useTranslation('newsCollector');
  const locale = i18n.language;
  const { hasPermission } = useAuth();
  const canRun = hasPermission('collection.run');
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedId = resolveNewsCollectorProjectId(searchParams, projectId, projects);
  const urlDate = searchParams.get('date') || '';
  const urlLanguage = searchParams.get('language') || '';

  // The project's settings, tagged with the project they belong to.
  const [config, setConfig] = useState({ key: null, data: null });
  const [controlsFor, setControlsFor] = useState(null);
  const [date, setDate] = useState('');
  const [language, setLanguage] = useState('ar');
  const [count, setCount] = useState(30);
  // The fetched day, tagged with the request it answers; "loading" is
  // derived from the tag, so nothing is set synchronously inside an effect.
  const [result, setResult] = useState({ key: null, data: null, error: '' });
  const [reloadToken, setReloadToken] = useState(0);
  const [activeRun, setActiveRun] = useState(null);
  const [runError, setRunError] = useState('');
  const [notice, setNotice] = useState('');
  const [exporting, setExporting] = useState(false);

  useEffect(() => {
    if (!selectedId) return undefined;
    let cancelled = false;
    getNewsCollectorSettings(selectedId)
      .then((data) => { if (!cancelled) setConfig({ key: selectedId, data }); })
      // Without settings the controls still work from the defaults below.
      .catch(() => { if (!cancelled) setConfig({ key: selectedId, data: { settings: {}, defaults: {} } }); });
    return () => { cancelled = true; };
  }, [selectedId]);

  // Pick up a News Collector run already in flight for this project (started
  // here earlier, from Runs, or by the schedule) so its banner shows.
  useEffect(() => {
    if (!selectedId) return undefined;
    let cancelled = false;
    listCollectionRuns({ projectId: selectedId, limit: 1 })
      .then((runs) => {
        const run = runs[0];
        if (!cancelled && run && ACTIVE_COLLECTION_STATUSES.has(run.status) && run.options?.news_collector) {
          setActiveRun(run);
        }
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [selectedId]);

  const loaded = config.key === selectedId ? config.data : null;
  const settings = loaded?.settings || {};
  const defaults = loaded?.defaults || {};
  const timeZone = settings.news_collector_timezone || defaults.timezone || 'Asia/Beirut';
  const today = todayIn(timeZone);
  const minDay = shiftDay(today, -(defaults.max_days_back ?? 30));
  const countMax = defaults.max_count || 100;
  const collectionOff = defaults.collection_enabled === false;
  // The collector step skips a project that has it turned off, so a run
  // started here would do nothing.
  const projectOff = Boolean(loaded) && !settings.news_collector_enabled;

  // A project switch resets the controls to that project's own settings
  // (adjusting state while rendering, per React's guidance for derived resets).
  if (loaded && controlsFor !== selectedId) {
    setControlsFor(selectedId);
    setDate(ISO_DAY.test(urlDate) ? urlDate : (settings.news_collector_date || today));
    setLanguage(LANGUAGES.includes(urlLanguage) ? urlLanguage : (settings.news_collector_language || defaults.language || 'ar'));
    setCount(settings.news_collector_count || defaults.count || 30);
    setRunError('');
    setNotice('');
  }

  const clampCount = (value) => {
    if (!Number.isFinite(value)) return COUNT_MIN;
    return Math.min(countMax, Math.max(COUNT_MIN, Math.round(value)));
  };

  const requestKey = controlsFor === selectedId && selectedId && date
    ? `${selectedId}|${date}|${language}|${reloadToken}` : null;
  const loading = requestKey != null && result.key !== requestKey;
  const collected = result.key === requestKey ? result.data : null;
  const loadError = result.key === requestKey ? result.error : '';

  useEffect(() => {
    if (requestKey == null) return undefined;
    let cancelled = false;
    getNewsCollectorDay(selectedId, { date, language })
      .then((data) => { if (!cancelled) setResult({ key: requestKey, data, error: '' }); })
      .catch((err) => {
        if (!cancelled) setResult({ key: requestKey, data: null, error: errorText(t, err, 'errors.load') });
      });
    return () => { cancelled = true; };
  }, [requestKey, selectedId, date, language, t]);

  const reload = () => setReloadToken((value) => value + 1);

  // Poll the collection run until it ends, then say how the briefing went
  // and reload the day.
  const activeRunId = activeRun?.id;
  useEffect(() => {
    if (!activeRunId || !selectedId) return undefined;
    let cancelled = false;
    let timer = null;
    async function finish(run) {
      let message = run?.message || '';
      try {
        const { runs } = await listNewsCollectorRuns(selectedId, { limit: 5 });
        const briefing = runs.find((row) => row.collection_run_id === activeRunId);
        if (briefing) {
          const status = t(`status.${briefing.status}`, { defaultValue: briefing.status });
          message = briefing.status === 'success'
            ? t('news.finished', { count: briefing.items_saved ?? 0, formatted: formatNumber(briefing.items_saved ?? 0, locale) })
            : [status, briefing.reason ? t(`reason.${briefing.reason}`, { defaultValue: briefing.reason }) : '']
              .filter(Boolean).join(' · ');
        }
      } catch {
        // The run's own message stands.
      }
      if (cancelled) return;
      setActiveRun(null);
      setNotice(message);
      setReloadToken((value) => value + 1);
    }
    async function tick() {
      try {
        const { run } = await getCollectionRun(activeRunId);
        if (cancelled) return;
        if (run && ACTIVE_COLLECTION_STATUSES.has(run.status)) {
          setActiveRun(run);
          timer = setTimeout(tick, POLL_MS);
          return;
        }
        await finish(run);
      } catch {
        if (!cancelled) timer = setTimeout(tick, POLL_MS);
      }
    }
    timer = setTimeout(tick, POLL_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [activeRunId, selectedId, t, locale]);

  const startRun = async () => {
    if (!selectedId || !date) return;
    setRunError('');
    setNotice('');
    try {
      const { run, started } = await startCollectionRun(selectedId, {
        sourceIds: [],
        options: { news_collector: true, target_date: date, language, count: clampCount(Number(count)), force: true },
      });
      if (!started) setNotice(t('news.alreadyRunning'));
      setActiveRun(run);
    } catch (err) {
      setRunError(errorText(t, err, 'errors.runFailed'));
    }
  };

  const items = collected?.items || [];
  const run = collected?.run;
  const error = runError || loadError;

  const exportJson = async () => {
    const payload = await exportNewsCollectorDay(selectedId, { date, language });
    return JSON.stringify(payload, null, 2);
  };

  const copyJson = async () => {
    setExporting(true);
    try {
      await navigator.clipboard.writeText(await exportJson());
      setNotice(t('export.copied', { count: items.length, formatted: formatNumber(items.length, locale) }));
    } catch {
      setNotice(t('export.copyFailed'));
    } finally {
      setExporting(false);
    }
  };

  const downloadJson = async () => {
    setExporting(true);
    try {
      const blob = new Blob([await exportJson()], { type: 'application/json;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `news-collector-${date}-${language}.json`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch {
      setNotice(t('export.failed'));
    } finally {
      setExporting(false);
    }
  };

  return (
    <div className="content-shell news-collector-page">
      <NewsCollectorHeader
        projects={projects}
        selectedId={selectedId}
        onProjectChange={(id) => setSearchParams({ project_id: String(id) })}
      />

      {!projects.length ? (
        <NewsCollectorNoProjects />
      ) : (
        <div className="report-body">
          <section className="news-collector-controls" aria-label={t('controls.label')}>
            <div className="news-collector-controls-fields">
              <div className="news-collector-field">
                <label className="news-collector-field-label" htmlFor="news-collector-date">
                  <CalendarDays size={13} aria-hidden="true" /> {t('controls.date')}
                </label>
                <div className="news-collector-field-row">
                  <input
                    id="news-collector-date"
                    type="date"
                    className="filter-select news-collector-date-input"
                    value={date}
                    min={minDay}
                    max={today}
                    onChange={(e) => e.target.value && setDate(e.target.value)}
                  />
                  <div className="news-collector-segmented" role="group" aria-label={t('controls.datePresets')}>
                    {[
                      { key: 'today', value: today },
                      { key: 'yesterday', value: shiftDay(today, -1) },
                    ].map((preset) => (
                      <button
                        key={preset.key}
                        type="button"
                        aria-pressed={date === preset.value}
                        onClick={() => setDate(preset.value)}
                      >
                        {t(`controls.${preset.key}`)}
                      </button>
                    ))}
                  </div>
                </div>
              </div>

              <div className="news-collector-field">
                <span className="news-collector-field-label" id="news-collector-language-label">
                  <Languages size={13} aria-hidden="true" /> {t('controls.language')}
                </span>
                <div className="news-collector-segmented" role="group" aria-labelledby="news-collector-language-label">
                  {LANGUAGES.map((code) => (
                    <button
                      key={code}
                      type="button"
                      lang={code}
                      aria-pressed={language === code}
                      onClick={() => setLanguage(code)}
                    >
                      {formatLanguageName(code, code) || t(`languages.${code}`)}
                    </button>
                  ))}
                </div>
              </div>

              <div className="news-collector-field">
                <label className="news-collector-field-label" htmlFor="news-collector-count">
                  <ListOrdered size={13} aria-hidden="true" /> {t('controls.count')}
                </label>
                <div className="news-collector-stepper">
                  <button
                    type="button"
                    aria-label={t('controls.fewer')}
                    onClick={() => setCount(clampCount(Number(count) - 1))}
                    disabled={Number(count) <= COUNT_MIN}
                  >
                    <Minus size={14} aria-hidden="true" />
                  </button>
                  <input
                    id="news-collector-count"
                    type="number"
                    inputMode="numeric"
                    min={COUNT_MIN}
                    max={countMax}
                    value={count}
                    onChange={(e) => setCount(e.target.value)}
                    onBlur={() => setCount(clampCount(Number(count)))}
                  />
                  <button
                    type="button"
                    aria-label={t('controls.more')}
                    onClick={() => setCount(clampCount(Number(count) + 1))}
                    disabled={Number(count) >= countMax}
                  >
                    <Plus size={14} aria-hidden="true" />
                  </button>
                </div>
              </div>
            </div>

            <div className="news-collector-controls-actions">
              <button type="button" className="btn-secondary" onClick={reload} disabled={loading || !requestKey}>
                <RefreshCw size={15} className={loading ? 'spin' : ''} aria-hidden="true" /> {t('controls.refresh')}
              </button>
              {canRun ? (
                <button
                  type="button"
                  className="btn-primary"
                  onClick={startRun}
                  disabled={Boolean(activeRun) || !date || collectionOff || projectOff}
                >
                  {activeRun ? (
                    <RefreshCw size={15} className="spin" aria-hidden="true" />
                  ) : (
                    <Play size={15} aria-hidden="true" />
                  )}{' '}
                  {activeRun ? t('controls.running') : t('controls.run')}
                </button>
              ) : null}
            </div>

            {collectionOff ? (
              <p className="news-collector-controls-note">
                <Info size={14} aria-hidden="true" /> {t('collectionOff')}
              </p>
            ) : projectOff ? (
              <p className="news-collector-controls-note">
                <Info size={14} aria-hidden="true" />
                <span>
                  {t('hints.disabledForProject')}{' '}
                  <Link to={`/projects/${selectedId}/edit`}>{t('hints.openSettings')}</Link>
                </span>
              </p>
            ) : null}
          </section>

          {activeRun ? (
            <div className="glass-card news-collector-banner" role="status">
              <RefreshCw size={15} className="spin" aria-hidden="true" />
              <span>{t('news.running')}</span>
              <Link to={`/collection-runs/${activeRun.id}`}>{t('news.viewRun')}</Link>
            </div>
          ) : null}
          {notice ? <div className="glass-card news-collector-banner" role="status">{notice}</div> : null}
          {error ? (
            <div className="glass-card news-collector-banner is-error" role="alert">
              <span>{error}</span>
              {loadError && !runError ? (
                <button type="button" className="btn-secondary" onClick={reload}>{t('workflow.retry')}</button>
              ) : null}
            </div>
          ) : null}

          {run ? (
            <div className="news-collector-run-summary">
              <span>{t('run.generated', { when: formatDateTime(run.finished_at || run.started_at, locale) })}</span>
              <span>{t('run.items', { count: run.items_saved ?? 0, formatted: formatNumber(run.items_saved ?? 0, locale) })}</span>
              <span>{t('run.candidates', { count: run.candidates_found ?? 0, formatted: formatNumber(run.candidates_found ?? 0, locale) })}</span>
              <span>{t('run.llmCalls', { count: run.llm_calls ?? 0, formatted: formatNumber(run.llm_calls ?? 0, locale) })}</span>
              {run.note ? <span dir="auto">{run.note}</span> : null}
              <div className="news-collector-run-export">
                <button type="button" className="btn-secondary" onClick={copyJson} disabled={!items.length || exporting}>
                  <Copy size={14} aria-hidden="true" /> {t('export.copy')}
                </button>
                <button type="button" className="btn-secondary" onClick={downloadJson} disabled={!items.length || exporting}>
                  <Download size={14} aria-hidden="true" /> {t('export.download')}
                </button>
              </div>
            </div>
          ) : null}

          {requestKey && !loading && !items.length && !loadError ? (
            <div className="glass-card admin-empty-state">
              <div className="admin-empty-state-icon"><Newspaper size={20} aria-hidden="true" /></div>
              <strong>{t('empty.title', { date: formatDate(date, locale) })}</strong>
              <p>{canRun && !collectionOff && !projectOff ? t('empty.messageCanRun') : t('empty.message')}</p>
            </div>
          ) : (
            <div className="news-collector-list" aria-busy={loading || !requestKey}>
              {items.map((item) => (
                <NewsCollectorItem key={`${item.rank}-${item.source_url}`} item={item} />
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
