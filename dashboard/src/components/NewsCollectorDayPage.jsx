import { useState, useEffect } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ChevronLeft, ChevronRight, Copy, Download, ExternalLink } from 'lucide-react';
import { exportNewsCollectorDay, getNewsCollectorDay } from '../api/newsCollectorApi.js';
import { formatDate, formatDateTime, formatNumber } from '../lib/i18nFormat.js';
import { newsCollectorPath, resolveNewsCollectorProjectId } from '../lib/newsCollectorProject.js';
import NewsCollectorHeader from './NewsCollectorHeader.jsx';
import '../styles/Collection.css';
import '../styles/NewsCollector.css';

const LANGUAGES = ['ar', 'en'];
const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;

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

function DayItem({ item }) {
  const { t, i18n } = useTranslation('newsCollector');
  const locale = i18n.language;
  const discovered = String(item.origin || '').startsWith('discovery:');
  const published = item.published_date
    ? (item.published_date.length > 10 ? formatDateTime(item.published_date, locale) : formatDate(item.published_date, locale))
    : null;
  return (
    <li className="news-collector-item">
      <span className="news-collector-item-rank" aria-label={t('day.rank', { rank: item.rank })}>
        {formatNumber(item.rank, locale)}
      </span>
      <div className="news-collector-item-body">
        <div className="news-collector-item-meta">
          {item.topic && (
            <span className="news-collector-chip">{t(`topics.${item.topic}`, { defaultValue: item.topic_label || item.topic })}</span>
          )}
          {item.kind === 'indicator' && <span className="news-collector-chip">{t('kinds.indicator')}</span>}
          <span className="news-collector-chip news-collector-chip--muted" title={item.origin || ''}>
            {discovered ? t('day.discovered') : t('day.searched')}
          </span>
          {published && <span className="collection-muted">{published}</span>}
        </div>
        <h3 className="news-collector-item-title" dir="auto">
          {item.article_id
            ? <Link to={`/articles/${item.article_id}`}>{item.title}</Link>
            : item.title}
        </h3>
        <p className="news-collector-item-text" dir="auto">{item.text}</p>
        <a className="news-collector-item-source" href={item.source_url} target="_blank" rel="noopener noreferrer">
          <ExternalLink size={13} aria-hidden="true" /> <span dir="ltr">{hostOf(item.source_url)}</span>
        </a>
      </div>
    </li>
  );
}

/**
 * The AI News Collector's day view: one day's briefing in one language, as
 * the collector wrote it, with a JSON export (copy or download) in the
 * portable format strata-scraper's export used. `?date=`/`?language=` in the
 * URL; without a date the server opens the newest day that saved anything.
 * Briefings are written inside collection runs - this page never starts one.
 */
export default function NewsCollectorDayPage({ projectId = null, projects = [] }) {
  const { t, i18n } = useTranslation('newsCollector');
  const locale = i18n.language;
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedId = resolveNewsCollectorProjectId(searchParams, projectId, projects);
  const dateParam = searchParams.get('date') || '';
  const languageParam = searchParams.get('language') || '';
  const requestKey = selectedId ? `${selectedId}|${dateParam}|${languageParam}` : null;

  // The answer tagged with the request it belongs to: "loading" is derived
  // from the tag, so nothing is set synchronously inside the effect.
  const [result, setResult] = useState({ key: null, data: null, error: '' });
  const [notice, setNotice] = useState('');
  const [exporting, setExporting] = useState(false);

  useEffect(() => {
    if (!requestKey) return undefined;
    let cancelled = false;
    getNewsCollectorDay(selectedId, { date: dateParam, language: languageParam })
      .then((data) => { if (!cancelled) setResult({ key: requestKey, data, error: '' }); })
      .catch((err) => {
        if (cancelled) return;
        const code = typeof err.detail === 'string' ? err.detail : '';
        setResult({ key: requestKey, data: null, error: code ? t(`errors.${code}`, { defaultValue: err.message }) : (err.message || t('errors.load')) });
      });
    return () => { cancelled = true; };
  }, [requestKey, selectedId, dateParam, languageParam, t]);

  const loading = requestKey !== null && result.key !== requestKey;
  const data = result.key === requestKey ? result.data : null;
  const error = result.key === requestKey ? result.error : '';
  const day = dateParam || data?.date || '';
  const language = languageParam || data?.language || '';
  const items = data?.items || [];

  const setView = (changes) => {
    const next = { project_id: String(selectedId), date: day, language, ...changes };
    setNotice('');
    setSearchParams(Object.fromEntries(Object.entries(next).filter(([, value]) => value)));
  };

  const exportJson = async () => {
    const payload = await exportNewsCollectorDay(selectedId, { date: day, language });
    return JSON.stringify(payload, null, 2);
  };

  const copyJson = async () => {
    setExporting(true);
    try {
      await navigator.clipboard.writeText(await exportJson());
      setNotice(t('day.copied', { count: items.length, formatted: formatNumber(items.length, locale) }));
    } catch {
      setNotice(t('day.copyFailed'));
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
      link.download = `news-collector-${selectedId}-${day}-${language}.json`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      setNotice('');
    } catch {
      setNotice(t('day.exportFailed'));
    } finally {
      setExporting(false);
    }
  };

  if (!projects.length) {
    return <section className="collection-page"><p className="collection-empty">{t('noProjects')}</p></section>;
  }

  const run = data?.run;
  const days = data?.days || [];
  return (
    <section className="collection-page" aria-labelledby="news-collector-title">
      <NewsCollectorHeader
        projects={projects}
        selectedId={selectedId}
        onProjectChange={(id) => setSearchParams({ project_id: String(id) })}
      />

      <section className="collection-card news-collector-day-controls" aria-label={t('day.controls')}>
        <div className="news-collector-day-fields">
          <div className="news-collector-day-field">
            <label htmlFor="news-collector-day-date">{t('day.date')}</label>
            <div className="news-collector-day-date">
              <button
                type="button"
                className="news-collector-icon-button"
                onClick={() => setView({ date: shiftDay(day, -1) })}
                disabled={!ISO_DAY.test(day)}
                aria-label={t('day.previous')}
                title={t('day.previous')}
              >
                <ChevronLeft size={16} aria-hidden="true" className="news-collector-flip-rtl" />
              </button>
              <input
                id="news-collector-day-date"
                type="date"
                value={day}
                onChange={(e) => e.target.value && setView({ date: e.target.value })}
              />
              <button
                type="button"
                className="news-collector-icon-button"
                onClick={() => setView({ date: shiftDay(day, 1) })}
                disabled={!ISO_DAY.test(day)}
                aria-label={t('day.next')}
                title={t('day.next')}
              >
                <ChevronRight size={16} aria-hidden="true" className="news-collector-flip-rtl" />
              </button>
            </div>
          </div>
          <div className="news-collector-day-field">
            <span id="news-collector-day-language">{t('day.language')}</span>
            <div className="source-type-tabs news-collector-segmented" role="group" aria-labelledby="news-collector-day-language">
              {LANGUAGES.map((code) => (
                <button
                  key={code}
                  type="button"
                  className={`source-type-tab${language === code ? ' active' : ''}`}
                  aria-pressed={language === code}
                  onClick={() => setView({ language: code })}
                >
                  {t(`languages.${code}`)}
                </button>
              ))}
            </div>
          </div>
        </div>
        {days.length > 0 && (
          <div className="news-collector-day-recent">
            <span className="collection-muted">{t('day.recent')}</span>
            {days.slice(0, 10).map((entry) => {
              const active = entry.date === day && entry.language === language;
              return (
                <button
                  key={`${entry.date}-${entry.language}`}
                  type="button"
                  className={`news-collector-chip news-collector-chip--button${active ? ' is-active' : ''}`}
                  aria-pressed={active}
                  onClick={() => setView({ date: entry.date, language: entry.language })}
                >
                  {formatDate(entry.date, locale)} · {t(`languages.${entry.language}`)} · {formatNumber(entry.items_saved, locale)}
                </button>
              );
            })}
          </div>
        )}
      </section>

      {error && <p className="collection-error" role="alert">{error}</p>}
      {loading && <p className="collection-muted">{t('loading')}</p>}

      {data && (
        <section className="collection-card" aria-labelledby="news-collector-day-title" aria-busy={loading}>
          <div className="collection-card-head news-collector-day-head">
            <h2 id="news-collector-day-title">
              {t('day.title', { date: day ? formatDate(day, locale) : '—', language: language ? t(`languages.${language}`) : '' })}
            </h2>
            {items.length > 0 && (
              <div className="news-collector-day-export">
                <button type="button" onClick={copyJson} disabled={exporting}>
                  <Copy size={14} aria-hidden="true" /> {t('day.copy')}
                </button>
                <button type="button" onClick={downloadJson} disabled={exporting}>
                  <Download size={14} aria-hidden="true" /> {t('day.download')}
                </button>
              </div>
            )}
          </div>
          {notice && <p className="collection-muted" role="status">{notice}</p>}
          {run && (
            <p className="collection-muted">
              {t('day.fromBriefing', {
                count: run.items_saved ?? items.length,
                formatted: formatNumber(run.items_saved ?? items.length, locale),
                started: run.started_at ? formatDateTime(run.started_at, locale) : '—',
              })}{' '}
              <Link to={`${newsCollectorPath('/news-collector', selectedId)}&briefing=${run.id}`}>{t('day.openBriefing')}</Link>
            </p>
          )}
          {!items.length ? (
            <div className="collection-empty">
              <p>{t('day.empty')}</p>
              <p className="collection-muted">{t('day.emptyHint')}</p>
            </div>
          ) : (
            <ol className="news-collector-items">
              {items.map((item) => (
                <DayItem key={`${item.rank}-${item.source_url}`} item={item} />
              ))}
            </ol>
          )}
        </section>
      )}
    </section>
  );
}
