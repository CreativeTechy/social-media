import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AlertTriangle, CalendarRange, ChevronDown, Clock, Crosshair, Download, FolderKanban, Languages,
  ClipboardList, PauseCircle, Pencil, Play, ScrollText, Siren,
} from 'lucide-react';
import { reportRunFileUrl, runReportScheduleNow, updateReportSchedule } from '../../api/reportSchedulesApi.js';
import { eventTypeColor, eventTypeLabel } from '../../lib/eventTypes.js';
import { formatRelativeTime } from '../../lib/i18nFormat.js';
import { clockTime, periodText, weekdayName, zonedDateTime } from './scheduleFormat.js';
import ProjectPicker from './ProjectPicker.jsx';
import RunHistory from './RunHistory.jsx';
import RunStatus from './RunStatus.jsx';

const LOCALES = [
  { value: 'en', label: 'English', lang: 'en' },
  { value: 'ar', label: 'العربية', lang: 'ar' },
];

function RecentStrip({ runs, onOpen }) {
  const { t, i18n } = useTranslation('admin');
  // Oldest on the reading-start side, newest at the end, like a timeline.
  const ordered = [...runs].reverse();
  return (
    <button type="button" className="sr-strip" onClick={onOpen} aria-label={t('scheduledReports.recent.open')}>
      {ordered.map((run) => (
        <span
          key={run.id}
          className={`sr-strip-dot sr-strip-${run.status}`}
          title={`${periodText(run, i18n.language)} · ${run.project_name || ''} · ${t(`scheduledReports.status.${run.status}`)}`}
        />
      ))}
    </button>
  );
}

export default function ScheduleCard({ schedule, projects, timezone, canUpdate, onSaved, onError }) {
  const { t, i18n } = useTranslation(['admin', 'common']);
  const locale = i18n.language;
  const [busy, setBusy] = useState(false);
  const [editingProjects, setEditingProjects] = useState(false);
  const [showHistory, setShowHistory] = useState(false);

  const act = async (request, { message, after } = {}) => {
    setBusy(true);
    onError('');
    try {
      const data = await request();
      onSaved(data?.schedule || null, message);
      after?.();
    } catch (err) {
      onError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const save = (body, message) => act(() => updateReportSchedule(schedule.id, body), { message });

  const runNow = () => act(() => runReportScheduleNow(schedule.id), {
    message: t('scheduledReports.notices.started'),
    after: () => setShowHistory(true),
  });

  const names = new Map(projects.map((project) => [project.id, project.name]));
  const selected = schedule.project_ids;
  const noProjects = selected.length === 0;
  const running = schedule.running > 0;
  const last = schedule.last_run;
  const time = clockTime(schedule.run_time, locale);
  const when = schedule.cadence === 'weekly'
    ? t('scheduledReports.cadence.weekly', { weekday: weekdayName(schedule.weekday, locale), time })
    : t('scheduledReports.cadence.daily', { time });
  const Icon = schedule.kind === 'incidents' ? Siren : schedule.kind === 'newspaper' ? ScrollText
    : schedule.kind === 'sunday_report' ? ClipboardList : Crosshair;
  const state = !schedule.enabled ? 'off' : noProjects ? 'idle' : 'on';

  return (
    <article className={`sr-card sr-card-${state}`} aria-labelledby={`sr-title-${schedule.id}`}>
      <header className="sr-card-header">
        <span className={`sr-card-icon sr-card-icon-${schedule.kind}`} aria-hidden="true"><Icon size={18} /></span>
        <div className="sr-card-heading">
          <h3 id={`sr-title-${schedule.id}`} className="sr-card-title">
            {t(`scheduledReports.titles.${schedule.kind}.${schedule.cadence}`)}
          </h3>
          <div className="sr-card-meta">
            <span><Clock size={13} aria-hidden="true" /> {when}</span>
            <span><CalendarRange size={13} aria-hidden="true" /> {t(`scheduledReports.period.${schedule.period}`)}</span>
          </div>
          {schedule.event_type && (
            <span className="sr-type">
              <i style={{ background: eventTypeColor(schedule.event_type) }} aria-hidden="true" />
              {eventTypeLabel(t, schedule.event_type)}
            </span>
          )}
        </div>
        <label className="sr-switch">
          <input
            type="checkbox"
            role="switch"
            checked={schedule.enabled}
            disabled={!canUpdate || busy}
            aria-label={schedule.enabled ? t('scheduledReports.disable') : t('scheduledReports.enable')}
            onChange={(event) => save(
              { enabled: event.target.checked },
              event.target.checked ? t('scheduledReports.notices.enabled') : t('scheduledReports.notices.disabled'),
            )}
          />
          <span className="sr-switch-track" aria-hidden="true"><span className="sr-switch-thumb" /></span>
          <span className="sr-switch-label">
            {schedule.enabled ? t('scheduledReports.enabled') : t('scheduledReports.disabled')}
          </span>
        </label>
      </header>

      <div className="sr-card-grid">
        <section className="sr-next">
          <h4 className="sr-label">{t('scheduledReports.fields.nextRun')}</h4>
          {state === 'off' ? (
            <p className="sr-next-paused"><PauseCircle size={18} aria-hidden="true" /> {t('scheduledReports.nextRun.off')}</p>
          ) : state === 'idle' ? (
            <p className="sr-next-paused sr-next-warn"><AlertTriangle size={18} aria-hidden="true" /> {t('scheduledReports.nextRun.noProjects')}</p>
          ) : (
            <>
              <p className="sr-next-when">{zonedDateTime(schedule.next_run.at, locale, timezone)}</p>
              <p className="sr-next-sub">
                <span className="sr-next-relative">{formatRelativeTime(schedule.next_run.at, locale)}</span>
                {' · '}
                {t('scheduledReports.covers', { period: periodText(schedule.next_run, locale) })}
              </p>
            </>
          )}
        </section>

        <section className="sr-lang">
          <h4 className="sr-label" id={`sr-lang-${schedule.id}`}><Languages size={12} aria-hidden="true" /> {t('scheduledReports.fields.language')}</h4>
          <div className="sr-segmented" role="radiogroup" aria-labelledby={`sr-lang-${schedule.id}`}>
            {LOCALES.map((option) => (
              <button
                key={option.value}
                type="button"
                role="radio"
                lang={option.lang}
                aria-checked={schedule.locale === option.value}
                className={schedule.locale === option.value ? 'is-active' : undefined}
                disabled={!canUpdate || busy}
                onClick={() => schedule.locale !== option.value && save({ locale: option.value }, t('scheduledReports.notices.saved'))}
              >
                {option.label}
              </button>
            ))}
          </div>
        </section>
      </div>

      <section className="sr-row sr-last">
        <h4 className="sr-label">{t('scheduledReports.fields.lastRun')}</h4>
        {last ? (
          <div className="sr-last-body">
            <RunStatus status={last.status} />
            <span className="sr-muted">{periodText(last, locale)}</span>
            {last.status === 'done' && (
              <a className="sr-download" href={reportRunFileUrl(last.id)} download>
                <Download size={14} aria-hidden="true" /> <span>{t('scheduledReports.runs.download')}</span>
              </a>
            )}
            {schedule.recent_runs?.length > 1 && (
              <RecentStrip runs={schedule.recent_runs} onOpen={() => setShowHistory(true)} />
            )}
          </div>
        ) : (
          <span className="sr-muted">{t('scheduledReports.never')}</span>
        )}
      </section>

      <section className="sr-row sr-projects">
        <div className="sr-row-head">
          <h4 className="sr-label">
            <FolderKanban size={12} aria-hidden="true" /> {t('scheduledReports.fields.projects', { count: selected.length })}
          </h4>
          {canUpdate && !editingProjects && projects.length > 0 && (
            <button type="button" className="sr-link" onClick={() => setEditingProjects(true)}>
              <Pencil size={12} aria-hidden="true" /> {noProjects ? t('scheduledReports.choose') : t('scheduledReports.edit')}
            </button>
          )}
        </div>
        {editingProjects ? (
          <ProjectPicker
            projects={projects}
            selected={selected}
            busy={busy}
            onCancel={() => setEditingProjects(false)}
            onSave={(ids) => act(() => updateReportSchedule(schedule.id, { project_ids: ids }), {
              message: t('scheduledReports.notices.saved'),
              after: () => setEditingProjects(false),
            })}
          />
        ) : projects.length === 0 ? (
          <span className="sr-muted">{t('scheduledReports.noEligibleProjects')}</span>
        ) : noProjects ? (
          <span className="sr-muted">{t('scheduledReports.pickProjects')}</span>
        ) : (
          <ul className="sr-chips">
            {selected.map((id) => <li key={id} className="sr-chip" dir="auto">{names.get(id) || `#${id}`}</li>)}
          </ul>
        )}
      </section>

      <footer className="sr-card-footer">
        <button
          type="button"
          className={`sr-history-toggle${showHistory ? ' is-open' : ''}`}
          onClick={() => setShowHistory(!showHistory)}
          aria-expanded={showHistory}
        >
          <ChevronDown size={16} aria-hidden="true" /> {t('scheduledReports.history')}
        </button>
        {canUpdate && (
          <button
            type="button"
            className="btn-secondary sr-btn"
            disabled={busy || noProjects || running}
            onClick={runNow}
            title={noProjects ? t('scheduledReports.pickProjects') : t('scheduledReports.runNowHint')}
          >
            {running ? <span className="loading-spinner sr-btn-spinner" aria-hidden="true" /> : <Play size={14} aria-hidden="true" />}
            {running ? t('scheduledReports.generating') : t('scheduledReports.runNow')}
          </button>
        )}
      </footer>

      {showHistory && (
        <RunHistory
          scheduleId={schedule.id}
          timezone={timezone}
          refreshKey={`${last?.id}:${last?.status}:${schedule.running}`}
        />
      )}
    </article>
  );
}
