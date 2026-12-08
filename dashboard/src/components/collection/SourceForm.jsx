import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { PROVIDER_KINDS, SOURCE_TYPES } from '../../api/collectionSourcesApi.js';

const TERM_TYPES = new Set(['keyword', 'hashtag']);

function initialDraft(source) {
  const settings = source?.settings && typeof source.settings === 'object' ? source.settings : {};
  return {
    url: source?.url || '',
    name: source?.name || '',
    source_type: source?.source_type || 'rss',
    enabled: source ? source.enabled !== false : true,
    limited: Boolean(source?.limited),
    settings,
    project_ids: [],
  };
}

/**
 * Create or edit one collection source: every source type, and for the
 * platforms that have one, strata-scraper's optional "what the URL points at"
 * setting (kept in `settings.<provider>_kind`; unset = the provider's
 * default). On create, the source can also be linked to projects.
 */
export default function SourceForm({ source = null, projects = [], busy = false, onSubmit, onCancel }) {
  const { t } = useTranslation('collectionSources');
  const [draft, setDraft] = useState(() => initialDraft(source));
  const [error, setError] = useState('');
  const editing = Boolean(source);
  const provider = PROVIDER_KINDS[draft.source_type];
  const kindValue = provider ? draft.settings[provider.key] || '' : '';

  const set = (field, value) => setDraft((prev) => ({ ...prev, [field]: value }));

  const setKind = (value) => setDraft((prev) => {
    const settings = { ...prev.settings };
    if (value) settings[provider.key] = value;
    else delete settings[provider.key];
    return { ...prev, settings };
  });

  const toggleProject = (projectId) => setDraft((prev) => ({
    ...prev,
    project_ids: prev.project_ids.includes(projectId)
      ? prev.project_ids.filter((id) => id !== projectId)
      : [...prev.project_ids, projectId],
  }));

  const submit = (event) => {
    event.preventDefault();
    if (!draft.url.trim()) {
      setError(t('form.urlRequired'));
      return;
    }
    setError('');
    // Drop the kind settings of other providers when the type changed.
    const settings = Object.fromEntries(
      Object.entries(draft.settings).filter(([key]) => (
        !Object.values(PROVIDER_KINDS).some((p) => p.key === key) || key === provider?.key
      )),
    );
    onSubmit({
      url: draft.url.trim(),
      name: draft.name.trim() || null,
      source_type: draft.source_type,
      enabled: draft.enabled,
      limited: draft.limited,
      settings,
    }, editing ? [] : draft.project_ids);
  };

  return (
    <form className="sources-form" onSubmit={submit} aria-label={editing ? t('form.editTitle') : t('form.createTitle')}>
      <label>
        <span>{t('form.type')}</span>
        <select value={draft.source_type} onChange={(e) => set('source_type', e.target.value)}>
          {SOURCE_TYPES.map((type) => (
            <option key={type} value={type}>{t(`types.${type}`)}</option>
          ))}
        </select>
      </label>
      <label>
        <span>{TERM_TYPES.has(draft.source_type) ? t('form.termOrUrl') : t('form.url')}</span>
        <input
          type="text"
          dir="ltr"
          value={draft.url}
          onChange={(e) => set('url', e.target.value)}
          placeholder={t(`form.placeholders.${draft.source_type}`)}
        />
      </label>
      <label>
        <span>{t('form.name')}</span>
        <input type="text" value={draft.name} onChange={(e) => set('name', e.target.value)} />
      </label>
      {provider && (
        <label>
          <span>{t('form.kind')}</span>
          <select value={kindValue} onChange={(e) => setKind(e.target.value)}>
            <option value="">{t('kinds.default')}</option>
            {provider.options.map((option) => (
              <option key={option} value={option}>{t(`kinds.${draft.source_type}.${option}`)}</option>
            ))}
          </select>
          <span className="sources-help">{t('form.kindHelp')}</span>
        </label>
      )}
      <label className="sources-check">
        <input type="checkbox" checked={draft.enabled} onChange={(e) => set('enabled', e.target.checked)} />
        <span>{t('form.enabled')}</span>
      </label>
      <label className="sources-check">
        <input type="checkbox" checked={draft.limited} onChange={(e) => set('limited', e.target.checked)} />
        <span>{t('form.limited')}</span>
      </label>
      {!editing && projects.length > 0 && (
        <fieldset>
          <legend>{t('form.projects')}</legend>
          {projects.map((project) => (
            <label key={project.id} className="sources-check">
              <input
                type="checkbox"
                checked={draft.project_ids.includes(project.id)}
                onChange={() => toggleProject(project.id)}
              />
              <span>{project.name}</span>
            </label>
          ))}
        </fieldset>
      )}
      {error && <p className="collection-error" role="alert">{error}</p>}
      <div className="sources-form-actions">
        <button type="submit" disabled={busy}>
          {busy ? t('form.saving') : editing ? t('form.save') : t('form.create')}
        </button>
        <button type="button" className="collection-link-button" onClick={onCancel} disabled={busy}>
          {t('cancel')}
        </button>
      </div>
    </form>
  );
}
