import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { Languages, Loader2, RotateCw } from 'lucide-react';

import { useTranslatedTexts } from '../../i18n/useTranslatedTexts.js';
import { needsTranslation } from '../../i18n/useTranslatedLabels.js';
import { splitForTranslation } from '../../lib/articleTranslation.js';
import { formatLanguageName } from '../../lib/i18nFormat.js';

const BODY_STYLE = { whiteSpace: 'pre-wrap', lineHeight: 1.6, fontSize: '0.95rem' };

/**
 * An article's full text, and - when `target` is set and the text isn't
 * already in that language - its translation beside it. The text goes a
 * few paragraphs at a time (splitForTranslation), so the translation fills
 * in as it arrives rather than after one long request.
 */
export default function BilingualArticleText({ text, target, projectId }) {
  const { t, i18n } = useTranslation(['articles']);
  const locale = i18n.language;
  const parts = useMemo(() => splitForTranslation(text), [text]);
  const active = Boolean(target) && projectId != null && projectId !== '';
  const foreign = parts.filter((part) => part.text.trim() && needsTranslation(part.text.trim(), target));
  const translated = useTranslatedTexts(foreign.map((part) => part.text), {
    projectId,
    locale: target,
    enabled: active,
  });

  if (!active || !foreign.length) {
    return (
      <>
        <div style={BODY_STYLE} dir="auto">{text}</div>
        {active ? (
          <p className="article-translation-note" style={{ marginTop: 10 }}>
            {t('translate.sameLanguage', { language: formatLanguageName(target, locale) })}
          </p>
        ) : null}
      </>
    );
  }

  const statuses = foreign.map((part) => translated.statusFor(part.text));
  const done = statuses.filter((status) => status === 'done' || status === 'partial').length;
  const failed = foreign.filter((part, index) => statuses[index] === 'failed');
  const pending = statuses.some((status) => status === 'pending');
  const partial = statuses.includes('partial') || failed.length > 0;
  const rendered = parts.map((part) => {
    const source = part.text.trim();
    const translation = source && needsTranslation(source, target) ? translated.translationFor(part.text) : part.text;
    return { ...part, translation };
  });
  const anyTranslated = done > 0;

  return (
    <div className="article-bilingual">
      <section>
        <div className="article-translation-heading">{t('translate.original')}</div>
        <div style={BODY_STYLE} dir="auto">{text}</div>
      </section>
      <section lang={target}>
        <div className="article-translation-heading">
          <Languages size={11} aria-hidden="true" /> {t('translate.heading', { language: formatLanguageName(target, locale) })}
        </div>
        {anyTranslated ? (
          <div style={BODY_STYLE} dir={target === 'ar' ? 'rtl' : 'ltr'}>
            {rendered.map((part, index) => (
              // Parts are positional and never reorder, so the index is the key.
              <span key={index} className={part.translation == null ? 'article-translation-missing' : undefined}>
                {part.translation == null ? part.text : part.translation}
                {part.separator}
              </span>
            ))}
          </div>
        ) : null}
        {pending ? (
          <div className="article-translation muted" aria-live="polite">
            <Loader2 size={12} className="spin" aria-hidden="true" /> {t('translate.translating')}
            {foreign.length > 1 ? ` ${done}/${foreign.length}` : ''}
          </div>
        ) : null}
        {!pending && failed.length ? (
          <div className="article-translation muted">
            {t('translate.failed')}{' '}
            <button type="button" className="article-translation-retry" onClick={() => failed.forEach((part) => translated.retry(part.text))}>
              <RotateCw size={11} aria-hidden="true" /> {t('translate.retry')}
            </button>
          </div>
        ) : null}
        {!pending && anyTranslated && partial ? <div className="article-translation-note">{t('translate.partial')}</div> : null}
      </section>
    </div>
  );
}
