import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { getCollectionSchedule, saveCollectionSchedule } from '../../api/collectionApi.js';
import { formatDateTime } from '../../lib/i18nFormat.js';

const UNITS = ['minutes', 'hours', 'days'];
const WEEKDAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'];

function toLocalInput(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function formFrom(schedule) {
  return {
    repeat_enabled: Boolean(schedule?.repeat_enabled),
    repeat_interval_value: schedule?.repeat_interval_value ?? 1,
    repeat_interval_unit: schedule?.repeat_interval_unit || 'days',
    repeat_weekdays: schedule?.repeat_weekdays || [],
    first_run_at: toLocalInput(schedule?.first_run_at),
  };
}

/**
 * A project's repeat collection schedule (strata-scraper's rules: an
 * interval, an optional weekday filter, an optional first run). The worker
 * queues the run when it is due; analysis is not scheduled from here.
 *
 * `load`/`save` default to the Collection page's routes; a competitor study
 * passes its own (`/api/competitor/studies/{id}/schedule`, competitor
 * permissions) - same settings row, same rules.
 */
export default function CollectionScheduleCard({
  projectId, canEdit, load = getCollectionSchedule, save: saveSchedule = saveCollectionSchedule, note = null,
}) {
  const { t, i18n } = useTranslation('collection');
  const locale = i18n.language;
  const [loaded, setLoaded] = useState({ projectId: null, schedule: null });
  const [form, setForm] = useState(null);
  const [status, setStatus] = useState({ busy: false, error: '', saved: false });

  useEffect(() => {
    let cancelled = false;
    load(projectId)
      .then((schedule) => {
        if (cancelled) return;
        setLoaded({ projectId, schedule });
        setForm(formFrom(schedule));
      })
      .catch((err) => { if (!cancelled) setStatus({ busy: false, error: err.message, saved: false }); });
    return () => { cancelled = true; };
  }, [projectId]); // eslint-disable-line react-hooks/exhaustive-deps

  if (loaded.projectId !== projectId || !form) return null;
  const schedule = loaded.schedule || {};

  const update = (patch) => {
    setForm((current) => ({ ...current, ...patch }));
    setStatus((current) => ({ ...current, saved: false }));
  };
  const toggleDay = (day) => update({
    repeat_weekdays: form.repeat_weekdays.includes(day)
      ? form.repeat_weekdays.filter((d) => d !== day)
      : [...form.repeat_weekdays, day],
  });

  const save = async (event) => {
    event.preventDefault();
    setStatus({ busy: true, error: '', saved: false });
    try {
      const saved = await saveSchedule(projectId, {
        ...form,
        repeat_interval_value: Number(form.repeat_interval_value),
        first_run_at: form.first_run_at ? new Date(form.first_run_at).toISOString() : null,
      });
      setLoaded({ projectId, schedule: saved });
      setForm(formFrom(saved));
      setStatus({ busy: false, error: '', saved: true });
    } catch (err) {
      const code = err.detail || err.message;
      setStatus({ busy: false, error: t(`schedule.errors.${code}`, { defaultValue: t('schedule.errors.save') }), saved: false });
    }
  };

  return (
    <section className="collection-card" aria-labelledby={`collection-schedule-${projectId}`}>
      <h2 id={`collection-schedule-${projectId}`}>{t('schedule.title')}</h2>
      <p className="collection-muted">
        {schedule.repeat_enabled && schedule.next_run_at
          ? t('schedule.next', { when: formatDateTime(schedule.next_run_at, locale) })
          : t('schedule.off')}
        {schedule.last_collection_at
          ? ` · ${t('schedule.last', {
            when: formatDateTime(schedule.last_collection_at, locale),
            status: t(`status.${schedule.last_collection_status}`, { defaultValue: schedule.last_collection_status || '' }),
          })}`
          : ''}
      </p>
      {note ? <p className="collection-muted" role="note">{note}</p> : null}
      <form className="collection-schedule-form" onSubmit={save}>
        <label className="collection-inline">
          <input
            type="checkbox"
            checked={form.repeat_enabled}
            disabled={!canEdit}
            onChange={(e) => update({ repeat_enabled: e.target.checked })}
          />
          <span>{t('schedule.enabled')}</span>
        </label>
        <div className="collection-schedule-row">
          <label>
            <span>{t('schedule.every')}</span>
            <input
              type="number"
              min="1"
              value={form.repeat_interval_value}
              disabled={!canEdit || !form.repeat_enabled}
              onChange={(e) => update({ repeat_interval_value: e.target.value })}
            />
          </label>
          <label>
            <span>{t('schedule.unit')}</span>
            <select
              value={form.repeat_interval_unit}
              disabled={!canEdit || !form.repeat_enabled}
              onChange={(e) => update({ repeat_interval_unit: e.target.value })}
            >
              {UNITS.map((unit) => <option key={unit} value={unit}>{t(`schedule.units.${unit}`)}</option>)}
            </select>
          </label>
          <label>
            <span>{t('schedule.firstRun')}</span>
            <input
              type="datetime-local"
              value={form.first_run_at}
              disabled={!canEdit || !form.repeat_enabled}
              onChange={(e) => update({ first_run_at: e.target.value })}
            />
          </label>
        </div>
        <fieldset className="collection-weekdays" disabled={!canEdit || !form.repeat_enabled}>
          <legend>{t('schedule.weekdays')}</legend>
          {WEEKDAYS.map((day) => (
            <label key={day} className="collection-inline">
              <input type="checkbox" checked={form.repeat_weekdays.includes(day)} onChange={() => toggleDay(day)} />
              <span>{t(`schedule.days.${day}`)}</span>
            </label>
          ))}
        </fieldset>
        {status.error && <p className="collection-error" role="alert">{status.error}</p>}
        {status.saved && <p className="collection-muted" role="status">{t('schedule.saved')}</p>}
        {canEdit && <button type="submit" disabled={status.busy}>{t('schedule.save')}</button>}
      </form>
    </section>
  );
}
