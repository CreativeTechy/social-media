import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Play } from 'lucide-react';
import { startRun } from '../../api/runsApi.js';
import { getCollectionHealth } from '../../api/collectionApi.js';
import { useAuth } from '../../auth/useAuth.js';
import { translateApiError } from '../../lib/apiError.js';

/**
 * The one place a run is started (phase 09). A run is `full` (collect from the
 * project's sources, score relevance, analyze), `collect` (stop after
 * collection) or `analyze` (screen and analyze what the project already
 * holds - the only mode while online collection is off, the offline default).
 * "Re-analyze everything" widens the analysis stage from articles not yet
 * analyzed to every article.
 */
export default function StartRunPanel({ projects = [], defaultProjectId = '', onStarted }) {
  const { t } = useTranslation('analysis');
  const { t: tErrors } = useTranslation('errors');
  const { hasPermission } = useAuth();
  const navigate = useNavigate();
  const [chosenProject, setChosenProject] = useState('');
  const [mode, setMode] = useState('analyze');
  const [reanalyze, setReanalyze] = useState(false);
  const [collectionOn, setCollectionOn] = useState(false);
  const [starting, setStarting] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  const mayCollect = hasPermission('collection.run') && hasPermission('collection.view');
  const canCollect = mayCollect && collectionOn;

  // The picker's own choice wins; until then the page's project filter, else the first project.
  const projectId = chosenProject || String(defaultProjectId || projects[0]?.id || '');

  useEffect(() => {
    if (!mayCollect) return undefined;
    let cancelled = false;
    getCollectionHealth()
      .then((health) => {
        if (cancelled) return;
        const on = Boolean(health?.collection_enabled);
        setCollectionOn(on);
        if (on) setMode((current) => (current === 'analyze' ? 'full' : current));
      })
      .catch(() => { if (!cancelled) setCollectionOn(false); });
    return () => { cancelled = true; };
  }, [mayCollect]);

  const effectiveMode = canCollect ? mode : 'analyze';
  const scopeApplies = effectiveMode !== 'collect';

  const submit = async (event) => {
    event.preventDefault();
    if (!projectId) return;
    setStarting(true);
    setError('');
    setNotice('');
    try {
      const body = await startRun({
        projectId, mode: effectiveMode, scope: scopeApplies && reanalyze ? 'all' : 'pending',
      });
      setNotice(body.started ? t('unifiedRuns.start.started') : t('unifiedRuns.start.alreadyActive'));
      if (onStarted) onStarted(body);
      if (body.started && body.detail_path) navigate(body.detail_path);
    } catch (err) {
      setError(err?.code ? translateApiError(tErrors, err) : (err?.message || t('unifiedRuns.start.failed')));
    } finally {
      setStarting(false);
    }
  };

  const modes = [
    { value: 'full', disabled: !canCollect },
    { value: 'collect', disabled: !canCollect },
    { value: 'analyze', disabled: false },
  ];

  return (
    <form className="glass-card start-run-panel" onSubmit={submit} aria-label={t('unifiedRuns.start.title')}>
      <h2 className="start-run-title">{t('unifiedRuns.start.title')}</h2>
      <div className="start-run-grid">
        <label className="start-run-field">
          <span>{t('unifiedRuns.projectFilter')}</span>
          <select className="filter-select" value={projectId} onChange={(e) => setChosenProject(e.target.value)}>
            {projects.map((p) => <option key={p.id} value={String(p.id)}>{p.display_name || p.name}</option>)}
          </select>
        </label>
        <fieldset className="start-run-modes">
          <legend>{t('unifiedRuns.start.mode')}</legend>
          {modes.map(({ value, disabled }) => (
            <label key={value} className={`start-run-mode${disabled ? ' is-disabled' : ''}`}>
              <input
                type="radio" name="run-mode" value={value} checked={effectiveMode === value}
                disabled={disabled} onChange={() => setMode(value)}
              />
              <span>
                <strong>{t(`unifiedRuns.start.modes.${value}.label`)}</strong>
                <small>{t(`unifiedRuns.start.modes.${value}.hint`)}</small>
              </span>
            </label>
          ))}
        </fieldset>
        <label className="start-run-check">
          <input
            type="checkbox" checked={scopeApplies && reanalyze} disabled={!scopeApplies}
            onChange={(e) => setReanalyze(e.target.checked)}
          />
          <span>
            <strong>{t('unifiedRuns.start.reanalyze')}</strong>
            <small>{t('unifiedRuns.start.reanalyzeHint')}</small>
          </span>
        </label>
        <button type="submit" className="btn-primary" disabled={starting || !projectId}>
          <Play size={16} aria-hidden="true" /> {starting ? t('unifiedRuns.start.starting') : t('unifiedRuns.start.submit')}
        </button>
      </div>
      {mayCollect && !collectionOn ? <p className="start-run-note">{t('unifiedRuns.start.collectionOff')}</p> : null}
      {notice ? <p className="start-run-note" role="status">{notice}</p> : null}
      {error ? <div className="inline-alert inline-alert-error" role="alert" dir="auto">{error}</div> : null}
    </form>
  );
}
