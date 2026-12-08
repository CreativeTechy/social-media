import { describe, expect, it } from 'vitest';
import en from '../i18n/locales/en/errors.json';
import ar from '../i18n/locales/ar/errors.json';
import { formatNumber } from './i18nFormat.js';
import { formatStoredMessage, parseStoredMessage } from './storedMessage.js';

/** A `t` over one errors catalog: i18next's `{{name}}` interpolation and
 *  `defaultValue` fallback, which is all formatStoredMessage relies on. */
function translator(catalog) {
  return (key, options = {}) => {
    const template = catalog[key] ?? options.defaultValue ?? key;
    return template.replace(/\{\{(\w+)\}\}/g, (_, name) => String(options[name] ?? ''));
  };
}

const tEn = translator(en);
const tAr = translator(ar);

describe('formatStoredMessage', () => {
  it('words a coded message, its params and its cause in the interface language', () => {
    const stored = JSON.stringify({
      code: 'doc_part_failed', params: { part: 3 }, cause: { code: 'doc_page_no_text' },
    });
    expect(formatStoredMessage(tEn, stored)).toBe('Part 3: No text found on this page, including with OCR.');
    expect(formatStoredMessage(tAr, stored)).toBe('الجزء 3: لم يُعثر على نص في هذه الصفحة، حتى بالتعرّف الضوئي.');
  });

  it("formats numbers the way the rest of the dashboard does when given a language", () => {
    const stored = JSON.stringify({ code: 'run_progress', params: { done: 12, total: 1500 } });
    expect(formatStoredMessage(tEn, stored, { language: 'en' })).toBe('Analyzed 12 of 1,500 articles...');
    expect(formatStoredMessage(tAr, stored, { language: 'ar' })).toContain(formatNumber(1500, 'ar'));
  });

  it("ends a stopped split with its reason, so the reason's full stop isn't doubled", () => {
    const stored = JSON.stringify({
      code: 'doc_split_stopped',
      params: { generated: 12, read: 3, total: 9, part: 4 },
      cause: { code: 'llm_timeout' },
    });
    const en_ = formatStoredMessage(tEn, stored);
    const ar_ = formatStoredMessage(tAr, stored);
    expect(en_.endsWith(`Reason: ${en.llm_timeout}`)).toBe(true);
    expect(ar_.endsWith(`السبب: ${ar.llm_timeout}`)).toBe(true);
    expect(en_).not.toMatch(/\.\./);
    expect(ar_).not.toMatch(/\.\./);
  });

  it('joins a list of messages', () => {
    const stored = JSON.stringify([
      { code: 'record_line', params: { n: 2 }, cause: { code: 'record_invalid_json' } },
      { code: 'record_more_unusable', params: { count: 4 } },
    ]);
    expect(formatStoredMessage(tEn, stored)).toBe('Line 2: not valid JSON | Other unusable records: 4');
  });

  it('keeps an untranslatable detail as written, after a translated lead', () => {
    const stored = JSON.stringify({
      code: 'doc_read_failed', cause: { code: 'error_detail', params: { detail: 'cannot open broken document' } },
    });
    expect(formatStoredMessage(tAr, stored)).toBe('تعذّرت قراءة هذا الملف: cannot open broken document');
  });

  it("words an article's analysis_error code, with or without its detail", () => {
    expect(formatStoredMessage(tAr, 'llm_connection_error')).toBe(ar.llm_connection_error);
    expect(formatStoredMessage(tEn, 'invalid_json: summary is missing')).toBe(
      "The AI model's answer wasn't in the expected format: summary is missing",
    );
    expect(formatStoredMessage(tEn, 'analysis_failed: boom')).toBe('The analysis failed: boom');
    expect(formatStoredMessage(tAr, 'analysis_failed: boom')).toBe(`${ar.analysis_failed.replace(/[.。۔]$/u, '')}: boom`);
    expect(formatStoredMessage(tAr, 'save_failed')).toBe(ar.save_failed);
  });

  it('shows older plain-text rows as they are', () => {
    expect(formatStoredMessage(tAr, 'Could not read this file: bad header')).toBe('Could not read this file: bad header');
    expect(formatStoredMessage(tEn, 'timeout')).toBe('timeout');
    expect(formatStoredMessage(tEn, '{"not": "a message"}')).toBe('{"not": "a message"}');
    expect(formatStoredMessage(tEn, null)).toBe('');
  });

  it('falls back to the generic message for a code the catalog lacks', () => {
    expect(formatStoredMessage(tAr, JSON.stringify({ code: 'brand_new_code' }))).toBe(ar.unknown);
  });
});

describe('parseStoredMessage', () => {
  it('accepts objects, lists and JSON text, and rejects anything else', () => {
    expect(parseStoredMessage({ code: 'run_queued' })).toEqual([{ code: 'run_queued' }]);
    expect(parseStoredMessage('[{"code":"a"},{"code":"b"}]')).toHaveLength(2);
    expect(parseStoredMessage('[{"code":"a"},{"x":1}]')).toBeNull();
    expect(parseStoredMessage('plain text')).toBeNull();
  });
});
