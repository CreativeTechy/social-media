import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { applyDefaultSources, getDefaultSourcesStatus } from '../../api/collectionSourcesApi.js';
import { formatNumber } from '../../lib/i18nFormat.js';

/**
 * "Use default sources" for one project: links the shipped default source
 * pack (opt-in, idempotent - re-applying only links what is missing) and
 * shows whether the project uses it. Rendered only for users who may create
 * and edit sources (the caller checks).
 */
export default function DefaultSourcesAction({ projectId, onApplied }) {
  const { t, i18n } = useTranslation('collectionSources');
  const locale = i18n.language;
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    if (!projectId) return undefined;
    let cancelled = false;
    getDefaultSourcesStatus(projectId)
      .then((next) => { if (!cancelled) setStatus({ ...next, projectId }); })
      .catch(() => { if (!cancelled) setStatus(null); });
    return () => { cancelled = true; };
  }, [projectId]);

  const current = status?.projectId === projectId ? status : null;

  const apply = async () => {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const result = await applyDefaultSources(projectId);
      setStatus({ uses_default_sources: result.uses_default_sources, total: result.total, linked: result.linked, projectId });
      setMessage(t('defaults.applied', {
        created: formatNumber(result.created, locale),
        linked: formatNumber(result.newly_linked, locale),
        already: formatNumber(result.already_linked, locale),
      }));
      if (onApplied) onApplied(result.sources || []);
    } catch (err) {
      setError(err.message || t('defaults.failed'));
    } finally {
      setBusy(false);
    }
  };

  const inUse = Boolean(current?.uses_default_sources);
  return (
    <div className="discovery-actions">
      <button type="button" onClick={apply} disabled={busy || !projectId}>
        {inUse ? t('defaults.reapply') : t('defaults.use')}
      </button>
      {inUse && !message && (
        <span className="collection-muted">
          {t('defaults.inUse', { linked: formatNumber(current.linked, locale), total: formatNumber(current.total, locale) })}
        </span>
      )}
      {message && <span className="discovery-success" role="status">{message}</span>}
      {error && <span className="collection-error" role="alert">{error}</span>}
    </div>
  );
}
