import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { getSourceDiagnostics } from '../../api/collectionSourcesApi.js';
import { formatDateTime, formatNumber } from '../../lib/i18nFormat.js';
import CollectionStatusBadge from './CollectionStatusBadge.jsx';

/**
 * One source's recent per-run outcomes (only runs of projects the user can
 * see - the server filters): status, HTTP status, network-guard block, fetch
 * note or error, and counts, with a summary line on top.
 */
export default function SourceDiagnostics({ source, onClose }) {
  const { t, i18n } = useTranslation('collectionSources');
  const locale = i18n.language;
  const [state, setState] = useState({ sourceId: null, data: null, error: '' });

  useEffect(() => {
    let cancelled = false;
    getSourceDiagnostics(source.id)
      .then((data) => { if (!cancelled) setState({ sourceId: source.id, data, error: '' }); })
      .catch((err) => { if (!cancelled) setState({ sourceId: source.id, data: null, error: err.message || t('errors.diagnostics') }); });
    return () => { cancelled = true; };
  }, [source.id, t]);

  const ready = state.sourceId === source.id;
  const rows = state.data?.diagnostics || [];
  const summary = state.data?.summary;

  return (
    <section className="collection-card sources-diagnostics" aria-labelledby="source-diagnostics-title">
      <div className="collection-card-head">
        <h2 id="source-diagnostics-title">{t('diag.title', { name: source.name || source.url })}</h2>
        <button type="button" className="collection-link-button" onClick={onClose}>{t('diag.close')}</button>
      </div>
      {!ready && <p className="collection-muted">{t('diag.loading')}</p>}
      {ready && state.error && <p className="collection-error" role="alert">{state.error}</p>}
      {ready && !state.error && !rows.length && <p className="collection-empty">{t('diag.empty')}</p>}
      {ready && summary && rows.length > 0 && (
        <>
          <p className="collection-muted">
            {t('diag.summary', {
              runs: formatNumber(summary.runs, locale),
              failed: formatNumber(summary.failed, locale),
              blocked: formatNumber(summary.network_blocked, locale),
              articles: formatNumber(summary.articles_new, locale),
            })}
          </p>
          {summary.consecutive_failures > 1 && (
            <p className="discovery-notice">{t('diag.streak', { count: summary.consecutive_failures })}</p>
          )}
          <table className="collection-table">
            <thead>
              <tr>
                <th scope="col">{t('diag.when')}</th>
                <th scope="col">{t('diag.project')}</th>
                <th scope="col">{t('diag.status')}</th>
                <th scope="col">{t('diag.http')}</th>
                <th scope="col">{t('diag.seen')}</th>
                <th scope="col">{t('diag.new')}</th>
                <th scope="col">{t('diag.note')}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={`${row.run_id}:${row.source_key}`}>
                  <td>
                    <Link to={`/collection-runs/${row.run_id}`}>
                      {formatDateTime(row.finished_at || row.started_at || row.run_created_at, locale)}
                    </Link>
                  </td>
                  <td>{row.project_name || (row.project_id ? `#${row.project_id}` : '')}</td>
                  <td><CollectionStatusBadge status={row.status} /></td>
                  <td>{row.http_status ?? ''}</td>
                  <td>{formatNumber(row.items_seen, locale)}</td>
                  <td>{formatNumber(row.articles_new, locale)}</td>
                  <td>
                    {row.network_blocked && <span className="discovery-tag">{t('diag.blocked')}</span>}{' '}
                    {[row.fetch_note, row.error].filter(Boolean).join(' - ')}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </section>
  );
}
