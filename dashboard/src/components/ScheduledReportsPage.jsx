import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AlertOctagon, CalendarClock, CheckCircle2, ClipboardList, Crosshair, Globe2, PlayCircle, ScrollText, Siren, Timer,
} from 'lucide-react';
import { useAuth } from '../auth/useAuth.js';
import { listReportSchedules } from '../api/reportSchedulesApi.js';
import { useEventTypes } from '../lib/eventTypes.js';
import { formatNumber, formatRelativeTime } from '../lib/i18nFormat.js';
import ScheduleCard from './scheduledReports/ScheduleCard.jsx';
import { zonedDateTime } from './scheduledReports/scheduleFormat.js';
import '../styles/AdminUsers.css';
import '../styles/ScheduledReports.css';

const POLL_MS = 5000;
const NOTICE_MS = 3000;
const SECTIONS = [
  { kind: 'incidents', icon: Siren },
  { kind: 'events', icon: Crosshair },
  { kind: 'newspaper', icon: ScrollText },
  { kind: 'sunday_report', icon: ClipboardList },
];

function StatTile({ icon: Icon, label, value, hint, tone = 'neutral' }) {
  return (
    <div className={`sr-stat sr-stat-${tone}`}>
      <span className="sr-stat-icon" aria-hidden="true"><Icon size={18} /></span>
      <div className="sr-stat-text">
        <span className="sr-stat-label">{label}</span>
        <span className="sr-stat-value">{value}</span>
        {hint && <span className="sr-stat-hint">{hint}</span>}
      </div>
    </div>
  );
}

function SkeletonCard() {
  return (
    <div className="sr-card sr-skeleton" aria-hidden="true">
      <div className="sr-skel sr-skel-title" />
      <div className="sr-skel sr-skel-line" />
      <div className="sr-skel sr-skel-block" />
      <div className="sr-skel sr-skel-line" />
    </div>
  );
}

/**
 * Admin > Scheduled reports: the Incidents/Events PDFs the backend
 * generates on a timetable (services/reports/scheduled_reports.py). Each
 * schedule can be switched off, pointed at projects and given a language;
 * its generated PDFs are listed under History. Times are in the backend's
 * REPORT_TIMEZONE, shown in the header.
 */
export default function ScheduledReportsPage() {
  const { t, i18n } = useTranslation(['admin', 'common']);
  const locale = i18n.language;
  const { hasPermission } = useAuth();
  const canUpdate = hasPermission('settings.update');
  useEventTypes();

  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const noticeTimer = useRef(null);

  const load = useCallback(() => listReportSchedules()
    .then((next) => setData(next))
    .catch((err) => setError(err.message))
    .finally(() => setLoading(false)), []);

  useEffect(() => { load(); }, [load]);
  useEffect(() => () => window.clearTimeout(noticeTimer.current), []);

  const schedules = useMemo(() => data?.schedules || [], [data]);
  const anyRunning = schedules.some((schedule) => schedule.running > 0);
  useEffect(() => {
    if (!anyRunning) return undefined;
    const timer = window.setInterval(load, POLL_MS);
    return () => window.clearInterval(timer);
  }, [anyRunning, load]);

  const showNotice = (message) => {
    if (!message) return;
    setNotice(message);
    window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => setNotice(''), NOTICE_MS);
  };

  const onSaved = (schedule, message) => {
    if (schedule) {
      setData((current) => ({
        ...current,
        schedules: current.schedules.map((item) => (item.id === schedule.id ? { ...item, ...schedule } : item)),
      }));
    } else {
      load();
    }
    showNotice(message);
  };

  const active = schedules.filter((schedule) => schedule.enabled && schedule.project_ids.length > 0);
  const upcoming = active
    .filter((schedule) => schedule.next_run)
    .sort((a, b) => new Date(a.next_run.at) - new Date(b.next_run.at))[0];
  const week = data?.last_7_days || { done: 0, failed: 0 };

  return (
    <div className="admin-page-shell sr-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker">
            <CalendarClock size={14} /> {t('kickers.settings')}
          </div>
          <h1 className="admin-page-title">{t('scheduledReports.title')}</h1>
          <p className="admin-page-subtitle">{t('scheduledReports.subtitle')}</p>
        </div>
        {data?.timezone && (
          <span className="sr-tz" title={t('scheduledReports.timezoneHint')}>
            <Globe2 size={14} aria-hidden="true" /> {t('scheduledReports.timezone', { timezone: data.timezone })}
          </span>
        )}
      </div>

      <div className="sr-notices" aria-live="polite">
        {error && <div className="sr-banner sr-banner-error" dir="auto">{error}</div>}
        {notice && <div className="sr-banner sr-banner-ok" role="status">{notice}</div>}
      </div>

      {!loading && data && (
        <div className="sr-stats">
          <StatTile
            icon={PlayCircle}
            label={t('scheduledReports.stats.active')}
            value={t('scheduledReports.stats.activeValue', {
              active: formatNumber(active.length, locale), total: formatNumber(schedules.length, locale),
            })}
            tone={active.length ? 'primary' : 'neutral'}
          />
          <StatTile
            icon={Timer}
            label={t('scheduledReports.stats.next')}
            value={upcoming ? formatRelativeTime(upcoming.next_run.at, locale) : '—'}
            hint={upcoming
              ? `${t(`scheduledReports.titles.${upcoming.kind}.${upcoming.cadence}`)} · ${zonedDateTime(upcoming.next_run.at, locale, data.timezone)}`
              : t('scheduledReports.stats.nothingScheduled')}
          />
          <StatTile
            icon={CheckCircle2}
            label={t('scheduledReports.stats.ready')}
            value={formatNumber(week.done, locale)}
            hint={t('scheduledReports.stats.last7')}
            tone="success"
          />
          <StatTile
            icon={AlertOctagon}
            label={t('scheduledReports.stats.failed')}
            value={formatNumber(week.failed, locale)}
            hint={t('scheduledReports.stats.last7')}
            tone={week.failed ? 'danger' : 'neutral'}
          />
        </div>
      )}

      {loading ? (
        <div className="sr-grid">{[0, 1, 2, 3].map((key) => <SkeletonCard key={key} />)}</div>
      ) : SECTIONS.map(({ kind, icon: Icon }) => {
        const items = schedules.filter((schedule) => schedule.kind === kind);
        if (!items.length) return null;
        return (
          <section key={kind} className="sr-section" aria-labelledby={`sr-section-${kind}`}>
            <h2 id={`sr-section-${kind}`} className="sr-section-title">
              <Icon size={16} aria-hidden="true" /> {t(`scheduledReports.sections.${kind}`)}
              <span className="sr-section-count">{formatNumber(items.length, locale)}</span>
            </h2>
            <p className="sr-section-hint">{t(`scheduledReports.sections.${kind}Hint`)}</p>
            <div className="sr-grid">
              {items.map((schedule) => (
                <ScheduleCard
                  key={schedule.id}
                  schedule={schedule}
                  projects={data.projects || []}
                  timezone={data.timezone}
                  canUpdate={canUpdate}
                  onSaved={onSaved}
                  onError={setError}
                />
              ))}
            </div>
          </section>
        );
      })}
    </div>
  );
}
