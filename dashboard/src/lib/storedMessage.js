/**
 * Words a message the backend saved for a page to show later - a document's
 * extraction_error/articles_error, an analysis or competitor run's
 * message/error and per-document note, an evidence generation's error, a
 * locations backfill's error, an article's analysis_error - in the
 * interface language (backend/services/common/stored_messages.py).
 *
 * Three shapes arrive:
 *  - JSON `{"code", "params", "cause"}` (or a list of them, shown joined by
 *    " | "): `code` is a key in the `errors` namespace, `params` are
 *    interpolated (numbers in the locale's digits) and `cause`, itself a
 *    message, is worded first and interpolated as `{{cause}}`;
 *  - `articles.analysis_error`'s own "code" / "code: detail" convention
 *    ("model_unavailable", "invalid_json: ...", "llm_connection_error");
 *  - plain text, from rows written before codes - shown as it is.
 */
import { formatNumber } from './i18nFormat.js';

const MISSING = '\u0000missing';
const CODE_WITH_DETAIL = /^([a-z][a-z0-9_]*)(?::\s*([\s\S]*))?$/;

function isMessage(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value) && typeof value.code === 'string';
}

/** The message(s) in a stored value, or null when it is plain text. */
export function parseStoredMessage(value) {
  if (isMessage(value)) return [value];
  if (Array.isArray(value)) return value.every(isMessage) ? value : null;
  if (typeof value !== 'string') return null;
  const text = value.trim();
  if (!text.startsWith('{') && !text.startsWith('[')) return null;
  try {
    const parsed = JSON.parse(text);
    return parseStoredMessage(parsed);
  } catch {
    return null;
  }
}

function translateCode(t, code, params) {
  const text = t(code, { ...params, defaultValue: MISSING });
  return text === MISSING ? null : text;
}

function localizedParams(params, language) {
  const out = {};
  Object.entries(params || {}).forEach(([key, value]) => {
    out[key] = typeof value === 'number' && language ? formatNumber(value, language) : value;
  });
  return out;
}

function formatMessage(t, msg, language) {
  const params = localizedParams(msg.params, language);
  if (msg.cause !== undefined && msg.cause !== null) {
    params.cause = formatStoredMessage(t, msg.cause, { language });
  }
  return translateCode(t, msg.code, params)
    ?? translateCode(t, 'unknown', {})
    ?? msg.code;
}

/**
 * `t` must be bound to (or include) the `errors` namespace, e.g.
 * `useTranslation('errors').t`. `language` (i18n.language) puts numbers in
 * the locale's digits. Returns '' for an empty value.
 */
export function formatStoredMessage(t, value, { language } = {}) {
  if (value === null || value === undefined || value === '') return '';
  const messages = parseStoredMessage(value);
  if (messages) return messages.map((msg) => formatMessage(t, msg, language)).join(' | ');

  const text = String(value);
  const legacy = CODE_WITH_DETAIL.exec(text.trim());
  if (legacy) {
    const [, code, detail] = legacy;
    const base = translateCode(t, code, {});
    if (base) {
      if (!detail) return base;
      // The detail may itself be a code ("save_failed: database_error").
      const inner = CODE_WITH_DETAIL.test(detail.trim()) ? translateCode(t, detail.trim(), {}) : null;
      // The catalog's sentences end in a full stop; drop it before the
      // colon, or "The analysis failed.: ..." reads doubled.
      const lead = base.replace(/[.。۔]\s*$/u, '');
      return translateCode(t, 'with_detail', { message: lead, detail: inner ?? detail }) ?? `${lead}: ${detail}`;
    }
  }
  return text;
}
