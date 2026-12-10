import { useEffect, useState } from 'react';
import { Link, Navigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { lookupRun } from '../api/runsApi.js';
import { formatDateTime } from '../lib/i18nFormat.js';
import { RunKindBadge } from './RunsPage.jsx';

/**
 * `/runs/:runId` - a link that names a run without saying which kind it is.
 * One visible match opens that run's own page; an id that names both an
 * analysis run and a collection run is shown as a choice rather than
 * guessed. (Typed pages stay the canonical links: /pipeline-runs/:id is
 * analysis, /collection-runs/:id is collection.)
 */
export default function RunLookupPage() {
  const { runId } = useParams();
  const { t, i18n } = useTranslation('analysis');
  const [state, setState] = useState({ runId: null, matches: null, error: null });

  useEffect(() => {
    let cancelled = false;
    lookupRun(runId)
      .then((body) => { if (!cancelled) setState({ runId, matches: body.matches || [], error: null }); })
      .catch((err) => { if (!cancelled) setState({ runId, matches: [], error: err }); });
    return () => { cancelled = true; };
  }, [runId]);

  if (state.runId !== runId) {
    return <div className="admin-page-shell"><p className="admin-page-subtitle">{t('unifiedRuns.lookup.loading')}</p></div>;
  }
  if (state.matches.length === 1) {
    return <Navigate to={state.matches[0].detail_path} replace />;
  }
  return (
    <div className="admin-page-shell">
      <div className="admin-page-header">
        <div>
          <h1 className="admin-page-title">
            {state.matches.length > 1 ? t('unifiedRuns.lookup.ambiguousTitle') : t('unifiedRuns.lookup.notFoundTitle')}
          </h1>
          <p className="admin-page-subtitle">
            {state.matches.length > 1 ? t('unifiedRuns.lookup.ambiguousBody') : t('unifiedRuns.lookup.notFoundBody')}
          </p>
          <p className="admin-page-subtitle" dir="ltr">{runId}</p>
        </div>
      </div>
      {state.matches.length > 1 ? (
        <ul className="glass-card runs-ledger-list" style={{ padding: 16 }}>
          {state.matches.map((match) => (
            <li key={match.kind} className="runs-ledger-row">
              <RunKindBadge kind={match.kind} />
              <div className="runs-ledger-main">
                <Link to={match.detail_path} dir="auto">{match.project_name || match.project_id}</Link>
                {match.created_at ? (
                  <p className="runs-ledger-message">{t('runsList.createdAt', { datetime: formatDateTime(match.created_at, i18n.language) })}</p>
                ) : null}
              </div>
              <Link to={match.detail_path} className="btn-secondary">{t(`unifiedRuns.lookup.open.${match.kind}`)}</Link>
            </li>
          ))}
        </ul>
      ) : (
        <Link to="/runs" className="btn-secondary">{t('unifiedRuns.lookup.back')}</Link>
      )}
    </div>
  );
}
