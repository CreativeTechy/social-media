import { useTranslation } from 'react-i18next';
import NewsCollectorTopicsEditor from './NewsCollectorTopicsEditor.jsx';

// Ported from strata-scraper's NewsCollectorSettingsCard. Values are stable
// API codes; only the labels are localized.
const NEWS_COLLECTOR_LANGUAGES = ['ar', 'en'];
const FALLBACK_MAX_DAYS_BACK = 30;
const NEWS_COLLECTOR_COUNT_MIN = 1;
const FALLBACK_COUNT_MAX = 100;

function isoDay(date) {
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 10);
}

function languageName(code, locale) {
  try {
    return new Intl.DisplayNames([locale], { type: 'language' }).of(code) || code;
  } catch {
    return code;
  }
}

/**
 * The AI News Collector settings, next to the default news sources in the
 * project wizard. An empty date means "today" at run time, so a scheduled
 * project keeps collecting the current day. `defaults` is the `defaults`
 * block of GET /api/projects/{id}/news-collector/settings.
 */
export default function NewsCollectorSettingsCard({ value, defaults, onChange, disabled }) {
  const { t, i18n } = useTranslation('projects');
  const enabled = value.ai_briefing_enabled !== false;
  const maxDaysBack = defaults?.max_days_back ?? FALLBACK_MAX_DAYS_BACK;
  const countMax = defaults?.max_count ?? FALLBACK_COUNT_MAX;

  const today = new Date();
  const minDate = new Date(today);
  minDate.setDate(minDate.getDate() - maxDaysBack);

  return (
    <div className="admin-item-card" style={{ margin: 0 }}>
      <div className="panel-header-tight" style={{ marginBottom: 10 }}>
        <strong style={{ fontSize: '0.94rem' }}>{t('wizard.newsCollector.title')}</strong>
        <span className={`panel-chip ${enabled ? 'success' : 'muted'}`}>
          {enabled ? t('wizard.newsCollector.on') : t('wizard.newsCollector.off')}
        </span>
      </div>
      <label style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <input
          type="checkbox"
          checked={enabled}
          onChange={(e) => onChange({ ai_briefing_enabled: e.target.checked })}
          disabled={disabled}
        />
        <span style={{ fontSize: '0.86rem' }}>{t('wizard.newsCollector.toggle')}</span>
      </label>
      <div style={{ marginTop: 8, color: 'var(--text-light)', fontSize: '0.84rem', lineHeight: 1.5 }}>
        {t('wizard.newsCollector.hint')}
      </div>

      {enabled && (
        <div className="form-row" style={{ marginTop: 12, display: 'grid', gap: 12, gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))' }}>
          <label className="form-field">
            <span>{t('wizard.newsCollector.language')}</span>
            <select
              value={value.ai_briefing_language || 'ar'}
              onChange={(e) => onChange({ ai_briefing_language: e.target.value })}
              disabled={disabled}
            >
              {NEWS_COLLECTOR_LANGUAGES.map((code) => (
                <option key={code} value={code}>{languageName(code, i18n.language)}</option>
              ))}
            </select>
          </label>
          <label className="form-field">
            <span>{t('wizard.newsCollector.count')}</span>
            <input
              type="number"
              min={NEWS_COLLECTOR_COUNT_MIN}
              max={countMax}
              value={value.ai_briefing_count ?? 30}
              onChange={(e) => onChange({ ai_briefing_count: e.target.value === '' ? '' : Number(e.target.value) })}
              disabled={disabled}
            />
          </label>
          <label className="form-field">
            <span>{t('wizard.newsCollector.date')}</span>
            <input
              type="date"
              min={isoDay(minDate)}
              max={isoDay(today)}
              value={value.ai_briefing_date || ''}
              onChange={(e) => onChange({ ai_briefing_date: e.target.value })}
              disabled={disabled}
            />
            <small style={{ color: 'var(--text-light)' }}>
              {value.ai_briefing_date ? t('wizard.newsCollector.dateFixed') : t('wizard.newsCollector.dateToday')}
            </small>
          </label>
        </div>
      )}

      {enabled && defaults?.topics?.length ? (
        <NewsCollectorTopicsEditor
          value={value.ai_briefing_topics ?? null}
          onChange={(topics) => onChange({ ai_briefing_topics: topics })}
          defaults={defaults}
          disabled={disabled}
        />
      ) : null}
    </div>
  );
}
