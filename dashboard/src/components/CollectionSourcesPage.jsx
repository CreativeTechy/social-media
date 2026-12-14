import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../auth/useAuth.js';
import {
  SOURCE_TYPES,
  createSource,
  deleteSource,
  linkSource,
  listLastOutcomes,
  listSources,
  unlinkSource,
  updateSource,
} from '../api/collectionSourcesApi.js';
import { formatDateTime } from '../lib/i18nFormat.js';
import CollectionStatusBadge from './collection/CollectionStatusBadge.jsx';
import SourceDiagnostics from './collection/SourceDiagnostics.jsx';
import SourceForm from './collection/SourceForm.jsx';
import '../styles/Collection.css';
import '../styles/CollectionSources.css';

/**
 * Every collection source the user can see (/collection/sources): type,
 * enabled state, linked projects and last outcome, with create/edit for every
 * source type, enable/disable, delete with confirmation, project linking and
 * a per-source diagnostics section. Actions are hidden without the matching
 * sources.* permission; the server enforces them regardless.
 */
export default function CollectionSourcesPage({ projects = [] }) {
  const { t, i18n } = useTranslation('collectionSources');
  const locale = i18n.language;
  const { hasPermission } = useAuth();
  const canCreate = hasPermission('sources.create');
  const canUpdate = hasPermission('sources.update');
  const canDelete = hasPermission('sources.delete');

  const [sources, setSources] = useState([]);
  const [outcomes, setOutcomes] = useState({});
  const [outcomesFailed, setOutcomesFailed] = useState(false);
  const [status, setStatus] = useState('loading'); // loading | ready | error
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [query, setQuery] = useState('');
  const [typeFilter, setTypeFilter] = useState('');
  const [editing, setEditing] = useState(null); // null | 'new' | source
  const [confirming, setConfirming] = useState(null);
  const [diagnosing, setDiagnosing] = useState(null);

  const projectNames = useMemo(() => new Map(projects.map((p) => [Number(p.id), p.name])), [projects]);

  const load = useCallback(async () => {
    const [sourcesResult, outcomesResult] = await Promise.allSettled([listSources(), listLastOutcomes()]);
    if (sourcesResult.status === 'rejected') {
      setLoadError(sourcesResult.reason?.message || t('errors.load'));
      setStatus('error');
      return;
    }
    setSources(sourcesResult.value);
    if (outcomesResult.status === 'fulfilled') {
      setOutcomes(outcomesResult.value);
      setOutcomesFailed(false);
    } else {
      setOutcomesFailed(true);
    }
    setStatus('ready');
  }, [t]);

  useEffect(() => {
    let cancelled = false;
    Promise.allSettled([listSources(), listLastOutcomes()]).then(([sourcesResult, outcomesResult]) => {
      if (cancelled) return;
      if (sourcesResult.status === 'rejected') {
        setLoadError(sourcesResult.reason?.message || t('errors.load'));
        setStatus('error');
        return;
      }
      setSources(sourcesResult.value);
      if (outcomesResult.status === 'fulfilled') setOutcomes(outcomesResult.value);
      else setOutcomesFailed(true);
      setStatus('ready');
    });
    return () => { cancelled = true; };
  }, [t]);

  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return sources.filter((source) => (
      (!typeFilter || source.source_type === typeFilter)
      && (!needle || `${source.name || ''} ${source.url}`.toLowerCase().includes(needle))
    ));
  }, [sources, query, typeFilter]);

  const run = async (action, fallbackMessage) => {
    setBusy(true);
    setError('');
    try {
      await action();
      await load();
      return true;
    } catch (err) {
      setError(err.status === 409 ? t('errors.duplicate') : err.message || fallbackMessage);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const save = async (payload, projectIds) => {
    const ok = await run(async () => {
      if (editing === 'new') {
        const created = await createSource(payload);
        for (const projectId of projectIds) {
          await linkSource(projectId, created.id);
        }
      } else {
        await updateSource(editing.id, payload);
      }
    }, t('errors.save'));
    if (ok) setEditing(null);
  };

  const toggleEnabled = (source) => run(() => updateSource(source.id, { enabled: !source.enabled }), t('errors.save'));

  const remove = async (source) => {
    const ok = await run(() => deleteSource(source.id), t('errors.delete'));
    if (ok) {
      setConfirming(null);
      if (diagnosing?.id === source.id) setDiagnosing(null);
    }
  };

  const link = (source, projectId) => run(() => linkSource(projectId, source.id), t('errors.link'));
  const unlink = (source, projectId) => run(() => unlinkSource(projectId, source.id), t('errors.link'));

  return (
    <section className="collection-page" aria-labelledby="collection-sources-title">
      <header className="collection-header">
        <div>
          <p className="collection-breadcrumb"><Link to="/collection">{t('back')}</Link></p>
          <h1 id="collection-sources-title">{t('title')}</h1>
          <p className="collection-subtitle">{t('subtitle')}</p>
        </div>
        {canCreate && editing !== 'new' && (
          <button type="button" onClick={() => setEditing('new')} disabled={busy}>{t('new')}</button>
        )}
      </header>

      {error && <p className="collection-error" role="alert">{error}</p>}

      {editing && (
        <section className="collection-card" aria-labelledby="source-form-title">
          <h2 id="source-form-title">{editing === 'new' ? t('form.createTitle') : t('form.editTitle')}</h2>
          <SourceForm
            key={editing === 'new' ? 'new' : editing.id}
            source={editing === 'new' ? null : editing}
            projects={canUpdate ? projects : []}
            busy={busy}
            onSubmit={save}
            onCancel={() => setEditing(null)}
          />
        </section>
      )}

      {diagnosing && <SourceDiagnostics source={diagnosing} onClose={() => setDiagnosing(null)} />}

      <section className="collection-card" aria-label={t('title')}>
        <div className="sources-toolbar">
          <label>
            <span>{t('search')}</span>
            <input type="search" value={query} placeholder={t('searchPlaceholder')} onChange={(e) => setQuery(e.target.value)} />
          </label>
          <label>
            <span>{t('columns.type')}</span>
            <select value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}>
              <option value="">{t('allTypes')}</option>
              {SOURCE_TYPES.map((type) => <option key={type} value={type}>{t(`types.${type}`)}</option>)}
            </select>
          </label>
        </div>

        {status === 'loading' && <p className="collection-muted">{t('loading')}</p>}
        {status === 'error' && (
          <div role="alert">
            <p className="collection-error">{loadError}</p>
            <button type="button" onClick={() => { setStatus('loading'); load(); }}>{t('retry')}</button>
          </div>
        )}
        {status === 'ready' && outcomesFailed && <p className="discovery-notice">{t('outcomesUnavailable')}</p>}
        {status === 'ready' && !sources.length && <p className="collection-empty">{t('empty')}</p>}
        {status === 'ready' && sources.length > 0 && !visible.length && <p className="collection-empty">{t('emptyFiltered')}</p>}

        {status === 'ready' && visible.length > 0 && (
          <div className="collection-table-scroll">
          <table className="collection-table sources-table">
            <thead>
              <tr>
                <th scope="col">{t('columns.source')}</th>
                <th scope="col">{t('columns.type')}</th>
                <th scope="col">{t('columns.state')}</th>
                <th scope="col">{t('columns.projects')}</th>
                <th scope="col">{t('columns.lastOutcome')}</th>
                <th scope="col">{t('columns.actions')}</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((source) => {
                const outcome = outcomes[String(source.id)];
                const linked = source.project_ids || [];
                const linkable = projects.filter((p) => !linked.includes(Number(p.id)));
                const label = source.name || source.url;
                return (
                  <tr key={source.id}>
                    <td>
                      <div className="sources-name">
                        <strong>{label}</strong>
                        <span className="collection-muted" dir="ltr">{source.url}</span>
                      </div>
                    </td>
                    <td>{t(`types.${source.source_type}`, { defaultValue: source.source_type })}</td>
                    <td className={source.enabled ? '' : 'sources-state--off'}>
                      {source.enabled ? t('enabled') : t('disabled')}
                    </td>
                    <td>
                      {linked.length === 0 && <span className="collection-muted">{t('noProjects')}</span>}
                      <ul className="sources-chips">
                        {linked.map((projectId) => {
                          const name = projectNames.get(projectId) || `#${projectId}`;
                          return (
                            <li key={projectId} className="sources-chip">
                              {name}
                              {canUpdate && (
                                <button type="button" aria-label={t('unlinkFrom', { project: name })}
                                  onClick={() => unlink(source, projectId)} disabled={busy}>×</button>
                              )}
                            </li>
                          );
                        })}
                      </ul>
                      {canUpdate && linkable.length > 0 && (
                        <select aria-label={t('linkTo')} value="" disabled={busy}
                          onChange={(e) => e.target.value && link(source, Number(e.target.value))}>
                          <option value="">{t('linkTo')}</option>
                          {linkable.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                        </select>
                      )}
                    </td>
                    <td>
                      {outcome ? (
                        <>
                          <CollectionStatusBadge status={outcome.status} />
                          <div className="collection-muted">
                            {formatDateTime(outcome.finished_at || outcome.started_at || outcome.run_created_at, locale)}
                          </div>
                        </>
                      ) : <span className="collection-muted">{t('neverRun')}</span>}
                    </td>
                    <td>
                      <div className="sources-actions">
                        <button type="button" className="collection-link-button" onClick={() => setDiagnosing(source)}>
                          {t('diagnostics')}
                        </button>
                        {canUpdate && (
                          <>
                            <button type="button" className="collection-link-button" disabled={busy}
                              onClick={() => toggleEnabled(source)}>
                              {source.enabled ? t('disable') : t('enable')}
                            </button>
                            <button type="button" className="collection-link-button" disabled={busy}
                              onClick={() => setEditing(source)}>
                              {t('edit')}
                            </button>
                          </>
                        )}
                        {canDelete && confirming !== source.id && (
                          <button type="button" className="collection-link-button" disabled={busy}
                            onClick={() => setConfirming(source.id)}>
                            {t('delete')}
                          </button>
                        )}
                      </div>
                      {canDelete && confirming === source.id && (
                        <div className="sources-confirm" role="alertdialog" aria-label={t('delete')}>
                          <span>{t('confirmDelete', { name: label })}</span>
                          <button type="button" onClick={() => remove(source)} disabled={busy}>{t('confirm')}</button>
                          <button type="button" className="collection-link-button" onClick={() => setConfirming(null)}>
                            {t('cancel')}
                          </button>
                        </div>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          </div>
        )}
      </section>
    </section>
  );
}
