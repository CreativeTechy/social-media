import { useTranslation } from 'react-i18next';
import { REPEAT_UNITS } from './scheduleForm.js';

// Ported from strata-scraper's wizard step 4 ("Run automatically"): the
// project's repeat collection schedule. Same fields as the collection
// schedule API (`/api/projects/{id}/collection-schedule`); the wizard loads
// and saves it (on Finish), this card only edits the form.

const WEEKDAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'];

function WeekdayPicker({ values, onChange, disabled }) {
  const { t } = useTranslation('projects');
  const toggleDay = (day) => {
    onChange(values.includes(day) ? values.filter((value) => value !== day) : [...values, day]);
  };

  return (
    <div style={{ display: 'grid', gap: 8 }}>
      <span className="wizard-field-label">{t('schedule.repeatOnDays')}</span>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
        {WEEKDAYS.map((day) => {
          const active = values.includes(day);
          return (
            <button
              key={day}
              type="button"
              className={`btn-secondary ${active ? 'active' : ''}`}
              onClick={() => toggleDay(day)}
              disabled={disabled}
              aria-pressed={active}
              style={{ padding: '8px 12px', fontSize: '0.8rem' }}
              title={t(`weekdays.${day}`)}
            >
              {t(`weekdaysShort.${day}`)}
            </button>
          );
        })}
      </div>
      <span style={{ fontSize: '0.78rem', color: 'var(--text-light)' }}>
        {values.length ? t('schedule.restrictedDays', { count: values.length }) : t('schedule.anyDay')}
      </span>
    </div>
  );
}

export default function RunAutomaticallyCard({ form, onChange, disabled }) {
  const { t, i18n } = useTranslation(['projects', 'collection']);
  const set = (patch) => onChange({ ...form, ...patch });

  const repeatSummary = () => {
    const value = Number(form.repeat_interval_value);
    if (!form.repeat_enabled || !Number.isFinite(value) || value <= 0) return '';
    const interval = t(`intervalUnits.${form.repeat_interval_unit}`, { count: value, defaultValue: `${value} ${form.repeat_interval_unit}` });
    if (!form.repeat_weekdays.length) return t('schedule.repeatSummary', { interval });
    const days = new Intl.ListFormat(i18n.language, { style: 'long', type: 'conjunction' })
      .format(form.repeat_weekdays.map((day) => t(`weekdays.${day}`)));
    return t('schedule.repeatSummaryOnDays', { interval, days });
  };

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <label className="wizard-field">
        <span className="wizard-field-label">{t('wizard.schedule.firstRunAt')}</span>
        <input
          type="datetime-local"
          className="source-input"
          value={form.first_run_at}
          onChange={(e) => set({ first_run_at: e.target.value })}
          disabled={disabled}
        />
      </label>

      <div className="admin-item-card" style={{ margin: 0 }}>
        <div className="panel-header-tight project-wizard-card-header">
          <strong style={{ fontSize: '0.94rem' }}>{t('wizard.schedule.runAutomatically')}</strong>
          <span className={`panel-chip ${form.repeat_enabled ? 'success' : 'muted'}`}>
            {form.repeat_enabled ? t('wizard.schedule.repeatOn') : t('wizard.schedule.repeatOff')}
          </span>
        </div>
        <label style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: form.repeat_enabled ? 12 : 0 }}>
          <input
            type="checkbox"
            checked={form.repeat_enabled}
            onChange={(e) => set({ repeat_enabled: e.target.checked })}
            disabled={disabled}
          />
          <span style={{ fontSize: '0.86rem' }}>{t('wizard.schedule.autoRerun')}</span>
        </label>
        {form.repeat_enabled && (
          <>
            <div className="form-row-even">
              <label className="wizard-field">
                <span className="wizard-field-label">{t('wizard.schedule.repeatEvery')}</span>
                <input
                  type="number"
                  min="1"
                  className="source-input"
                  value={form.repeat_interval_value}
                  onChange={(e) => set({ repeat_interval_value: e.target.value })}
                  disabled={disabled}
                />
              </label>
              <label className="wizard-field">
                <span className="wizard-field-label">{t('wizard.schedule.unit')}</span>
                <select
                  className="filter-select"
                  value={form.repeat_interval_unit}
                  onChange={(e) => set({ repeat_interval_unit: e.target.value })}
                  disabled={disabled}
                >
                  {REPEAT_UNITS.map((unit) => (
                    <option key={unit} value={unit}>{t(`collection:schedule.units.${unit}`)}</option>
                  ))}
                </select>
              </label>
            </div>
            <div style={{ marginTop: 12 }}>
              <WeekdayPicker
                values={form.repeat_weekdays}
                onChange={(next) => set({ repeat_weekdays: next })}
                disabled={disabled}
              />
            </div>
            <div style={{ marginTop: 10, color: 'var(--text-light)', fontSize: '0.84rem' }}>{repeatSummary()}</div>
          </>
        )}
      </div>
    </div>
  );
}
