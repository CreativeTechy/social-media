import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronLeft, ChevronRight, Download, Hand } from 'lucide-react';
import { listReportScheduleRuns, reportRunFileUrl } from '../../api/reportSchedulesApi.js';
import { formatNumber } from '../../lib/i18nFormat.js';
import { durationSeconds, fileSize, periodText, zonedDateTime } from './scheduleFormat.js';
import RunStatus from './RunStatus.jsx';

const PAGE_SIZE = 8;
const ERROR_CODES = ['generation_failed', 'project_missing', 'interrupted', 'restarted'];

// A failed run's `error` is a code the backend sets (scheduled_reports.py);
// anything else is shown as sent.
function runErrorText(t, error) {
  return ERROR_CODES.includes(error) ? t(`scheduledReports.errors.${error}`) : error;
}

/** A schedule's generated reports, newest first, a page at a time. */
export default function RunHistory({ scheduleId, refreshKey, timezone }) {
  const { t, i18n } = useTranslation('admin');
  const locale = i18n.language;
  const [state, setState] = useState({ runs: [], total: 0, loading: true, error: '' });
  const [page, setPage] = useState(0);

  useEffect(() => {
    let cancelled = false;
    listReportScheduleRuns(scheduleId, { limit: PAGE_SIZE, offset: page * PAGE_SIZE })
      .then((data) => {
        if (!cancelled) setState({ runs: data.runs || [], total: data.total || 0, loading: false, error: '' });
      })
      .catch((err) => {
        if (!cancelled) setState((current) => ({ ...current, loading: false, error: err.message }));
      });
    return () => { cancelled = true; };
  }, [scheduleId, page, refreshKey]);

  const { runs, total, loading, error } = state;
  if (loading) return <div className="sr-history-state"><div className="loading-spinner" /> {t('scheduledReports.loading')}</div>;
  if (error) return <div className="sr-history-state sr-error-text" dir="auto">{error}</div>;
  if (!runs.length) return <div className="sr-history-state subtitle">{t('scheduledReports.runs.empty')}</div>;

  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  return (
    <div className="sr-history">
      <ul className="sr-history-list">
        {runs.map((run) => {
          const seconds = durationSeconds(run);
          return (
            <li key={run.id} className="sr-history-row">
              <RunStatus status={run.status} compact />
              <div className="sr-history-main">
                <div className="sr-history-title">
                  <span>{periodText(run, locale)}</span>
                  {run.trigger === 'manual' && (
                    <span className="sr-tag" title={t('scheduledReports.runs.manualHint')}>
                      <Hand size={11} aria-hidden="true" /> {t('scheduledReports.runs.manual')}
                    </span>
                  )}
                </div>
                <div className="sr-history-meta">
                  {[
                    <bdi key="project">{run.project_name || `#${run.project_id ?? '—'}`}</bdi>,
                    run.item_count != null && (
                      <span key="items">{t('scheduledReports.runs.itemCount', { count: run.item_count, formatted: formatNumber(run.item_count, locale) })}</span>
                    ),
                    <span key="at">{zonedDateTime(run.finished_at || run.started_at, locale, timezone)}</span>,
                    seconds != null && <span key="took">{t('scheduledReports.runs.took', { seconds: formatNumber(seconds, locale) })}</span>,
                  ].filter(Boolean).flatMap((item, index) => (
                    index ? [<span key={`sep-${index}`} className="sr-sep" aria-hidden="true">·</span>, item] : [item]
                  ))}
                </div>
                {run.error && <div className="sr-error-text">{runErrorText(t, run.error)}</div>}
              </div>
              {run.status === 'done' && (
                <a className="sr-download" href={reportRunFileUrl(run.id)} download title={run.filename || ''}>
                  <Download size={14} aria-hidden="true" />
                  <span>{t('scheduledReports.runs.download')}</span>
                  {run.file_size != null && <span className="sr-download-size">{fileSize(run.file_size, locale)}</span>}
                </a>
              )}
            </li>
          );
        })}
      </ul>
      {pages > 1 && (
        <div className="sr-pager">
          <button type="button" className="sr-icon-btn" disabled={page === 0} onClick={() => setPage(page - 1)}
                  aria-label={t('scheduledReports.runs.newer')}>
            <ChevronLeft size={16} className="sr-flip-rtl" />
          </button>
          <span className="subtitle">{t('scheduledReports.runs.page', { page: page + 1, pages })}</span>
          <button type="button" className="sr-icon-btn" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}
                  aria-label={t('scheduledReports.runs.older')}>
            <ChevronRight size={16} className="sr-flip-rtl" />
          </button>
        </div>
      )}
    </div>
  );
}
