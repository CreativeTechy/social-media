import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { getArticleCollectionProvenance } from '../../api/collectionApi.js';
import { formatDateTime } from '../../lib/i18nFormat.js';
import '../../styles/Collection.css';

/**
 * Article page: how this article first arrived (upload / import / collection)
 * and every collection observation of it, each linking to its collection run.
 * Renders nothing for an article collection never saw and that has no
 * recorded origin (an older database, or no permission).
 */
export default function CollectionProvenancePanel({ articleId }) {
  const { t, i18n } = useTranslation('collection');
  const locale = i18n.language;
  // Keyed by article so a previous article's provenance is never shown
  // while the next one loads (no reset inside the effect).
  const [loaded, setLoaded] = useState({ articleId: null, payload: null });

  useEffect(() => {
    let cancelled = false;
    getArticleCollectionProvenance(articleId)
      .then((payload) => { if (!cancelled) setLoaded({ articleId, payload }); })
      .catch(() => { if (!cancelled) setLoaded({ articleId, payload: null }); });
    return () => { cancelled = true; };
  }, [articleId]);

  const data = loaded.articleId === articleId ? loaded.payload : null;
  if (!data || (!data.origin && !(data.observations || []).length)) return null;
  const { origin, observations = [] } = data;

  return (
    <section className="collection-provenance" style={{ marginTop: 18 }} aria-labelledby={`collection-provenance-${articleId}`}>
      <h2 id={`collection-provenance-${articleId}`}>{t('provenance.title')}</h2>
      {origin && (
        <p>
          {t(`provenance.firstSeen.${origin.first_seen_kind}`, { defaultValue: origin.first_seen_kind })}
          {' · '}
          {formatDateTime(origin.first_seen_at, locale)}
          {origin.first_seen_collection_run_id && (
            <>
              {' · '}
              <Link to={`/collection-runs/${origin.first_seen_collection_run_id}`}>{t('provenance.openRun')}</Link>
            </>
          )}
        </p>
      )}
      {observations.length > 0 && (
        <ul className="collection-observation-list">
          {observations.map((obs) => (
            <li key={obs.id}>
              <span>{formatDateTime(obs.observed_at, locale)}</span>
              <span dir="ltr">{obs.source_url}</span>
              {obs.content_changed && <span className="collection-muted">{t('run.contentChanged')}</span>}
              {obs.collection_run_id && (
                <Link to={`/collection-runs/${obs.collection_run_id}`}>{t('provenance.openRun')}</Link>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
