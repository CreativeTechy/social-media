import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';

import { resetTranslatedTextsCache, useTranslatedTexts } from './useTranslatedTexts.js';
import { splitForTranslation } from '../lib/articleTranslation.js';
import { translateTexts } from '../api/i18nApi.js';

vi.mock('../api/i18nApi.js', () => ({ translateTexts: vi.fn() }));

function Text({ value, locale = 'en', projectId = 5, enabled = true }) {
  const { translationFor, statusFor } = useTranslatedTexts([value], { projectId, locale, enabled });
  return <span data-testid={value}>{`${statusFor(value)}|${translationFor(value) || ''}`}</span>;
}

describe('useTranslatedTexts', () => {
  beforeEach(() => {
    resetTranslatedTextsCache();
    translateTexts.mockReset();
  });

  it('asks for nothing when off, or when the text is already in the target language', async () => {
    render(<><Text value="خبر" enabled={false} /><Text value="Already English" /></>);
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(translateTexts).not.toHaveBeenCalled();
    expect(screen.getByTestId('خبر').textContent).toBe('null|');
    expect(screen.getByTestId('Already English').textContent).toBe('same|');
  });

  it('translates every article on the page in batches and renders each result', async () => {
    translateTexts.mockImplementation(async (projectId, locale, texts) => ({
      translations: Object.fromEntries(texts.map((text) => [text, `EN ${text.length}`])),
      incomplete: texts.filter((text) => text === 'ثاني'),
    }));
    render(<><Text value="أول" /><Text value="ثاني" /><Text value="أول" /></>);
    await waitFor(() => expect(screen.getAllByTestId('أول')[0].textContent).toBe('done|EN 3'));
    expect(screen.getByTestId('ثاني').textContent).toBe('partial|EN 4');
    expect(translateTexts).toHaveBeenCalledTimes(1);
    expect(translateTexts.mock.calls[0][0]).toBe(5);
    expect(translateTexts.mock.calls[0][1]).toBe('en');
    expect([...translateTexts.mock.calls[0][2]].sort()).toEqual(['أول', 'ثاني']);
  });

  it('marks a text failed when the request fails', async () => {
    translateTexts.mockRejectedValue(new Error('down'));
    render(<Text value="خبر" />);
    await waitFor(() => expect(screen.getByTestId('خبر').textContent).toBe('failed|'));
  });

  it('translates into Arabic too', async () => {
    translateTexts.mockResolvedValue({ translations: { 'Airstrike': 'غارة' }, incomplete: [] });
    render(<Text value="Airstrike" locale="ar" />);
    await waitFor(() => expect(screen.getByTestId('Airstrike').textContent).toBe('done|غارة'));
    expect(translateTexts.mock.calls[0][1]).toBe('ar');
  });
});

describe('splitForTranslation', () => {
  it('groups paragraphs and puts the text back together exactly', () => {
    const text = 'One para.\n\nTwo para.\nThree para.\n';
    const parts = splitForTranslation(text, 15);
    expect(parts.map((part) => part.text + part.separator).join('')).toBe(text);
    expect(parts.length).toBeGreaterThan(1);
    parts.forEach((part) => expect(part.text).not.toMatch(/^\s|\s$/));
  });

  it('keeps a short body in one part', () => {
    expect(splitForTranslation('a\nb', 100)).toEqual([{ text: 'a\nb', separator: '' }]);
  });

  function expectBounded(text, maxChars) {
    const parts = splitForTranslation(text, maxChars);
    expect(parts.map((part) => part.text + part.separator).join('')).toBe(text);
    parts.forEach((part) => {
      expect(part.text.length).toBeLessThanOrEqual(maxChars);
      expect(part.text).not.toMatch(/\s$/);
    });
    return parts;
  }

  it('cuts a body with no line breaks at sentences, never over the limit', () => {
    const text = 'قصفت الطائرات المدينة صباح اليوم. '.repeat(40).trim();
    const parts = expectBounded(text, 200);
    expect(parts.length).toBeGreaterThan(1);
    parts.forEach((part) => expect(part.text).toMatch(/\.$/));
  });

  it('falls back to words, then a hard cut', () => {
    expectBounded(`${'word '.repeat(60)}end`, 25);
    expectBounded(`intro\n${'x'.repeat(130)}\noutro`, 50);
  });

  it('keeps leading and trailing line breaks', () => {
    expectBounded('\n\nOne.\nTwo.\n\n', 4);
  });
});

describe('texts too long to request', () => {
  beforeEach(() => {
    resetTranslatedTextsCache();
    translateTexts.mockReset();
  });

  it('are never sent and get a status that offers no retry', async () => {
    const long = 'خ'.repeat(30_001);
    function Long() {
      const { statusFor } = useTranslatedTexts([long], { projectId: 5, locale: 'en' });
      return <span data-testid="long">{statusFor(long)}</span>;
    }
    render(<Long />);
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(screen.getByTestId('long').textContent).toBe('too_long');
    expect(translateTexts).not.toHaveBeenCalled();
  });
});
