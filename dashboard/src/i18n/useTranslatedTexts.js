/**
 * Article text - titles, summaries, a full body - rendered into a chosen
 * language, so an article can be read in both. Backed by POST
 * /api/i18n/texts (backend/services/i18n/text_translation.py), which
 * translates through the configured LLM and caches per passage server-side.
 *
 * Unlike useTranslatedLabels (a handful of short labels, all at once), this
 * is a page of articles through what is usually one local model, so requests
 * go out one at a time, a few texts each, in the order the page asked for
 * them - the first cards fill in first instead of the whole page waiting on
 * one long call. A text no mounted component wants any more (the page moved
 * on) is dropped from the queue before its turn. Results are cached per
 * (project, target language) for the life of the page.
 */
import { useCallback, useEffect, useSyncExternalStore } from 'react';

import { translateTexts } from '../api/i18nApi.js';
import { needsTranslation } from './useTranslatedLabels.js';

// Per request: a few texts, bounded in characters so one request stays a
// reasonable wait on a local model. A single text over MAX_REQUEST_CHARS
// (a long body) still goes, alone. Mirrors text_translation.py's bounds.
const MAX_TEXTS_PER_REQUEST = 6;
const MAX_REQUEST_CHARS = 6_000;
const MAX_TEXT_LENGTH = 30_000;

const EMPTY = new Map();

// scope (`${projectId}:${locale}`) -> Map(text -> entry), replaced on update.
// entry = { status: 'pending' | 'done' | 'failed', translation?, complete? }
const entries = new Map();
const wanted = new Map(); // `${scope}\n${text}` -> mounted components showing it
const queue = []; // [{ scope, text }] in the order asked for
const listeners = new Set();
let running = false;

function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function setEntries(scope, updates) {
  const next = new Map(entries.get(scope) || EMPTY);
  for (const [text, entry] of updates) {
    if (entry) next.set(text, entry);
    else next.delete(text);
  }
  entries.set(scope, next);
  listeners.forEach((listener) => listener());
}

function wantKey(scope, text) {
  return `${scope}\n${text}`;
}

function isWanted(scope, text) {
  return (wanted.get(wantKey(scope, text)) || 0) > 0;
}

function nextBatch() {
  // Skip what nobody shows any more; forget it so a later mount asks again.
  while (queue.length && !isWanted(queue[0].scope, queue[0].text)) {
    const { scope, text } = queue.shift();
    setEntries(scope, [[text, null]]);
  }
  if (!queue.length) return null;
  const { scope } = queue[0];
  const texts = [];
  let chars = 0;
  for (let index = 0; index < queue.length && texts.length < MAX_TEXTS_PER_REQUEST;) {
    const item = queue[index];
    if (item.scope !== scope || !isWanted(item.scope, item.text)) {
      index += 1;
      continue;
    }
    if (texts.length && chars + item.text.length > MAX_REQUEST_CHARS) break;
    texts.push(item.text);
    chars += item.text.length;
    queue.splice(index, 1);
  }
  return { scope, texts };
}

async function drain() {
  if (running) return;
  running = true;
  try {
    for (let batch = nextBatch(); batch; batch = nextBatch()) {
      const { scope, texts } = batch;
      const separator = scope.indexOf(':');
      const projectId = Number(scope.slice(0, separator));
      const locale = scope.slice(separator + 1);
      let result;
      try {
        result = await translateTexts(projectId, locale, texts);
      } catch {
        result = null;
      }
      const incomplete = new Set(result?.incomplete || []);
      setEntries(scope, texts.map((text) => {
        const translation = result?.translations?.[text];
        if (typeof translation === 'string' && translation.trim() && translation.trim() !== text) {
          return [text, { status: 'done', translation, complete: !incomplete.has(text) }];
        }
        return [text, { status: 'failed' }];
      }));
    }
  } finally {
    running = false;
  }
}

function request(scope, texts) {
  const current = entries.get(scope) || EMPTY;
  const fresh = texts.filter((text) => !current.has(text));
  if (!fresh.length) return;
  fresh.forEach((text) => queue.push({ scope, text }));
  setEntries(scope, fresh.map((text) => [text, { status: 'pending' }]));
  // Next tick, so every component mounted in this render is queued first.
  setTimeout(drain, 0);
}

function normalize(texts, locale) {
  const distinct = new Set();
  for (const value of texts || []) {
    const text = typeof value === 'string' ? value.trim() : '';
    if (text && text.length <= MAX_TEXT_LENGTH && needsTranslation(text, locale)) distinct.add(text);
  }
  return [...distinct];
}

/**
 * `texts` rendered into `locale` for `projectId` while `enabled`. Returns
 * `{ translationFor(text), statusFor(text), retry(text) }`:
 * - translationFor: the rendering, or null (not asked, still pending,
 *   failed, or already written in `locale`);
 * - statusFor: 'same' (already in `locale`, nothing to do), 'pending',
 *   'done', 'partial' (some passages kept their wording), 'failed',
 *   'too_long' (over MAX_TEXT_LENGTH, never sent - retrying can't help), or null
 *   when disabled;
 * - retry: ask again for a text that failed.
 */
export function useTranslatedTexts(texts, { projectId, locale, enabled = true } = {}) {
  const scope = enabled && locale && projectId != null && projectId !== '' ? `${projectId}:${locale}` : null;
  const key = JSON.stringify(scope ? normalize(texts, locale) : []);
  const current = useSyncExternalStore(subscribe, () => (scope && entries.get(scope)) || EMPTY);

  useEffect(() => {
    if (scope == null) return undefined;
    const list = JSON.parse(key);
    if (!list.length) return undefined;
    list.forEach((text) => {
      const id = wantKey(scope, text);
      wanted.set(id, (wanted.get(id) || 0) + 1);
    });
    request(scope, list);
    return () => {
      list.forEach((text) => {
        const id = wantKey(scope, text);
        const count = (wanted.get(id) || 1) - 1;
        if (count > 0) wanted.set(id, count);
        else wanted.delete(id);
      });
    };
  }, [scope, key]);

  const translationFor = useCallback((value) => {
    if (scope == null || typeof value !== 'string') return null;
    const entry = current.get(value.trim());
    return entry?.status === 'done' ? entry.translation : null;
  }, [scope, current]);

  const statusFor = useCallback((value) => {
    if (scope == null || typeof value !== 'string' || !value.trim()) return null;
    const text = value.trim();
    if (!needsTranslation(text, locale)) return 'same';
    const entry = current.get(text);
    // Too long for one request (normalize() never asks for it), so a retry
    // couldn't help: its own status, which offers none.
    if (!entry) return text.length > MAX_TEXT_LENGTH ? 'too_long' : 'pending';
    if (entry.status === 'done') return entry.complete ? 'done' : 'partial';
    return entry.status;
  }, [scope, current, locale]);

  const retry = useCallback((value) => {
    if (scope == null || typeof value !== 'string') return;
    const text = value.trim();
    if (current.get(text)?.status !== 'failed') return;
    setEntries(scope, [[text, null]]);
    request(scope, [text]);
  }, [scope, current]);

  return { translationFor, statusFor, retry };
}

// Test hook: forget every cached/queued translation.
export function resetTranslatedTextsCache() {
  entries.clear();
  wanted.clear();
  queue.length = 0;
  running = false;
}
