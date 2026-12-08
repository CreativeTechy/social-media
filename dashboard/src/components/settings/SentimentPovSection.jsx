import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Check, ChevronDown, Eye } from 'lucide-react';
import { useAuth } from '../../auth/useAuth.js';
import { clearSentimentPov, getSentimentPov, saveSentimentPov } from '../../api/sentimentPovApi.js';

const EMPTY = { name_en: '', name_ar: '', country: '', aliases: '', description: '' };

function toForm(pov) {
  if (!pov?.configured) return { ...EMPTY };
  return {
    name_en: pov.name_en || '',
    name_ar: pov.name_ar || '',
    country: pov.country || '',
    aliases: (pov.aliases || []).join(', '),
    description: pov.description || '',
  };
}

function toPayload(form) {
  return {
    name_en: form.name_en.trim(),
    name_ar: form.name_ar.trim(),
    country: form.country.trim().toUpperCase(),
    aliases: form.aliases.split(',').map((alias) => alias.trim()).filter(Boolean),
    description: form.description.trim(),
  };
}

/**
 * The Settings page's "Sentiment point of view" section: pick a project, then
 * set or clear the one country or party its second sentiment reading is
 * judged from (backend services/projects/sentiment_pov.py). Changing it
 * needs `projects.update`; the backend also checks the project is visible.
 * It applies to articles analyzed from then on - the dashboard counts the
 * rest as "not assessed from this view" until they are re-analyzed.
 */
export default function SentimentPovSection({ projects = [], open = true, onToggle }) {
  const { t } = useTranslation(['admin', 'common']);
  const { hasPermission } = useAuth();
  const canEdit = hasPermission('projects.update');

  // The picked project, else the first one (a list that arrives late still
  // gets one picked without an effect).
  const [selectedId, setSelectedId] = useState('');
  const projectId = selectedId || (projects[0] ? String(projects[0].id) : '');
  // What the server holds for `loaded.projectId`; while it differs from the
  // picked project, that project's point of view is still loading.
  const [loaded, setLoaded] = useState({ projectId: '', pov: null, error: '' });
  const [form, setForm] = useState({ ...EMPTY });
  const [action, setAction] = useState({ saving: false, error: '', justSaved: false });

  useEffect(() => {
    if (!projectId) return undefined;
    const controller = new AbortController();
    getSentimentPov(projectId, controller.signal)
      .then((data) => {
        setLoaded({ projectId, pov: data.point_of_view || null, error: '' });
        setForm(toForm(data.point_of_view));
      })
      .catch((err) => {
        if (err.name === 'AbortError') return;
        setLoaded({ projectId, pov: null, error: err.message });
      });
    return () => controller.abort();
  }, [projectId]);

  const loading = loaded.projectId !== projectId;
  const saved = loading ? null : loaded.pov;
  const error = action.error || (loading ? '' : loaded.error);
  const state = { loading, saving: action.saving, error, justSaved: action.justSaved };

  // Bumped on every project pick: a save/clear still in flight for the
  // project picked before must not land on the one picked now.
  const pickToken = useRef(0);

  const pickProject = (event) => {
    pickToken.current += 1;
    setSelectedId(event.target.value);
    setForm({ ...EMPTY });
    setAction({ saving: false, error: '', justSaved: false });
  };

  const dirty = useMemo(
    () => JSON.stringify(toPayload(form)) !== JSON.stringify(toPayload(toForm(saved))),
    [form, saved],
  );
  const hasName = Boolean(form.name_en.trim() || form.name_ar.trim());

  const update = (field) => (event) => {
    const { value } = event.target;
    setForm((prev) => ({ ...prev, [field]: value }));
    setAction((prev) => ({ ...prev, justSaved: false }));
  };

  const run = async (request) => {
    const token = pickToken.current;
    setAction({ saving: true, error: '', justSaved: false });
    try {
      const data = await request();
      if (token !== pickToken.current) return;
      setLoaded({ projectId, pov: data.point_of_view || null, error: '' });
      setForm(toForm(data.point_of_view));
      setAction({ saving: false, error: '', justSaved: true });
    } catch (err) {
      if (token !== pickToken.current) return;
      setAction({ saving: false, error: err.message, justSaved: false });
    }
  };

  if (!projects.length) return null;
  const disabled = !canEdit || state.loading || state.saving;

  return (
    <div className="settings-section">
      <button type="button" className="settings-section-toggle" onClick={onToggle} aria-expanded={open}>
        <h2 className="settings-section-title">{t('settings.pov.title')}</h2>
        <ChevronDown size={16} className={`settings-section-chevron${open ? '' : ' settings-section-chevron-closed'}`} />
      </button>
      {open && (
        <div className="glass-card settings-card">
          <div className="settings-row settings-pov-row">
            <div className="settings-row-icon">
              <Eye size={18} />
            </div>
            <div className="settings-row-body">
              <p className="settings-row-description" dir="auto">{t('settings.pov.description')}</p>

              <label className="settings-pov-field settings-pov-project">
                <span>{t('settings.pov.project')}</span>
                <select className="filter-select" value={projectId} onChange={pickProject}>
                  {projects.map((project) => (
                    <option key={project.id} value={String(project.id)}>{project.name}</option>
                  ))}
                </select>
              </label>

              <div className="settings-pov-grid">
                <label className="settings-pov-field">
                  <span>{t('settings.pov.nameEn')}</span>
                  <input className="settings-text-input" dir="ltr" value={form.name_en} onChange={update('name_en')}
                    disabled={disabled} placeholder={t('settings.pov.nameEnPlaceholder')} />
                </label>
                <label className="settings-pov-field">
                  <span>{t('settings.pov.nameAr')}</span>
                  <input className="settings-text-input" dir="rtl" value={form.name_ar} onChange={update('name_ar')}
                    disabled={disabled} placeholder={t('settings.pov.nameArPlaceholder')} />
                </label>
                <label className="settings-pov-field">
                  <span>{t('settings.pov.country')}</span>
                  <input className="settings-text-input" dir="ltr" maxLength={2} value={form.country}
                    onChange={update('country')} disabled={disabled} placeholder="LB" />
                </label>
                <label className="settings-pov-field">
                  <span>{t('settings.pov.aliases')}</span>
                  <input className="settings-text-input" dir="auto" value={form.aliases} onChange={update('aliases')}
                    disabled={disabled} placeholder={t('settings.pov.aliasesPlaceholder')} />
                </label>
                <label className="settings-pov-field settings-pov-wide">
                  <span>{t('settings.pov.whoseInterests')}</span>
                  <input className="settings-text-input" dir="auto" value={form.description}
                    onChange={update('description')} disabled={disabled}
                    placeholder={t('settings.pov.whoseInterestsPlaceholder')} />
                </label>
              </div>

              <p className="settings-row-description" dir="auto">{t('settings.pov.reanalysisNote')}</p>
              {state.error && (
                <p className="settings-pov-error" role="alert" dir="auto">{state.error}</p>
              )}
            </div>
            <div className="settings-row-actions">
              {canEdit ? (
                <>
                  {state.justSaved && !dirty ? (
                    <span className="settings-saved-badge">
                      <Check size={14} /> {t('common:actions.saved')}
                    </span>
                  ) : (
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={disabled || !dirty || !hasName}
                      onClick={() => run(() => saveSentimentPov(projectId, toPayload(form)))}
                    >
                      {state.saving ? t('common:actions.saving') : t('common:actions.save')}
                    </button>
                  )}
                  {saved?.configured && (
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={disabled}
                      onClick={() => run(() => clearSentimentPov(projectId))}
                    >
                      {t('settings.pov.clear')}
                    </button>
                  )}
                </>
              ) : (
                <span className="subtitle">{t('roles.table.viewOnly')}</span>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
