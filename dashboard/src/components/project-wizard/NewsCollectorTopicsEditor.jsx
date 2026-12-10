import { useState } from 'react';
import { Plus, RotateCcw, Trash2, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';

const QUERY_LANGUAGES = ['en', 'ar'];

function sameTopics(a, b) {
  return JSON.stringify(a) === JSON.stringify(b);
}

function newTopicKey(existing) {
  let n = existing.length + 1;
  while (existing.some((topic) => topic.key === `custom_${n}`)) n += 1;
  return `custom_${n}`;
}

function QueryChips({ values, onChange, disabled, label, dir }) {
  const { t } = useTranslation('projects');
  const [draft, setDraft] = useState('');
  const add = () => {
    const term = draft.trim();
    if (term && !values.includes(term)) onChange([...values, term]);
    setDraft('');
  };
  return (
    <div className="news-collector-topic-queries">
      <span className="news-collector-topic-field-label">{label}</span>
      <div className="news-collector-topic-chips">
        {values.map((term) => (
          <span key={term} className="panel-chip" dir={dir}>
            {term}
            <button
              type="button"
              className="news-collector-chip-remove"
              onClick={() => onChange(values.filter((item) => item !== term))}
              disabled={disabled}
              aria-label={t('wizard.newsCollector.topics.removeQuery', { term })}
            >
              <X size={11} />
            </button>
          </span>
        ))}
        <input
          type="text"
          dir={dir}
          value={draft}
          placeholder={t('wizard.newsCollector.topics.addQuery')}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              add();
            }
          }}
          onBlur={add}
          disabled={disabled}
        />
      </div>
    </div>
  );
}

/**
 * Per-project news collector topics (projects.ai_briefing_topics). `value` is null
 * while the project follows the global template; any edit stores the full
 * list, and an edit that lands back on the template stores null again so the
 * project keeps picking up template changes.
 */
export default function NewsCollectorTopicsEditor({ value, onChange, defaults, disabled }) {
  const { t } = useTranslation('projects');
  const templateTopics = defaults?.topics || [];
  const indicatorTargets = defaults?.indicators || [];
  const active = Array.isArray(value) ? value : templateTopics;
  const activeKeys = new Set(active.map((topic) => topic.key));
  const templateKeys = new Set(templateTopics.map((topic) => topic.key));
  // Template topics that are switched off stay listed (unchecked) so they can
  // be switched back on; custom topics are removed instead.
  const rows = [
    ...active.map((topic) => ({ topic, checked: true })),
    ...templateTopics.filter((topic) => !activeKeys.has(topic.key)).map((topic) => ({ topic, checked: false })),
  ];

  const emit = (nextRows) => {
    const next = nextRows.filter((row) => row.checked).map((row) => row.topic);
    onChange(sameTopics(next, templateTopics) ? null : next);
  };
  const update = (key, patch) =>
    emit(rows.map((row) => (row.topic.key === key ? { ...row, topic: { ...row.topic, ...patch } } : row)));
  const toggle = (key, checked) => {
    const next = rows.map((row) => (row.topic.key === key ? { ...row, checked } : row));
    if (!next.some((row) => row.checked)) return; // a news collector needs at least one topic
    emit(next);
  };
  const remove = (key) => emit(rows.filter((row) => row.topic.key !== key));
  const add = () =>
    emit([
      ...rows,
      {
        checked: true,
        topic: {
          key: newTopicKey(rows.map((row) => row.topic)),
          label: t('wizard.newsCollector.topics.newLabel'),
          description: '',
          max_share: 0.3,
          kind: 'news',
          queries: { en: [], ar: [] },
        },
      },
    ]);

  const checkedCount = rows.filter((row) => row.checked).length;

  return (
    <details className="news-collector-topics">
      <summary>
        {t('wizard.newsCollector.topics.summary', { count: checkedCount })}
        {value ? <span className="panel-chip info">{t('wizard.newsCollector.topics.customized')}</span> : null}
      </summary>
      <p className="news-collector-topics-hint">{t('wizard.newsCollector.topics.hint')}</p>

      <div className="news-collector-topic-list">
        {rows.map(({ topic, checked }) => {
          const isCustom = !templateKeys.has(topic.key);
          const isIndicators = topic.kind === 'indicators';
          const selectedTargets = topic.targets || indicatorTargets.map((target) => target.key);
          return (
            <details key={topic.key} className={`news-collector-topic ${checked ? '' : 'is-off'}`}>
              <summary>
                {isCustom ? (
                  <button
                    type="button"
                    className="news-collector-chip-remove"
                    onClick={(e) => {
                      e.preventDefault();
                      remove(topic.key);
                    }}
                    disabled={disabled}
                    aria-label={t('wizard.newsCollector.topics.remove', { label: topic.label })}
                  >
                    <Trash2 size={13} />
                  </button>
                ) : (
                  <input
                    type="checkbox"
                    checked={checked}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => toggle(topic.key, e.target.checked)}
                    disabled={disabled || (checked && checkedCount === 1)}
                    aria-label={topic.label}
                  />
                )}
                <span className="news-collector-topic-label" dir="auto">{topic.label}</span>
                <span className="panel-chip muted">
                  {isIndicators ? t('wizard.newsCollector.topics.kindIndicators') : t('wizard.newsCollector.topics.kindNews')}
                </span>
              </summary>

              {checked ? (
                <div className="news-collector-topic-body">
                  <label className="form-field">
                    <span>{t('wizard.newsCollector.topics.label')}</span>
                    <input
                      type="text"
                      dir="auto"
                      value={topic.label}
                      onChange={(e) => update(topic.key, { label: e.target.value })}
                      disabled={disabled}
                    />
                  </label>
                  <label className="form-field">
                    <span>{t('wizard.newsCollector.topics.description')}</span>
                    <textarea
                      rows={3}
                      dir="auto"
                      value={topic.description}
                      onChange={(e) => update(topic.key, { description: e.target.value })}
                      disabled={disabled}
                    />
                  </label>
                  <label className="form-field news-collector-topic-share">
                    <span>{t('wizard.newsCollector.topics.maxShare')}</span>
                    <input
                      type="number"
                      min={5}
                      max={100}
                      step={5}
                      value={Math.round((topic.max_share ?? 0.3) * 100)}
                      onChange={(e) => update(topic.key, { max_share: Math.min(100, Math.max(5, Number(e.target.value) || 30)) / 100 })}
                      disabled={disabled}
                    />
                  </label>
                  {isIndicators ? (
                    <fieldset className="news-collector-topic-targets">
                      <legend>{t('wizard.newsCollector.topics.targets')}</legend>
                      {indicatorTargets.map((target) => (
                        <label key={target.key}>
                          <input
                            type="checkbox"
                            checked={selectedTargets.includes(target.key)}
                            onChange={(e) => {
                              const next = e.target.checked
                                ? indicatorTargets.map((item) => item.key)
                                    .filter((key) => key === target.key || selectedTargets.includes(key))
                                : selectedTargets.filter((key) => key !== target.key);
                              if (!next.length) return;
                              // All selected = no `targets` key at all, which
                              // is how the template says "every indicator".
                              update(topic.key, { targets: next.length === indicatorTargets.length ? undefined : next });
                            }}
                            disabled={disabled}
                          />
                          <span>{t(`wizard.newsCollector.indicators.${target.key}`, { defaultValue: target.name })}</span>
                        </label>
                      ))}
                    </fieldset>
                  ) : (
                    QUERY_LANGUAGES.map((lang) => (
                      <QueryChips
                        key={lang}
                        label={t(`wizard.newsCollector.topics.queries_${lang}`)}
                        dir={lang === 'ar' ? 'rtl' : 'ltr'}
                        values={topic.queries?.[lang] || []}
                        onChange={(terms) => update(topic.key, { queries: { ...(topic.queries || {}), [lang]: terms } })}
                        disabled={disabled}
                      />
                    ))
                  )}
                </div>
              ) : null}
            </details>
          );
        })}
      </div>

      <div className="news-collector-topics-actions">
        <button type="button" className="btn-secondary" onClick={add} disabled={disabled}>
          <Plus size={14} /> {t('wizard.newsCollector.topics.add')}
        </button>
        {value ? (
          <button type="button" className="btn-secondary" onClick={() => onChange(null)} disabled={disabled}>
            <RotateCcw size={14} /> {t('wizard.newsCollector.topics.reset')}
          </button>
        ) : null}
      </div>
    </details>
  );
}
