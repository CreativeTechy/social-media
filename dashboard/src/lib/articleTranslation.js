import { useCallback, useState } from 'react';

// The languages an article can be translated into - the interface locales,
// which are what the backend's /api/i18n/texts accepts.
export const TRANSLATION_TARGETS = ['en', 'ar'];

const STORAGE_KEY = 'articles-translate-to';

function readPreference() {
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    return TRANSLATION_TARGETS.includes(value) ? value : '';
  } catch {
    return '';
  }
}

/**
 * The reader's "translate articles to" choice ('' = original only), shared
 * by the Articles list and the article page so turning it on in one carries
 * over to the other. Remembered per browser - a convenience, never required.
 */
export function useArticleTranslationTarget() {
  const [target, setTarget] = useState(readPreference);
  const update = useCallback((value) => {
    const next = TRANSLATION_TARGETS.includes(value) ? value : '';
    setTarget(next);
    try {
      if (next) window.localStorage.setItem(STORAGE_KEY, next);
      else window.localStorage.removeItem(STORAGE_KEY);
    } catch {
      // ignore - persistence is a nicety, not a requirement
    }
  }, []);
  return [target, update];
}

// The same cut points as text_translation.py's split_passages: paragraphs,
// then sentences (. ! ? and the Arabic marks), then words, then a hard cut.
const LINE_BREAKS = /(\s*\n\s*)/;
const SPLIT_LEVELS = [/(?<=[.!?؟۔…])(\s+)/, /(\s+)/];

// `text` (no line breaks) as [{ text, separator }] units of at most `limit`
// characters each, going one level finer only where a unit is still too long.
function splitLong(text, limit, level = 0) {
  if (text.length <= limit) return [{ text, separator: '' }];
  const pattern = SPLIT_LEVELS[level];
  if (!pattern) {
    const cuts = [];
    for (let start = 0; start < text.length; start += limit) {
      cuts.push({ text: text.slice(start, start + limit), separator: '' });
    }
    return cuts;
  }
  const pieces = text.split(pattern);
  const units = [];
  for (let index = 0; index < pieces.length; index += 2) {
    const sub = splitLong(pieces[index], limit, level + 1);
    sub[sub.length - 1].separator += pieces[index + 1] || '';
    units.push(...sub);
  }
  return units;
}

/**
 * `text` cut into consecutive parts of at most `maxChars`, each
 * `{ text, separator }` where `separator` is the whitespace that followed
 * it, so parts.map((p) => p.text + p.separator).join('') is `text` again.
 * Whole paragraphs are packed together where they fit; a paragraph longer
 * than `maxChars` (a body with no line breaks, common in imports and OCR) is
 * cut at sentences, then words, so no part - and so no request - is ever
 * bigger than that. Lets a long body translate a few paragraphs at a time and
 * fill in as it goes instead of waiting on one long request.
 */
export function splitForTranslation(text, maxChars = 3000) {
  if (typeof text !== 'string' || !text) return [];
  const pieces = text.split(LINE_BREAKS);
  const units = [];
  for (let index = 0; index < pieces.length; index += 2) {
    const sub = splitLong(pieces[index], maxChars);
    sub[sub.length - 1].separator += pieces[index + 1] || '';
    for (const unit of sub) {
      // An empty piece (text starting with a line break) only carries its
      // whitespace: fold it into the neighbour rather than make a part of it.
      if (!unit.text && units.length) units[units.length - 1].separator += unit.separator;
      else units.push({ ...unit });
    }
  }
  const parts = [];
  let current = null;
  for (const unit of units) {
    if (current && current.text && current.text.length + current.separator.length + unit.text.length <= maxChars) {
      current.text += current.separator + unit.text;
      current.separator = unit.separator;
      continue;
    }
    if (current) parts.push(current);
    current = unit;
  }
  if (current) parts.push(current);
  // Keep any whitespace at a part's end in its separator, never its text.
  return parts.map((part) => {
    const trailing = part.text.match(/\s*$/)[0];
    if (!trailing) return part;
    return { text: part.text.slice(0, part.text.length - trailing.length), separator: trailing + part.separator };
  });
}
