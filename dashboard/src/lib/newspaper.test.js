import { describe, expect, it } from 'vitest';
import { pointCertainty } from './newspaper.js';

const ARTICLES = {
  1: { id: 1, certainty: 'confirmed' },
  2: { id: 2, certainty: 'unverified' },
  3: { id: 3, certainty: 'disputed' },
  4: { id: 4, certainty: 'not_checkable' },
  5: { id: 5 },
};

describe('pointCertainty', () => {
  it('takes the strongest checkable level among the cited articles', () => {
    expect(pointCertainty([2, 1], ARTICLES)).toBe('confirmed');
    expect(pointCertainty([2, 4], ARTICLES)).toBe('unverified');
  });

  it('is disputed when any cited article is', () => {
    expect(pointCertainty([1, 3], ARTICLES)).toBe('disputed');
  });

  it('is not_checkable only when nothing checkable is cited, and null with no levels', () => {
    expect(pointCertainty([4], ARTICLES)).toBe('not_checkable');
    expect(pointCertainty([5, 99], ARTICLES)).toBeNull();
    expect(pointCertainty([], ARTICLES)).toBeNull();
  });
});
