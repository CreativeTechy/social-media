import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Check, Search, X } from 'lucide-react';

/**
 * Picks a schedule's projects as a draft: nothing is saved until Save, so
 * ticking five projects is one request rather than five.
 */
export default function ProjectPicker({ projects, selected, busy, onSave, onCancel }) {
  const { t } = useTranslation('admin');
  const [draft, setDraft] = useState(() => new Set(selected));
  const [query, setQuery] = useState('');

  const shown = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    if (!needle) return projects;
    return projects.filter((project) => (project.name || '').toLocaleLowerCase().includes(needle));
  }, [projects, query]);

  const toggle = (id) => {
    setDraft((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const changed = draft.size !== selected.length || selected.some((id) => !draft.has(id));

  return (
    <div className="srp">
      <div className="srp-toolbar">
        {projects.length > 6 && (
          <label className="srp-search">
            <Search size={14} aria-hidden="true" />
            <input
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t('scheduledReports.picker.search')}
              aria-label={t('scheduledReports.picker.search')}
            />
          </label>
        )}
        <div className="srp-bulk">
          <button type="button" className="sr-link" onClick={() => setDraft(new Set(projects.map((p) => p.id)))}>
            {t('scheduledReports.picker.all')}
          </button>
          <span aria-hidden="true">·</span>
          <button type="button" className="sr-link" onClick={() => setDraft(new Set())}>
            {t('scheduledReports.picker.none')}
          </button>
        </div>
      </div>

      <div className="srp-list" role="group" aria-label={t('scheduledReports.picker.label')}>
        {shown.length === 0 ? (
          <span className="subtitle srp-empty">{t('scheduledReports.picker.noMatch')}</span>
        ) : shown.map((project) => {
          const on = draft.has(project.id);
          return (
            <label key={project.id} className={`srp-option${on ? ' srp-option-on' : ''}`}>
              <input type="checkbox" checked={on} onChange={() => toggle(project.id)} />
              <span className="srp-check" aria-hidden="true">{on && <Check size={12} strokeWidth={3} />}</span>
              <span className="srp-name" dir="auto">{project.name || `#${project.id}`}</span>
            </label>
          );
        })}
      </div>

      <div className="srp-actions">
        <span className="subtitle">{t('scheduledReports.picker.count', { count: draft.size })}</span>
        <button type="button" className="btn-secondary sr-btn" onClick={onCancel} disabled={busy}>
          <X size={14} /> {t('scheduledReports.picker.cancel')}
        </button>
        <button
          type="button"
          className="btn-primary sr-btn"
          disabled={busy || !changed}
          onClick={() => onSave(projects.filter((p) => draft.has(p.id)).map((p) => p.id))}
        >
          <Check size={14} /> {t('scheduledReports.picker.save')}
        </button>
      </div>
    </div>
  );
}
