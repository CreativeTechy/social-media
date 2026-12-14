import { useEffect, useState } from 'react';
import { Link, Navigate, useLocation, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { lookupRun } from '../api/runsApi.js';

/**
 * `/collection-runs/:runId` - old links to a collection run (provenance panels,
 * source diagnostics, bookmarks). A collection run that was part of a run
 * (phase 09) opens that run's page; a standalone one from before has no page of
 * its own any more, so it gets a pointer to the Runs list.
 */
export default function CollectionRunRedirect() {
  const { runId } = useParams();
  const { pathname } = useLocation();
  const { t } = useTranslation('analysis');
  const [state, setState] = useState({ runId: null, path: null });

  useEffect(() => {
    let cancelled = false;
    lookupRun(runId)
      .then((body) => {
        const match = (body.matches || []).find((m) => m.kind === 'collection');
        if (!cancelled) setState({ runId, path: match?.detail_path || null });
      })
      .catch(() => { if (!cancelled) setState({ runId, path: null }); });
    return () => { cancelled = true; };
  }, [runId]);

  if (state.runId !== runId) {
    return <div className="admin-page-shell"><p className="admin-page-subtitle">{t('unifiedRuns.lookup.loading')}</p></div>;
  }
  if (state.path && state.path !== pathname) return <Navigate to={state.path} replace />;
  return (
    <div className="admin-page-shell">
      <h1 className="admin-page-title">{t('unifiedRuns.lookup.standaloneTitle')}</h1>
      <p className="admin-page-subtitle">{t('unifiedRuns.lookup.standaloneBody')}</p>
      <Link to="/runs" className="btn-secondary">{t('unifiedRuns.lookup.back')}</Link>
    </div>
  );
}
