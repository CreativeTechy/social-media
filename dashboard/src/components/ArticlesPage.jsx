import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { AnimatePresence } from 'framer-motion';
import { Calendar, Search, ChevronLeft, ChevronRight, SlidersHorizontal, Trash2, Filter, Download, Upload, AlertTriangle, LayoutGrid, Languages, List, FolderKanban, X } from 'lucide-react';
import ConfirmModal from './ConfirmModal';
import DocumentImportBanner from './articles/DocumentImportBanner.jsx';
import ImportOptionsModal from './articles/ImportOptionsModal.jsx';
import RemoveProjectArticlesDialog from './articles/RemoveProjectArticlesDialog.jsx';
import SkeletonArticleCard from './articles/SkeletonArticleCard.jsx';
import ArticleCard from './articles/ArticleCard.jsx';
import ArticleRow from './articles/ArticleRow.jsx';
import { CERTAINTY_LEVELS } from '../lib/certainty.js';
import { useAuth } from '../auth/useAuth.js';
import {
  SENTIMENTS, ARTICLE_STATUSES, ARTICLE_ORIGINS, SORT_OPTIONS, PAGE_SIZES, DOCUMENT_NAME_RE,
  FULL_IMPORT_ACCEPT, getPageNumbers,
} from '../lib/articleHelpers.jsx';
import {
  uploadDocuments,
  pollDocumentExtraction,
  pollArticleCandidates,
  listDocumentArticles,
  approveDocumentArticlesForDocuments,
  listDocuments,
} from '../api/projectDocumentsApi.js';
import {
  listArticles,
  exportArticles,
  getArticleFacets,
} from '../api/articlesApi.js';
import { listProjectSources } from '../api/projectsApi.js';
import { getPipelineRun } from '../api/pipelineRunsApi.js';
import { formatNumber } from '../lib/i18nFormat.js';
import {
  evidenceApiParams, readEvidenceParams, removeEvidenceKey, publishedDateBucket, readPublishedDate,
  PLACE_COMPANION_KEYS, LABEL_COMPANION_KEYS,
} from '../lib/evidenceLinks.js';
import { today, parseDay, toDay } from '../lib/incidentPeriods.js';
import { eventTypeLabel, useEventTypes } from '../lib/eventTypes.js';
import EvidenceFilterBar from './articles/EvidenceFilterBar.jsx';
import ArticleFacetFilters from './articles/ArticleFacetFilters.jsx';
import { LabelProjectProvider, useLabelProjectId } from '../i18n/LabelProjectContext.jsx';
import { TranslationTargetSelect } from './articles/ArticleTranslation.jsx';
import { useArticleTranslationTarget } from '../lib/articleTranslation.js';
import '../styles/Articles.css';
import { formatStoredMessage } from '../lib/storedMessage.js';

const VIEW_MODES = [
  { value: 'card', labelKey: 'viewMode.cards', icon: LayoutGrid },
  { value: 'list', labelKey: 'viewMode.list', icon: List },
];

// SORT_OPTIONS' own `label` (from articleHelpers.jsx, not owned by this
// localization pass) stays the English fallback if a future sort value isn't
// in this map yet - the `value` driving the actual sort query is untouched
// either way.
const SORT_LABEL_KEYS = {
  'published.desc': 'sort.publishedDesc',
  'published.asc': 'sort.publishedAsc',
  'relevance_score.desc': 'sort.relevanceDesc',
  'relevance_score.asc': 'sort.relevanceAsc',
  'created_at.desc': 'sort.createdDesc',
};

// Bounded enum (positive/negative/neutral/mixed) - only the displayed label
// is translated, the <option value=""> stays the raw English enum code.
const SENTIMENT_LABEL_KEYS = {
  positive: 'sentiment.positive',
  negative: 'sentiment.negative',
  neutral: 'sentiment.neutral',
  mixed: 'sentiment.mixed',
};

const STATUS_LABEL_KEYS = {
  assessed: 'status.assessed',
  pending: 'status.pending',
  failed: 'status.failed',
  not_assessed: 'status.notAssessed',
};

// Where a search looks (backend articles_search.SEARCH_FIELDS): everything,
// with semantic matching, or one field by keyword.
const SEARCH_FIELDS = ['all', 'title', 'body'];
// One shared empty list, so memos over a not-yet-loaded list stay stable.
const EMPTY_LIST = [];

// The published-date quick picks, in days back from today (inclusive).
const PUBLISHED_PRESETS = ['7', '30', '90'];

// The project-scoped filters behind "More filters": evidence params the
// page sets itself (see ArticleFacetFilters), counted for the button badge.
const MORE_EVIDENCE_KEYS = ['language', 'region', 'trust', 'alignment', 'actor', 'theme', 'place', 'has'];

function daysAgo(days) {
  const date = parseDay(today());
  date.setDate(date.getDate() - (days - 1));
  return toDay(date);
}

function readMoreFiltersOpen() {
  try {
    return window.localStorage.getItem('articles-more-filters-open') === '1';
  } catch {
    return false;
  }
}

export default function ArticlesPage({ project = null, projectId = null, projects = [] }) {
  const { t, i18n } = useTranslation(['articles', 'common']);
  const { t: tErrors } = useTranslation('errors');
  const locale = i18n.language;
  const normalizedProjectId = useMemo(() => {
    if (projectId == null) return null;
    if (typeof projectId === 'object') {
      const nestedId = Number(projectId?.id);
      return Number.isFinite(nestedId) ? nestedId : null;
    }
    const parsed = Number(projectId);
    return Number.isFinite(parsed) ? parsed : null;
  }, [projectId]);
  // Read once on mount (lazy initializers only run on the first render) so a link
  // like /articles?search=EV&project_id=3 (e.g. from the "Trending keywords &
  // hashtags" card) pre-fills the filters. Later edits to these filters do
  // get mirrored back into the URL (see the sync effect below), so a round
  // trip through the article detail page can restore them on return.
  const [searchParams, setSearchParams] = useSearchParams();
  const location = useLocation();
  const [searchInput, setSearchInput] = useState(() => searchParams.get('search') || '');
  const [search, setSearch] = useState(() => searchParams.get('search') || '');
  const [searchIn, setSearchIn] = useState(() => (
    SEARCH_FIELDS.includes(searchParams.get('search_in')) ? searchParams.get('search_in') : 'all'
  ));
  const [sentiment, setSentiment] = useState(() => searchParams.get('sentiment') || 'all');
  const [status, setStatus] = useState(() => searchParams.get('status') || 'all');
  // How each article first arrived: an uploaded/imported document or online
  // collection (GET /api/articles' `origin`, article_origins.first_seen_kind).
  const [origin, setOrigin] = useState(() => (
    ARTICLE_ORIGINS.includes(searchParams.get('origin')) ? searchParams.get('origin') : 'all'
  ));
  // A certainty level (services/articles/certainty.py) only exists per
  // project, so the filter is cleared with the project like the source filters.
  const [certainty, setCertainty] = useState(() => searchParams.get('certainty') || 'all');
  const [projectFilter, setProjectFilter] = useState(() => (
    searchParams.get('project_id') || (normalizedProjectId != null ? String(normalizedProjectId) : 'all')
  ));
  // Lets a link from the Sources tab (SourcesPage.jsx) deep-link straight
  // into the matching document's articles, the same way `search`/`project_id`
  // above pre-fill from the URL.
  const [sourceFilter, setSourceFilter] = useState(() => searchParams.get('source') || 'all');
  // The real-source counterpart to sourceFilter above: a "real" source (an
  // article whose own url isn't the document:// scheme, grouped by hostname -
  // see list_project_sources()) instead of an uploaded document. The two are
  // mutually exclusive by construction (an article is either a document split
  // or has its own real url, never both), so picking one clears the other.
  const [sourceHostFilter, setSourceHostFilter] = useState(() => searchParams.get('source_host') || 'all');
  // A dashboard/report evidence link's scope (period or run_id) and the
  // chart bucket it was opened from (platform, region, ...) - see
  // lib/evidenceLinks.js. Kept as one object: they arrive together, are
  // shown together as removable chips, and only mean anything for the
  // project they were counted in.
  const [evidence, setEvidence] = useState(() => readEvidenceParams(searchParams));
  const [limit, setLimit] = useState(24);
  const [offset, setOffset] = useState(() => {
    const parsed = Number(searchParams.get('offset'));
    return Number.isFinite(parsed) && parsed > 0 ? parsed : 0;
  });
  const [sort, setSort] = useState(() => searchParams.get('sort') || 'published.desc');
  const [addedFrom, setAddedFrom] = useState(() => searchParams.get('added_from') || '');
  const [addedTo, setAddedTo] = useState(() => searchParams.get('added_to') || '');
  const [articles, setArticles] = useState([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [exporting, setExporting] = useState(false);
  const [importing, setImporting] = useState(false);
  const [documentImportStatus, setDocumentImportStatus] = useState(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [showRemoveModal, setShowRemoveModal] = useState(false);
  const [showExportModal, setShowExportModal] = useState(false);
  const [showImportModal, setShowImportModal] = useState(false);
  const [viewMode, setViewMode] = useState(() => {
    try {
      return window.localStorage.getItem('articles-view-mode') === 'list' ? 'list' : 'card';
    } catch {
      return 'card';
    }
  });
  const [expandedRows, setExpandedRows] = useState(() => new Set());
  // "Translate to": every article on the page shows its title and summary
  // in that language under the originals ('' = originals only).
  const [translateTo, setTranslateTo] = useArticleTranslationTarget();
  const [translationRequest, setTranslationRequest] = useState('');
  const hasArticlesRef = useRef(false);
  const searchInputRef = useRef(null);
  const importInputRef = useRef(null);
  const importFolderInputRef = useRef(null);
  const navigate = useNavigate();
  const { hasPermission } = useAuth();
  const canRemoveProjectArticles = hasPermission('articles.delete');
  const canImport = hasPermission('articles.import');

  useEffect(() => {
    const timer = setTimeout(() => setSearch(searchInput.trim()), 250);
    return () => clearTimeout(timer);
  }, [searchInput]);

  // Compares the actual filter *values* against what they were last time,
  // rather than counting invocations ("have I run before?"): the latter
  // breaks under React StrictMode, which deliberately double-invokes a
  // fresh mount's effects (with identical deps both times) to surface
  // exactly this kind of bug - an invocation-count flag sees the harmless
  // second invocation as a "real" subsequent change and zeroes offset right
  // back out, undoing the restore-from-URL below on every single mount in
  // dev. Comparing values instead of counting runs means the ref only ever
  // reads as "changed" when a filter actually did.
  const filtersKeyRef = useRef(null);
  useEffect(() => {
    const key = JSON.stringify([search, searchIn, sentiment, status, origin, certainty, projectFilter, sourceFilter, sourceHostFilter, evidence, limit, sort, addedFrom, addedTo]);
    if (filtersKeyRef.current !== null && filtersKeyRef.current !== key) {
      setOffset(0);
    }
    filtersKeyRef.current = key;
  }, [search, searchIn, sentiment, status, origin, certainty, projectFilter, sourceFilter, sourceHostFilter, evidence, limit, sort, addedFrom, addedTo]);

  const activeProject = useMemo(() => {
    if (projectFilter === 'all') return null;
    return projects.find((item) => String(item.id) === String(projectFilter)) || null;
  }, [projects, projectFilter]);

  // Keeps the URL's query string mirroring the live filters/offset (a plain
  // `replace`, so it doesn't grow the back-button history) so that navigating
  // to /articles/:id and back lands on the same search, filters, and page
  // instead of resetting to the defaults - the round trip a routed detail
  // page (as opposed to the old in-place modal) makes possible.
  useEffect(() => {
    const next = new URLSearchParams();
    if (search) next.set('search', search);
    if (search && searchIn !== 'all') next.set('search_in', searchIn);
    if (projectFilter !== 'all') next.set('project_id', projectFilter);
    if (sourceFilter !== 'all') next.set('source', sourceFilter);
    if (sourceHostFilter !== 'all') next.set('source_host', sourceHostFilter);
    if (sentiment !== 'all') next.set('sentiment', sentiment);
    if (status !== 'all') next.set('status', status);
    if (origin !== 'all') next.set('origin', origin);
    if (certainty !== 'all') next.set('certainty', certainty);
    Object.entries(evidence).forEach(([key, value]) => next.set(key, value));
    if (addedFrom) next.set('added_from', addedFrom);
    if (addedTo) next.set('added_to', addedTo);
    if (sort !== 'published.desc') next.set('sort', sort);
    if (offset > 0) next.set('offset', String(offset));
    setSearchParams(next, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search, searchIn, projectFilter, sourceFilter, sourceHostFilter, sentiment, status, origin, certainty, evidence, addedFrom, addedTo, sort, offset]);

  // Every article split out of a document shares that document's synthetic
  // source_url, so filtering by source_url is filtering by document.
  // Kept with the project it was loaded for and read back only for that
  // project, so no project (or a switch, until the new list lands) is an
  // empty list without resetting state inside the effect.
  const [loadedDocuments, setLoadedDocuments] = useState({ projectId: null, items: [] });
  const documents = activeProject?.id != null && loadedDocuments.projectId === activeProject.id
    ? loadedDocuments.items
    : EMPTY_LIST;

  useEffect(() => {
    const id = activeProject?.id;
    if (id == null) return undefined;
    let cancelled = false;
    listDocuments(id)
      .then((data) => {
        if (!cancelled) setLoadedDocuments({ projectId: id, items: Array.isArray(data?.documents) ? data.documents : [] });
      })
      .catch(() => { if (!cancelled) setLoadedDocuments({ projectId: id, items: [] }); });
    return () => { cancelled = true; };
  }, [activeProject?.id]);

  const sourceOptions = useMemo(
    () => documents.map((document) => ({
      value: `document://project-document/${document.id}`,
      label: document.original_filename || `Document #${document.id}`,
    })),
    [documents],
  );

  // The real (hostname-grouped) sources for the same project - see
  // list_project_sources()'s "real" groups, whose `label` is already the
  // plain hostname. A generous limit rather than real pagination: this feeds
  // a dropdown, and a project's distinct real hostnames are few compared to
  // its articles.
  // Same project-keyed shape as the documents above.
  const [loadedRealSources, setLoadedRealSources] = useState({ projectId: null, items: [] });
  const realSources = activeProject?.id != null && loadedRealSources.projectId === activeProject.id
    ? loadedRealSources.items
    : EMPTY_LIST;

  useEffect(() => {
    const id = activeProject?.id;
    if (id == null) return undefined;
    let cancelled = false;
    listProjectSources(id, { limit: 500 })
      .then((data) => {
        if (cancelled) return;
        const sources = Array.isArray(data?.sources) ? data.sources : [];
        setLoadedRealSources({ projectId: id, items: sources.filter((source) => source.type === 'real') });
      })
      .catch(() => { if (!cancelled) setLoadedRealSources({ projectId: id, items: [] }); });
    return () => { cancelled = true; };
  }, [activeProject?.id]);

  const sourceHostOptions = useMemo(
    () => realSources.map((source) => ({
      value: source.label,
      label: `${source.label} (${source.article_count})`,
    })),
    [realSources],
  );

  // The values the project-scoped filters can take, with article counts
  // (GET .../articles/facets). Keyed by project so a slow answer for the
  // previous project never fills this one's dropdowns.
  const [loadedFacets, setLoadedFacets] = useState(null);
  const facets = loadedFacets && loadedFacets.projectId === activeProject?.id ? loadedFacets.facets : null;
  useEffect(() => {
    const id = activeProject?.id;
    if (id == null) return undefined;
    const controller = new AbortController();
    getArticleFacets(id, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setLoadedFacets({ projectId: id, facets: data }); })
      .catch(() => { if (!controller.signal.aborted) setLoadedFacets({ projectId: id, facets: null }); });
    return () => controller.abort();
  }, [activeProject?.id, reloadToken]);

  useEventTypes(); // re-render once custom event type labels load

  /** Merges `patch` into the evidence params; '' removes a key (and a
   *  removed place/labelled bucket takes its companions with it). */
  const patchEvidence = (patch) => {
    setEvidence((current) => {
      let next = { ...current };
      Object.entries(patch).forEach(([key, value]) => {
        if (value) {
          next[key] = value;
        } else if (!PLACE_COMPANION_KEYS.includes(key) && !Object.values(LABEL_COMPANION_KEYS).includes(key)) {
          next = removeEvidenceKey(next, key);
        } else {
          delete next[key];
        }
      });
      return next;
    });
  };

  const [moreFiltersOpen, setMoreFiltersOpen] = useState(readMoreFiltersOpen);
  const toggleMoreFilters = () => {
    setMoreFiltersOpen((open) => {
      try {
        window.localStorage.setItem('articles-more-filters-open', open ? '0' : '1');
      } catch {
        // ignore - remembering the panel is a nicety
      }
      return !open;
    });
  };

  // The published-date quick pick shown in the select; the range itself is
  // the `date` evidence param. A range from a link reads as "custom".
  const [publishedPreset, setPublishedPreset] = useState(() => (searchParams.get('date') ? 'custom' : ''));
  const publishedRange = readPublishedDate(evidence.date);
  const shownPublishedPreset = evidence.date ? (publishedPreset || 'custom') : (publishedPreset === 'custom' ? 'custom' : '');
  const changePublishedPreset = (value) => {
    setPublishedPreset(value);
    if (!value) patchEvidence({ date: '' });
    else if (value !== 'custom') patchEvidence({ date: publishedDateBucket(daysAgo(Number(value)), today()) });
  };
  const changePublishedBound = (bound, value) => {
    const range = { ...publishedRange, [bound]: value };
    patchEvidence({ date: publishedDateBucket(range.from, range.to) });
  };

  const moreFiltersCount = [
    sourceFilter !== 'all', sourceHostFilter !== 'all', Boolean(addedFrom || addedTo),
    status !== 'all', certainty !== 'all' && projectFilter !== 'all',
    ...MORE_EVIDENCE_KEYS.map((key) => Boolean(evidence[key])),
  ].filter(Boolean).length;

  // Documents, real sources, a period/run scope and a chart bucket all
  // belong to the project they were picked in, so switching project clears
  // them in the same update. Done in the change handler rather than an
  // effect watching projectFilter: an effect lands a render late, so one
  // request would go out pairing the new project with the old project's
  // filters (for a run scope the backend refuses that outright), and a
  // skip-the-mount-run flag on such an effect is spent by StrictMode's
  // double mount-time invocation, wiping `?source=`/evidence deep links.
  const changeProjectFilter = (value) => {
    setProjectFilter(value);
    setSourceFilter('all');
    setSourceHostFilter('all');
    setEvidence({});
    setSentiment('all');
    setCertainty('all');
    setPublishedPreset('');
  };

  // The plain column filters, as chips beside the evidence ones.
  const extraChips = [
    search ? {
      key: 'search',
      label: searchIn === 'all' ? t('evidence.dimensions.search') : t(`filters.searchIn.chip.${searchIn}`),
      value: search,
      onRemove: () => { setSearchInput(''); setSearch(''); },
    } : null,
    status !== 'all' ? { key: 'status', label: t('evidence.dimensions.status'), value: t(STATUS_LABEL_KEYS[status]), onRemove: () => setStatus('all') } : null,
    origin !== 'all' ? { key: 'origin', label: t('origin.label'), value: t(`origin.values.${origin}`), onRemove: () => setOrigin('all') } : null,
    certainty !== 'all' && projectFilter !== 'all'
      ? { key: 'certainty', label: t('evidence.dimensions.certainty'), value: t(`certainty.levels.${certainty}`), onRemove: () => setCertainty('all') }
      : null,
    sourceFilter !== 'all' ? {
      key: 'source',
      label: t('evidence.dimensions.document'),
      value: sourceOptions.find((option) => option.value === sourceFilter)?.label || sourceFilter,
      onRemove: () => setSourceFilter('all'),
    } : null,
    sourceHostFilter !== 'all' ? {
      key: 'source_host', label: t('evidence.dimensions.source'), value: sourceHostFilter, onRemove: () => setSourceHostFilter('all'),
    } : null,
    addedFrom || addedTo ? {
      key: 'added',
      label: t('evidence.dimensions.added'),
      value: t('toolbar.addedRange', { from: addedFrom || t('toolbar.any'), to: addedTo || t('toolbar.any') }),
      onRemove: () => { setAddedFrom(''); setAddedTo(''); },
    } : null,
  ].filter(Boolean);

  const clearAllFilters = () => {
    setEvidence({});
    setSentiment('all');
    setStatus('all');
    setCertainty('all');
    setSourceFilter('all');
    setSourceHostFilter('all');
    setAddedFrom('');
    setAddedTo('');
    setSearchInput('');
    setSearch('');
    setPublishedPreset('');
  };

  // "Analysis #N" for a run-scoped link's chip - the run id alone means
  // nothing to a reader. Falls back to a generic label if it can't load.
  // Keyed by run id so a stale answer for a previous link never labels this one.
  const [loadedEvidenceRun, setLoadedEvidenceRun] = useState(null);
  const evidenceRun = loadedEvidenceRun && loadedEvidenceRun.id === evidence.run_id ? loadedEvidenceRun.run : null;
  useEffect(() => {
    const runId = evidence.run_id;
    if (!runId) return undefined;
    let cancelled = false;
    getPipelineRun(runId)
      .then((data) => { if (!cancelled) setLoadedEvidenceRun({ id: runId, run: data?.run || null }); })
      .catch(() => { if (!cancelled) setLoadedEvidenceRun({ id: runId, run: null }); });
    return () => { cancelled = true; };
  }, [evidence.run_id]);

  useEffect(() => {
    const controller = new AbortController();
    async function loadArticles() {
      setLoading(true);
      setError('');
      try {
        const data = await listArticles({
          search: search || undefined,
          search_in: search && searchIn !== 'all' ? searchIn : undefined,
          sentiment: sentiment !== 'all' ? sentiment : undefined,
          status: status !== 'all' ? status : undefined,
          origin: origin !== 'all' ? origin : undefined,
          certainty: certainty !== 'all' && projectFilter !== 'all' ? certainty : undefined,
          project_id: projectFilter !== 'all' ? projectFilter : undefined,
          source_url: sourceFilter !== 'all' ? sourceFilter : undefined,
          source_host: sourceHostFilter !== 'all' ? sourceHostFilter : undefined,
          added_from: addedFrom || undefined,
          added_to: addedTo || undefined,
          ...evidenceApiParams(evidence),
          limit,
          offset,
          sort,
        }, controller.signal);

        // A superseded request can still settle after abort() (a fast error
        // response is read before the abort lands) - only the current one
        // may touch the list, the error, or the loading flag.
        if (controller.signal.aborted) return;
        setArticles(Array.isArray(data?.articles) ? data.articles : []);
        setTotal(Number(data?.total) || 0);
      } catch (err) {
        if (err?.name !== 'AbortError' && !controller.signal.aborted) {
          setError(err?.message || t('errors.loadFailed'));
          if (!hasArticlesRef.current) {
            setArticles([]);
            setTotal(0);
          }
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }

    loadArticles();
    return () => controller.abort();
  }, [search, searchIn, sentiment, status, origin, certainty, projectFilter, sourceFilter, sourceHostFilter, evidence, limit, offset, sort, addedFrom, addedTo, reloadToken, t]);

  useEffect(() => {
    hasArticlesRef.current = articles.length > 0;
  }, [articles.length]);

  const changeViewMode = (mode) => {
    setViewMode(mode);
    try {
      window.localStorage.setItem('articles-view-mode', mode);
    } catch {
      // ignore - persistence is a nicety, not a requirement
    }
  };

  const toggleRowExpanded = (id) => {
    setExpandedRows((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const start = total === 0 ? 0 : offset + 1;
  const end = Math.min(offset + articles.length, total);
  const hasPrev = offset > 0;
  const hasNext = offset + limit < total;
  const isInitialLoading = loading && articles.length === 0;
  const isRefreshing = loading && articles.length > 0;
  // Free-text labels (region chips, evidence chips) translate for the
  // project the list is filtered to; across all projects they keep the
  // dashboard's selected project, as before.
  const inheritedLabelProjectId = useLabelProjectId();
  const labelProjectId = projectFilter === 'all' ? inheritedLabelProjectId : Number(projectFilter);
  const canTranslate = labelProjectId != null && !Number.isNaN(labelProjectId);
  const activeTranslateTo = canTranslate ? translateTo : '';
  // Translation runs on request only: the remembered "Translate to" choice
  // picks the language, but nothing goes to the model until the user asks
  // (the Translate button, or choosing a language in the picker). A request
  // covers the articles on screen for that project and language - paging,
  // filtering or searching to a different set needs a new one - because on a
  // slow model each batch takes minutes and holds up the shared translation
  // queue, including an opened article's own translation.
  const visibleArticleIds = articles.map((article) => article.id).join(',');
  const translationRequestKeyFor = (target) => (target && canTranslate && visibleArticleIds
    ? `${labelProjectId}:${target}:${visibleArticleIds}`
    : '');
  const translationRequestKey = translationRequestKeyFor(activeTranslateTo);
  const listTranslationRequested = Boolean(translationRequestKey) && translationRequest === translationRequestKey;
  const shownTranslateTo = listTranslationRequested ? activeTranslateTo : '';
  const handleTranslateToChange = (value) => {
    setTranslateTo(value);
    setTranslationRequest(translationRequestKeyFor(value));
  };
  const scopeLabel = projectFilter === 'all' ? t('toolbar.allProjectsScope') : (activeProject?.display_name || activeProject?.name || t('toolbar.selectedProjectScope'));

  const visibleRange = useMemo(() => `${start}-${end}`, [start, end]);
  const searchBusy = Boolean(searchInput) && (searchInput.trim() !== search || loading);

  const clearSearch = () => {
    setSearchInput('');
    setSearch('');
    searchInputRef.current?.focus();
  };

  const totalPages = Math.max(1, Math.ceil(total / limit));
  const currentPage = Math.min(totalPages, Math.floor(offset / limit) + 1);
  const pageNumbers = useMemo(() => getPageNumbers(currentPage, totalPages), [currentPage, totalPages]);
  const goToPage = (page) => setOffset((page - 1) * limit);

  // Removal is always one project's articles (never "all projects" - SM-101),
  // so the list stays on that project and only the page resets.
  const handleProjectArticlesRemoved = (result, projectName) => {
    setShowRemoveModal(false);
    setError('');
    setNotice(t('removeProject.success', {
      name: projectName,
      removed: formatNumber(Number(result?.articles_removed) || 0, locale),
    }));
    setOffset(0);
    setReloadToken((value) => value + 1);
  };

  const handleExportJsonl = async () => {
    if (exporting) return;
    setExporting(true);
    setError('');
    try {
      const blob = await exportArticles({
        search: search || undefined,
        search_in: search && searchIn !== 'all' ? searchIn : undefined,
        sentiment: sentiment !== 'all' ? sentiment : undefined,
        status: status !== 'all' ? status : undefined,
        origin: origin !== 'all' ? origin : undefined,
        certainty: certainty !== 'all' && projectFilter !== 'all' ? certainty : undefined,
        project_id: projectFilter !== 'all' ? projectFilter : undefined,
        source_url: sourceFilter !== 'all' ? sourceFilter : undefined,
        source_host: sourceHostFilter !== 'all' ? sourceHostFilter : undefined,
        added_from: addedFrom || undefined,
        added_to: addedTo || undefined,
        ...evidenceApiParams(evidence),
        sort,
      });
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      const timestamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
      anchor.href = objectUrl;
      anchor.download = `articles-${timestamp}.jsonl`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (err) {
      setError(err?.message || t('errors.exportFailed'));
    } finally {
      setExporting(false);
    }
  };

  // Imports a batch of documents (PDF/DOC/XLS/CSV/image/JSON/JSONL/NDJSON) via
  // the same upload -> extract -> LLM-split pipeline the project-create
  // wizard uses, then approves only the candidates split out of *these*
  // documents (not every pending candidate in the project - see
  // approve_for_documents' docstring - a wizard mid-review elsewhere
  // shouldn't get its candidates silently approved by an Articles-page
  // import). Every resulting article gets a document_id (via its synthetic
  // source_url), so it's filterable by document the same way any other
  // uploaded document's articles are.
  const importDocumentFiles = async (files) => {
    const projectId = projectFilter;
    setDocumentImportStatus({ message: t('import.uploadingFiles', { count: files.length }) });
    const { documents } = await uploadDocuments(projectId, files);
    await finishDocumentImport(projectId, documents);
  };

  // Everything after the upload itself: wait for the documents to be read
  // and split, approve just their candidates, then report. Shared by file
  // imports and the Import dialog's "Write an article" form, whose article
  // the backend saves as a one-record .json document (createManualArticle).
  const finishDocumentImport = async (projectId, documents, { manual = false } = {}) => {
    const documentIds = documents.map((doc) => doc.id);

    setDocumentImportStatus({ message: t('import.extractingText') });
    await pollDocumentExtraction(projectId, documentIds, () => {});

    setDocumentImportStatus({ message: t('import.splittingIntoArticles') });
    const afterSplit = await pollArticleCandidates(projectId, documentIds, () => {});
    const thisBatch = afterSplit.filter((doc) => documentIds.includes(doc.id));
    const failedIds = new Set(
      thisBatch.filter((doc) => doc.status === 'failed' || doc.articles_status === 'failed').map((doc) => doc.id)
    );
    // A document can finish 'ready' and still leave a note behind:
    // articles_error also carries a .json/.jsonl/.ndjson upload's truncation
    // report (records left behind past the per-file cap - see
    // project_documents_store.py's _process_record_document and
    // listDocuments' own doc comment). That must not be swallowed just
    // because the document itself didn't fail outright.
    const notes = thisBatch
      .filter((doc) => !failedIds.has(doc.id) && doc.articles_error)
      .map((doc) => t('import.documentNote', { name: doc.original_filename || `Document #${doc.id}`, error: formatStoredMessage(tErrors, doc.articles_error, { language: i18n.language }) }));

    setDocumentImportStatus({ message: t('import.addingArticles') });
    // One request for the whole batch, scoped to just these documents (see
    // approve_for_documents' docstring), instead of one approval request per
    // candidate - process_document already auto-approves each document as it
    // finishes splitting, so this is also a safety net for whatever that
    // missed, and it's what starts (or joins) the one analysis run this
    // import needs rather than a run-start call per document/candidate.
    await approveDocumentArticlesForDocuments(projectId, documentIds);
    setReloadToken((value) => value + 1);

    const { articles: candidates } = await listDocumentArticles(projectId);
    const approved = candidates.filter(
      (candidate) => documentIds.includes(candidate.document_id) && candidate.status === 'approved'
    ).length;

    setDocumentImportStatus({
      message:
        (manual
          ? t('import.manualAdded', { count: approved })
          : `${t('import.addedCount', { count: approved })} ${t('import.fromFileCount', { count: documents.length })}`)
        + (notes.length ? ` ${notes.join(' ')}` : ''),
      done: true,
      warning: notes.length > 0,
    });

    if (failedIds.size && manual) {
      const failed = thisBatch.find((doc) => failedIds.has(doc.id));
      throw new Error(t('import.manualFailed', { error: formatStoredMessage(tErrors, failed?.extraction_error || failed?.articles_error, { language: i18n.language }) }).trim());
    }
    if (failedIds.size) {
      const names = documents.filter((doc) => failedIds.has(doc.id)).map((doc) => doc.original_filename || `Document #${doc.id}`);
      throw new Error(t('import.filesFailedToProcess', { count: failedIds.size, names: names.join(', ') }));
    }
  };

  // The Import dialog's "Write an article" form has already saved the
  // article (so a validation error stayed in the form with the text intact);
  // from here it is an ordinary one-document import.
  const handleManualArticleCreated = async (documents) => {
    if (importing) return;
    setShowImportModal(false);
    setImporting(true);
    setError('');
    setDocumentImportStatus({ message: t('import.extractingText') });
    try {
      await finishDocumentImport(projectFilter, documents, { manual: true });
    } catch (err) {
      setError(err?.message || t('import.genericFailure'));
    }
    setOffset(0);
    setReloadToken((value) => value + 1);
    setImporting(false);
  };

  const handleImportFile = async (event) => {
    const picked = Array.from(event.target.files || []);
    // Clear the input straight away so re-picking the same file(s)/folder still fires onChange.
    event.target.value = '';
    if (!picked.length || importing) return;

    // All supported formats (PDF/DOC/XLS/CSV/image/JSON/JSONL/NDJSON) go
    // through the project-documents pipeline, which is project-scoped - so
    // they're only accepted once a specific project is in the filter, same
    // as project-create requires one.
    const hasProject = projectFilter !== 'all';
    const documentFiles = [];
    const skipped = [];
    for (const file of picked) {
      const name = file.webkitRelativePath || file.name;
      if (DOCUMENT_NAME_RE.test(name)) {
        if (hasProject) documentFiles.push(file);
        else skipped.push(name);
      }
    }

    if (!documentFiles.length) {
      setError(
        skipped.length
          ? t('import.selectProjectToImport', { names: skipped.join(', ') })
          : t('import.noSupportedFiles')
      );
      return;
    }

    setImporting(true);
    setError('');
    setDocumentImportStatus(null);

    const failures = [];
    try {
      await importDocumentFiles(documentFiles);
    } catch (err) {
      const name = documentFiles.length > 1 ? `${documentFiles.length} document(s)` : (documentFiles[0].webkitRelativePath || documentFiles[0].name);
      failures.push({ name, error: err?.message || t('import.genericFailure') });
    }

    const messages = [];
    if (failures.length) messages.push(failures[0].error);
    if (skipped.length) {
      messages.push(t('import.selectProjectToImport', { names: skipped.join(', ') }));
    }
    if (messages.length) setError(messages.join(' '));

    setOffset(0);
    setReloadToken((value) => value + 1);
    setImporting(false);
  };

  return (
    <LabelProjectProvider value={labelProjectId}>
    <div className="admin-page-shell articles-page-shell">
      <div className="content-shell">
        <div className="admin-page-header">
          <div>
            <div className="admin-page-kicker" style={{ marginBottom: 10 }}>
              <SlidersHorizontal size={26} color="#ff6b35" />
              <span>{t('list.kicker')}</span>
            </div>
            <h1 className="admin-page-title">{t('list.title')}</h1>
            <p className="admin-page-subtitle">
              {t('list.subtitle')}
              {project ? t('list.subtitleProjectSuffix', { name: project.display_name || project.name }) : t('list.subtitleAllProjects')}
            </p>
          </div>

          <div className="dashboard-hero-actions">
            <div className="report-project-control">
              <label className="report-project-control-label" htmlFor="articles-project-select">
                <FolderKanban size={13} /> {t('list.projectScopeLabel')}
              </label>
              <div className="report-project-select-wrap">
                <FolderKanban size={16} aria-hidden="true" />
                <select
                  id="articles-project-select"
                  className="filter-select report-project-select"
                  value={projectFilter}
                  onChange={(e) => {
                    changeProjectFilter(e.target.value);
                    // A "removed articles from X" notice belongs to the project it was about.
                    setNotice('');
                  }}
                  aria-label={t('list.projectScopeAriaLabel')}
                >
                  <option value="all">{t('list.allProjectsOption')}</option>
                  {projects.map((item) => (
                    <option key={item.id} value={item.id} dir="auto">
                      {item.display_name || item.name} ({item.status || t('list.draftStatus')})
                    </option>
                  ))}
                </select>
              </div>
            </div>
            {canRemoveProjectArticles && activeProject && (
              <button
                type="button"
                className="btn-secondary"
                onClick={() => setShowRemoveModal(true)}
                disabled={loading}
              >
                <Trash2 size={16} aria-hidden="true" />
                {t('removeProject.openButton')}
              </button>
            )}
            <Link to="/dashboard" className="btn-secondary" style={{ textDecoration: 'none' }}>
              {t('list.backToDashboard')}
            </Link>
          </div>
        </div>

        {showRemoveModal && activeProject ? (
          <RemoveProjectArticlesDialog
            key={activeProject.id}
            open
            project={activeProject}
            onClose={() => setShowRemoveModal(false)}
            onRemoved={handleProjectArticlesRemoved}
          />
        ) : null}

        <ConfirmModal
          open={showExportModal}
          title={t('list.exportModal.title')}
          message={t('list.exportModal.message', { count: total, formatted: formatNumber(total, locale) })}
          confirmLabel={exporting ? t('list.exportModal.confirmLabelBusy') : t('list.exportModal.confirmLabel')}
          cancelLabel={t('common:actions.cancel')}
          onClose={() => {
            if (!exporting) setShowExportModal(false);
          }}
          onConfirm={async () => {
            if (exporting) return;
            setShowExportModal(false);
            await handleExportJsonl();
          }}
        />

        <ImportOptionsModal
          open={showImportModal}
          hasProject={projectFilter !== 'all'}
          projectId={projectFilter !== 'all' ? projectFilter : null}
          onManualArticleCreated={handleManualArticleCreated}
          disabled={importing}
          onClose={() => setShowImportModal(false)}
          onChooseFiles={() => {
            setShowImportModal(false);
            importInputRef.current?.click();
          }}
          onChooseFolder={() => {
            setShowImportModal(false);
            importFolderInputRef.current?.click();
          }}
        />

        <div className="glass-card articles-filter-panel articles-filter-primary">
          <div className="articles-search-group">
            <label className="articles-search">
              <Search size={18} color="var(--text-light)" />
              <input
                ref={searchInputRef}
                type="text"
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Escape' && searchInput) {
                    e.stopPropagation();
                    clearSearch();
                  }
                }}
                placeholder={t('filters.searchPlaceholder')}
                aria-label={t('filters.searchAriaLabel')}
                dir="auto"
                style={{ width: '100%', border: 'none', outline: 'none', background: 'transparent', fontSize: '0.95rem' }}
              />
              {searchBusy ? (
                <span className="articles-search-spinner" aria-hidden="true" />
              ) : searchInput ? (
                <button
                  type="button"
                  className="articles-search-clear"
                  onClick={clearSearch}
                  aria-label={t('filters.clearSearchAriaLabel')}
                  title={t('filters.clearSearchAriaLabel')}
                >
                  <X size={14} />
                </button>
              ) : null}
            </label>
            <select
              className="filter-select articles-search-in"
              value={searchIn}
              onChange={(e) => setSearchIn(e.target.value)}
              aria-label={t('filters.searchIn.ariaLabel')}
              title={t('filters.searchIn.hint')}
            >
              {SEARCH_FIELDS.map((field) => (
                <option key={field} value={field}>{t(`filters.searchIn.options.${field}`)}</option>
              ))}
            </select>
          </div>

          <select
            className="filter-select"
            value={origin}
            onChange={(e) => setOrigin(e.target.value)}
            aria-label={t('origin.filterAriaLabel')}
          >
            <option value="all">{t('origin.all')}</option>
            {ARTICLE_ORIGINS.map((value) => (
              <option key={value} value={value}>{t(`origin.values.${value}`)}</option>
            ))}
          </select>

          <select
            className="filter-select"
            value={projectFilter === 'all' ? '' : shownPublishedPreset}
            onChange={(e) => changePublishedPreset(e.target.value)}
            disabled={projectFilter === 'all'}
            title={projectFilter === 'all' ? t('filters.needsProject') : undefined}
            aria-label={t('filters.published.ariaLabel')}
          >
            <option value="">{t('filters.published.any')}</option>
            {PUBLISHED_PRESETS.map((days) => (
              <option key={days} value={days}>{t('filters.published.lastDays', { count: Number(days) })}</option>
            ))}
            <option value="custom">{t('filters.published.custom')}</option>
          </select>

          <select className="filter-select" value={sentiment} onChange={(e) => setSentiment(e.target.value)} aria-label={t('filters.sentimentAriaLabel')}>
            {SENTIMENTS.map((value) => (
              <option key={value} value={value}>
                {value === 'all' ? t('filters.allSentiments') : t(SENTIMENT_LABEL_KEYS[value] || 'sentiment.neutral')}
              </option>
            ))}
          </select>

          <select
            className="filter-select"
            value={evidence.event_type || ''}
            onChange={(e) => patchEvidence({ event_type: e.target.value })}
            disabled={projectFilter === 'all'}
            title={projectFilter === 'all' ? t('filters.needsProject') : undefined}
            aria-label={t('filters.eventType.ariaLabel')}
          >
            <option value="">{t('filters.eventType.all')}</option>
            {evidence.event_type && !(facets?.event_types || []).some((option) => option.value === evidence.event_type) ? (
              <option value={evidence.event_type}>{eventTypeLabel(t, evidence.event_type)}</option>
            ) : null}
            {(facets?.event_types || []).map((option) => (
              <option key={option.value} value={option.value}>
                {`${eventTypeLabel(t, option.value)} (${formatNumber(option.count, locale)})`}
              </option>
            ))}
          </select>

          <select className="filter-select" value={sort} onChange={(e) => setSort(e.target.value)} aria-label={t('filters.sortAriaLabel')}>
            {SORT_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {SORT_LABEL_KEYS[option.value] ? t(SORT_LABEL_KEYS[option.value]) : option.label}
              </option>
            ))}
          </select>

          <button
            type="button"
            className={`btn-secondary articles-more-filters-toggle ${moreFiltersOpen ? 'active' : ''}`}
            onClick={toggleMoreFilters}
            aria-expanded={moreFiltersOpen}
            aria-controls="articles-more-filters"
          >
            <SlidersHorizontal size={15} aria-hidden="true" />
            {t('filters.more.button')}
            {moreFiltersCount > 0 ? <span className="articles-more-filters-count">{formatNumber(moreFiltersCount, locale)}</span> : null}
          </button>

          {projectFilter !== 'all' && shownPublishedPreset === 'custom' ? (
            <div className="articles-date-range">
              <span className="articles-date-range-label">
                <Calendar size={14} /> {t('filters.published.between')}
              </span>
              <input
                type="date"
                className="filter-select"
                value={publishedRange.from}
                max={publishedRange.to || undefined}
                onChange={(e) => changePublishedBound('from', e.target.value)}
                aria-label={t('filters.published.fromAriaLabel')}
              />
              <span className="articles-date-range-sep">{t('filters.dateRangeSeparator')}</span>
              <input
                type="date"
                className="filter-select"
                value={publishedRange.to}
                min={publishedRange.from || undefined}
                onChange={(e) => changePublishedBound('to', e.target.value)}
                aria-label={t('filters.published.toAriaLabel')}
              />
              <span className="articles-filter-note">{t('filters.published.undatedNote')}</span>
            </div>
          ) : null}
        </div>

        {moreFiltersOpen ? (
          <div id="articles-more-filters" className="glass-card articles-filter-panel articles-more-filters">
            {projectFilter === 'all' ? <p className="articles-filter-note">{t('filters.more.needsProject')}</p> : null}

            <select
              className="filter-select"
              value={sourceFilter}
              onChange={(e) => {
                setSourceFilter(e.target.value);
                if (e.target.value !== 'all') setSourceHostFilter('all');
              }}
              disabled={!activeProject || sourceOptions.length === 0}
              aria-label={t('filters.documentAriaLabel')}
            >
              <option value="all">
                {activeProject ? t('filters.allDocuments') : t('filters.selectProjectForDocuments')}
              </option>
              {sourceOptions.map((option) => (
                <option key={option.value} value={option.value} dir="auto">
                  {option.label}
                </option>
              ))}
            </select>

            <select
              className="filter-select"
              value={sourceHostFilter}
              onChange={(e) => {
                setSourceHostFilter(e.target.value);
                if (e.target.value !== 'all') setSourceFilter('all');
              }}
              disabled={!activeProject || sourceHostOptions.length === 0}
              aria-label={t('filters.sourceAriaLabel')}
            >
              <option value="all">
                {activeProject ? t('filters.allRealSources') : t('filters.selectProjectForSources')}
              </option>
              {sourceHostOptions.map((option) => (
                <option key={option.value} value={option.value} dir="ltr">
                  {option.label}
                </option>
              ))}
            </select>

            <select className="filter-select" value={status} onChange={(e) => setStatus(e.target.value)} aria-label={t('filters.statusAriaLabel')}>
              {ARTICLE_STATUSES.map((value) => (
                <option key={value} value={value}>
                  {value === 'all' ? t('filters.allStatuses') : t(STATUS_LABEL_KEYS[value])}
                </option>
              ))}
            </select>

            <select
              className="filter-select"
              value={projectFilter === 'all' ? 'all' : certainty}
              onChange={(e) => setCertainty(e.target.value)}
              disabled={projectFilter === 'all'}
              title={projectFilter === 'all' ? t('certainty.filterNeedsProject') : undefined}
              aria-label={t('certainty.filterAriaLabel')}
            >
              <option value="all">{t('certainty.filterAll')}</option>
              {CERTAINTY_LEVELS.map((value) => (
                <option key={value} value={value}>{t(`certainty.levels.${value}`)}</option>
              ))}
            </select>

            <ArticleFacetFilters
              projectId={activeProject?.id ?? null}
              facets={facets}
              evidence={evidence}
              onSet={patchEvidence}
              disabled={projectFilter === 'all'}
            />

            <div className="articles-date-range">
              <span className="articles-date-range-label">
                <Calendar size={14} /> {t('filters.addedBetween')}
              </span>
              <input
                type="date"
                className="filter-select"
                value={addedFrom}
                max={addedTo || undefined}
                onChange={(e) => setAddedFrom(e.target.value)}
                title={t('filters.addedFromTitle')}
                aria-label={t('filters.addedFromAriaLabel')}
              />
              <span className="articles-date-range-sep">{t('filters.dateRangeSeparator')}</span>
              <input
                type="date"
                className="filter-select"
                value={addedTo}
                min={addedFrom || undefined}
                onChange={(e) => setAddedTo(e.target.value)}
                title={t('filters.addedToTitle')}
                aria-label={t('filters.addedToAriaLabel')}
              />
            </div>
          </div>
        ) : null}

        <EvidenceFilterBar
          evidence={evidence}
          sentiment={sentiment}
          run={evidenceRun}
          extraChips={extraChips}
          onRemove={(key) => {
            if (key === 'date') setPublishedPreset('');
            setEvidence((current) => removeEvidenceKey(current, key));
          }}
          onRemoveSentiment={() => setSentiment('all')}
          onClear={clearAllFilters}
        />

        <div className="admin-toolbar-row" style={{ justifyContent: 'space-between' }}>
          <div className="articles-toolbar-summary">
            <span>{loading ? t('toolbar.loading') : t('toolbar.totalShowing', { total: formatNumber(total, locale), range: visibleRange })}</span>
            <span className="panel-chip muted" style={{ textTransform: 'none', letterSpacing: 0 }} dir="auto">
              <Filter size={12} />
              {scopeLabel}
            </span>
          </div>
          <div className="articles-pager-actions">
            <div className="source-type-tabs" role="tablist" aria-label={t('viewMode.ariaLabel')}>
              {VIEW_MODES.map((mode) => {
                const Icon = mode.icon;
                const isActive = viewMode === mode.value;
                return (
                  <button
                    key={mode.value}
                    type="button"
                    role="tab"
                    aria-selected={isActive}
                    className={`source-type-tab ${isActive ? 'active' : ''}`}
                    onClick={() => changeViewMode(mode.value)}
                  >
                    <Icon size={14} /> {t(mode.labelKey)}
                  </button>
                );
              })}
            </div>
            <TranslationTargetSelect value={translateTo} onChange={handleTranslateToChange} disabled={!canTranslate} />
            {translationRequestKey && !listTranslationRequested ? (
              <button
                type="button"
                className="btn-secondary"
                onClick={() => setTranslationRequest(translationRequestKey)}
                disabled={loading}
                title={t('translate.runListTitle')}
              >
                <Languages size={16} /> {t('translate.run')}
              </button>
            ) : null}
            <select className="filter-select" value={limit} onChange={(e) => setLimit(Number(e.target.value))} aria-label={t('perPage.ariaLabel')}>
              {PAGE_SIZES.map((size) => (
                <option key={size} value={size}>
                  {t('perPage.option', { count: size })}
                </option>
              ))}
            </select>
            <button className="btn-secondary" onClick={() => setShowExportModal(true)} disabled={loading || exporting}>
              <Upload size={16} />
              {exporting ? t('list.exportModal.confirmLabelBusy') : t('common:actions.export')}
            </button>
            {canImport && (
              <>
                <input
                  ref={importInputRef}
                  type="file"
                  accept={FULL_IMPORT_ACCEPT}
                  multiple
                  onChange={handleImportFile}
                  style={{ display: 'none' }}
                />
                <input
                  ref={importFolderInputRef}
                  type="file"
                  webkitdirectory=""
                  directory=""
                  multiple
                  onChange={handleImportFile}
                  style={{ display: 'none' }}
                />
                <button
                  className="btn-secondary"
                  onClick={() => setShowImportModal(true)}
                  disabled={loading || importing}
                >
                  <Download size={16} />
                  {importing ? t('import.importingButton') : t('common:actions.import')}
                </button>
              </>
            )}
          </div>
        </div>

        {error ? (
          <div className="glass-card articles-error-banner">
            <AlertTriangle size={18} />
            <span dir="auto">{error}</span>
          </div>
        ) : null}

        {notice ? (
          <div className="glass-card articles-notice-banner" role="status">
            <span dir="auto">{notice}</span>
            <button type="button" className="confirm-modal-close" onClick={() => setNotice('')} aria-label={t('removeProject.dismiss')}>
              <X size={16} />
            </button>
          </div>
        ) : null}

        {documentImportStatus ? (
          <DocumentImportBanner status={documentImportStatus} onDismiss={() => setDocumentImportStatus(null)} />
        ) : null}

        {isInitialLoading ? (
          viewMode === 'list' ? (
            <div className="articles-list">
              {Array.from({ length: Math.min(limit, 12) }).map((_, i) => (
                <div key={i} className="glass-card article-row article-skeleton" aria-hidden="true">
                  <div className="skeleton-row">
                    <div className="skeleton-pill skeleton-shimmer" style={{ width: '46%' }} />
                    <div className="skeleton-pill skeleton-shimmer" style={{ width: '18%' }} />
                    <div className="skeleton-pill skeleton-shimmer" style={{ width: '14%' }} />
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="articles-grid">
              {Array.from({ length: Math.min(limit, 12) }).map((_, i) => (
                <SkeletonArticleCard key={i} />
              ))}
            </div>
          )
        ) : (
          <>
            {isRefreshing && (
              <div className="glass-card" style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 18, padding: '14px 18px' }}>
                <div className="loading-spinner" />
                <div>
                  <div style={{ fontWeight: 600, marginBottom: 3 }}>{t('refreshing.title')}</div>
                  <div style={{ color: 'var(--text-light)', fontSize: '0.9rem' }}>
                    {t('refreshing.body')}
                  </div>
                </div>
              </div>
            )}

            {viewMode === 'list' ? (
              <div className="articles-list">
                <AnimatePresence>
                  {articles.map((article, i) => (
                    <ArticleRow
                      key={article.url}
                      article={article}
                      search={search}
                      index={i}
                      isExpanded={expandedRows.has(article.id)}
                      isRefreshing={isRefreshing}
                      onToggleExpanded={() => toggleRowExpanded(article.id)}
                      translateTo={shownTranslateTo}
                      translationProjectId={labelProjectId}
                      onShowDetails={() => navigate(`/articles/${article.id}`, { state: { from: `${location.pathname}${location.search}` } })}
                    />
                  ))}
                </AnimatePresence>
              </div>
            ) : (
              <div className="articles-grid">
                <AnimatePresence>
                  {articles.map((article, i) => (
                    <ArticleCard
                      key={article.url}
                      article={article}
                      search={search}
                      index={i}
                      isRefreshing={isRefreshing}
                      onShowDetails={() => navigate(`/articles/${article.id}`, { state: { from: `${location.pathname}${location.search}` } })}
                      translateTo={shownTranslateTo}
                      translationProjectId={labelProjectId}
                    />
                  ))}
                </AnimatePresence>
              </div>
            )}

            {articles.length === 0 && (
              <div className="glass-card">
                <div className="admin-empty-state">
                  <div className="admin-empty-state-icon">
                    <Search size={18} />
                  </div>
                  <strong>{t('emptyState.title')}</strong>
                  <span>{t('emptyState.body')}</span>
                </div>
              </div>
            )}
          </>
        )}

        {!isInitialLoading && articles.length > 0 && (
          <div className="articles-pagination" role="navigation" aria-label={t('pagination.ariaLabel')}>
            <button className="btn-secondary" onClick={() => setOffset((prev) => Math.max(0, prev - limit))} disabled={!hasPrev || loading}>
              <ChevronLeft size={16} className="rtl-mirror" /> {t('common:actions.previous')}
            </button>
            {pageNumbers.map((page, index) =>
              page === '...' ? (
                <span key={`ellipsis-${index}`} className="articles-page-ellipsis">
                  &hellip;
                </span>
              ) : (
                <button
                  key={page}
                  type="button"
                  className={`articles-page-btn ${page === currentPage ? 'active' : ''}`}
                  onClick={() => goToPage(page)}
                  disabled={loading}
                  aria-current={page === currentPage ? 'page' : undefined}
                >
                  {page}
                </button>
              )
            )}
            <button className="btn-secondary" onClick={() => setOffset((prev) => prev + limit)} disabled={!hasNext || loading}>
              {t('common:actions.next')} <ChevronRight size={16} className="rtl-mirror" />
            </button>
          </div>
        )}
      </div>
    </div>
    </LabelProjectProvider>
  );
}
