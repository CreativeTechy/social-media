import { forwardRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Check, Info, Lock, Pencil, Plus, RotateCcw, Sparkles, X } from 'lucide-react';
import { formatNumber } from '../lib/i18nFormat.js';
import {
  EMPTY_DRAFT, MAX_ALIAS, MAX_ALIASES, MAX_DESCRIPTION, MAX_LABEL, PRESET_COLORS, previewKey,
} from '../lib/eventTypeEditing.js';

function splitAliases(text) {
  return String(text || '').split(/[,،\n]/).map((part) => part.trim()).filter(Boolean);
}

function addAliases(list, text) {
  const next = [...list];
  splitAliases(text).forEach((alias) => {
    const clipped = alias.slice(0, MAX_ALIAS);
    if (next.length < MAX_ALIASES && !next.some((item) => item.toLowerCase() === clipped.toLowerCase())) {
      next.push(clipped);
    }
  });
  return next;
}

function Counter({ value, max, lang }) {
  const length = value.length;
  const near = length >= max * 0.9;
  return (
    <span className={`etf-counter${near ? ' etf-counter-near' : ''}`} aria-hidden="true">
      {formatNumber(length, lang)}/{formatNumber(max, lang)}
    </span>
  );
}

/**
 * The add/edit form of Admin > Event types: names, color, description and
 * aliases on the left, a live preview of how the type will look in filters
 * and charts - and what the AI will be shown - on the right.
 */
const EventTypeForm = forwardRef(function EventTypeForm(
  { draft, setDraft, editingKey, busy, onSubmit, onCancel },
  ref,
) {
  const { t, i18n } = useTranslation(['admin', 'common']);
  const lang = i18n.language;
  const arabicUi = String(lang || '').startsWith('ar');
  const [aliasText, setAliasText] = useState('');

  const set = (name, value) => setDraft((prev) => ({ ...prev, [name]: value }));
  const commitAliasText = () => {
    if (!aliasText.trim()) return draft.aliases;
    const next = addAliases(draft.aliases, aliasText);
    set('aliases', next);
    setAliasText('');
    return next;
  };

  const onAliasKey = (event) => {
    if (event.key === 'Enter' || event.key === ',' || event.key === '،') {
      event.preventDefault();
      commitAliasText();
    } else if (event.key === 'Backspace' && !aliasText && draft.aliases.length) {
      set('aliases', draft.aliases.slice(0, -1));
    }
  };

  const onAliasPaste = (event) => {
    const text = event.clipboardData?.getData('text') || '';
    if (/[,،\n]/.test(text)) {
      event.preventDefault();
      set('aliases', addAliases(draft.aliases, `${aliasText},${text}`));
      setAliasText('');
    }
  };

  const submit = (event) => {
    event.preventDefault();
    // An alias still being typed counts - nobody expects to press Enter first.
    const aliases = commitAliasText();
    onSubmit({ ...draft, aliases });
  };

  const clear = () => {
    setDraft(EMPTY_DRAFT);
    setAliasText('');
  };

  const key = editingKey || previewKey(draft.label_en);
  const shownColor = draft.color || PRESET_COLORS[0];
  const shownName = (arabicUi && draft.label_ar.trim()) || draft.label_en.trim() || t('eventTypes.preview.placeholderName');
  const dirty = Boolean(draft.label_en || draft.label_ar || draft.description || draft.aliases.length || draft.color || aliasText);
  const customColor = draft.color && !PRESET_COLORS.includes(draft.color.toLowerCase());
  const aliasesFull = draft.aliases.length >= MAX_ALIASES;

  return (
    <form ref={ref} onSubmit={submit} className={`glass-card etf${editingKey ? ' etf-editing' : ''}`} aria-labelledby="etf-title">
      <header className="etf-header">
        <span className="etf-header-icon" aria-hidden="true">
          {editingKey ? <Pencil size={18} /> : <Sparkles size={18} />}
        </span>
        <div className="etf-header-text">
          <h2 id="etf-title" className="etf-title">
            {editingKey ? t('eventTypes.form.editTitleShort') : t('eventTypes.form.addTitle')}
            {editingKey && <code className="etf-key-badge" dir="ltr">{editingKey}</code>}
          </h2>
          <p className="etf-subtitle">
            {editingKey ? t('eventTypes.form.editSubtitle') : t('eventTypes.form.addSubtitle')}
          </p>
        </div>
      </header>

      <div className="etf-body">
        <div className="etf-fields">
          <fieldset className="etf-group">
            <legend className="etf-group-title">{t('eventTypes.form.sections.name')}</legend>
            <div className="etf-row">
              <label className="etf-field">
                <span className="etf-label">
                  {t('eventTypes.fields.labelEn')}
                  <span className="etf-required" title={t('eventTypes.form.required')}>*</span>
                  <Counter value={draft.label_en} max={MAX_LABEL} lang={lang} />
                </span>
                <input
                  className="filter-select" dir="ltr" maxLength={MAX_LABEL} required autoComplete="off"
                  value={draft.label_en} disabled={busy}
                  onChange={(e) => set('label_en', e.target.value)}
                  placeholder={t('eventTypes.placeholders.labelEn')}
                />
              </label>
              <label className="etf-field">
                <span className="etf-label">
                  {t('eventTypes.fields.labelAr')}
                  <span className="etf-optional">{t('eventTypes.form.optional')}</span>
                  <Counter value={draft.label_ar} max={MAX_LABEL} lang={lang} />
                </span>
                <input
                  className="filter-select" dir="rtl" lang="ar" maxLength={MAX_LABEL} autoComplete="off"
                  value={draft.label_ar} disabled={busy}
                  onChange={(e) => set('label_ar', e.target.value)}
                  placeholder={t('eventTypes.placeholders.labelAr')}
                />
              </label>
            </div>
            <p className="etf-key-line">
              {editingKey ? <Lock size={12} aria-hidden="true" /> : <Info size={12} aria-hidden="true" />}
              <span>{t('eventTypes.fields.key')}:</span>
              <code dir="ltr" className={key ? undefined : 'etf-key-empty'}>{key || '—'}</code>
              <span className="etf-key-note">
                {editingKey ? t('eventTypes.hints.keyFixed') : t('eventTypes.hints.keyAuto')}
              </span>
            </p>
          </fieldset>

          <fieldset className="etf-group">
            <legend className="etf-group-title">{t('eventTypes.fields.color')}</legend>
            <div className="etf-swatches" role="radiogroup" aria-label={t('eventTypes.fields.color')}>
              <button
                type="button" role="radio" aria-checked={!draft.color} disabled={busy}
                className={`etf-swatch etf-swatch-auto${!draft.color ? ' is-selected' : ''}`}
                onClick={() => set('color', '')}
                title={t('eventTypes.color.autoHint')}
              >
                {t('eventTypes.color.auto')}
              </button>
              {PRESET_COLORS.map((color) => {
                const selected = draft.color.toLowerCase() === color;
                return (
                  <button
                    key={color} type="button" role="radio" aria-checked={selected} disabled={busy}
                    className={`etf-swatch${selected ? ' is-selected' : ''}`}
                    style={{ '--swatch': color }}
                    onClick={() => set('color', color)}
                    aria-label={t('eventTypes.color.pick', { color })}
                    title={color}
                  >
                    {selected && <Check size={14} aria-hidden="true" />}
                  </button>
                );
              })}
              <label
                className={`etf-swatch etf-swatch-custom${customColor ? ' is-selected' : ''}`}
                style={customColor ? { '--swatch': draft.color } : undefined}
                title={t('eventTypes.color.custom')}
              >
                <input
                  type="color" disabled={busy}
                  value={draft.color || '#888888'}
                  onChange={(e) => set('color', e.target.value)}
                  aria-label={t('eventTypes.color.custom')}
                />
                {customColor ? <Check size={14} aria-hidden="true" /> : <Plus size={14} aria-hidden="true" />}
              </label>
            </div>
          </fieldset>

          <fieldset className="etf-group">
            <legend className="etf-group-title">{t('eventTypes.form.sections.meaning')}</legend>
            <label className="etf-field">
              <span className="etf-label">
                {t('eventTypes.fields.description')}
                <Counter value={draft.description} max={MAX_DESCRIPTION} lang={lang} />
              </span>
              <textarea
                className="filter-select etf-textarea" dir="auto" rows={3} maxLength={MAX_DESCRIPTION}
                value={draft.description} disabled={busy}
                onChange={(e) => set('description', e.target.value)}
                placeholder={t('eventTypes.placeholders.description')}
              />
              <small className="etf-hint">{t('eventTypes.hints.description')}</small>
            </label>

            <div className="etf-field">
              <span className="etf-label" id="etf-aliases-label">
                {t('eventTypes.fields.aliases')}
                <span className="etf-counter" aria-hidden="true">
                  {formatNumber(draft.aliases.length, lang)}/{formatNumber(MAX_ALIASES, lang)}
                </span>
              </span>
              <div className={`etf-tags filter-select${busy ? ' is-disabled' : ''}`}>
                {draft.aliases.map((alias) => (
                  <span key={alias} className="etf-tag" dir="auto">
                    {alias}
                    <button
                      type="button" disabled={busy}
                      onClick={() => set('aliases', draft.aliases.filter((item) => item !== alias))}
                      aria-label={t('eventTypes.aliases.remove', { alias })}
                    >
                      <X size={12} aria-hidden="true" />
                    </button>
                  </span>
                ))}
                <input
                  aria-labelledby="etf-aliases-label" dir="auto" autoComplete="off"
                  value={aliasText} disabled={busy || aliasesFull} maxLength={MAX_ALIAS * 4}
                  onChange={(e) => setAliasText(e.target.value)}
                  onKeyDown={onAliasKey}
                  onPaste={onAliasPaste}
                  onBlur={commitAliasText}
                  placeholder={aliasesFull
                    ? t('eventTypes.aliases.full')
                    : (draft.aliases.length ? t('eventTypes.aliases.more') : t('eventTypes.placeholders.aliases'))}
                />
              </div>
              <small className="etf-hint">{t('eventTypes.hints.aliases')}</small>
            </div>
          </fieldset>
        </div>

        <aside className="etf-preview" aria-label={t('eventTypes.preview.title')}>
          <div className="etf-preview-title">{t('eventTypes.preview.title')}</div>

          <div className="etf-preview-block">
            <span className="etf-preview-caption">{t('eventTypes.preview.chip')}</span>
            <span className="etf-preview-chip" style={{ '--swatch': shownColor }} dir="auto">
              <i aria-hidden="true" />
              {shownName}
            </span>
          </div>

          <div className="etf-preview-block">
            <span className="etf-preview-caption">{t('eventTypes.preview.chart')}</span>
            <div className="etf-preview-bars" aria-hidden="true">
              <div className="etf-preview-bar" style={{ '--w': '78%', '--swatch': shownColor }}>
                <span dir="auto">{shownName}</span>
              </div>
              <div className="etf-preview-bar is-muted" style={{ '--w': '52%' }}><span /></div>
              <div className="etf-preview-bar is-muted" style={{ '--w': '30%' }}><span /></div>
            </div>
          </div>

          {(draft.label_en.trim() || draft.label_ar.trim()) && (
            <div className="etf-preview-block">
              <span className="etf-preview-caption">{t('eventTypes.preview.names')}</span>
              <div className="etf-preview-names">
                <span dir="ltr" lang="en">{draft.label_en.trim() || '—'}</span>
                <span dir="rtl" lang="ar">{draft.label_ar.trim() || draft.label_en.trim() || '—'}</span>
              </div>
            </div>
          )}

          <div className="etf-preview-block">
            <span className="etf-preview-caption">{t('eventTypes.preview.prompt')}</span>
            <code className="etf-preview-prompt" dir="ltr">
              {key || 'new_type'}
              {draft.description.trim() ? ` (${draft.description.trim()})` : ''}
            </code>
            {!draft.description.trim() && (
              <small className="etf-preview-warning">
                <Info size={12} aria-hidden="true" /> {t('eventTypes.preview.noDescription')}
              </small>
            )}
          </div>
        </aside>
      </div>

      <footer className="etf-footer">
        <p className="etf-footer-hint">
          <Info size={14} aria-hidden="true" />
          <span>{t('eventTypes.hints.reanalyze')}</span>
        </p>
        <div className="etf-actions">
          {editingKey ? (
            <button type="button" className="btn-secondary" onClick={onCancel} disabled={busy}>
              <X size={14} /> {t('common:actions.cancel')}
            </button>
          ) : dirty && (
            <button type="button" className="btn-secondary" onClick={clear} disabled={busy}>
              <RotateCcw size={14} /> {t('eventTypes.actions.clear')}
            </button>
          )}
          <button type="submit" className="btn-primary" disabled={busy || !draft.label_en.trim()}>
            {busy
              ? <span className="etf-spinner" aria-hidden="true" />
              : (editingKey ? <Check size={14} /> : <Plus size={14} />)}
            {editingKey ? t('common:actions.save') : t('eventTypes.actions.add')}
          </button>
        </div>
      </footer>
    </form>
  );
});

export default EventTypeForm;
