import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import '../styles/Intelligence.css';
import {
  Send,
  Bot,
  User,
  X,
  FileText,
  ChevronRight,
  ChevronLeft,
  ChevronsLeft,
  ChevronsRight,
  ChevronDown,
  Filter,
  ExternalLink,
} from 'lucide-react';
import { motion, AnimatePresence } from 'framer-motion';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { computeOverallTone } from '../lib/tone.js';
import { articleSourceLink, articleSourceLabel } from '../lib/articleHelpers.jsx';
import { listArticles, sendChatMessage } from '../api/articlesApi.js';
import { formatDate, formatNumber } from '../lib/i18nFormat.js';
import { SUPPORTED_LOCALES, LOCALE_NATIVE_NAMES } from '../i18n/locales.js';

const MATCHES_PAGE_SIZE = 4;

// Local-date helpers for the date-range filter. Using local (not UTC)
// components keeps `YYYY-MM-DD` strings round-tripping consistently between
// the <input type="date"> values, the week/month presets, and the filter.
function formatLocalDate(d) {
  const year = d.getFullYear();
  const month = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

function parseLocalDate(value) {
  const [year, month, day] = value.split('-').map(Number);
  return new Date(year, month - 1, day);
}

// /api/chat reports a failure as a 200 carrying {error, error_code} (an LLM
// failure - see backend/llm_client.py's LLMError subclasses) or, for a
// rejected request like an invalid `locale`, a non-2xx with
// {error: {code, params}} (see backend/services/common/api_errors.py). Both
// carry a stable code translatable through the `errors` namespace; only an
// unrecognized shape falls back to whatever raw string the backend sent.
function resolveChatErrorText(data, tErrors) {
  const coded = data?.error && typeof data.error === 'object' ? data.error : null;
  const code = coded?.code || data?.error_code;
  if (code) return tErrors(code, { ...(coded?.params || {}), defaultValue: tErrors('unknown') });
  if (typeof data?.error === 'string' && data.error) return data.error;
  return tErrors('unknown');
}

export default function IntelligencePage({ project = null, projectId = null, projects = [] }) {
  const { t } = useTranslation('copilot');
  const { t: tCommon, i18n } = useTranslation('common');
  const { t: tErrors } = useTranslation('errors');
  const locale = i18n.language;
  // The Copilot reply's output language is an explicit, independent request -
  // it defaults to the current interface locale for convenience but does not
  // stay coupled to it: changing the interface language afterwards must not
  // silently change an already-chosen response language.
  const [replyLocale, setReplyLocale] = useState(locale);
  const normalizedProjectId = useMemo(() => {
    if (projectId == null) return null;
    if (typeof projectId === 'object') {
      const nestedId = Number(projectId?.id);
      return Number.isFinite(nestedId) ? nestedId : null;
    }
    const parsed = Number(projectId);
    return Number.isFinite(parsed) ? parsed : null;
  }, [projectId]);
  const [articles, setArticles] = useState([]);
  const [matchesPage, setMatchesPage] = useState(1);

  const [selectedSites, setSelectedSites] = useState([]);
  const [selectedSentiments, setSelectedSentiments] = useState([]);
  const [selectedCategories, setSelectedCategories] = useState([]);

  // Route-scoped project filter, following the same pattern as ArticlesPage:
  // seeded from the dashboard's selected project but overridable on this page.
  const [projectFilter, setProjectFilter] = useState(() => (normalizedProjectId != null ? String(normalizedProjectId) : 'all'));
  const activeProject = useMemo(() => {
    if (projectFilter === 'all') return null;
    return projects.find((item) => String(item.id) === String(projectFilter)) || project;
  }, [projects, projectFilter, project]);

  // Each filter section collapses independently; matches panel collapses as a whole.
  // All start collapsed.
  const [openSections, setOpenSections] = useState({ site: false, sentiment: false, topic: false, date: false });
  const toggleSection = (key) => setOpenSections((current) => ({ ...current, [key]: !current[key] }));
  const [matchesCollapsed, setMatchesCollapsed] = useState(true);

  const [dateStart, setDateStart] = useState('');
  const [dateEnd, setDateEnd] = useState('');
  const [datePreset, setDatePreset] = useState('');

  const [chatInput, setChatInput] = useState('');
  const [isThinking, setIsThinking] = useState(false);
  const [chatHistory, setChatHistory] = useState([
    { role: 'bot', text: t('greeting') },
  ]);

  const [selectedArticle, setSelectedArticle] = useState(null);
  // Below the 960px breakpoint the filters sidebar and matches preview become
  // slide-in drawers instead of permanent grid columns; null means both closed.
  const [mobilePanel, setMobilePanel] = useState(null); // 'filters' | 'matches' | null
  // On mobile the matches drawer always renders fully expanded; only the
  // desktop rail collapses (same pattern as the main app Sidebar).
  const showMatchesCollapsed = matchesCollapsed && mobilePanel !== 'matches';

  const formatMatchScore = (value) => {
    const score = Number(value);
    if (!Number.isFinite(score)) return '';
    return score.toFixed(2);
  };

  useEffect(() => {
    async function fetchData() {
      try {
        const data = await listArticles({
          limit: 100,
          offset: 0,
          sort: 'published.desc',
          project_id: projectFilter !== 'all' ? projectFilter : undefined,
        });

        const curated = (data.articles || []).map((a) => ({ ...a, origin: 'curated' }));
        setArticles(curated);
      } catch (e) {
        console.error(e);
        setArticles([]);
      }
    }
    fetchData();
  }, [projectFilter]);

  const filteredArticles = useMemo(() => {
    let result = articles;
    if (selectedSites.length > 0) {
      result = result.filter((a) => selectedSites.includes(a.source));
    }
    if (selectedSentiments.length > 0) {
      result = result.filter((a) => selectedSentiments.includes(a.sentiment?.toLowerCase() || 'neutral'));
    }
    if (selectedCategories.length > 0) {
      result = result.filter((a) => selectedCategories.includes(a.category));
    }
    if (dateStart) {
      const startTime = parseLocalDate(dateStart).getTime();
      result = result.filter((a) => a.published && new Date(a.published).getTime() >= startTime);
    }
    if (dateEnd) {
      // Treat the end date as inclusive of the whole day.
      const endTime = parseLocalDate(dateEnd).getTime() + 24 * 60 * 60 * 1000 - 1;
      result = result.filter((a) => a.published && new Date(a.published).getTime() <= endTime);
    }
    return result;
  }, [articles, selectedSites, selectedSentiments, selectedCategories, dateStart, dateEnd]);

  const totalMatchesPages = Math.max(1, Math.ceil(filteredArticles.length / MATCHES_PAGE_SIZE));
  const safeMatchesPage = Math.min(matchesPage, totalMatchesPages);
  const pagedArticles = useMemo(
    () => filteredArticles.slice((safeMatchesPage - 1) * MATCHES_PAGE_SIZE, safeMatchesPage * MATCHES_PAGE_SIZE),
    [filteredArticles, safeMatchesPage]
  );

  const sites = [...new Set(articles.map((a) => a.source).filter(Boolean))];
  const categories = [...new Set(articles.map((a) => a.category).filter(Boolean))];
  const sentiments = ['positive', 'negative', 'neutral', 'mixed'];

  const toggleFilter = (setFn, currentList, value) => {
    if (currentList.includes(value)) {
      setFn(currentList.filter((v) => v !== value));
    } else {
      setFn([...currentList, value]);
    }
    setMatchesPage(1);
  };

  const applyDatePreset = (preset) => {
    const now = new Date();
    let start;
    let end;
    if (preset === 'week') {
      const daysSinceMonday = (now.getDay() + 6) % 7;
      start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - daysSinceMonday);
      end = new Date(start.getFullYear(), start.getMonth(), start.getDate() + 6);
    } else if (preset === 'month') {
      start = new Date(now.getFullYear(), now.getMonth(), 1);
      end = new Date(now.getFullYear(), now.getMonth() + 1, 0);
    } else {
      setDatePreset('');
      setDateStart('');
      setDateEnd('');
      setMatchesPage(1);
      return;
    }
    setDatePreset(preset);
    setDateStart(formatLocalDate(start));
    setDateEnd(formatLocalDate(end));
    setMatchesPage(1);
  };

  const handleDateStartChange = (value) => {
    setDateStart(value);
    setDatePreset('');
    setMatchesPage(1);
  };

  const handleDateEndChange = (value) => {
    setDateEnd(value);
    setDatePreset('');
    setMatchesPage(1);
  };

  const handleSendMessage = async (presetText, { skipUserBubble = false } = {}) => {
    const question = (presetText ?? chatInput).trim();
    if (!question || isThinking) return;

    const baseHistory = skipUserBubble ? chatHistory : [...chatHistory, { role: 'user', text: question }];
    setChatHistory(baseHistory);
    if (!skipUserBubble) setChatInput('');
    setIsThinking(true);

    try {
      const { ok, data } = await sendChatMessage({
        question,
        total: filteredArticles.length,
        locale: replyLocale,
        project: activeProject
          ? {
              id: activeProject.id,
              name: activeProject.name,
              status: activeProject.status,
              start_date: activeProject.start_date,
              end_date: activeProject.end_date,
              description: activeProject.description,
              location: activeProject.location,
              target_audience: activeProject.target_audience,
              hashtags: activeProject.hashtags,
              keywords: activeProject.keywords,
            }
          : null,
        project_id: activeProject ? activeProject.id : null,
        articles: filteredArticles.map((a) => ({
          source: a.source,
          sentiment: a.sentiment,
          category: a.category,
          article_category: a.article_category,
          writer_tone: a.writer_tone,
          article_tone: a.article_tone,
          title: a.title,
          summary: a.summary,
          insight_json: a.insight_json,
          relevance_score: a.relevance_score,
          project_similarity_score: a.project_similarity_score,
        })),
      });
      if (ok) {
        setChatHistory([...baseHistory, { role: 'bot', text: data.reply || t('chat.noResponse') }]);
      } else {
        const text = resolveChatErrorText(data, tErrors);
        setChatHistory([...baseHistory, { role: 'bot', text, isError: true, retryText: question }]);
      }
    } catch {
      setChatHistory([
        ...baseHistory,
        { role: 'bot', text: t('chat.networkError'), isError: true, retryText: question },
      ]);
    } finally {
      setIsThinking(false);
    }
  };

  const handleRetry = (question) => {
    if (!question || isThinking) return;
    handleSendMessage(question, { skipUserBubble: true });
  };

  return (
    <div className={`intelligence-layout ${showMatchesCollapsed ? 'matches-collapsed' : ''}`}>
      <div className="bg-pattern"></div>

      {mobilePanel && <div className="intell-mobile-backdrop" onClick={() => setMobilePanel(null)} />}

      <div className={`intell-sidebar ${mobilePanel === 'filters' ? 'mobile-open' : ''}`}>
        <button type="button" className="intell-mobile-close" onClick={() => setMobilePanel(null)}>
          <X size={16} /> {t('detail.close')}
        </button>
        <h2 style={{ fontSize: '1.2rem', display: 'flex', alignItems: 'center', gap: '8px' }}>
          <Filter size={18} /> {t('filters.title')}
        </h2>

        <label style={{ display: 'block', fontSize: '0.85rem', color: 'var(--text-light)', marginBottom: '16px' }}>
          {t('filters.projectLabel')}
          <select
            className="filter-select"
            style={{ display: 'block', width: '100%', marginTop: '6px' }}
            value={projectFilter}
            onChange={(e) => {
              setProjectFilter(e.target.value);
              setMatchesPage(1);
            }}
          >
            <option value="all">{t('filters.allProjects')}</option>
            {projects.map((item) => (
              <option key={item.id} value={item.id}>
                {item.display_name || item.name} ({item.status || 'draft'})
              </option>
            ))}
          </select>
        </label>

        <label style={{ display: 'block', fontSize: '0.85rem', color: 'var(--text-light)', marginBottom: '16px' }}>
          {t('outputLanguage.label')}
          <select
            className="filter-select"
            style={{ display: 'block', width: '100%', marginTop: '6px' }}
            value={replyLocale}
            onChange={(e) => setReplyLocale(e.target.value)}
            title={t('outputLanguage.hint')}
          >
            {SUPPORTED_LOCALES.map((code) => (
              <option key={code} value={code} lang={code}>{LOCALE_NATIVE_NAMES[code]}</option>
            ))}
          </select>
        </label>

        <div className="filter-group">
          <button type="button" className="filter-group-header" onClick={() => toggleSection('site')}>
            <h4>{t('filters.byDocument')}</h4>
            <ChevronDown size={16} className={`filter-group-chevron ${openSections.site ? 'open' : ''}`} />
          </button>
          {openSections.site && (
            <div className="filter-group-content">
              {sites.map((site) => (
                <label key={site} className="filter-option">
                  <input
                    type="checkbox"
                    checked={selectedSites.includes(site)}
                    onChange={() => toggleFilter(setSelectedSites, selectedSites, site)}
                  />
                  <span dir="auto">{site}</span>
                </label>
              ))}
            </div>
          )}
        </div>

        <div className="filter-group">
          <button type="button" className="filter-group-header" onClick={() => toggleSection('sentiment')}>
            <h4>{t('filters.bySentiment')}</h4>
            <ChevronDown size={16} className={`filter-group-chevron ${openSections.sentiment ? 'open' : ''}`} />
          </button>
          {openSections.sentiment && (
            <div className="filter-group-content">
              {sentiments.map((sent) => (
                <label key={sent} className="filter-option">
                  <input
                    type="checkbox"
                    checked={selectedSentiments.includes(sent)}
                    onChange={() => toggleFilter(setSelectedSentiments, selectedSentiments, sent)}
                  />
                  <span>{t(`sentimentLabels.${sent}`)}</span>
                </label>
              ))}
            </div>
          )}
        </div>

        <div className="filter-group">
          <button type="button" className="filter-group-header" onClick={() => toggleSection('topic')}>
            <h4>{t('filters.byTopic')}</h4>
            <ChevronDown size={16} className={`filter-group-chevron ${openSections.topic ? 'open' : ''}`} />
          </button>
          {openSections.topic && (
            <div className="filter-group-content">
              {categories.map((cat) => (
                <label key={cat} className="filter-option">
                  <input
                    type="checkbox"
                    checked={selectedCategories.includes(cat)}
                    onChange={() => toggleFilter(setSelectedCategories, selectedCategories, cat)}
                  />
                  <span dir="auto">{cat}</span>
                </label>
              ))}
            </div>
          )}
        </div>

        <div className="filter-group">
          <button type="button" className="filter-group-header" onClick={() => toggleSection('date')}>
            <h4>{t('filters.byDatePublished')}</h4>
            <ChevronDown size={16} className={`filter-group-chevron ${openSections.date ? 'open' : ''}`} />
          </button>
          {openSections.date && (
            <div className="filter-group-content">
              <div className="date-filter-presets">
                <button
                  type="button"
                  className={`btn-secondary ${datePreset === 'week' ? 'active' : ''}`}
                  onClick={() => applyDatePreset(datePreset === 'week' ? '' : 'week')}
                >
                  {t('filters.thisWeek')}
                </button>
                <button
                  type="button"
                  className={`btn-secondary ${datePreset === 'month' ? 'active' : ''}`}
                  onClick={() => applyDatePreset(datePreset === 'month' ? '' : 'month')}
                >
                  {t('filters.thisMonth')}
                </button>
                {(dateStart || dateEnd) && (
                  <button type="button" className="btn-secondary" onClick={() => applyDatePreset('')}>
                    {tCommon('actions.clearAll')}
                  </button>
                )}
              </div>
              <div className="date-filter-inputs">
                <label>
                  {t('filters.from')}
                  <input
                    type="date"
                    className="filter-select date-input"
                    value={dateStart}
                    max={dateEnd || undefined}
                    onChange={(e) => handleDateStartChange(e.target.value)}
                  />
                </label>
                <label>
                  {t('filters.to')}
                  <input
                    type="date"
                    className="filter-select date-input"
                    value={dateEnd}
                    min={dateStart || undefined}
                    onChange={(e) => handleDateEndChange(e.target.value)}
                  />
                </label>
              </div>
            </div>
          )}
        </div>
      </div>

      <div className="intell-chat">
        <div className="intell-chat-header">
          <h2 className="title" style={{ fontSize: '1.5rem' }}>
            {t('chatTitle', { brand: tCommon('app.name') })}
          </h2>
          <p className="subtitle" style={{ fontSize: '0.9rem' }}>
            {t('chattingOver', { count: filteredArticles.length })}
            {' - '}
            {activeProject ? <span dir="auto">{activeProject.display_name || activeProject.name}</span> : t('allProjectsScope')}
          </p>

          <div className="intell-mobile-toggle-row">
            <button type="button" className="btn-secondary" onClick={() => setMobilePanel('filters')}>
              <Filter size={14} /> {t('filters.title')}
            </button>
            <button type="button" className="btn-secondary" onClick={() => setMobilePanel('matches')}>
              <FileText size={14} /> {t('matches.button', { count: filteredArticles.length })}
            </button>
          </div>
        </div>

        <div className="chat-history">
          {chatHistory.map((msg, i) => (
            <motion.div
              key={i}
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              className={`chat-bubble ${msg.role}`}
            >
              <div style={{ display: 'flex', gap: '10px', alignItems: 'flex-start' }}>
                {msg.role === 'bot' ? (
                  <Bot size={18} style={{ marginTop: '2px', color: 'var(--primary-color)', flexShrink: 0 }} />
                ) : (
                  <User size={18} style={{ marginTop: '2px', flexShrink: 0 }} />
                )}
                {msg.role === 'bot' ? (
                  <div className="md-content" dir="auto">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.text}</ReactMarkdown>
                    {msg.isError && (
                      <button
                        type="button"
                        className="btn-secondary"
                        style={{ marginTop: '8px', fontSize: '0.8rem', padding: '4px 10px' }}
                        disabled={isThinking}
                        onClick={() => handleRetry(msg.retryText)}
                      >
                        {tCommon('actions.retry')}
                      </button>
                    )}
                  </div>
                ) : (
                  <div style={{ whiteSpace: 'pre-wrap' }} dir="auto">{msg.text}</div>
                )}
              </div>
            </motion.div>
          ))}
          {isThinking && (
            <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} className="chat-bubble bot">
              <div style={{ display: 'flex', gap: '10px', alignItems: 'center' }}>
                <Bot size={18} style={{ color: 'var(--primary-color)' }} />
                <div style={{ color: 'var(--text-light)' }}>{t('chat.analyzing', { count: filteredArticles.length })}</div>
              </div>
            </motion.div>
          )}
        </div>

        <div className="chat-input-container">
          <div className="chat-input-box">
            <input
              type="text"
              dir="auto"
              placeholder={isThinking ? t('chat.inputPlaceholderThinking') : t('chat.inputPlaceholderAsk', { count: filteredArticles.length })}
              value={chatInput}
              disabled={isThinking || filteredArticles.length === 0}
              onChange={(e) => setChatInput(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && handleSendMessage()}
            />
            <button className="chat-send-btn" onClick={() => handleSendMessage()} disabled={isThinking || filteredArticles.length === 0}>
              <Send size={18} className="rtl-mirror" />
            </button>
          </div>
          <div className="chat-quick-actions">
            <button
              className="btn-secondary"
              style={{ fontSize: '0.8rem', padding: '6px 12px', background: 'rgb(var(--surface-rgb) / 0.6)' }}
              disabled={isThinking || filteredArticles.length === 0}
              onClick={() => handleSendMessage(t('chat.summarizeThemesPrompt'))}
            >
              {t('chat.summarizeThemes')}
            </button>
            <button
              className="btn-secondary"
              style={{ fontSize: '0.8rem', padding: '6px 12px', background: 'rgb(var(--surface-rgb) / 0.6)' }}
              disabled={isThinking || filteredArticles.length === 0}
              onClick={() => handleSendMessage(t('chat.draftBriefPrompt'))}
            >
              {t('chat.draftBrief')}
            </button>
          </div>
        </div>
      </div>

      <div
        className={`intell-preview ${mobilePanel === 'matches' ? 'mobile-open' : ''} ${showMatchesCollapsed ? 'intell-preview-collapsed' : ''}`}
      >
        <button type="button" className="intell-mobile-close" onClick={() => setMobilePanel(null)}>
          <X size={16} /> {t('detail.close')}
        </button>

        <div className="matches-panel-header">
          <button
            type="button"
            className="matches-collapse-btn"
            onClick={() => setMatchesCollapsed((value) => !value)}
            title={matchesCollapsed ? t('matches.expandPanel') : t('matches.collapsePanel')}
            aria-label={matchesCollapsed ? t('matches.expandPanel') : t('matches.collapsePanel')}
          >
            {showMatchesCollapsed ? <ChevronsLeft size={18} className="rtl-mirror" /> : <ChevronsRight size={18} className="rtl-mirror" />}
          </button>
          {!showMatchesCollapsed && (
            <h3 style={{ fontSize: '1.1rem', color: 'var(--text-light)', margin: 0 }}>
              {t('matches.title', { count: filteredArticles.length })}
            </h3>
          )}
        </div>

        {showMatchesCollapsed && (
          <span className="matches-collapsed-count" title={t('matches.collapsedTooltip', { count: filteredArticles.length })}>
            {formatNumber(filteredArticles.length, locale)}
          </span>
        )}

        {!showMatchesCollapsed && (
        <>
        {pagedArticles.length === 0 ? (
          <div className="preview-empty">{t('matches.noMatches')}</div>
        ) : (
          pagedArticles.map((article) => (
            <motion.div
              key={article.url}
              layout
              className="preview-card"
              onClick={() => {
                setSelectedArticle(article);
                setMobilePanel(null);
              }}
            >
              <div className="preview-meta">
                <span style={{ color: 'var(--secondary-color)', fontWeight: '500' }} dir="auto">{articleSourceLabel(article)}</span>
                <span className={`badge ${article.sentiment?.toLowerCase() || 'neutral'}`} style={{ padding: '2px 6px', fontSize: '0.65rem' }}>
                  {t(`sentimentLabels.${(article.sentiment || 'neutral').toLowerCase()}`)}
                </span>
                <span className="badge category" style={{ padding: '2px 6px', fontSize: '0.65rem' }} title={t('detail.writerTone')}>
                  {t('matches.writerTone')}: {t(`toneLabels.${article.writer_tone || 'neutral'}`)}
                </span>
                <span className="badge category" style={{ padding: '2px 6px', fontSize: '0.65rem' }} title={t('detail.articleTone')}>
                  {t('matches.articleTone')}: {t(`toneLabels.${article.article_tone || 'neutral'}`)}
                </span>
                <span className="badge category" style={{ padding: '2px 6px', fontSize: '0.65rem' }} title={t('detail.overallTone')}>
                  {t('matches.overallTone')}: {t(`toneLabels.${computeOverallTone(article.article_tone, article.writer_tone)}`)}
                </span>
                {article.project_similarity_score != null && (
                  <span className="badge score" style={{ padding: '2px 6px', fontSize: '0.65rem' }}>
                    {t('matches.match')}: {formatMatchScore(article.project_similarity_score)}
                  </span>
                )}
              </div>
              <div className="preview-title" dir="auto">{article.title}</div>
              <div style={{ display: 'flex', justifyContent: 'flex-end', fontSize: '0.8rem', color: 'var(--primary-color)' }}>
                {t('matches.viewDetails')} <ChevronRight size={14} className="rtl-mirror" />
              </div>
            </motion.div>
          ))
        )}

        {filteredArticles.length > MATCHES_PAGE_SIZE && (
          <div className="matches-pagination">
            <div className="matches-pagination-meta">
              {t('matches.showingOfTotal', {
                from: formatNumber((safeMatchesPage - 1) * MATCHES_PAGE_SIZE + 1, locale),
                to: formatNumber(Math.min(safeMatchesPage * MATCHES_PAGE_SIZE, filteredArticles.length), locale),
                total: formatNumber(filteredArticles.length, locale),
              })}
            </div>
            <div className="matches-pagination-controls">
              <button
                type="button"
                className="btn-secondary"
                onClick={() => setMatchesPage((value) => Math.max(1, value - 1))}
                disabled={safeMatchesPage <= 1}
                style={{ padding: '8px 10px', fontSize: '0.8rem' }}
              >
                <ChevronLeft size={14} className="rtl-mirror" /> {tCommon('pagination.previousPage')}
              </button>
              <span className="matches-pagination-chip">
                {tCommon('pagination.pageOfTotal', { page: safeMatchesPage, totalPages: totalMatchesPages })}
              </span>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => setMatchesPage((value) => Math.min(totalMatchesPages, value + 1))}
                disabled={safeMatchesPage >= totalMatchesPages}
                style={{ padding: '8px 10px', fontSize: '0.8rem' }}
              >
                Next <ChevronRight size={14} />
              </button>
            </div>
          </div>
        )}
        </>
        )}
      </div>

      <AnimatePresence>
        {selectedArticle && (
          <motion.div
            initial={{ opacity: 0, x: 50 }}
            animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: 0, x: 50 }}
            className="article-detail-overlay"
          >
            <button className="btn-secondary" style={{ alignSelf: 'flex-end', padding: '8px' }} onClick={() => setSelectedArticle(null)}>
              <X size={20} /> {t('detail.close')}
            </button>

            <div className="content-shell">
              <div className="article-meta-badges">
                <span className="badge category" dir="auto">{selectedArticle.article_category || selectedArticle.category || t('detail.topicFallback')}</span>
                <span className={`badge ${selectedArticle.sentiment?.toLowerCase() || 'neutral'}`}>
                  {t(`sentimentLabels.${(selectedArticle.sentiment || 'neutral').toLowerCase()}`)}
                </span>
                <span className="badge category" title={t('detail.writerTone')}>
                  {t('detail.writerTone')}: {t(`toneLabels.${selectedArticle.writer_tone || 'neutral'}`)}
                </span>
                <span className="badge category" title={t('detail.articleTone')}>
                  {t('detail.articleTone')}: {t(`toneLabels.${selectedArticle.article_tone || 'neutral'}`)}
                </span>
                <span className="badge category" title={t('detail.overallTone')}>
                  {t('detail.overallTone')}: {t(`toneLabels.${computeOverallTone(selectedArticle.article_tone, selectedArticle.writer_tone)}`)}
                </span>
                <span className="badge score">{t('detail.score')}: {selectedArticle.relevance_score}/10</span>
                {selectedArticle.project_similarity_score != null && (
                  <span className="badge score">{t('detail.projectMatch')}: {formatMatchScore(selectedArticle.project_similarity_score)}</span>
                )}
              </div>

              <h1 style={{ fontSize: '2rem', marginBottom: '10px' }} dir="auto">{selectedArticle.title}</h1>
              <div className="article-byline">
                <span dir="auto">{articleSourceLabel(selectedArticle)}</span>
                {selectedArticle.published && <span>{formatDate(selectedArticle.published, locale)}</span>}
                {selectedArticle.author && <span dir="auto">{t('detail.byAuthor', { author: selectedArticle.author })}</span>}
                {articleSourceLink(selectedArticle) && (
                  <a href={articleSourceLink(selectedArticle)} target="_blank" rel="noopener noreferrer" style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                    {t('detail.viewOriginal')} <ExternalLink size={12} />
                  </a>
                )}
              </div>

              <div
                style={{
                  background: 'rgb(var(--blue-rgb) / 0.05)',
                  padding: '20px',
                  borderRadius: '12px',
                  borderInlineStart: '4px solid var(--secondary-color)',
                  marginBottom: '30px',
                }}
              >
                <h3 style={{ marginBottom: '10px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <Bot size={18} /> {t('detail.aiAnalysis')}
                </h3>
                <p style={{ lineHeight: '1.6' }} dir="auto">{selectedArticle.insight_json?.summary || selectedArticle.summary}</p>
                {selectedArticle.insight_json?.frequent_ideas?.length ? (
                  <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', marginTop: '12px' }}>
                    {selectedArticle.insight_json.frequent_ideas.slice(0, 4).map((item) => (
                      <span key={item.idea} className="badge score" style={{ textTransform: 'none' }} dir="auto">
                        {item.idea}
                      </span>
                    ))}
                  </div>
                ) : null}
              </div>

              <h3 style={{ marginBottom: '15px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <FileText size={18} /> {t('detail.fullText')}
              </h3>
              <div style={{ lineHeight: '1.8', whiteSpace: 'pre-wrap', color: 'var(--ink-2)' }} dir="auto">
                {selectedArticle.text}
              </div>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
