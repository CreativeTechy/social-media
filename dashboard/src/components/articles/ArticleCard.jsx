import { useTranslation } from 'react-i18next';
import { motion } from 'framer-motion';
import { ExternalLink, Calendar, CarFront, Tag, Info } from 'lucide-react';
import {
  categoryLabel, formatMatchScore, highlightMatches,
  articleSourceLink, articleSourceLabel, sentimentBadgeState,
} from '../../lib/articleHelpers.jsx';
import { useDemographicLabels } from '../../lib/demographicLabels.js';
import CertaintyBadge from './CertaintyBadge.jsx';
import OriginBadge from './OriginBadge.jsx';
import ArticleTranslation from './ArticleTranslation.jsx';
import { useTranslatedTexts } from '../../i18n/useTranslatedTexts.js';
import { formatDate, formatDateTime, formatNumber, formatLanguageName } from '../../lib/i18nFormat.js';

// Bounded enum (positive/negative/neutral/mixed) - only the displayed label
// is translated, never the underlying article.sentiment code itself.
const SENTIMENT_KEYS = {
  positive: 'sentiment.positive',
  negative: 'sentiment.negative',
  neutral: 'sentiment.neutral',
  mixed: 'sentiment.mixed',
};

function sentimentLabel(t, sentiment) {
  if (sentiment === 'pending') return t('sentiment.pending');
  if (sentiment === 'failed') return t('sentiment.failed');
  if (sentiment === 'not_assessed') return t('sentiment.notAssessed');
  return t(SENTIMENT_KEYS[sentiment] || 'sentiment.neutral');
}

// articleHelpers.jsx's articleDate()/addedAtLabel() are ad hoc,
// locale-unaware toLocaleDateString()/toLocaleString() wrappers - these use
// the shared, locale-explicit formatters instead (see lib/i18nFormat.js),
// falling back to the same "Unknown date"/raw-value behavior those helpers had.
function displayDate(value, t, locale) {
  if (!value) return t('common.unknownDate');
  const formatted = formatDate(value, locale);
  return formatted || value;
}

function displayDateTime(value, t, locale) {
  if (!value) return t('common:misc.unknown');
  const formatted = formatDateTime(value, locale);
  return formatted || value;
}

// One card in the grid ("Cards") view mode.
// `translateTo` ('' = off) shows the title and summary in that language
// under the originals, translated for `translationProjectId`.
export default function ArticleCard({ article, search, index, isRefreshing, onShowDetails, translateTo = '', translationProjectId = null }) {
  const { t, i18n } = useTranslation(['articles', 'common']);
  const locale = i18n.language;
  const sourceLink = articleSourceLink(article);
  const sentimentState = sentimentBadgeState(article);
  const regionLabel = useDemographicLabels([article.region]);
  const summaryText = article.summary || article.insight_json?.summary || (article.text ? article.text.substring(0, 160) : '');
  const translated = useTranslatedTexts([article.title, summaryText], {
    projectId: translationProjectId,
    locale: translateTo,
    enabled: Boolean(translateTo),
  });
  return (
    <motion.div
      layout
      initial={{ opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.18, delay: Math.min((index % 12) * 0.015, 0.15) }}
      className="glass-card article-card"
      style={isRefreshing ? { opacity: 0.72, pointerEvents: 'none' } : undefined}
    >
      {/* Signal first: what the article says (sentiment) and how well it is
          backed (certainty); identity and the details action sit at the end. */}
      <div className="article-header">
        <div className="article-meta">
          <span className={`badge ${sentimentState}`}>
            {sentimentLabel(t, sentimentState)}
          </span>
          <CertaintyBadge certainty={article.certainty} />
          <OriginBadge origin={article.origin} />
        </div>
        <div className="article-header-actions">
          <span className="article-card-id" dir="ltr">#{article.id}</span>
          <button
            type="button"
            className="btn-secondary btn-ghost article-card-details"
            onClick={onShowDetails}
            title={t('card.viewAnalysisDetailsTitle')}
          >
            <Info size={14} aria-hidden="true" /> {t('card.detailsButton')}
          </button>
        </div>
      </div>

      <h3 className="article-title" dir="auto">
        {sourceLink ? (
          <a href={sourceLink} target="_blank" rel="noopener noreferrer" className="article-title-link">
            {highlightMatches(article.title || t('common.untitledArticle'), search)} <ExternalLink size={13} aria-hidden="true" className="article-title-link-icon" />
          </a>
        ) : (
          highlightMatches(article.title || t('common.untitledArticle'), search)
        )}
      </h3>
      <ArticleTranslation
        target={translateTo}
        variant="title"
        showHeading={false}
        status={translated.statusFor(article.title)}
        translation={translated.translationFor(article.title)}
        onRetry={() => translated.retry(article.title)}
      />

      <p className="article-summary" dir="auto">
        {highlightMatches(
          article.summary || article.insight_json?.summary || (article.text ? `${article.text.substring(0, 160)}...` : t('common.noSummaryAvailable')),
          search
        )}
      </p>
      <ArticleTranslation
        target={translateTo}
        status={translated.statusFor(summaryText)}
        translation={translated.translationFor(summaryText)}
        onRetry={() => translated.retry(summaryText)}
      />

      {article.insight_json?.frequent_ideas?.length ? (
        <div className="article-card-ideas">
          {article.insight_json.frequent_ideas.slice(0, 3).map((item) => (
            <span key={item.idea} className="article-card-idea" dir="auto">
              {item.idea}
            </span>
          ))}
        </div>
      ) : null}

      {(article.brands?.length > 0 || article.car_models?.length > 0) && (
        <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap', marginTop: 5 }}>
          {article.brands?.slice(0, 2).map((brand) => (
            <span key={brand} style={{ fontSize: '0.75rem', color: 'var(--ink-2)', display: 'flex', alignItems: 'center', gap: 3 }} dir="auto">
              <Tag size={12} /> {brand}
            </span>
          ))}
          {article.car_models?.slice(0, 2).map((model) => (
            <span key={model} style={{ fontSize: '0.75rem', color: 'var(--ink-2)', display: 'flex', alignItems: 'center', gap: 3 }} dir="auto">
              <CarFront size={12} /> {model}
            </span>
          ))}
        </div>
      )}

      {/* Provenance: published date + outlet, then the analysis metadata as
          one quiet line rather than a row of equal-weight tags. */}
      <div className="article-footer">
        <span className="article-footer-date">
          <Calendar size={13} aria-hidden="true" /> {displayDate(article.published, t, locale)}
        </span>
        <span dir="auto">{articleSourceLabel(article)}</span>
      </div>
      <ul className="article-card-facts">
        <li>{categoryLabel(t, article.article_category || article.category || 'general_article')}</li>
        {article.author ? (
          <li title={t('common.authorTitle')} dir="auto">{t('common.byAuthor', { author: article.author })}</li>
        ) : null}
        {article.region && article.region !== 'unknown' ? (
          <li title={t('common.regionTitle')}>{t('common.regionLabel', { region: regionLabel(article.region) })}</li>
        ) : null}
        {article.source_language ? (
          <li title={t('common.languageTitle')}>{t('common.languageLabel', { language: formatLanguageName(article.source_language, locale) })}</li>
        ) : null}
        {article.source_run_snapshot?.started_at ? (
          <li title={t('common.collectedTitle', { runId: article.source_run_snapshot.id })}>
            {t('common.collectedLabel', { date: displayDate(article.source_run_snapshot.started_at, t, locale) })}
          </li>
        ) : null}
        <li title={t('common.addedTitle')}>{t('common.addedLabel', { date: displayDateTime(article.created_at, t, locale) })}</li>
        {article.relevance_score != null && (
          <li>{t('common.scoreLabel', { score: formatNumber(article.relevance_score, locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 }) })}</li>
        )}
        {article.project_similarity_score != null && (
          <li>{t('common.projectMatchLabel', { score: formatMatchScore(article.project_similarity_score) })}</li>
        )}
      </ul>
    </motion.div>
  );
}
