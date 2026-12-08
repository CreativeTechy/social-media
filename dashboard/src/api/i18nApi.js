/**
 * Client for the display-label translation endpoint
 * (backend/services/i18n/label_translation.py). Only ever used through
 * i18n/useTranslatedLabels.js, which batches and caches these calls.
 */

export async function translateLabels(projectId, locale, values, { signal } = {}) {
  const response = await fetch('/api/i18n/labels', {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, locale, values }),
    signal,
  });
  if (!response.ok) throw new Error(`Label translation failed (${response.status})`);
  const payload = await response.json();
  return payload?.labels && typeof payload.labels === 'object' ? payload.labels : {};
}

/**
 * Article text (titles, summaries, full bodies) rendered into `locale`
 * (backend/services/i18n/text_translation.py). Only ever used through
 * i18n/useTranslatedTexts.js, which batches, paces and caches these calls.
 * Resolves to { translations: {text: rendering}, incomplete: [text] }.
 */
export async function translateTexts(projectId, locale, texts, { signal } = {}) {
  const response = await fetch('/api/i18n/texts', {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, locale, texts }),
    signal,
  });
  if (!response.ok) throw new Error(`Text translation failed (${response.status})`);
  const payload = await response.json();
  return {
    translations: payload?.translations && typeof payload.translations === 'object' ? payload.translations : {},
    incomplete: Array.isArray(payload?.incomplete) ? payload.incomplete : [],
  };
}
