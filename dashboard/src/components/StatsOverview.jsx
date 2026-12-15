import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useNavigate } from 'react-router-dom';
import { AlertTriangle, ArrowRight, Briefcase, CalendarRange, CircleMinus, FileText, Globe2, Languages, Lightbulb, RefreshCw, Sparkles, Tag, ThumbsDown, ThumbsUp, TrendingUp, Users } from 'lucide-react';
import { CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart, Tooltip } from 'recharts';
import { XAxis, YAxis } from './ChartAxes.jsx';
import SearchableSelect from './SearchableSelect';
import DemographicPieCarousel from './DemographicPieCarousel';
import ResponsiveContainer from './ResponsiveChartContainer.jsx';
import VariationFromLastRun from './VariationFromLastRun.jsx';
import AIPredictions from './AIPredictions.jsx';
import IntelligenceEmptyState, { PendingAnalysisNotice, ReportSkeleton } from './IntelligenceEmptyState.jsx';
import { getKeywordExistence, getProjectIntelligence, getTrendSummary } from '../api/projectsApi.js';
import { listDocuments } from '../api/projectDocumentsApi.js';
import { SUPPORTED_LOCALES, LOCALE_NATIVE_NAMES, isSupportedLocale, isRtlLocale, DEFAULT_LOCALE } from '../i18n/locales.js';
import { formatDate as formatLocaleDate, formatNumber, formatPercent } from '../lib/i18nFormat.js';
import { resolveIntelligenceState } from '../lib/intelligenceState.js';
import { articlesEvidencePath, isLinkableBucket } from '../lib/evidenceLinks.js';
import '../styles/IntelligenceDashboard.css';

const COLORS = { positive: '#16a34a', neutral: '#64748b', negative: '#e11d48', mixed: '#f59e0b' };
const SENTIMENT_KEYS = ['positive', 'neutral', 'negative', 'mixed'];
// Categorical palette for keyword lines (validated CVD-safe order, see dataviz skill).
const KEYWORD_COLORS = ['#2a78d6', '#eb6834', '#1baf7a', '#eda100', '#e87ba4', '#008300', '#4a3aa7', '#e34948'];

function sentimentLabel(t, key) {
  return t(`dashboard:sentiment.${key}`, key);
}

function percent(value, total) { return total ? Math.round((Number(value || 0) / total) * 100) : 0; }
function formatDate(value, locale) {
  const formatted = formatLocaleDate(value, locale, { month: 'short', day: 'numeric' });
  return formatted || value;
}

function Section({ id, number, title, actions, children }) {
  return <section id={id} className="report-brief-section"><header><span>{number}</span><h3>{title}</h3>{actions ? <span className="report-trend-actions">{actions}</span> : null}</header>{children}</section>;
}

// One evidence-linked scan item under the executive summary ("Key finding",
// "Main concern", "Change since previous run"). `item` is a raw insights
// entry (has `.sources`) when there's something to point at; without one
// (nothing found, or no analysis run selected yet) this renders emptyText
// instead of a dead link.
function ExecutiveFinding({ icon, kicker, item, text, projectId, emptyText, anchorHref, anchorLabel }) {
  const { t } = useTranslation('dashboard');
  const label = text || item?.text || item?.idea;

  let body;
  if (anchorHref) {
    body = <a href={anchorHref} className="report-finding-link" dir="auto">{label}<ArrowRight size={13} aria-hidden="true" className="rtl-mirror" /></a>;
  } else if (label && projectId && item?.sources?.length) {
    body = (
      <Link
        className="report-finding-link"
        to={`/projects/${projectId}/topics`}
        state={{ idea: label, type: item.type, category: item.category, frequencyEstimate: item.frequency_estimate || item.count, sources: mapTopicSources(item.sources), projectId, backTo: '/reports', backLabel: t('dashboard:report.backLabel') }}
        dir="auto"
      >
        {label}<ArrowRight size={13} aria-hidden="true" className="rtl-mirror" />
      </Link>
    );
  } else if (label) {
    body = <span dir="auto">{label}</span>;
  } else {
    body = <span className="report-finding-empty">{emptyText}</span>;
  }

  return (
    <div className="report-finding">
      <span className="report-finding-kicker">{icon}{kicker}</span>
      {body}
      {anchorHref && anchorLabel ? <span className="report-finding-hint">{anchorLabel}</span> : null}
    </div>
  );
}

// A topic's `sources` come back from the API as {id, url, title,
// pipeline_run_id, published} - snake_case straight off the DB row - so they
// need mapping to camelCase before landing in router state for TopicDetailPage.
function mapTopicSources(sources) {
  return (Array.isArray(sources) ? sources : []).map((source) => ({
    id: source.id,
    url: source.url,
    title: source.title,
    pipelineRunId: source.pipeline_run_id,
    published: source.published,
  }));
}

function FeedbackColumn({ title, icon, tone, items, projectId }) {
  const { t } = useTranslation('dashboard');
  return <article className={`report-feedback-column ${tone}`}><h4>{icon}{title}</h4>{items.length ? <ul>{items.slice(0, 5).map((item) => {
    const label = item.text || item.idea;
    // The evidence workspace matches topics against the original English
    // text the analysis pipeline extracted, which a translated `label`
    // can't match - source_text (see feedback_translation.py) carries that
    // original text through for the evidence-link query, while `label`
    // keeps rendering (and the page title) in the chosen locale.
    const topicQuery = item.source_text || label;
    const count = item.count || item.frequency_estimate || 1;
    if (!projectId || !item.sources?.length) {
      return <li key={label} dir="auto">{label}<strong>{count}</strong></li>;
    }
    return <li key={label}>
      <Link
        className="feedback-topic-link"
        to={`/projects/${projectId}/topics`}
        state={{ idea: label, topicQuery, type: item.type, category: item.category, frequencyEstimate: item.frequency_estimate || item.count, sources: mapTopicSources(item.sources), projectId, backTo: '/reports', backLabel: t('dashboard:report.backLabel') }}
        style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 10, width: '100%', color: 'inherit', textDecoration: 'none' }}
        dir="auto"
      >
        {label}<strong>{count}</strong>
      </Link>
    </li>;
  })}</ul> : <p>{t('dashboard:report.feedback.noSignals')}</p>}</article>;
}

export default function StatsOverview({
  intelligence = {}, scopeLabel, loading, error, onRetry, project = null, period = 'all', runId = null,
  rangeLabel, onShowAllTime, onAnalysisStarted, projectRuns = [], onPredictionVersionChange,
}) {
  const { t, i18n } = useTranslation(['dashboard', 'reports']);
  const locale = i18n.language;
  const projectId = project?.id ?? null;
  const resolvedScopeLabel = scopeLabel || t('dashboard:report.defaultScope');

  const configuredKeywords = useMemo(
    () => (project?.keywords || []).map((keyword) => String(keyword || '').trim()).filter(Boolean),
    [project]
  );
  const keywordOptions = useMemo(() => configuredKeywords.map((keyword) => ({ value: keyword, label: keyword })), [configuredKeywords]);

  // Articles split out of a document all share that document's synthetic
  // source_url (see project_document_articles._materialize), so the existing
  // source_url filter is exactly a per-document filter here.
  const [documents, setDocuments] = useState([]);
  const documentOptions = useMemo(
    () => documents.map((document) => ({
      value: `document://project-document/${document.id}`,
      label: document.original_filename || t('dashboard:report.keyword.documentFallback', { id: document.id }),
    })),
    [documents, t],
  );

  const [sourceFilter, setSourceFilter] = useState('all');
  const [keywordFilter, setKeywordFilter] = useState('all');
  const [keywordReport, setKeywordReport] = useState(null);
  const [keywordLoading, setKeywordLoading] = useState(false);
  const [keywordError, setKeywordError] = useState(null);

  const [trendSummary, setTrendSummary] = useState(null);
  const [trendSummaryLoading, setTrendSummaryLoading] = useState(false);
  const [trendSummaryError, setTrendSummaryError] = useState(null);
  const [trendSummaryNonce, setTrendSummaryNonce] = useState(0);
  // The trend summary's own output-language choice - deliberately separate
  // state from the interface locale (i18n.language above). It defaults to
  // whatever the interface locale is *at mount*, but once the user (or this
  // default) has set it, switching the interface language later must never
  // silently change it back out from under an already-chosen value (same
  // "interface language / AI output language are separate concepts"
  // principle CLAUDE.md calls out for reanalysis-on-locale-change).
  const [trendSummaryLocale, setTrendSummaryLocale] = useState(
    () => (isSupportedLocale(i18n.language) ? i18n.language : DEFAULT_LOCALE),
  );
  // The "Categorized feedback" section's own output-language choice - same
  // "separate from the interface locale" reasoning as trendSummaryLocale
  // above. Translated positive_feedback/negative_feedback/frequent_ideas
  // text is fetched (and cached server-side by text, see
  // services/intelligence/feedback_translation.py) only when it differs
  // from the default locale the initial `intelligence` load already carries.
  const [feedbackLocale, setFeedbackLocale] = useState(
    () => (isSupportedLocale(i18n.language) ? i18n.language : DEFAULT_LOCALE),
  );
  const [feedbackInsights, setFeedbackInsights] = useState(null);
  // Set right before bumping trendSummaryNonce from the refresh button, and
  // read (then cleared) inside the effect it triggers - a plain nonce bump
  // from a dependency change (project/period/run switch) must NOT force a
  // fresh LLM call, only the explicit refresh click should.
  const forceRegenerateRef = useRef(false);
  const scopeState = resolveIntelligenceState(intelligence);
  // Only a scope with real analysis behind it counts - `total` also includes
  // articles still holding neutral placeholders (see intelligenceState.js),
  // and the trend summary below spends an LLM call on whatever it's given.
  const totalArticles = !loading && scopeState.kind === 'ready' ? Number(intelligence?.total || 0) : 0;
  const navigate = useNavigate();
  // Same evidence links as the dashboard (lib/evidenceLinks.js), in the
  // report's own project and scope.
  const evidencePath = (filters = {}) => articlesEvidencePath({ projectId, period, runId, filters });
  const openArticlesTitle = (label) => t('dashboard:evidence.openArticles', { label });

  useEffect(() => {
    setSourceFilter('all');
    setKeywordFilter('all');
  }, [projectId]);

  useEffect(() => {
    if (projectId == null) {
      setDocuments([]);
      return undefined;
    }
    let cancelled = false;
    listDocuments(projectId)
      .then((data) => { if (!cancelled) setDocuments(Array.isArray(data?.documents) ? data.documents : []); })
      .catch(() => { if (!cancelled) setDocuments([]); });
    return () => { cancelled = true; };
  }, [projectId]);

  useEffect(() => {
    if (projectId == null || configuredKeywords.length === 0) {
      setKeywordReport(null);
      setKeywordError(null);
      setKeywordLoading(false);
      return undefined;
    }
    let cancelled = false;
    setKeywordLoading(true);
    setKeywordError(null);
    getKeywordExistence(projectId, {
      period,
      source_url: sourceFilter !== 'all' ? sourceFilter : undefined,
      keyword: keywordFilter !== 'all' ? keywordFilter : undefined,
      run_id: runId || undefined,
    })
      .then((data) => { if (!cancelled) setKeywordReport(data); })
      .catch((err) => {
        if (!cancelled) {
          console.error('Failed to load keyword existence', err);
          setKeywordReport(null);
          setKeywordError(err?.message || t('dashboard:report.keyword.loadErrorFallback'));
        }
      })
      .finally(() => { if (!cancelled) setKeywordLoading(false); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, period, runId, sourceFilter, keywordFilter, configuredKeywords.length]);

  useEffect(() => {
    if (projectId == null || totalArticles === 0) {
      setTrendSummary(null);
      setTrendSummaryError(null);
      setTrendSummaryLoading(false);
      return undefined;
    }
    let cancelled = false;
    const forceRegenerate = forceRegenerateRef.current;
    forceRegenerateRef.current = false;
    setTrendSummaryLoading(true);
    setTrendSummaryError(null);
    getTrendSummary(projectId, {
      period,
      run_id: runId || undefined,
      regenerate: forceRegenerate ? 'true' : undefined,
      locale: trendSummaryLocale,
    })
      .then(({ ok, data }) => {
        if (cancelled) return;
        if (!ok || data?.error) {
          setTrendSummary(null);
          setTrendSummaryError(data?.error || t('dashboard:report.trendSummaryErrorFallback'));
          return;
        }
        setTrendSummary(data);
      })
      .catch((err) => {
        if (!cancelled) {
          console.error('Failed to load trend summary', err);
          setTrendSummary(null);
          setTrendSummaryError(err?.message || t('dashboard:report.trendSummaryErrorFallback'));
        }
      })
      .finally(() => { if (!cancelled) setTrendSummaryLoading(false); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, period, runId, totalArticles, trendSummaryNonce, trendSummaryLocale]);

  useEffect(() => {
    // `intelligence` (this component's own prop) is already rendered in the
    // interface locale (App.jsx fetches it with locale: i18n.language), so a
    // feedbackLocale matching the interface locale needs no extra request -
    // only a choice that diverges from it does.
    if (projectId == null || totalArticles === 0 || feedbackLocale === i18n.language) {
      setFeedbackInsights(null);
      return undefined;
    }
    let cancelled = false;
    getProjectIntelligence(projectId, { period, run_id: runId || undefined, locale: feedbackLocale })
      .then((data) => { if (!cancelled) setFeedbackInsights(data?.insights || null); })
      .catch((err) => {
        if (!cancelled) {
          console.error('Failed to load translated feedback', err);
          setFeedbackInsights(null);
        }
      });
    return () => { cancelled = true; };
  }, [projectId, period, runId, totalArticles, feedbackLocale, i18n.language]);

  if (loading) return <ReportSkeleton />;
  if (error) return <section className="report-brief"><div className="glass-card admin-empty-state report-error-state" role="alert"><div className="admin-empty-state-icon"><AlertTriangle size={20} /></div><strong>{t('dashboard:report.errorTitle')}</strong><p className="subtitle" dir="auto">{error}</p>{onRetry && <button className="btn-secondary" type="button" onClick={onRetry}>{t('dashboard:report.tryAgain')}</button>}</div></section>;

  const total = totalArticles;
  const assessedTotal = Number(intelligence.sentiment_assessed ?? total);
  const populationTotal = Number(intelligence.articles_total ?? assessedTotal);
  const notAssessedTotal = Number(intelligence.sentiment_not_assessed ?? Math.max(0, populationTotal - assessedTotal));
  // Market/price reports carry no sentiment, so the shares are over the rest
  // (backend sentiment_bucket()).
  const marketReports = Number(intelligence.market_reports || 0);
  const sentimentTotal = Number(intelligence.sentiment_total ?? Math.max(0, assessedTotal - marketReports));
  const sentimentDenominator = t('dashboard:sentimentBreakdown.denominator', {
    assessed: formatNumber(assessedTotal, locale),
    total: formatNumber(populationTotal, locale),
    notAssessed: formatNumber(notAssessedTotal, locale),
  }) + (marketReports > 0
    ? ` · ${t('dashboard:sentimentBreakdown.marketReports', { count: marketReports, formattedCount: formatNumber(marketReports, locale) })}`
    : '');
  if (!total) return <section className="report-brief"><IntelligenceEmptyState state={scopeState} project={project} rangeLabel={rangeLabel} onShowAllTime={onShowAllTime} onAnalysisStarted={onAnalysisStarted} /></section>;

  const sentiments = SENTIMENT_KEYS.map((name) => ({ name, value: Number(intelligence[name] || 0) }));
  const insights = intelligence.insights || {};
  const leadingIdeaItem = insights.frequent_ideas?.[0];
  const leadingIdea = leadingIdeaItem?.idea;
  const leadingConcernItem = insights.negative_feedback?.[0] || insights.complaints?.[0];
  const leadingConcern = leadingConcernItem?.text;
  const formattedTotal = formatNumber(total, locale);
  const formattedNetSentiment = formatNumber(intelligence.net_sentiment || 0, locale, { signDisplay: 'always', maximumFractionDigits: 0 });
  const netSentimentTone = Number(intelligence.net_sentiment || 0) > 0
    ? 'positive'
    : Number(intelligence.net_sentiment || 0) < 0 ? 'negative' : 'neutral';
  const headline = leadingIdea
    ? (leadingConcern
      ? t('dashboard:report.headlineWithIdeaConcern', { scope: resolvedScopeLabel, total: formattedTotal, idea: leadingIdea, concern: leadingConcern })
      : t('dashboard:report.headlineWithIdea', { scope: resolvedScopeLabel, total: formattedTotal, idea: leadingIdea }))
    : t('dashboard:report.headlineWithoutIdea', { scope: resolvedScopeLabel, total: formattedTotal, netSentiment: formattedNetSentiment });

  const keywordSeriesData = keywordReport?.series || [];
  const isMultiKeyword = Boolean(keywordReport?.all_keywords);
  const keywordSeriesKeys = isMultiKeyword
    ? (keywordReport?.selected_keywords?.length ? keywordReport.selected_keywords : configuredKeywords)
    : ['matches'];
  const keywordHasMatches = keywordSeriesData.some((point) => keywordSeriesKeys.some((key) => Number(point[key] || 0) > 0));

  return <section className="report-brief">
    <PendingAnalysisNotice state={scopeState} project={project} onAnalysisStarted={onAnalysisStarted} />
    <Section
      id="report-section-summary"
      number="01"
      title={t('dashboard:report.sections.executiveSummary')}
      actions={
        <button
          type="button"
          className="report-trend-refresh-btn"
          onClick={() => { forceRegenerateRef.current = true; setTrendSummaryNonce((n) => n + 1); }}
          disabled={trendSummaryLoading}
          aria-busy={trendSummaryLoading}
          aria-label={t('dashboard:report.regenerateAria')}
          title={t('dashboard:report.regenerateAria')}
        >
          <RefreshCw size={13} className={trendSummaryLoading ? 'spin' : ''} />
        </button>
      }
    >
      <div className="report-summary-toolbar">
        {trendSummary?.summary ? (
          <span className="ai-generated-badge"><Sparkles size={11} aria-hidden="true" />{t('dashboard:report.aiGeneratedLabel')}</span>
        ) : <span />}
        <div className="language-switcher" role="group" aria-label={t('reports:outputLanguage.label')} title={t('reports:outputLanguage.hint')}>
          <Languages size={14} aria-hidden="true" className="language-switcher-icon" />
          {SUPPORTED_LOCALES.map((code) => (
            <button
              key={code}
              type="button"
              lang={code}
              dir={isRtlLocale(code) ? 'rtl' : 'ltr'}
              className={`language-switcher-option${code === trendSummaryLocale ? ' is-active' : ''}`}
              aria-pressed={code === trendSummaryLocale}
              onClick={() => setTrendSummaryLocale(code)}
            >
              {LOCALE_NATIVE_NAMES[code]}
            </button>
          ))}
        </div>
      </div>
      <p className="report-brief-summary" dir="auto">{trendSummary?.summary || headline}</p>
      {trendSummary?.locale_fallback ? <p className="report-trend-summary-status">{t('reports:trendSummary.fallbackNotice')}</p> : null}
      {trendSummaryLoading ? <p className="report-trend-summary-status">{t('dashboard:report.generating')}</p> : null}
      {!trendSummaryLoading && trendSummaryError ? (
        <p className="report-trend-summary-status report-trend-summary-error">
          {t('dashboard:report.generateError')}
        </p>
      ) : null}
      <div className="report-brief-metrics">
        <Link className="report-brief-metric-link" to={evidencePath()} title={t('dashboard:evidence.openScope')}><strong>{formattedTotal}</strong><span>{t('dashboard:metrics.analyzedArticles.label')}</span></Link>
        <Link className="report-brief-metric-link" to={evidencePath()} title={t('dashboard:evidence.openScope')}><strong className={intelligence.net_sentiment >= 0 ? 'positive-text' : 'negative-text'}>{formattedNetSentiment}</strong><span>{t('dashboard:metrics.netSentiment.label')}</span></Link>
        <Link className="report-brief-metric-link" to="/articles" title={t('dashboard:evidence.openSources')}><strong>{formatNumber(intelligence.document_count || 0, locale)}</strong><span>{t('dashboard:metrics.documents.label')}</span></Link>
      </div>
      <div className="report-brief-findings">
        <ExecutiveFinding
          icon={<Lightbulb size={13} aria-hidden="true" />}
          kicker={t('dashboard:report.findings.keyFinding')}
          item={leadingIdeaItem}
          projectId={projectId}
          emptyText={t('dashboard:report.findings.noneYet')}
        />
        <ExecutiveFinding
          icon={<ThumbsDown size={13} aria-hidden="true" />}
          kicker={t('dashboard:report.findings.mainConcern')}
          item={leadingConcernItem}
          projectId={projectId}
          emptyText={t('dashboard:report.findings.noneYet')}
        />
        <ExecutiveFinding
          icon={<TrendingUp size={13} aria-hidden="true" />}
          kicker={t('dashboard:report.findings.changeSincePrevious')}
          anchorHref="#report-section-changes"
          anchorLabel={t('dashboard:report.findings.viewChanges')}
          text={runId ? t('dashboard:report.findings.changeAvailable') : t('dashboard:report.findings.changeNeedsRun')}
        />
      </div>
    </Section>

    <AIPredictions projectId={projectId} period={period} runId={runId} number="02" id="report-section-predictions" onVersionChange={onPredictionVersionChange} />

    <VariationFromLastRun projectId={projectId} runId={runId} projectRuns={projectRuns} number="03" id="report-section-changes" />

    <Section id="report-section-sentiment" number="04" title={t('dashboard:report.sections.sentimentAnalysis')}>
      <p className="subtitle">
        {sentimentDenominator}
      </p>
      <div className="report-sentiment-grid"><div className="report-donut"><ResponsiveContainer width="100%" height="100%"><PieChart><Pie data={sentiments} dataKey="value" innerRadius="58%" outerRadius="82%" paddingAngle={3} stroke="none" className="intelligence-clickable-chart" onClick={(sector) => { const name = sector?.payload?.name ?? sector?.name; if (name) navigate(evidencePath({ sentiment: name })); }}>{sentiments.map((entry) => <Cell key={entry.name} fill={COLORS[entry.name]} />)}</Pie><Tooltip formatter={(value, name) => [t('dashboard:counts.articlesCount', { count: value }), sentimentLabel(t, name)]} /></PieChart></ResponsiveContainer><div className={`report-donut-score ${netSentimentTone}`} aria-label={t('dashboard:report.sentimentScoreAria', { score: formattedNetSentiment })} title={t('dashboard:report.sentimentScoreHelp')}><strong>{formattedNetSentiment}</strong><span>{t('dashboard:sentimentBreakdown.netSentimentCaption')}</span></div></div><div className="report-sentiment-bars">{sentiments.map((entry) => { const row = <><span><i style={{ background: COLORS[entry.name] }} />{sentimentLabel(t, entry.name)}</span><div><b style={{ width: `${percent(entry.value, sentimentTotal)}%`, background: COLORS[entry.name] }} /></div><strong>{formatPercent(percent(entry.value, sentimentTotal), locale, { alreadyWhole: true })}</strong></>; return entry.value > 0 ? <Link key={entry.name} className="report-sentiment-link" to={evidencePath({ sentiment: entry.name })} title={openArticlesTitle(sentimentLabel(t, entry.name))}>{row}</Link> : <div key={entry.name}>{row}</div>; })}<p>{t('dashboard:report.sentimentNote')}</p></div></div>
    </Section>

    <Section id="report-section-keywords" number="05" title={t('dashboard:report.sections.keywordExistence')}>

      {configuredKeywords.length > 0 ? (
        <p className="report-section-scope-note">{t('dashboard:report.keyword.sectionScopeNote')}</p>
      ) : null}

      {configuredKeywords.length === 0 ? (
        <div className="glass-card admin-empty-state intelligence-keyword-empty">
          <strong>{t('dashboard:report.keyword.noKeywordsTitle')}</strong>
          <p className="subtitle">{t('dashboard:report.keyword.noKeywordsBody', { scope: resolvedScopeLabel })}</p>
          <Link to="/projects" className="btn-secondary">{t('dashboard:report.keyword.manageLink')}</Link>
        </div>
      ) : (
        <>
          <div className="keyword-existence-filters">
            <SearchableSelect
              label={t('dashboard:report.keyword.documentLabel')}
              icon={<FileText size={13} />}
              value={sourceFilter}
              onChange={setSourceFilter}
              options={documentOptions}
              allLabel={t('dashboard:report.keyword.allDocuments')}
              placeholder={t('dashboard:report.keyword.documentPlaceholder')}
              disabled={documentOptions.length === 0}
            />
            <SearchableSelect
              label={t('dashboard:report.keyword.keywordLabel')}
              icon={<Tag size={13} />}
              value={keywordFilter}
              onChange={setKeywordFilter}
              options={keywordOptions}
              allLabel={t('dashboard:report.keyword.allKeywords')}
              placeholder={t('dashboard:report.keyword.keywordPlaceholder')}
            />
          </div>

          {keywordLoading ? (
            <p className="intelligence-empty">{t('dashboard:report.keyword.loading')}</p>
          ) : keywordError ? (
            <div className="glass-card admin-empty-state report-error-state" role="alert">
              <div className="admin-empty-state-icon"><AlertTriangle size={20} /></div>
              <strong>{t('dashboard:report.keyword.errorTitle')}</strong>
              <p className="subtitle" dir="auto">{keywordError}</p>
            </div>
          ) : !keywordHasMatches ? (
            <div className="glass-card admin-empty-state">
              <strong>{t('dashboard:report.keyword.noMatchesTitle')}</strong>
              <p className="subtitle">{t('dashboard:report.keyword.noMatchesBody')}</p>
            </div>
          ) : (
            <ResponsiveContainer width="100%" height={260}>
              <LineChart data={keywordSeriesData}>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(15,23,42,.09)" />
                <XAxis dataKey="date" tickFormatter={(value) => formatDate(value, locale)} minTickGap={24} />
                <YAxis allowDecimals={false} />
                <Tooltip labelFormatter={(value) => formatDate(value, locale)} />
                {isMultiKeyword && <Legend />}
                {keywordSeriesKeys.map((key, index) => (
                  <Line
                    key={key}
                    dataKey={key}
                    name={isMultiKeyword ? key : keywordFilter}
                    type="monotone"
                    stroke={isMultiKeyword ? KEYWORD_COLORS[index % KEYWORD_COLORS.length] : '#2563eb'}
                    strokeWidth={2.5}
                    dot={false}
                  />
                ))}
              </LineChart>
            </ResponsiveContainer>
          )}
        </>
      )}
    </Section>

    <Section id="report-section-volume" number="06" title={t('dashboard:report.sections.volumeTrend')}>
      <ResponsiveContainer width="100%" height={285}><LineChart data={intelligence.sentiment_over_time || []} className="intelligence-clickable-chart" onClick={(state) => { if (state?.activeLabel) navigate(evidencePath({ date: state.activeLabel })); }}><CartesianGrid strokeDasharray="3 3" stroke="rgba(15,23,42,.09)" /><XAxis dataKey="date" tickFormatter={(value) => formatDate(value, locale)} minTickGap={24} /><YAxis allowDecimals={false} /><Tooltip labelFormatter={(value) => formatDate(value, locale)} /><Legend /><Line dataKey="total" name={t('dashboard:series.total')} type="monotone" stroke="#2563eb" strokeWidth={2.5} dot={false} /><Line dataKey="positive" name={t('dashboard:series.positive')} type="monotone" stroke={COLORS.positive} strokeWidth={2} dot={false} /><Line dataKey="negative" name={t('dashboard:series.negative')} type="monotone" stroke={COLORS.negative} strokeWidth={2} dot={false} /></LineChart></ResponsiveContainer>
      <p className="intelligence-chart-hint">{t('dashboard:evidence.chartHint')}</p>
    </Section>

    <Section
      id="report-section-feedback"
      number="07"
      title={t('dashboard:report.sections.categorizedFeedback')}
    >
      <div className="report-summary-toolbar">
        <span />
        <div className="language-switcher" role="group" aria-label={t('reports:outputLanguage.label')} title={t('reports:outputLanguage.hint')}>
          <Languages size={14} aria-hidden="true" className="language-switcher-icon" />
          {SUPPORTED_LOCALES.map((code) => (
            <button
              key={code}
              type="button"
              lang={code}
              dir={isRtlLocale(code) ? 'rtl' : 'ltr'}
              className={`language-switcher-option${code === feedbackLocale ? ' is-active' : ''}`}
              aria-pressed={code === feedbackLocale}
              onClick={() => setFeedbackLocale(code)}
            >
              {LOCALE_NATIVE_NAMES[code]}
            </button>
          ))}
        </div>
      </div>
      <div className="report-feedback-grid"><FeedbackColumn title={t('dashboard:report.feedback.positiveDrivers')} icon={<ThumbsUp size={16} />} tone="positive" items={(feedbackInsights || insights).positive_feedback || []} projectId={projectId} /><FeedbackColumn title={t('dashboard:report.feedback.negativeDrivers')} icon={<ThumbsDown size={16} />} tone="negative" items={(feedbackInsights || insights).negative_feedback || []} projectId={projectId} /><FeedbackColumn title={t('dashboard:report.feedback.neutralMixed')} icon={<CircleMinus size={16} />} tone="neutral" items={((feedbackInsights || insights).frequent_ideas || []).filter((item) => !['praise', 'complaint'].includes(item.type))} projectId={projectId} /></div>
    </Section>

    <Section id="report-section-demographics" number="08" title={t('dashboard:report.sections.sentimentByDemographics')}>

      <p className="report-demographics-intro">
        {t('dashboard:report.demographics.intro')}
      </p>
      <div className="report-demographics-grid">
        <div className="report-demographics-block">
          <h4><Users size={16} />{t('dashboard:report.demographics.gender')}</h4>
          <DemographicPieCarousel data={insights.gender_breakdown} pathFor={(value, sentiment) => (isLinkableBucket(value) ? evidencePath({ gender: value, sentiment }) : null)} emptyLabel={t('dashboard:distributions.gender.empty')} />
        </div>
        <div className="report-demographics-block">
          <h4><Globe2 size={16} />{t('dashboard:report.demographics.region')}</h4>
          <DemographicPieCarousel data={insights.region_breakdown} pathFor={(value, sentiment) => (isLinkableBucket(value) ? evidencePath({ region: value, sentiment }) : null)} emptyLabel={t('dashboard:distributions.region.empty')} />
        </div>
        <div className="report-demographics-block">
          <h4><CalendarRange size={16} />{t('dashboard:report.demographics.ageRange')}</h4>
          <DemographicPieCarousel data={insights.age_range_breakdown} pathFor={(value, sentiment) => (isLinkableBucket(value) ? evidencePath({ age_range: value, sentiment }) : null)} emptyLabel={t('dashboard:distributions.ageRange.empty')} />
        </div>
        <div className="report-demographics-block">
          <h4><Briefcase size={16} />{t('dashboard:report.demographics.segment')}</h4>
          <DemographicPieCarousel data={insights.segment_breakdown} pathFor={(value, sentiment) => (isLinkableBucket(value) ? evidencePath({ segment: value, sentiment }) : null)} emptyLabel={t('dashboard:distributions.segment.empty')} />
        </div>
      </div>
    </Section>
  </section>;
}
