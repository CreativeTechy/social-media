import { describe, expect, it } from 'vitest';
import { clampPage, draftFrom, pageNumbers, previewKey } from './eventTypeEditing.js';

describe('previewKey', () => {
  it('mirrors the backend slugify', () => {
    expect(previewKey('Cyber attack')).toBe('cyber_attack');
    expect(previewKey('  Drugs / Smuggling & co-op ')).toBe('drugs_smuggling_co_op');
    expect(previewKey('5G rollout')).toBe('type_5g_rollout');
    expect(previewKey('هجوم')).toBe('');
  });
});

describe('pageNumbers', () => {
  it('lists every page up to 7', () => {
    expect(pageNumbers(2, 3)).toEqual([1, 2, 3]);
  });

  it('collapses long ranges around the current page', () => {
    expect(pageNumbers(5, 10)).toEqual([1, '...', 4, 5, 6, '...', 10]);
    expect(pageNumbers(1, 10)).toEqual([1, 2, '...', 10]);
  });
});

describe('clampPage', () => {
  it('keeps a page inside a list that shrank', () => {
    expect(clampPage(3, 9, 8)).toBe(2);
    expect(clampPage(Number.MAX_SAFE_INTEGER, 17, 8)).toBe(3);
    expect(clampPage(2, 0, 8)).toBe(1);
  });
});

describe('draftFrom', () => {
  it('copies aliases as a fresh array', () => {
    const item = { label_en: 'Cyber', aliases: ['hack'] };
    const draft = draftFrom(item);
    draft.aliases.push('breach');
    expect(item.aliases).toEqual(['hack']);
    expect(draft.color).toBe('');
  });
});
