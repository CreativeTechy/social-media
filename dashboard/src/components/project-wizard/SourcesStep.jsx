import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Plus, RefreshCw, Rss, Search } from 'lucide-react';
import NewsCollectorSettingsCard from './NewsCollectorSettingsCard.jsx';
import {
  applyDefaultSources, createSource, getDefaultSourcesStatus, linkSource, listDefaultSources, listSources, unlinkSource,
} from '../../api/collectionSourcesApi.js';
import { getNewsCollectorSettings, saveNewsCollectorSettings } from '../../api/newsCollectorApi.js';
import { listProjectCollectionSources } from '../../api/collectionApi.js';

// Mirrors strata-scraper's ProjectsPage.jsx step 5 ("Sources"): same cards,
// same tabs, same inline new-source form. The one difference is when things
// are written: here the project already exists by this step, so linking a
// source is immediate, and the default pack / News Collector settings are
// written on Continue (the scraper sent both with its final create call).

const emptyNewSourceDraft = {
  url: '',
  name: '',
  source_type: 'rss',
  reddit_kind: 'subreddit',
  linkedin_kind: 'company',
  threads_kind: 'profile',
  facebook_kind: 'page',
  instagram_kind: 'profile',
};

const SOURCE_TYPE_OPTIONS = [
  'rss', 'web', 'hashtag', 'keyword', 'username', 'tweet', 'reddit', 'telegram', 'linkedin', 'threads', 'facebook', 'instagram',
];
const SOURCE_ASSIGN_TABS = ['all', ...SOURCE_TYPE_OPTIONS];

const TERM_SOURCE_TYPES = new Set(['hashtag', 'keyword', 'username']);
// hashtag/username/tweet are grouped under one "Twitter/X" tab in the new-source
// form; "keyword" is a Google News search, not an X search, so it stays its own tab.
const TWITTER_SOURCE_TYPES = new Set(['hashtag', 'username', 'tweet']);
const SOURCE_TYPE_FORM_TABS = ['rss', 'web', 'keyword', 'twitter', 'reddit', 'telegram', 'linkedin', 'threads', 'facebook', 'instagram'];
const TWITTER_SUB_TYPE_OPTIONS = ['hashtag', 'username', 'tweet'];
const TERM_SOURCE_PLACEHOLDER_TYPES = new Set(['hashtag', 'username', 'keyword']);
const URL_FIELD_PLACEHOLDER_TYPES = new Set(['reddit', 'telegram', 'linkedin', 'tweet', 'threads', 'facebook', 'instagram']);

// A bare keyword is crawled as a Google News search, so "coffee" alone returns
// industry-wide news; prefixing the project name scopes it to the project.
function scopeKeywordTerm(projectName, term, sourceType) {
  const trimmedTerm = (term || '').trim();
  if (sourceType !== 'keyword') return trimmedTerm;
  const trimmedName = (projectName || '').trim();
  if (!trimmedName || trimmedTerm.toLowerCase().includes(trimmedName.toLowerCase())) return trimmedTerm;
  return `${trimmedName} ${trimmedTerm}`.trim();
}

// The unified API stores the News Collector settings as news_collector_*;
// the card edits the scraper's ai_briefing_* shape.
function fromApiSettings(settings = {}) {
  return {
    ai_briefing_enabled: Boolean(settings.news_collector_enabled),
    ai_briefing_language: settings.news_collector_language || 'ar',
    ai_briefing_count: settings.news_collector_count ?? 30,
    ai_briefing_date: settings.news_collector_date || '',
    ai_briefing_topics: settings.news_collector_topics ?? null,
  };
}

function toApiSettings(value) {
  return {
    news_collector_enabled: value.ai_briefing_enabled !== false,
    news_collector_language: value.ai_briefing_language || 'ar',
    news_collector_count: value.ai_briefing_count === '' ? null : value.ai_briefing_count,
    news_collector_date: value.ai_briefing_date || null,
    news_collector_topics: value.ai_briefing_topics ?? null,
  };
}

export default function SourcesStep({
  stepNumber, draft, setDraft, projectId, isEditRoute = false, canEditSources, canEditNewsCollector,
  disabled, onBack, onContinue,
}) {
  const { t } = useTranslation('projects');
  const [pool, setPool] = useState([]);
  const [linked, setLinked] = useState(() => new Set());
  const [activeSourceTab, setActiveSourceTab] = useState('all');
  const [sourceAssignQuery, setSourceAssignQuery] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const [showNewSourceForm, setShowNewSourceForm] = useState(false);
  const [newSourceDraft, setNewSourceDraft] = useState(emptyNewSourceDraft);
  const [isCreatingSource, setIsCreatingSource] = useState(false);
  const [newSourceError, setNewSourceError] = useState('');

  // Default source pack: offered as the scraper's "add the defaults" toggle
  // until the project uses it; applied on Continue.
  const [defaultSources, setDefaultSources] = useState([]);
  const [defaultsInUse, setDefaultsInUse] = useState(false);
  const [includeDefaults, setIncludeDefaults] = useState(!isEditRoute);

  // News Collector settings: loaded from the project, saved on Continue.
  const [newsCollector, setNewsCollector] = useState(null);
  const [newsCollectorDefaults, setNewsCollectorDefaults] = useState(null);
  const [newsCollectorDirty, setNewsCollectorDirty] = useState(false);

  const applyLinkedRows = (rows) => setLinked(new Set(rows.map((s) => Number(s.id))));

  const load = useCallback(async () => {
    if (!projectId) return;
    try {
      const [all, mine] = await Promise.all([listSources(), listProjectCollectionSources(projectId)]);
      setPool(all);
      applyLinkedRows(mine);
    } catch (err) {
      setError(err?.message || t('wizard.sources.loadFailed'));
    }
  }, [projectId, t]);

  useEffect(() => {
    if (!projectId) return undefined;
    let cancelled = false;
    Promise.all([listSources(), listProjectCollectionSources(projectId)])
      .then(([all, mine]) => {
        if (cancelled) return;
        setPool(all);
        applyLinkedRows(mine);
      })
      .catch((err) => { if (!cancelled) setError(err?.message || t('wizard.sources.loadFailed')); });
    if (canEditSources) {
      listDefaultSources()
        .then((rows) => { if (!cancelled) setDefaultSources(rows); })
        .catch(() => {});
      getDefaultSourcesStatus(projectId)
        .then((status) => { if (!cancelled) setDefaultsInUse(Boolean(status?.uses_default_sources)); })
        .catch(() => {});
    }
    getNewsCollectorSettings(projectId)
      .then((payload) => {
        if (cancelled) return;
        setNewsCollector(fromApiSettings(payload.settings));
        setNewsCollectorDefaults(payload.defaults || null);
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [projectId, canEditSources, t]);

  const toggleSource = async (source) => {
    const id = Number(source.id);
    setBusy(true);
    setError('');
    try {
      const rows = linked.has(id) ? await unlinkSource(projectId, id) : await linkSource(projectId, id);
      applyLinkedRows(rows);
    } catch (err) {
      setError(err?.message || t('wizard.sources.linkFailed'));
    } finally {
      setBusy(false);
    }
  };

  const sourceTabCounts = useMemo(() => {
    const result = { all: pool.length };
    pool.forEach((s) => { const type = s.source_type || 'rss'; result[type] = (result[type] || 0) + 1; });
    return result;
  }, [pool]);

  const visibleSourcesForActiveTab = useMemo(() => {
    const needle = sourceAssignQuery.trim().toLowerCase();
    return pool.filter((s) => (activeSourceTab === 'all' || (s.source_type || 'rss') === activeSourceTab)
      && (!needle || [s.name, s.url, s.source_type].filter(Boolean).some((v) => String(v).toLowerCase().includes(needle))));
  }, [pool, activeSourceTab, sourceAssignQuery]);

  const bulk = async (select) => {
    const targets = visibleSourcesForActiveTab.filter((source) => linked.has(Number(source.id)) !== select);
    setBusy(true);
    setError('');
    try {
      let rows = null;
      for (const source of targets) {
        rows = select ? await linkSource(projectId, source.id) : await unlinkSource(projectId, source.id);
      }
      if (Array.isArray(rows)) applyLinkedRows(rows);
    } catch (err) {
      setError(err?.message || t('wizard.sources.linkFailed'));
      await load();
    } finally {
      setBusy(false);
    }
  };
  const visibleSelectedCountForActiveTab = visibleSourcesForActiveTab.filter((s) => linked.has(Number(s.id))).length;
  const allVisibleSelectedForActiveTab = visibleSourcesForActiveTab.length > 0
    && visibleSelectedCountForActiveTab === visibleSourcesForActiveTab.length;

  const createSourceInline = async () => {
    const isTermType = TERM_SOURCE_TYPES.has(newSourceDraft.source_type);
    const payload = {
      url: isTermType ? '' : newSourceDraft.url.trim(),
      name: isTermType
        ? scopeKeywordTerm(draft.name, newSourceDraft.name, newSourceDraft.source_type)
        : newSourceDraft.name.trim(),
      source_type: newSourceDraft.source_type,
      enabled: true,
    };
    for (const type of ['reddit', 'linkedin', 'threads', 'facebook', 'instagram']) {
      if (newSourceDraft.source_type === type) payload[`${type}_kind`] = newSourceDraft[`${type}_kind`] || emptyNewSourceDraft[`${type}_kind`];
    }
    if (isCreatingSource) return;
    if (isTermType ? !payload.name : !payload.url) return;

    setIsCreatingSource(true);
    setNewSourceError('');
    try {
      const created = await createSource(payload);
      applyLinkedRows(await linkSource(projectId, created.id));
      setPool(await listSources());
      setNewSourceDraft(emptyNewSourceDraft);
      setShowNewSourceForm(false);
    } catch (err) {
      setNewSourceError(err?.message || t('errors.createSourceFailed'));
    } finally {
      setIsCreatingSource(false);
    }
  };

  const continueStep = async () => {
    setBusy(true);
    setError('');
    try {
      if (canEditSources && includeDefaults && !defaultsInUse && defaultSources.length > 0) {
        const result = await applyDefaultSources(projectId);
        if (Array.isArray(result?.sources)) applyLinkedRows(result.sources);
        setDefaultsInUse(true);
      }
      if (canEditNewsCollector && newsCollector && newsCollectorDirty) {
        const saved = await saveNewsCollectorSettings(projectId, toApiSettings(newsCollector));
        setNewsCollector(fromApiSettings(saved.settings));
        setNewsCollectorDirty(false);
      }
      onContinue();
    } catch (err) {
      setError(err?.message || t('wizard.sources.linkFailed'));
    } finally {
      setBusy(false);
    }
  };

  const sourceTypeLabel = (type) => t(`sourceTypes.${type || 'rss'}`, { defaultValue: type || 'RSS' });
  const locked = disabled || busy;
  const selectedSourceCount = linked.size;

  return (
    <div className="glass-card project-wizard-panel">
      <div className="panel-header-tight project-wizard-panel-header">
        <strong style={{ fontSize: '1rem' }}>{t('wizard.sources.stepHeading', { step: stepNumber })}</strong>
        <span className="panel-chip">{t('wizard.sources.selectedSources', { count: selectedSourceCount })}</span>
      </div>

      <div className="project-wizard-form">
        <div className="admin-item-card" style={{ margin: 0 }}>
          <div className="panel-header-tight project-wizard-card-header">
            <strong style={{ fontSize: '0.94rem' }}>{t('wizard.sources.windowTitle')}</strong>
          </div>
          <div className="form-row-even">
            <label className="wizard-field">
              <span className="wizard-field-label">{t('wizard.sources.startDate')}</span>
              <input
                type="date"
                className="source-input"
                value={draft.start_date}
                onChange={(e) => setDraft((prev) => ({ ...prev, start_date: e.target.value }))}
                disabled={locked}
              />
            </label>
            <label className="wizard-field">
              <span className="wizard-field-label">{t('wizard.sources.endDate')}</span>
              <input
                type="date"
                className="source-input"
                value={draft.end_date}
                onChange={(e) => setDraft((prev) => ({ ...prev, end_date: e.target.value }))}
                disabled={locked}
              />
            </label>
          </div>
          <div style={{ marginTop: 10, color: 'var(--text-light)', fontSize: '0.84rem', lineHeight: 1.5 }}>
            {t('wizard.sources.windowHint')}
          </div>
        </div>

        {canEditSources && !defaultsInUse && defaultSources.length > 0 && (
          <div className="admin-item-card" style={{ margin: 0 }}>
            <div className="panel-header-tight project-wizard-card-header">
              <strong style={{ fontSize: '0.94rem' }}>{t('wizard.sources.defaultsTitle')}</strong>
              <span className={`panel-chip ${includeDefaults ? 'success' : 'muted'}`}>
                {t('wizard.sources.defaultsCount', { count: defaultSources.length })}
              </span>
            </div>
            <label style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <input
                type="checkbox"
                checked={includeDefaults}
                onChange={(e) => setIncludeDefaults(e.target.checked)}
                disabled={locked}
              />
              <span style={{ fontSize: '0.86rem' }}>{t('wizard.sources.defaultsToggle')}</span>
            </label>
            <details style={{ marginTop: 10 }}>
              <summary style={{ cursor: 'pointer', color: 'var(--text-light)', fontSize: '0.84rem' }}>
                {t('wizard.sources.defaultsShow')}
              </summary>
              <ul style={{ margin: '8px 0 0', paddingInlineStart: 18, columns: '2 220px', fontSize: '0.84rem', lineHeight: 1.6 }}>
                {defaultSources.map((source) => (
                  <li key={source.url} dir="auto" title={source.url}>{source.name || source.url}</li>
                ))}
              </ul>
            </details>
          </div>
        )}

        {newsCollector && (
          <NewsCollectorSettingsCard
            value={newsCollector}
            defaults={newsCollectorDefaults}
            onChange={(patch) => {
              setNewsCollector((prev) => ({ ...prev, ...patch }));
              setNewsCollectorDirty(true);
            }}
            disabled={locked || !canEditNewsCollector}
          />
        )}

        <div className="assign-sources-panel">
          <div className="assign-sources-header">
            <div>
              <div className="assign-sources-kicker">{t('wizard.sources.kicker')}</div>
              <strong className="assign-sources-title">{t('wizard.sources.heading')}</strong>
            </div>
            <div className="assign-sources-summary">
              <span className="panel-chip">{t('wizard.sources.selected', { n: selectedSourceCount })}</span>
              <span className="panel-chip muted">{t('wizard.sources.shown', { n: visibleSourcesForActiveTab.length })}</span>
            </div>
          </div>

          {pool.length > 0 && (
            <div className="source-type-tabs" role="tablist" aria-label={t('wizard.sources.filterByType')}>
              {SOURCE_ASSIGN_TABS.map((tab) => {
                const isActive = activeSourceTab === tab;
                return (
                  <button
                    key={tab}
                    type="button"
                    role="tab"
                    aria-selected={isActive}
                    className={`source-type-tab ${isActive ? 'active' : ''}`}
                    onClick={() => setActiveSourceTab(tab)}
                    disabled={locked}
                  >
                    {tab === 'all' ? t('wizard.sources.allTab') : sourceTypeLabel(tab)}
                    <span className="source-type-tab-count">{sourceTabCounts[tab] || 0}</span>
                  </button>
                );
              })}
            </div>
          )}

          <div className="assign-sources-toolbar">
            <label className="assign-sources-search">
              <Search size={14} />
              <input
                type="text"
                value={sourceAssignQuery}
                onChange={(e) => setSourceAssignQuery(e.target.value)}
                placeholder={t('wizard.sources.filterPlaceholder')}
                disabled={locked}
                dir="auto"
              />
            </label>

            {canEditSources && (
              <div className="assign-sources-actions">
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => bulk(true)}
                  disabled={locked || visibleSourcesForActiveTab.length === 0 || allVisibleSelectedForActiveTab}
                  style={{ padding: '8px 10px', fontSize: '0.78rem' }}
                >
                  {t('wizard.sources.selectVisible')}
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => bulk(false)}
                  disabled={locked || visibleSelectedCountForActiveTab === 0}
                  style={{ padding: '8px 10px', fontSize: '0.78rem' }}
                >
                  {t('wizard.sources.clearVisible')}
                </button>
                <button
                  type="button"
                  className={`btn-secondary ${showNewSourceForm ? 'active' : ''}`}
                  onClick={() => {
                    setNewSourceError('');
                    setShowNewSourceForm((prev) => !prev);
                  }}
                  disabled={locked}
                  style={{ padding: '8px 10px', fontSize: '0.78rem' }}
                >
                  <Rss size={14} /> {showNewSourceForm ? t('common:actions.close') : t('wizard.sources.newSource')}
                </button>
              </div>
            )}
          </div>

          {showNewSourceForm && (
            <div
              style={{
                display: 'grid',
                gap: 10,
                padding: 14,
                marginBottom: 10,
                borderRadius: 14,
                border: '1px solid var(--border)',
                background: 'var(--surface)',
              }}
            >
              <strong style={{ fontSize: '0.86rem' }}>{t('wizard.newSource.title')}</strong>
              <div style={{ display: 'grid', gap: 6 }}>
                <span className="wizard-field-label">{t('wizard.newSource.typeLabel')}</span>
                <div className="source-type-tabs" role="tablist" aria-label={t('wizard.newSource.chooseType')}>
                  {SOURCE_TYPE_FORM_TABS.map((option) => {
                    const isActive = option === 'twitter'
                      ? TWITTER_SOURCE_TYPES.has(newSourceDraft.source_type)
                      : newSourceDraft.source_type === option;
                    return (
                      <button
                        key={option}
                        type="button"
                        role="tab"
                        aria-selected={isActive}
                        className={`source-type-tab ${isActive ? 'active' : ''}`}
                        onClick={() => setNewSourceDraft((prev) => ({
                          ...prev,
                          source_type: option === 'twitter'
                            ? (TWITTER_SOURCE_TYPES.has(prev.source_type) ? prev.source_type : 'hashtag')
                            : option,
                        }))}
                        disabled={isCreatingSource}
                      >
                        {sourceTypeLabel(option)}
                      </button>
                    );
                  })}
                </div>
              </div>
              {TWITTER_SOURCE_TYPES.has(newSourceDraft.source_type) && (
                <label className="wizard-field">
                  <span className="wizard-field-label">{t('wizard.newSource.twitterKind')}</span>
                  <select
                    className="filter-select"
                    value={newSourceDraft.source_type}
                    onChange={(e) => setNewSourceDraft((prev) => ({ ...prev, source_type: e.target.value }))}
                    disabled={isCreatingSource}
                  >
                    {TWITTER_SUB_TYPE_OPTIONS.map((option) => (
                      <option key={option} value={option}>{sourceTypeLabel(option)}</option>
                    ))}
                  </select>
                </label>
              )}
              {newSourceDraft.source_type === 'reddit' && (
                <label className="wizard-field">
                  <span className="wizard-field-label">{t('wizard.newSource.redditKind')}</span>
                  <select
                    className="filter-select"
                    value={newSourceDraft.reddit_kind}
                    onChange={(e) => setNewSourceDraft((prev) => ({ ...prev, reddit_kind: e.target.value }))}
                    disabled={isCreatingSource}
                  >
                    <option value="subreddit">{t('wizard.newSource.redditKinds.subreddit')}</option>
                    <option value="user">{t('wizard.newSource.redditKinds.user')}</option>
                    <option value="search">{t('wizard.newSource.redditKinds.search')}</option>
                    <option value="subreddit_search">{t('wizard.newSource.redditKinds.subreddit_search')}</option>
                  </select>
                  <span style={{ fontSize: '0.78rem', color: 'var(--text-light)' }}>
                    {newSourceDraft.reddit_kind === 'subreddit_search'
                      ? t('wizard.newSource.redditSubredditSearchHint')
                      : t('wizard.newSource.redditHint')}
                  </span>
                </label>
              )}
              {newSourceDraft.source_type === 'linkedin' && (
                <label className="wizard-field">
                  <span className="wizard-field-label">{t('wizard.newSource.linkedinKind')}</span>
                  <select
                    className="filter-select"
                    value={newSourceDraft.linkedin_kind}
                    onChange={(e) => setNewSourceDraft((prev) => ({ ...prev, linkedin_kind: e.target.value }))}
                    disabled={isCreatingSource}
                  >
                    <option value="company">{t('wizard.newSource.linkedinKinds.company')}</option>
                    <option value="profile">{t('wizard.newSource.linkedinKinds.profile')}</option>
                    <option value="search">{t('wizard.newSource.linkedinKinds.search')}</option>
                  </select>
                  <span style={{ fontSize: '0.78rem', color: 'var(--text-light)' }}>{t('wizard.newSource.linkedinHint')}</span>
                </label>
              )}
              {newSourceDraft.source_type === 'threads' && (
                <label className="wizard-field">
                  <span className="wizard-field-label">{t('wizard.newSource.threadsKind')}</span>
                  <select
                    className="filter-select"
                    value={newSourceDraft.threads_kind}
                    onChange={(e) => setNewSourceDraft((prev) => ({ ...prev, threads_kind: e.target.value }))}
                    disabled={isCreatingSource}
                  >
                    <option value="profile">{t('wizard.newSource.threadsKinds.profile')}</option>
                    <option value="search">{t('wizard.newSource.threadsKinds.search')}</option>
                  </select>
                  <span style={{ fontSize: '0.78rem', color: 'var(--text-light)' }}>{t('wizard.newSource.requiresApify')}</span>
                </label>
              )}
              {newSourceDraft.source_type === 'facebook' && (
                <label className="wizard-field">
                  <span className="wizard-field-label">{t('wizard.newSource.facebookKind')}</span>
                  <select
                    className="filter-select"
                    value={newSourceDraft.facebook_kind}
                    onChange={(e) => setNewSourceDraft((prev) => ({ ...prev, facebook_kind: e.target.value }))}
                    disabled={isCreatingSource}
                  >
                    <option value="page">{t('wizard.newSource.facebookKinds.page')}</option>
                    <option value="group">{t('wizard.newSource.facebookKinds.group')}</option>
                    <option value="profile">{t('wizard.newSource.facebookKinds.profile')}</option>
                    <option value="search">{t('wizard.newSource.facebookKinds.search')}</option>
                  </select>
                  <span style={{ fontSize: '0.78rem', color: 'var(--text-light)' }}>{t('wizard.newSource.facebookHint')}</span>
                </label>
              )}
              {newSourceDraft.source_type === 'instagram' && (
                <label className="wizard-field">
                  <span className="wizard-field-label">{t('wizard.newSource.instagramKind')}</span>
                  <select
                    className="filter-select"
                    value={newSourceDraft.instagram_kind}
                    onChange={(e) => setNewSourceDraft((prev) => ({ ...prev, instagram_kind: e.target.value }))}
                    disabled={isCreatingSource}
                  >
                    <option value="profile">{t('wizard.newSource.instagramKinds.profile')}</option>
                    <option value="hashtag">{t('wizard.newSource.instagramKinds.hashtag')}</option>
                    <option value="search">{t('wizard.newSource.instagramKinds.search')}</option>
                  </select>
                  <span style={{ fontSize: '0.78rem', color: 'var(--text-light)' }}>{t('wizard.newSource.requiresApify')}</span>
                </label>
              )}
              {!TERM_SOURCE_TYPES.has(newSourceDraft.source_type) && (
                <input
                  type="text"
                  className="source-input"
                  placeholder={
                    newSourceDraft.source_type === 'reddit' && newSourceDraft.reddit_kind === 'subreddit_search'
                      ? t('wizard.newSource.urlPlaceholderRedditSubredditSearch')
                      : URL_FIELD_PLACEHOLDER_TYPES.has(newSourceDraft.source_type)
                        ? t(`wizard.newSource.urlPlaceholders.${newSourceDraft.source_type}`)
                        : t('wizard.newSource.urlPlaceholderDefault')
                  }
                  value={newSourceDraft.url}
                  onChange={(e) => setNewSourceDraft((prev) => ({ ...prev, url: e.target.value }))}
                  disabled={isCreatingSource}
                  dir="auto"
                />
              )}
              <input
                type="text"
                className="source-input"
                placeholder={
                  TERM_SOURCE_PLACEHOLDER_TYPES.has(newSourceDraft.source_type)
                    ? t(`wizard.newSource.termPlaceholders.${newSourceDraft.source_type}`)
                    : t('wizard.newSource.namePlaceholderDefault')
                }
                value={newSourceDraft.name}
                onChange={(e) => setNewSourceDraft((prev) => ({ ...prev, name: e.target.value }))}
                disabled={isCreatingSource}
                dir="auto"
              />
              {newSourceError && <p className="collection-error" role="alert">{newSourceError}</p>}
              <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="btn-primary"
                  onClick={createSourceInline}
                  disabled={
                    isCreatingSource
                    || (TERM_SOURCE_TYPES.has(newSourceDraft.source_type) ? !newSourceDraft.name.trim() : !newSourceDraft.url.trim())
                  }
                  style={{ minWidth: 160 }}
                >
                  {isCreatingSource ? (
                    <><RefreshCw size={16} className="spin" /> {t('wizard.newSource.creating')}</>
                  ) : (
                    <><Plus size={16} /> {t('wizard.newSource.create')}</>
                  )}
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => {
                    setShowNewSourceForm(false);
                    setNewSourceDraft(emptyNewSourceDraft);
                    setNewSourceError('');
                  }}
                  disabled={isCreatingSource}
                >
                  {t('common:actions.cancel')}
                </button>
              </div>
            </div>
          )}

          <div className="assign-sources-list">
            {pool.length === 0 ? (
              <div style={{ color: 'var(--text-light)', fontSize: '0.85rem' }}>{t('wizard.sources.noSources')}</div>
            ) : visibleSourcesForActiveTab.length === 0 ? (
              <div className="admin-empty-state" style={{ padding: '16px 10px' }}>
                <div className="admin-empty-state-icon" style={{ width: 36, height: 36 }}>
                  <Search size={16} />
                </div>
                <strong>{t('wizard.sources.noMatchesTitle')}</strong>
                <span>
                  {sourceAssignQuery.trim()
                    ? t('wizard.sources.tryDifferentSearch')
                    : activeSourceTab === 'all'
                      ? t('wizard.sources.noneAvailable')
                      : t('wizard.sources.noneOfType', { type: sourceTypeLabel(activeSourceTab) })}
                </span>
              </div>
            ) : (
              visibleSourcesForActiveTab.map((source) => {
                const isSelected = linked.has(Number(source.id));
                const projectCount = Array.isArray(source.project_ids) ? source.project_ids.length : 0;
                return (
                  <label key={source.id} className={`assign-source-item ${isSelected ? 'selected' : ''}`}>
                    <input
                      type="checkbox"
                      checked={isSelected}
                      onChange={() => toggleSource(source)}
                      disabled={locked || !canEditSources}
                    />
                    <div className="assign-source-copy">
                      <div className="assign-source-topline">
                        <strong className="assign-source-name project-term-name" dir="auto">{source.name || source.url}</strong>
                        <span className={`panel-chip ${source.enabled ? 'success' : 'muted'}`}>
                          {source.enabled ? t('sourceState.enabled') : t('sourceState.disabled')}
                        </span>
                      </div>
                      <div className="assign-source-url ltr-isolate">{source.url}</div>
                      <div className="assign-source-meta">
                        <span>{sourceTypeLabel(source.source_type)}</span>
                        <span>{t('wizard.sources.projectCount', { count: projectCount })}</span>
                      </div>
                    </div>
                  </label>
                );
              })
            )}
          </div>
        </div>

        {error && <p className="collection-error" role="alert">{error}</p>}

        <div className="project-wizard-nav-row">
          <button type="button" className="btn-secondary wizard-btn-back" onClick={onBack} disabled={locked}>
            {t('common:actions.back')}
          </button>
          <button type="button" className="btn-primary wizard-btn-continue" onClick={continueStep} disabled={locked}>
            {busy ? <RefreshCw size={16} className="spin" /> : null}
            {t('wizard.actions.continue')}
          </button>
        </div>
      </div>
    </div>
  );
}
