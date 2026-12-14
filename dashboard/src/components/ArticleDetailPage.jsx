import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useLocation, useParams } from 'react-router-dom';
import { ArrowLeft, AlertTriangle, ExternalLink, FileText, Languages, Loader2, ScanEye, Trash2 } from 'lucide-react';
import { getArticleAnalysis, reprocessArticle, removeArticleFromProject, restoreArticleToProject } from '../api/articlesApi.js';
import { articleSourceLabel, categoryLabel, toneLabel, sentimentBadgeState, isLlmFallbackStatus } from '../lib/articleHelpers.jsx';
import { useDemographicLabels } from '../lib/demographicLabels.js';
import { formatDate, formatDateTime, formatPercent, formatLanguageName } from '../lib/i18nFormat.js';
import { useAuth } from '../auth/useAuth.js';
import ConfirmModal from './ConfirmModal';
import CertaintyPanel from './articles/CertaintyPanel.jsx';
import IncidentPanel from './articles/IncidentPanel.jsx';
import { usePageVisibility } from '../lib/pageVisibility.js';
import CollectionProvenancePanel from './collection/CollectionProvenancePanel.jsx';
import NewsDetailsPanel from './articles/NewsDetailsPanel.jsx';
import ArticleTranslation, { TranslationTargetSelect } from './articles/ArticleTranslation.jsx';
import BilingualArticleText from './articles/BilingualArticleText.jsx';
import { useArticleTranslationTarget } from '../lib/articleTranslation.js';
import { useTranslatedTexts } from '../i18n/useTranslatedTexts.js';
import { formatStoredMessage } from '../lib/storedMessage.js';
import { underScopeClaimPath } from '../lib/underScope.js';

// Bounded enum (pending/success/failed) - reuses the shared common:status.*
// labels rather than duplicating them, keeping data.analysis_status itself
// untouched (it still drives the badge's negative/positive/neutral className).
const STATUS_LABEL_KEYS = {
  pending: 'common:status.pending',
  success: 'common:status.success',
  failed: 'common:status.failed',
};

const SENTIMENT_STATE_LABEL_KEYS = {
  pending: 'sentiment.pending',
  failed: 'sentiment.failed',
  not_assessed: 'sentiment.notAssessed',
  positive: 'sentiment.positive',
  negative: 'sentiment.negative',
  neutral: 'sentiment.neutral',
  mixed: 'sentiment.mixed',
};

// articleHelpers.jsx's articleDate() is an ad hoc, locale-unaware
// toLocaleDateString() wrapper - this uses the shared, locale-explicit
// formatDate() instead (see lib/i18nFormat.js), keeping the same fallback.
function displayDate(value, locale) {
  if (!value) return null;
  return formatDate(value, locale) || value;
}

// The article's real source link (the backend's publisher_url: its own url
// when real, else the imported record's original link) - only an http(s)
// address is linked, never a document:// reference or a javascript: URL.
// Shown decoded so a percent-encoded Arabic path reads as written.
function sourceLink(value) {
  const href = typeof value === 'string' ? value.trim() : '';
  if (!/^https?:\/\//i.test(href)) return null;
  let label = href;
  try {
    label = decodeURI(href);
  } catch {
    // Malformed escapes: show the address as stored.
  }
  return { href, label };
}

// Tags a stage's value as coming from the structured-extraction LLM's own
// fallback answer (backend's 'ran_via_llm' outcome) rather than the
// dedicated HF/local classifier model, so it reads distinctly from a
// regular model-produced value.
function LlmFallbackTag({ t }) {
  return (
    <span className="badge neutral" style={{ marginLeft: 6, fontSize: '0.72rem' }} title={t('detail.llmFallbackHint')}>
      {t('detail.llmFallbackTag')}
    </span>
  );
}

// Full-page version of what used to be the "Analysis details" modal opened
// from an article card/row - a self-contained read (plus optional reprocess
// and delete actions) of one article's stored analysis and full text, now at
// its own /articles/:id URL instead of a popover so it can be linked to
// directly. Delete used to live on the card/row - it's here instead so it
// isn't one accidental click away from the list.
export default function ArticleDetailPage() {
  const { t, i18n } = useTranslation(['articles', 'common']);
  const { t: tErrors } = useTranslation('errors');
  const locale = i18n.language;
  const { articleId } = useParams();
  const { pages: optionalPages } = usePageVisibility();
  const location = useLocation();
  // Where "Back to Articles" should return to - the article list's own
  // path+query at the moment Details was clicked, so its filters/search/page
  // survive the round trip instead of resetting to the article library's
  // default view. Falls back to a bare /articles for any other way of
  // landing on this page (a direct link, a bookmark).
  const backTo = location.state?.from || '/articles';
  const { hasPermission } = useAuth();
  const canReprocess = hasPermission('pipeline.run');
  const canDelete = hasPermission('articles.delete');
  // Under Scope's claim check, prefilled with this article (phase 06).
  const canCheckClaims = hasPermission('verify.view', 'verify.run');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [data, setData] = useState(null);
  const [reprocessing, setReprocessing] = useState(false);
  const [actionMessage, setActionMessage] = useState('');
  const [showDeleteModal, setShowDeleteModal] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState('');
  // The project a removal would target. Auto-picked when the article is only
  // linked to one project; left for the user to choose from the modal's
  // dropdown when it's linked to several (the same article row can be shared
  // across projects, so "delete" has to say which link it means).
  const [selectedProjectId, setSelectedProjectId] = useState('');
  // Set right after a successful removal so the page can offer an inline
  // Undo instead of just navigating away - the article/project link still
  // exists in the trash table at this point, so restoring is instant.
  const [removedInfo, setRemovedInfo] = useState(null);
  const [restoring, setRestoring] = useState(false);
  const activeArticle = useRef(articleId);

  useEffect(() => {
    activeArticle.current = articleId;
    return () => { activeArticle.current = null; };
  }, [articleId]);

  useEffect(() => {
    if (!articleId) return undefined;
    const controller = new AbortController();
    setLoading(true);
    setError('');
    setActionMessage('');
    setRemovedInfo(null);
    getArticleAnalysis(articleId, { locale }, controller.signal)
      .then((res) => setData(res?.analysis || null))
      .catch((err) => {
        if (err?.name !== 'AbortError') setError(err?.message || t('detail.loadFailed'));
      })
      .finally(() => setLoading(false));
    return () => controller.abort();
  }, [articleId, locale, t]);

  const projects = data?.projects || [];
  const source = sourceLink(data?.publisher_url);
  // Derived at render time rather than mirrored into state via an effect:
  // whichever project selectedProjectId last pointed at, falling back to the
  // only (or first) project once the article data loads or a removal
  // changes the list.
  const effectiveProjectId = projects.some((p) => String(p.id) === String(selectedProjectId))
    ? selectedProjectId
    : String(projects[0]?.id || '');
  // A free-text region is translated for the article's own project, not
  // whichever project the dashboard happens to have selected.
  const regionLabel = useDemographicLabels([data?.region], { projectId: effectiveProjectId || null });
  // "Translate to" - the same choice as the Articles list's, so turning it on
  // there carries over here: the title, summary and full text in that
  // language beside the originals, translated for the article's own project.
  const [translateTo, setTranslateTo] = useArticleTranslationTarget();
  const activeTranslateTo = effectiveProjectId ? translateTo : '';
  // Translation runs on request only: the language remembered from the list
  // picks *what* to translate into, but nothing is sent to the model until
  // the user asks for this article (the Translate button, or choosing a
  // language here). A local/serverless model can take minutes per call, and
  // translating every opened article's title, summary and full body made
  // just looking at an article wait on it.
  const [translateRequest, setTranslateRequest] = useState('');
  const requestKey = activeTranslateTo ? `${articleId}:${activeTranslateTo}` : '';
  const translationRequested = Boolean(requestKey) && translateRequest === requestKey;
  const shownTranslateTo = translationRequested ? activeTranslateTo : '';
  const handleTranslateToChange = (value) => {
    setTranslateTo(value);
    setTranslateRequest(value ? `${articleId}:${value}` : '');
  };
  const translated = useTranslatedTexts([data?.title, data?.summary, data?.sentiment_reason, data?.pov_sentiment?.reason], {
    projectId: effectiveProjectId || null,
    locale: shownTranslateTo,
    enabled: Boolean(shownTranslateTo) && !loading,
  });

  const handleReprocess = async () => {
    if (reprocessing) return;
    setReprocessing(true);
    setActionMessage('');
    try {
      await reprocessArticle(articleId);
      setActionMessage(t('detail.reprocessSuccess'));
    } catch (err) {
      setActionMessage(err?.message || t('detail.reprocessFailed'));
    } finally {
      setReprocessing(false);
    }
  };

  const handleDelete = async () => {
    if (deleting || !effectiveProjectId) return;
    setDeleting(true);
    setDeleteError('');
    try {
      const target = projects.find((p) => String(p.id) === String(effectiveProjectId));
      await removeArticleFromProject(effectiveProjectId, articleId);
      // Stays on the page instead of navigating away - the article's row and
      // analysis are untouched, so there's something left to show, and an
      // inline Undo is only meaningful while the user is still looking at it.
      setShowDeleteModal(false);
      setRemovedInfo({ projectId: effectiveProjectId, projectName: target?.display_name || target?.name || '', projectCanonicalName: target?.name || '' });
      setData((prev) => (prev ? { ...prev, projects: prev.projects.filter((p) => String(p.id) !== String(effectiveProjectId)) } : prev));
    } catch (err) {
      setDeleteError(err?.message || t('detail.deleteFailed'));
    } finally {
      setDeleting(false);
    }
  };

  const handleUndo = async () => {
    if (restoring || !removedInfo) return;
    setRestoring(true);
    setActionMessage('');
    try {
      await restoreArticleToProject(removedInfo.projectId, articleId);
      setActionMessage(t('detail.restoredBanner', { title: data?.title || t('common.untitledArticle'), project: removedInfo.projectName }));
      setData((prev) => (prev
        ? { ...prev, projects: [...prev.projects, { id: Number(removedInfo.projectId), name: removedInfo.projectCanonicalName, display_name: removedInfo.projectName }] }
        : prev));
      setRemovedInfo(null);
    } catch (err) {
      setActionMessage(err?.message || t('detail.undoFailed'));
    } finally {
      setRestoring(false);
    }
  };

  return (
    <div className="admin-page-shell">
      <ConfirmModal
        open={showDeleteModal}
        title={t('detail.deleteModal.title')}
        message={
          projects.length > 1
            ? t('detail.deleteModal.messageMultiProject', { title: data?.title || t('common.untitledArticle') })
            : t('detail.deleteModal.messageSingleProject', {
                title: data?.title || t('common.untitledArticle'),
                project: (projects[0]?.display_name || projects[0]?.name) || '',
              })
        }
        confirmLabel={deleting ? t('detail.deleteModal.confirmLabelBusy') : t('detail.deleteModal.confirmLabel')}
        cancelLabel={t('detail.deleteModal.cancelLabel')}
        confirmDisabled={!effectiveProjectId}
        confirmButtonStyle={{
          background: 'linear-gradient(135deg, #be123c, #e03131)',
          boxShadow: '0 4px 15px rgba(255, 71, 87, 0.28)',
        }}
        onClose={() => {
          if (!deleting) setShowDeleteModal(false);
        }}
        onConfirm={handleDelete}
      >
        {projects.length > 1 ? (
          <label style={{ display: 'block', fontSize: '0.85rem', margin: '8px 0' }}>
            {t('detail.deleteProjectLabel')}
            <select
              value={effectiveProjectId}
              onChange={(e) => setSelectedProjectId(e.target.value)}
              style={{ display: 'block', width: '100%', marginTop: 4 }}
            >
              {projects.map((p) => (
                <option key={p.id} value={p.id}>{p.display_name || p.name}</option>
              ))}
            </select>
          </label>
        ) : null}
        {deleteError ? <p style={{ color: 'var(--negative)', fontSize: '0.85rem' }} dir="auto">{deleteError}</p> : null}
      </ConfirmModal>

      {removedInfo ? (
        <div className="glass-card" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, borderInlineStart: '4px solid #ff8787', marginBottom: 14 }}>
          <span dir="auto">{t('detail.removedBanner', { title: data?.title || t('common.untitledArticle'), project: removedInfo.projectName })}</span>
          <button type="button" className="btn-secondary" onClick={handleUndo} disabled={restoring}>
            {restoring ? t('detail.undoingButton') : t('detail.undoButton')}
          </button>
        </div>
      ) : null}

      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker">
            <FileText size={14} /> {t('detail.kicker')}
          </div>
          <h1 className="admin-page-title" dir="auto">{data?.title || t('detail.titleFallback')}</h1>
          {data?.title ? (
            <ArticleTranslation
              target={shownTranslateTo}
              variant="page-title"
              showHeading={false}
              status={translated.statusFor(data.title)}
              translation={translated.translationFor(data.title)}
              onRetry={() => translated.retry(data.title)}
            />
          ) : null}
          {data?.source || data?.author || data?.published ? (
            <p className="admin-page-subtitle" dir="auto">
              {[data ? articleSourceLabel(data) : null, data?.author ? t('common.byAuthor', { author: data.author }) : null, data?.published ? displayDate(data.published, locale) : null]
                .filter(Boolean)
                .join(' · ')}
            </p>
          ) : null}
          {source ? (
            <p className="admin-page-subtitle" style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
              <strong style={{ flexShrink: 0 }}>{t('detail.sourceUrlLabel')}</strong>
              <a
                href={source.href}
                target="_blank"
                rel="noopener noreferrer"
                title={t('detail.sourceUrlTitle')}
                dir="ltr"
                style={{ display: 'inline-flex', alignItems: 'center', gap: 4, minWidth: 0, overflowWrap: 'anywhere' }}
              >
                <span>{source.label}</span>
                <ExternalLink size={13} aria-hidden="true" style={{ flexShrink: 0 }} />
              </a>
            </p>
          ) : null}
        </div>
        <div className="admin-page-toolbar">
          <TranslationTargetSelect value={translateTo} onChange={handleTranslateToChange} disabled={!effectiveProjectId} />
          {activeTranslateTo && !translationRequested ? (
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTranslateRequest(requestKey)}
              disabled={loading || !data}
              title={t('translate.runTitle')}
            >
              <Languages size={16} /> {t('translate.run')}
            </button>
          ) : null}
          <Link to={backTo} className="btn-secondary" style={{ textDecoration: 'none' }}>
            <ArrowLeft size={16} className="rtl-mirror" /> {t('detail.backToArticles')}
          </Link>
          {canCheckClaims && data ? (
            <Link
              to={underScopeClaimPath(data, effectiveProjectId)}
              className="btn-secondary"
              style={{ textDecoration: 'none' }}
              title={t('detail.checkClaimsTitle')}
            >
              <ScanEye size={16} aria-hidden="true" /> {t('detail.checkClaims')}
            </Link>
          ) : null}
          {canReprocess ? (
            <button type="button" className="btn-secondary" onClick={handleReprocess} disabled={reprocessing || loading}>
              {reprocessing ? t('detail.reprocessingButton') : t('detail.reprocessButton')}
            </button>
          ) : null}
          {canDelete ? (
            <button
              type="button"
              className="btn-secondary"
              style={{ color: 'var(--negative)', borderColor: 'var(--negative-rule)' }}
              onClick={() => setShowDeleteModal(true)}
              // Gated on `data`, not just `loading`: a failed/404 load
              // leaves `data` null with `loading` already false, and
              // confirming a delete with no article to name and no
              // confirmed title is worse than just disabling the button.
              // Also gated on having a project left to remove it from - once
              // the article has no project links, there's nothing left for
              // this project-scoped action to do.
              disabled={loading || !data || !projects.length}
              title={
                !loading && !data
                  ? t('detail.deleteDisabledTitle')
                  : !loading && data && !projects.length
                    ? t('detail.deleteDisabledNoProject')
                    : undefined
              }
            >
              <Trash2 size={16} /> {t('detail.deleteButton')}
            </button>
          ) : null}
        </div>
      </div>

      {loading ? (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--text-light)', padding: '24px 0' }}>
          <Loader2 size={18} className="spin" /> {t('detail.loading')}
        </div>
      ) : error ? (
        <div className="glass-card" style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--negative)', borderInlineStart: '4px solid var(--negative)' }}>
          <AlertTriangle size={18} /> <span dir="auto">{error}</span>
        </div>
      ) : !data ? (
        <div className="glass-card">
          <p className="subtitle">{t('detail.noData')}</p>
        </div>
      ) : (
        <div className="glass-card" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <span
              className={`badge ${
                data.analysis_status === 'failed' ? 'negative' : data.analysis_status === 'success' ? 'positive' : 'neutral'
              }`}
            >
              {t(STATUS_LABEL_KEYS[data.analysis_status] || 'common:status.unknown')}
            </span>
            {data.analysis_error ? <span className="badge negative" dir="auto">{formatStoredMessage(tErrors, data.analysis_error, { language: i18n.language })}</span> : null}
          </div>

          {data.summary ? <p className="article-summary" dir="auto">{data.summary}</p> : null}
          {data.summary ? (
            <ArticleTranslation
              target={shownTranslateTo}
              status={translated.statusFor(data.summary)}
              translation={translated.translationFor(data.summary)}
              onRetry={() => translated.retry(data.summary)}
            />
          ) : null}

          <div>
            <strong>{t('detail.sentimentLabel')}</strong>{' '}
            <span className={`badge ${sentimentBadgeState(data)}`}>
              {t(SENTIMENT_STATE_LABEL_KEYS[sentimentBadgeState(data)] || 'sentiment.notAssessed')}
            </span>
            {isLlmFallbackStatus(data.sentiment_status) ? <LlmFallbackTag t={t} /> : null}
            {formatPercent(data.confidence?.sentiment, locale) && (
              <span style={{ marginLeft: 6, color: 'var(--text-light)', fontSize: '0.85rem' }}>
                {data.confidence?.sentiment_low_confidence
                  ? t('detail.confidenceLowConfidence', { pct: formatPercent(data.confidence.sentiment, locale) })
                  : t('detail.confidence', { pct: formatPercent(data.confidence.sentiment, locale) })}
              </span>
            )}
            {data.market_report ? (
              <span className="badge neutral" style={{ marginLeft: 6 }} title={t(data.market_report_excluded ? 'detail.marketReportHint' : 'detail.marketReportCountedHint')}>
                {t('detail.marketReport')}
              </span>
            ) : null}
            {data.sentiment_reason ? (
              <>
                <p className="article-sentiment-reason" dir="auto" style={{ margin: '4px 0 0', color: 'var(--text-light)', fontSize: '0.85rem' }}>
                  {data.sentiment_reason}
                </p>
                <ArticleTranslation
                  target={shownTranslateTo}
                  status={translated.statusFor(data.sentiment_reason)}
                  translation={translated.translationFor(data.sentiment_reason)}
                  onRetry={() => translated.retry(data.sentiment_reason)}
                />
              </>
            ) : null}
          </div>
          {/* The reading from the project's point of view (backend
              services/projects/sentiment_pov.py), judged in the same call. */}
          {data.pov_sentiment?.label ? (
            <div>
              <strong>{t('detail.povSentimentLabel', { name: data.pov_sentiment.pov_name })}</strong>{' '}
              <span className={`badge ${data.pov_sentiment.label}`}>
                {t(SENTIMENT_STATE_LABEL_KEYS[data.pov_sentiment.label] || 'sentiment.neutral')}
              </span>
              {data.pov_sentiment.reason ? (
                <>
                  <p className="article-sentiment-reason" dir="auto" style={{ margin: '4px 0 0', color: 'var(--text-light)', fontSize: '0.85rem' }}>
                    {data.pov_sentiment.reason}
                  </p>
                  <ArticleTranslation
                    target={shownTranslateTo}
                    status={translated.statusFor(data.pov_sentiment.reason)}
                    translation={translated.translationFor(data.pov_sentiment.reason)}
                    onRetry={() => translated.retry(data.pov_sentiment.reason)}
                  />
                </>
              ) : null}
            </div>
          ) : null}
          {data.stance && data.stance.position !== 'not_applicable' ? (
            <div>
              <strong>{t('detail.stanceLabel')}</strong>{' '}
              <span className={`badge stance-badge ${data.stance.position}`}>{t(`stance.${data.stance.position}`)}</span>{' '}
              <span dir="auto" style={{ color: 'var(--text-light)', fontSize: '0.85rem' }}>
                {t('detail.stanceToward', { target: data.stance.target })}
              </span>
            </div>
          ) : null}
          <div>
            <strong>{t('detail.categoryLabel')}</strong>{' '}
            {data.classification_status === 'ran' || data.classification_status === 'ran_via_llm'
              || !Object.prototype.hasOwnProperty.call(data, 'classification_status')
              ? categoryLabel(t, data.article_category)
              : t('sentiment.notAssessed')}
            {isLlmFallbackStatus(data.category_status) ? <LlmFallbackTag t={t} /> : null}
            {formatPercent(data.confidence?.category, locale) && (
              <span style={{ marginLeft: 6, color: 'var(--text-light)', fontSize: '0.85rem' }}>
                {t('detail.confidence', { pct: formatPercent(data.confidence.category, locale) })}
              </span>
            )}
          </div>
          <div>
            <strong>{t('detail.writerToneLabel')}</strong> {toneLabel(t, data.writer_tone)}
            {isLlmFallbackStatus(data.writer_tone_status) ? <LlmFallbackTag t={t} /> : null}
            {formatPercent(data.confidence?.writer_tone, locale) && (
              <span style={{ marginLeft: 6, color: 'var(--text-light)', fontSize: '0.85rem' }}>
                {t('detail.confidence', { pct: formatPercent(data.confidence.writer_tone, locale) })}
              </span>
            )}
          </div>
          <div>
            <strong>{t('detail.articleToneLabel')}</strong> {toneLabel(t, data.article_tone)}
            {isLlmFallbackStatus(data.article_tone_status) ? <LlmFallbackTag t={t} /> : null}
            {formatPercent(data.confidence?.article_tone, locale) && (
              <span style={{ marginLeft: 6, color: 'var(--text-light)', fontSize: '0.85rem' }}>
                {t('detail.confidence', { pct: formatPercent(data.confidence.article_tone, locale) })}
              </span>
            )}
          </div>
          <div>
            <strong>{t('detail.overallToneLabel')}</strong> {toneLabel(t, data.overall_tone)}
          </div>
          <div>
            <strong>{t('detail.regionLabel')}</strong> {regionLabel(data.region)}
            {formatPercent(data.confidence?.region, locale) && (
              <span style={{ marginLeft: 6, color: 'var(--text-light)', fontSize: '0.85rem' }}>
                {t('detail.confidence', { pct: formatPercent(data.confidence.region, locale) })}
              </span>
            )}
          </div>
          {data.source_language ? (
            <div>
              <strong>{t('detail.sourceLanguageLabel')}</strong> {formatLanguageName(data.source_language, locale)}
              {formatPercent(data.source_language_confidence, locale) && (
                <span style={{ marginLeft: 6, color: 'var(--text-light)', fontSize: '0.85rem' }}>
                  {t('detail.confidence', { pct: formatPercent(data.source_language_confidence, locale) })}
                </span>
              )}
            </div>
          ) : null}

          <div style={{ fontSize: '0.82rem', color: 'var(--text-light)', borderTop: '1px solid rgb(var(--ink-rgb) / 0.08)', paddingTop: 10 }}>
            <div>
              {t('detail.modelsLine', {
                sentiment: data.models?.sentiment || t('detail.notApplicable'),
                classification: data.models?.classification || t('detail.notApplicable'),
                extraction: data.models?.extraction || t('detail.notApplicable'),
              })}
            </div>
            <div style={{ marginTop: 4 }}>
              {t('detail.attemptsLine', {
                count: data.processing?.attempt_count ?? 0,
                lastRun: data.processing?.finished_at ? formatDateTime(data.processing.finished_at, locale) : t('detail.notYet'),
              })}
            </div>
          </div>

          {actionMessage ? <p style={{ fontSize: '0.85rem', color: 'var(--text-light)' }} dir="auto">{actionMessage}</p> : null}
        </div>
      )}

      {!loading && !error && data?.analysis_status === 'success' ? <NewsDetailsPanel article={data} /> : null}

      {!loading && !error && data?.analysis_status === 'success' && effectiveProjectId ? (
        <CertaintyPanel projectId={effectiveProjectId} articleId={articleId} />
      ) : null}

      {/* The incident card goes with the Incidents page when Settings hides it. */}
      {optionalPages.incidents && !loading && !error && data?.analysis_status === 'success' && effectiveProjectId ? (
        <IncidentPanel projectId={effectiveProjectId} articleId={articleId} />
      ) : null}

      {!loading && !error && data ? <CollectionProvenancePanel articleId={articleId} /> : null}

      {!loading && !error && data?.text ? (
        <div className="glass-card" style={{ marginTop: 18 }}>
          <h3 className="run-detail-section-title">{t('detail.fullArticleHeading')}</h3>
          <BilingualArticleText text={data.text} target={shownTranslateTo} projectId={effectiveProjectId || null} />
        </div>
      ) : null}
    </div>
  );
}
