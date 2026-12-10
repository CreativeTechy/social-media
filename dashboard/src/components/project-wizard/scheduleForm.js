// Form helpers for the wizard's "Run automatically" card (RunAutomaticallyCard.jsx).

export const REPEAT_UNITS = ['minutes', 'hours', 'days'];

function toLocalInput(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** The API's schedule -> this card's form. */
export function scheduleFormFrom(schedule) {
  return {
    repeat_enabled: Boolean(schedule?.repeat_enabled),
    repeat_interval_value: schedule?.repeat_interval_value ?? 30,
    repeat_interval_unit: schedule?.repeat_interval_unit || 'minutes',
    repeat_weekdays: Array.isArray(schedule?.repeat_weekdays) ? schedule.repeat_weekdays : [],
    first_run_at: toLocalInput(schedule?.first_run_at),
  };
}

/** This card's form -> the API's schedule payload. */
export function schedulePayloadFrom(form) {
  return {
    ...form,
    repeat_interval_value: Number(form.repeat_interval_value),
    first_run_at: form.first_run_at ? new Date(form.first_run_at).toISOString() : null,
  };
}

/** Same rule as the scraper's step 3 completeness check. */
export function scheduleFormValid(form) {
  return !form?.repeat_enabled || Boolean(Number(form.repeat_interval_value) > 0 && form.repeat_interval_unit);
}
