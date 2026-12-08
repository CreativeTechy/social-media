import { useTranslation } from 'react-i18next';
import { Languages, Loader2, RotateCw } from 'lucide-react';

import { formatLanguageName } from '../../lib/i18nFormat.js';
import { TRANSLATION_TARGETS } from '../../lib/articleTranslation.js';

/**
 * The "Translate to" picker: original only, or one of TRANSLATION_TARGETS.
 * Disabled (with a hint) when there's no project to translate for - the
 * translation cache is per project, like the label translations.
 */
export function TranslationTargetSelect({ value, onChange, disabled = false, style }) {
  const { t, i18n } = useTranslation(['articles']);
  const locale = i18n.language;
  return (
    <label
      className="article-translate-select"
      title={disabled ? t('translate.needsProject') : t('translate.ariaLabel')}
      style={style}
    >
      <Languages size={15} aria-hidden="true" />
      <select
        className="filter-select"
        value={disabled ? '' : value}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
        aria-label={t('translate.ariaLabel')}
      >
        <option value="">{t('translate.off')}</option>
        {TRANSLATION_TARGETS.map((code) => (
          <option key={code} value={code}>
            {t('translate.to', { language: formatLanguageName(code, locale) })}
          </option>
        ))}
      </select>
    </label>
  );
}

/**
 * One text's translation shown under its original: nothing when off or the
 * text is already in the target language, a spinner while pending, the
 * rendering (marked when only partly translated), or a retry on failure.
 * `status`/`translation` come from useTranslatedTexts for this text.
 */
export default function ArticleTranslation({ target, status, translation, onRetry, variant = 'summary', showHeading = true }) {
  const { t, i18n } = useTranslation(['articles']);
  if (!target || !status || status === 'same') return null;
  const language = formatLanguageName(target, i18n.language);
  const className = `article-translation article-translation-${variant}`;

  if (status === 'pending') {
    return (
      <div className={`${className} muted`} aria-live="polite">
        <Loader2 size={12} className="spin" aria-hidden="true" /> {t('translate.translating')}
      </div>
    );
  }
  if (status === 'failed' || status === 'too_long') {
    return (
      <div className={`${className} muted`}>
        {t('translate.failed')}{' '}
        {onRetry && status === 'failed' ? (
          <button type="button" className="article-translation-retry" onClick={onRetry}>
            <RotateCw size={11} aria-hidden="true" /> {t('translate.retry')}
          </button>
        ) : null}
      </div>
    );
  }
  return (
    <div className={className} lang={target}>
      {showHeading ? (
        <div className="article-translation-heading">
          <Languages size={11} aria-hidden="true" /> {t('translate.heading', { language })}
        </div>
      ) : null}
      <div className="article-translation-text" dir={target === 'ar' ? 'rtl' : 'ltr'}>{translation}</div>
      {status === 'partial' ? <div className="article-translation-note">{t('translate.partial')}</div> : null}
    </div>
  );
}
