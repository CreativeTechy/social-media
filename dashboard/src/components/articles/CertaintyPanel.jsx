import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { Info, Loader2, RefreshCw } from 'lucide-react';
import { getArticleCertainty, recomputeProjectCertainty } from '../../api/articlesApi.js';
import { useAuth } from '../../auth/useAuth.js';
import CertaintyBadge from './CertaintyBadge.jsx';

// The one sentence shown under the level: a reason that overrode the ideas
// (hedged wording, no ideas at all) wins over the level's own explanation.
const OVERRIDING_REASONS = ['hedged_wording', 'no_ideas_source_only', 'only_opinion_or_forecast'];

function primaryReason(t, certainty) {
  const override = OVERRIDING_REASONS.find((reason) => (certainty.reasons || []).includes(reason));
  return override ? t(`certainty.reasons.${override}`) : t(`certainty.levelHints.${certainty.level}`);
}

function SourceChip({ source, currentArticleId }) {
  const { t } = useTranslation(['articles', 'sources']);
  const others = source.articles.filter((article) => String(article.id) !== String(currentArticleId));
  const target = others[0];
  const tier = t(`sources:trustTier.${source.tier}`, { defaultValue: source.tier });
  const title = source.articles.map((article) => article.title).filter(Boolean).join('\n');
  const content = (
    <>
      <span className={`certainty-tier-dot ${source.tier}`} aria-hidden="true" />
      <span dir="auto">{source.label}</span>
      {source.articles.length > 1 ? <span className="certainty-source-count">×{source.articles.length}</span> : null}
      <span className="sr-only">{tier}</span>
    </>
  );
  const className = `certainty-source${source.is_own ? ' own' : ''}`;
  const chipTitle = [`${tier}${source.is_own ? ` · ${t('certainty.thisSource')}` : ''}`, title].filter(Boolean).join('\n');
  return target ? (
    <Link className={className} to={`/articles/${target.id}`} title={chipTitle}>{content}</Link>
  ) : (
    <span className={className} title={chipTitle}>{content}</span>
  );
}

// The article page's certainty card: the level and its reason, then each
// idea with every independent source that states it.
export default function CertaintyPanel({ projectId, articleId }) {
  const { t } = useTranslation('articles');
  const { hasPermission } = useAuth();
  const [certainty, setCertainty] = useState(null);
  const [loaded, setLoaded] = useState(false);
  const [recomputing, setRecomputing] = useState(false);
  const [error, setError] = useState('');
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    if (!projectId || !articleId) return undefined;
    const controller = new AbortController();
    getArticleCertainty(projectId, articleId, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        setCertainty(data?.certainty || null);
        setLoaded(true);
      })
      .catch((err) => {
        if (err?.name === 'AbortError' || controller.signal.aborted) return;
        setCertainty(null);
        setLoaded(true);
      });
    return () => controller.abort();
  }, [projectId, articleId, reloadToken]);

  const recompute = async () => {
    setRecomputing(true);
    setError('');
    try {
      await recomputeProjectCertainty(projectId);
      setReloadToken((value) => value + 1);
    } catch {
      setError(t('certainty.recomputeFailed'));
    } finally {
      setRecomputing(false);
    }
  };

  if (!projectId || !loaded) return null;
  const ideas = certainty?.ideas || [];

  return (
    <section className="glass-card certainty-panel" aria-labelledby="certainty-heading">
      <header className="certainty-header">
        <h3 id="certainty-heading" className="certainty-title">
          {t('certainty.heading')}
          <span className="certainty-info" title={t('certainty.disclaimer')} aria-label={t('certainty.disclaimer')} role="img">
            <Info size={14} aria-hidden="true" />
          </span>
        </h3>
        {certainty ? <CertaintyBadge certainty={certainty} size="large" /> : null}
        {hasPermission('pipeline.run') ? (
          <button type="button" className="btn-secondary certainty-recompute" onClick={recompute} disabled={recomputing}>
            {recomputing ? <Loader2 size={14} className="spin" /> : <RefreshCw size={14} />}
            {recomputing ? t('certainty.recomputing') : t('certainty.recompute')}
          </button>
        ) : null}
      </header>

      <p className="certainty-reason">{certainty ? primaryReason(t, certainty) : t('certainty.notComputed')}</p>
      {error ? <p className="certainty-error" role="alert">{error}</p> : null}

      {ideas.length ? (
        <ul className="certainty-ideas">
          {ideas.map((idea) => (
            <li key={idea.idea_cluster_id} className="certainty-idea">
              <div className="certainty-idea-head">
                <CertaintyBadge certainty={idea} />
                <span className="certainty-idea-text" dir="auto">{idea.idea}</span>
              </div>
              <div className="certainty-sources" aria-label={t('certainty.reportedBy')}>
                {(idea.sources || []).map((source) => (
                  <SourceChip key={`${source.label}-${source.articles[0]?.id}`} source={source} currentArticleId={articleId} />
                ))}
              </div>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
