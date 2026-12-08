/** Helpers shared by the Event types admin page's form and lists
 *  (components/EventTypeForm.jsx, EventTypesPager.jsx). */

// The same palette the backend picks from when no color is given
// (services/events/event_types.py DEFAULT_COLORS), so "Auto" and a pick from
// here look alike.
export const PRESET_COLORS = [
  '#c2185b', '#00897b', '#5e35b1', '#f4511e', '#3949ab', '#7cb342',
  '#8d6e63', '#00acc1', '#d81b60', '#546e7a', '#fb8c00', '#43a047',
];

export const MAX_LABEL = 60;
export const MAX_DESCRIPTION = 300;
export const MAX_ALIASES = 20;
export const MAX_ALIAS = 40;

export const EMPTY_DRAFT = { label_en: '', label_ar: '', description: '', aliases: [], color: '' };

export function draftFrom(item) {
  return {
    label_en: item.label_en || '',
    label_ar: item.label_ar || '',
    description: item.description || '',
    aliases: [...(item.aliases || [])],
    color: item.color || '',
  };
}

/** Mirrors the backend's slugify(): the key a new type gets from its English
 *  name ("Cyber attack" -> cyber_attack). Display-only; the server decides. */
export function previewKey(label) {
  let text = String(label || '').trim().toLowerCase().replace(/[\s/&-]+/g, '_');
  text = text.replace(/[^a-z0-9_]/g, '').replace(/_+/g, '_').replace(/^_+|_+$/g, '');
  if (text && !/^[a-z]/.test(text)) text = `type_${text}`;
  return text.slice(0, 40).replace(/_+$/, '');
}

/** 1-based page numbers to show, with '...' gaps once there are more than 7. */
export function pageNumbers(current, total) {
  if (total <= 7) return Array.from({ length: total }, (_, index) => index + 1);
  const pages = new Set([1, total, current - 1, current, current + 1]);
  const sorted = [...pages].filter((page) => page >= 1 && page <= total).sort((a, b) => a - b);
  const out = [];
  sorted.forEach((page, index) => {
    if (index && page - sorted[index - 1] > 1) out.push('...');
    out.push(page);
  });
  return out;
}

/** Clamp a page to what a list of `total` items has (a list can shrink
 *  under the page it was on - an archive, a narrower search). */
export function clampPage(page, total, pageSize) {
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  return Math.min(Math.max(1, page), totalPages);
}
