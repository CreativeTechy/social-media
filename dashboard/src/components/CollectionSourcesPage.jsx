import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import { motion } from 'framer-motion';
import { useTranslation } from 'react-i18next';
import {
  AlertCircle,
  AlertTriangle,
  Check,
  CheckCircle2,
  Layers3,
  Link2,
  Pencil,
  Plus,
  RefreshCw,
  Rss,
  Search,
  ToggleLeft,
  ToggleRight,
  Trash2,
  X,
} from 'lucide-react';
import ConfirmModal from './ConfirmModal';
import { useAuth } from '../auth/useAuth.js';
import {
  createSource,
  deleteSource,
  linkSource,
  listSources,
  unlinkSource,
  updateSource,
} from '../api/collectionSourcesApi.js';
import { formatNumber } from '../lib/i18nFormat.js';
import '../styles/SourceManager.css';

/*
 * The collection Source Manager (/sources, /sources/new,
 * /sources/:sourceId/edit): strata-scraper's Sources page, ported
 * as it is. Differences are only where this app's API differs: `/api/sources`
 * returns every source with its `project_ids`, so filtering, type counts and
 * paging happen here, and a source's projects are linked/unlinked through
 * `/api/projects/{id}/collection-sources/{source_id}` after it is saved.
 * The backend (services/collection/source_types.py) accepts the same payload
 * as strata-scraper: a term type sends its term as `name` with an empty
 * `url`, and `<type>_kind` is stored as `settings.kind`.
 */

const BASE_PATH = '/sources';

const emptyDraft = {
  url: '',
  name: '',
  source_type: 'rss',
  enabled: true,
  limited: true,
  project_ids: [],
  reddit_kind: 'subreddit',
  linkedin_kind: 'company',
  threads_kind: 'profile',
  facebook_kind: 'page',
  instagram_kind: 'profile',
};

// Values are stable API codes; display labels come from sourceManager:types.<value>.
const SOURCE_TYPE_OPTIONS = [
  { value: 'rss' },
  { value: 'web' },
  { value: 'hashtag' },
  { value: 'keyword' },
  { value: 'username' },
  { value: 'tweet' },
  { value: 'reddit' },
  { value: 'telegram' },
  { value: 'linkedin' },
  { value: 'threads' },
  { value: 'facebook' },
  { value: 'instagram' },
];

const SOURCE_TYPE_TABS = [{ value: 'all' }, ...SOURCE_TYPE_OPTIONS];

const TERM_SOURCE_TYPES = new Set(['hashtag', 'keyword', 'username']);

// hashtag/username/tweet are grouped under the form's "Twitter/X" tab.
// "keyword" stays its own tab: its primary crawl is a Google News search,
// not an X search.
const TWITTER_SOURCE_TYPES = new Set(['hashtag', 'username', 'tweet']);

const SOURCE_TYPE_FORM_TABS = [
  { value: 'rss' },
  { value: 'web' },
  { value: 'keyword' },
  { value: 'twitter' },
  { value: 'reddit' },
  { value: 'telegram' },
  { value: 'linkedin' },
  { value: 'threads' },
  { value: 'facebook' },
  { value: 'instagram' },
];

const TWITTER_SUB_TYPE_OPTIONS = [
  { value: 'hashtag' },
  { value: 'username' },
  { value: 'tweet' },
];

const TERM_SOURCE_PLACEHOLDERS = {
  hashtag: 'form.termPlaceholders.hashtag',
  username: 'form.termPlaceholders.username',
  keyword: 'form.termPlaceholders.keyword',
};

const URL_FIELD_PLACEHOLDERS = {
  reddit: 'form.urlPlaceholders.reddit',
  telegram: 'form.urlPlaceholders.telegram',
  linkedin: 'form.urlPlaceholders.linkedin',
  tweet: 'form.urlPlaceholders.tweet',
  threads: 'form.urlPlaceholders.threads',
  facebook: 'form.urlPlaceholders.facebook',
  instagram: 'form.urlPlaceholders.instagram',
};

// Types whose URL field only ever takes a URL/handle (always LTR); the others
// also accept a free-text search phrase, which may be Arabic.
const URL_ONLY_SOURCE_TYPES = new Set(['rss', 'web', 'tweet', 'telegram']);

const KIND_OPTIONS = {
  reddit: ['subreddit', 'user', 'search', 'subreddit_search'],
  linkedin: ['company', 'profile', 'search'],
  threads: ['profile', 'search'],
  facebook: ['page', 'group', 'profile', 'search'],
  instagram: ['profile', 'hashtag', 'search'],
};

function urlParts(url) {
  try {
    const parsed = new URL(url);
    return { path: parsed.pathname, query: parsed.search };
  } catch {
    // Not a full URL (a bare term) - read it as a path.
    return { path: url || '', query: '' };
  }
}

function inferRedditKind(url) {
  const { path, query } = urlParts(url);
  if (/\/user\//i.test(path)) return 'user';
  if (/^\/r\/[^/]+\/search/i.test(path) || /subreddit%3A|subreddit:/i.test(query)) return 'subreddit_search';
  if (/\/search/i.test(path)) return 'search';
  return 'subreddit';
}

function inferLinkedinKind(url) {
  const { path } = urlParts(url);
  if (/\/search\/results\/content/i.test(path)) return 'search';
  if (/\/in\//i.test(path)) return 'profile';
  return 'company';
}

function inferThreadsKind(url) {
  const { path } = urlParts(url);
  if (/\/search/i.test(path)) return 'search';
  return 'profile';
}

function inferFacebookKind(url) {
  const { path, query } = urlParts(url);
  if (/\/groups\//i.test(path)) return 'group';
  if (/\/search/i.test(path)) return 'search';
  if (/\/people\//i.test(path) || /profile\.php/i.test(path) || /fb_kind=profile/i.test(query)) return 'profile';
  return 'page';
}

function inferInstagramKind(url) {
  const { path } = urlParts(url);
  if (/\/explore\/tags\//i.test(path)) return 'hashtag';
  if (/\/explore\/search\//i.test(path)) return 'search';
  return 'profile';
}

const KIND_INFERENCE = {
  reddit: inferRedditKind,
  linkedin: inferLinkedinKind,
  threads: inferThreadsKind,
  facebook: inferFacebookKind,
  instagram: inferInstagramKind,
};

// The stored kind (`settings.kind`) when the source has one, else what its
// URL shape says.
function kindFor(source, type) {
  const stored = source?.settings && typeof source.settings === 'object' ? source.settings.kind : null;
  if (source?.source_type === type && KIND_OPTIONS[type].includes(stored)) return stored;
  return KIND_INFERENCE[type](source?.url);
}

function sourceTypeLabel(t, sourceType) {
  const type = sourceType || 'rss';
  return t(`types.${type}`, { defaultValue: type });
}

// First-strong isolate, so a URL/name interpolated into a sentence keeps its
// own direction regardless of the UI language.
function isolate(value) {
  return `⁨${value}⁩`;
}

const PAGE_SIZES = [12, 24, 48, 96];

const FIELD_LABEL_STYLE = { fontSize: '0.78rem', textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--text-light)' };
const FIELD_MARKER_STYLE = { textTransform: 'none', letterSpacing: 0 };

// The backend answers an invalid source with a stable code as the 400 detail
// (source_types.py): the term types' rejections are about the name field,
// which holds their term; every other input rejection is about the URL field.
const NAME_FIELD_ERROR_CODES = new Set(['source_hashtag_invalid', 'source_username_invalid', 'source_keyword_invalid']);

function errorCode(error) {
  if (!error || typeof error !== 'object') return null;
  if (error.status === 409) return 'duplicate';
  const detail = typeof error.detail === 'string' ? error.detail : error.message;
  return typeof detail === 'string' && /^source_[a-z_:]+$/.test(detail) ? detail : null;
}

function errorText(t, error) {
  if (!error) return '';
  if (typeof error === 'string') return error;
  const code = errorCode(error);
  if (code === 'duplicate') return t('apiErrors.duplicate');
  if (code) {
    const base = code.split(':')[0];
    const typeMatch = base.match(/^source_([a-z]+)_invalid$/);
    if (typeMatch && !['url', 'type', 'kind', 'settings'].includes(typeMatch[1])) {
      return t('apiErrors.invalidForType', { type: sourceTypeLabel(t, typeMatch[1]) });
    }
    return t(`apiErrors.${base}`, { defaultValue: error.message || t('errorNotice.fallback') });
  }
  return error.message || t('errorNotice.fallback');
}

// { name: message } or { url: message } for an error that belongs on a field;
// null for any other error.
const NOT_FIELD_ERROR_CODES = new Set(['source_type_invalid', 'source_kind_invalid', 'source_settings_invalid']);

function fieldErrorFor(t, error) {
  const code = errorCode(error);
  if (!code) return null;
  let field = null;
  if (NAME_FIELD_ERROR_CODES.has(code)) field = 'name';
  else if (code === 'duplicate' || code.startsWith('source_url_')) field = 'url';
  else if (/^source_[a-z]+_invalid$/.test(code) && !NOT_FIELD_ERROR_CODES.has(code)) field = 'url';
  if (!field) return null;
  return { [field]: errorText(t, error) };
}

function FieldError({ id, message }) {
  if (!message) return null;
  return (
    <p id={id} className="source-field-error">
      <AlertCircle size={14} aria-hidden="true" />
      <span>{message}</span>
    </p>
  );
}

// strata-scraper's ErrorNotice: what failed, why, and a retry/dismiss. Pass
// `ref` (React 19 forwards it as a prop) to make it focusable.
function ErrorNotice({ error, context, onRetry, onDismiss, className = '', action, ref }) {
  const { t } = useTranslation('sourceManager');
  if (!error) return null;
  return (
    <div
      ref={ref}
      tabIndex={ref ? -1 : undefined}
      className={`error-notice ${className}`.trim()}
      role="alert"
    >
      <AlertTriangle className="error-notice-icon" size={18} aria-hidden="true" />
      <div className="error-notice-content">
        <strong>{t('errorNotice.title', { context })}</strong>
        <span>{errorText(t, error)}</span>
        {action ? <span className="error-notice-action">{action}</span> : null}
      </div>
      <div className="error-notice-buttons">
        {onRetry ? (
          <button type="button" className="error-notice-button" onClick={onRetry}>
            <RefreshCw size={14} /> {t('errorNotice.retry')}
          </button>
        ) : null}
        {onDismiss ? (
          <button type="button" className="error-notice-dismiss" onClick={onDismiss} aria-label={t('errorNotice.dismiss')}>
            <X size={15} />
          </button>
        ) : null}
      </div>
    </div>
  );
}

function normalizeDraftForCompare(value) {
  return {
    url: String(value?.url || '').trim(),
    name: String(value?.name || '').trim(),
    source_type: String(value?.source_type || 'rss').trim().toLowerCase(),
    enabled: Boolean(value?.enabled),
    limited: Boolean(value?.limited),
    project_ids: Array.isArray(value?.project_ids)
      ? [...new Set(value.project_ids.map((item) => Number(item)).filter((item) => Number.isFinite(item)))].sort((a, b) => a - b)
      : [],
    reddit_kind: String(value?.reddit_kind || 'subreddit').trim().toLowerCase(),
    linkedin_kind: String(value?.linkedin_kind || 'company').trim().toLowerCase(),
    threads_kind: String(value?.threads_kind || 'profile').trim().toLowerCase(),
    facebook_kind: String(value?.facebook_kind || 'page').trim().toLowerCase(),
    instagram_kind: String(value?.instagram_kind || 'profile').trim().toLowerCase(),
  };
}

function matchesSource(source, needle, projectNames) {
  if (!needle) return true;
  const haystack = [
    source.name,
    source.url,
    ...(source.project_ids || []).map((id) => projectNames.get(Number(id))),
  ];
  return haystack.filter(Boolean).some((value) => String(value).toLowerCase().includes(needle));
}

export default function CollectionSourcesPage({
  projects = [],
  projectId = null,
  onProjectChange = () => {},
}) {
  const { t, i18n } = useTranslation('sourceManager');
  const locale = i18n.language;
  const fmt = useCallback((value) => formatNumber(value, locale), [locale]);
  const location = useLocation();
  const navigate = useNavigate();
  const params = useParams();
  const { hasPermission } = useAuth();
  const canEdit = hasPermission('sources.create') || hasPermission('sources.update') || hasPermission('sources.delete');
  const pathname = location.pathname;
  const isCreateRoute = pathname.endsWith('/new');
  const isEditRoute = pathname.endsWith('/edit');
  const isFormRoute = isCreateRoute || isEditRoute;
  const editingId = isEditRoute ? Number(params.sourceId) : null;

  const [sources, setSources] = useState([]);
  const [isLoadingSources, setIsLoadingSources] = useState(true);
  // A failed load is shown as an error, never as "no sources".
  const [pageError, setPageError] = useState(null);
  const [reloadKey, setReloadKey] = useState(0);

  const currentSource = useMemo(
    () => (editingId != null ? sources.find((source) => Number(source.id) === Number(editingId)) || null : null),
    [editingId, sources]
  );

  const [draft, setDraft] = useState(emptyDraft);
  const [query, setQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState('all');
  const [typeFilter, setTypeFilter] = useState('all');
  const [reachFilter, setReachFilter] = useState('all');
  // Starts from the app-wide project selection; a concrete pick is written
  // back, "All projects" stays page-local.
  const globalProjectId = Number(projectId) > 0 ? Number(projectId) : null;
  const [projectFilter, setProjectFilter] = useState(() => (globalProjectId != null ? String(globalProjectId) : 'all'));
  const [pageSize, setPageSize] = useState(PAGE_SIZES[0]);
  const [currentPage, setCurrentPage] = useState(1);
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [projectAssignQuery, setProjectAssignQuery] = useState('');
  const [initialDraft, setInitialDraft] = useState(emptyDraft);
  const [showCancelModal, setShowCancelModal] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState(null);
  const [actionError, setActionError] = useState('');
  // Inline, per-field messages for the create/edit form ({ url?, name? }).
  const [fieldErrors, setFieldErrors] = useState({});
  const submittingRef = useRef(false);
  const urlInputRef = useRef(null);
  const nameInputRef = useRef(null);
  const formErrorRef = useRef(null);
  const fieldIdPrefix = useId();
  const urlFieldId = `${fieldIdPrefix}-url`;
  const nameFieldId = `${fieldIdPrefix}-name`;

  useEffect(() => {
    let cancelled = false;
    listSources()
      .then((list) => {
        if (cancelled) return;
        setSources(Array.isArray(list) ? list : []);
        setIsLoadingSources(false);
      })
      .catch((error) => {
        if (cancelled) return;
        setPageError(error);
        setIsLoadingSources(false);
      });
    return () => { cancelled = true; };
  }, [reloadKey]);

  const refreshSources = () => {
    setIsLoadingSources(true);
    setPageError(null);
    setReloadKey((key) => key + 1);
  };

  // The banner sits above a long form whose submit button is at the bottom,
  // so a failed save would otherwise change nothing on screen: bring the
  // banner into view and move focus to it.
  useEffect(() => {
    if (!actionError || !isFormRoute) return;
    const node = formErrorRef.current;
    if (!node) return;
    const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    node.scrollIntoView?.({ block: 'start', behavior: reduceMotion ? 'auto' : 'smooth' });
    node.focus({ preventScroll: true });
  }, [actionError, isFormRoute]);

  // Field messages belong to the form they were raised on: drop them when the
  // route changes (adjusted during render, not in an effect).
  const [fieldErrorsPath, setFieldErrorsPath] = useState(pathname);
  if (fieldErrorsPath !== pathname) {
    setFieldErrorsPath(pathname);
    setFieldErrors({});
  }

  // The draft follows the route: reset when the form opens, closes or its
  // source (re)loads (adjusted during render, not in an effect).
  const draftKey = isFormRoute
    ? `${pathname}|${currentSource ? `${currentSource.id}:${currentSource.updated_at || ''}` : ''}|${globalProjectId ?? ''}`
    : '';
  const [draftFor, setDraftFor] = useState(null);
  if (draftFor !== draftKey) {
    setDraftFor(draftKey);
    setProjectAssignQuery('');
    let nextDraft = emptyDraft;
    if (!isFormRoute) {
      setShowCancelModal(false);
      setDeleteTarget(null);
    } else if (isEditRoute) {
      if (currentSource) {
        nextDraft = {
          url: currentSource.url || '',
          name: currentSource.name || '',
          source_type: currentSource.source_type || 'rss',
          enabled: currentSource.enabled ?? true,
          limited: currentSource.limited ?? false,
          project_ids: (currentSource.project_ids || []).map(Number),
          reddit_kind: kindFor(currentSource, 'reddit'),
          linkedin_kind: kindFor(currentSource, 'linkedin'),
          threads_kind: kindFor(currentSource, 'threads'),
          facebook_kind: kindFor(currentSource, 'facebook'),
          instagram_kind: kindFor(currentSource, 'instagram'),
        };
      }
    } else {
      nextDraft = { ...emptyDraft, project_ids: globalProjectId != null ? [globalProjectId] : [] };
    }
    setDraft(nextDraft);
    setInitialDraft(nextDraft);
  }

  const projectsById = useMemo(() => new Map(projects.map((project) => [Number(project.id), project])), [projects]);
  const projectNames = useMemo(() => new Map(projects.map((project) => [Number(project.id), project.name])), [projects]);

  const projectsForSource = useCallback(
    (source) => (source.project_ids || []).map((id) => projectsById.get(Number(id))).filter(Boolean),
    [projectsById]
  );

  const visibleAssignableProjects = useMemo(() => {
    const needle = projectAssignQuery.trim().toLowerCase();
    if (!needle) return projects;
    return projects.filter((project) =>
      [project.name, project.status, project.description].filter(Boolean).some((value) => String(value).toLowerCase().includes(needle))
    );
  }, [projects, projectAssignQuery]);

  const stats = useMemo(() => {
    const total = sources.length;
    const enabled = sources.filter((source) => source.enabled).length;
    const assigned = sources.filter((source) => projectsForSource(source).length > 0).length;
    const rss = sources.filter((source) => (source.source_type || 'rss') === 'rss').length;
    return { total, enabled, assigned, rss };
  }, [sources, projectsForSource]);

  // Debounce typing so each keystroke doesn't refilter.
  useEffect(() => {
    const id = setTimeout(() => {
      setDebouncedQuery(query.trim().toLowerCase());
      setCurrentPage(1);
    }, 300);
    return () => clearTimeout(id);
  }, [query]);

  // Changing a filter or the page size returns to the first page.
  const withFirstPage = (setter) => (value) => {
    setter(value);
    setCurrentPage(1);
  };
  const changeStatusFilter = withFirstPage(setStatusFilter);
  const changeTypeFilter = withFirstPage(setTypeFilter);
  const changeReachFilter = withFirstPage(setReachFilter);
  const changeProjectFilter = withFirstPage(setProjectFilter);
  const changePageSize = withFirstPage(setPageSize);

  // Every filter but the type tab; the tab counts are taken over this.
  const filteredExceptType = useMemo(() => sources.filter((source) => {
    const assigned = projectsForSource(source).length > 0;
    if (statusFilter === 'enabled' && !source.enabled) return false;
    if (statusFilter === 'disabled' && source.enabled) return false;
    if (statusFilter === 'assigned' && !assigned) return false;
    if (statusFilter === 'unassigned' && assigned) return false;
    if (reachFilter === 'limited' && !source.limited) return false;
    if (reachFilter === 'global' && source.limited) return false;
    if (projectFilter !== 'all' && !(source.project_ids || []).map(Number).includes(Number(projectFilter))) return false;
    return matchesSource(source, debouncedQuery, projectNames);
  }), [sources, statusFilter, reachFilter, projectFilter, debouncedQuery, projectNames, projectsForSource]);

  const filteredSources = useMemo(
    () => (typeFilter === 'all'
      ? filteredExceptType
      : filteredExceptType.filter((source) => (source.source_type || 'rss') === typeFilter)),
    [filteredExceptType, typeFilter]
  );

  const total = filteredSources.length;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const safePage = Math.min(currentPage, totalPages);
  const pageSources = filteredSources.slice((safePage - 1) * pageSize, safePage * pageSize);

  const sourceTypeTabCounts = useMemo(() => {
    const counts = { all: filteredExceptType.length };
    filteredExceptType.forEach((source) => {
      const type = source.source_type || 'rss';
      counts[type] = (counts[type] || 0) + 1;
    });
    return counts;
  }, [filteredExceptType]);

  const discardChanges = () => {
    setShowCancelModal(false);
    setDraft(emptyDraft);
    setProjectAssignQuery('');
    navigate(BASE_PATH);
  };

  const clearFieldError = (field) => {
    setFieldErrors((prev) => (prev[field] ? { ...prev, [field]: undefined } : prev));
  };

  const selectSourceType = (sourceType) => {
    // The other type may show a different field; an old message no longer applies.
    setFieldErrors({});
    setDraft((prev) => ({ ...prev, source_type: sourceType(prev) }));
  };

  // Link the projects the draft added and unlink the ones it dropped.
  const syncProjects = async (sourceId, wanted, current) => {
    const want = new Set(wanted.map(Number));
    const have = new Set(current.map(Number));
    for (const id of want) {
      if (!have.has(id)) await linkSource(id, sourceId);
    }
    for (const id of have) {
      if (!want.has(id)) await unlinkSource(id, sourceId);
    }
  };

  const submit = async (event) => {
    event?.preventDefault();
    if (submittingRef.current) return;
    setActionError('');
    const isTermType = TERM_SOURCE_TYPES.has(draft.source_type);
    const payload = {
      url: isTermType ? '' : draft.url.trim(),
      name: draft.name.trim(),
      source_type: draft.source_type,
      enabled: Boolean(draft.enabled),
      limited: Boolean(draft.limited),
    };
    if (KIND_OPTIONS[draft.source_type]) {
      payload[`${draft.source_type}_kind`] = draft[`${draft.source_type}_kind`] || KIND_OPTIONS[draft.source_type][0];
    }

    // A term type (hashtag/keyword/username) has no URL field: its term goes
    // in the name field, so that is the one that's required.
    if (isTermType ? !payload.name : !payload.url) {
      if (isTermType) {
        setFieldErrors({ name: t(`form.errors.termRequired.${draft.source_type}`) });
        nameInputRef.current?.focus();
      } else {
        setFieldErrors({ url: t('form.errors.urlRequired') });
        urlInputRef.current?.focus();
      }
      return;
    }

    setFieldErrors({});
    submittingRef.current = true;
    try {
      if (editingId) {
        await updateSource(editingId, payload);
        if (hasPermission('sources.update')) {
          await syncProjects(editingId, draft.project_ids, currentSource?.project_ids || []);
        }
      } else {
        const created = await createSource(payload);
        if (created?.id != null && hasPermission('sources.update')) {
          await syncProjects(created.id, draft.project_ids, []);
        }
      }
      refreshSources();
      navigate(BASE_PATH);
    } catch (error) {
      // Only highlight a field the current type actually shows: a term type
      // has no URL field.
      const fieldError = fieldErrorFor(t, error);
      if (fieldError && !(isTermType && fieldError.url)) setFieldErrors(fieldError);
      setActionError(error?.message ? error : t('form.saveFailed'));
    } finally {
      submittingRef.current = false;
    }
  };

  const toggleProject = (id) => {
    const projectIdNumber = Number(id);
    setDraft((prev) => ({
      ...prev,
      project_ids: prev.project_ids.includes(projectIdNumber)
        ? prev.project_ids.filter((value) => value !== projectIdNumber)
        : [...prev.project_ids, projectIdNumber],
    }));
  };

  const remove = async (source) => {
    setActionError('');
    try {
      await deleteSource(source.id);
      refreshSources();
      if (editingId === source.id) {
        navigate(BASE_PATH);
      }
    } catch (error) {
      setActionError(error?.message ? error : t('list.deleteFailed'));
    }
  };

  const isDirty = useMemo(() => {
    return JSON.stringify(normalizeDraftForCompare(draft)) !== JSON.stringify(normalizeDraftForCompare(initialDraft));
  }, [draft, initialDraft]);

  const handleCancel = () => {
    if (isDirty) {
      setShowCancelModal(true);
      return;
    }
    discardChanges();
  };

  if (isFormRoute) {
    const heading = isEditRoute ? t('form.editTitle') : t('form.createTitle');
    const buttonLabel = isEditRoute ? t('form.saveButton') : t('form.createButton');
    const kindSelect = (type, labelKey, helpText) => (
      <label style={{ display: 'grid', gap: 6 }}>
        <span style={FIELD_LABEL_STYLE}>{t(labelKey)}</span>
        <select
          className="filter-select"
          value={draft[`${type}_kind`]}
          onChange={(e) => setDraft((prev) => ({ ...prev, [`${type}_kind`]: e.target.value }))}
        >
          {KIND_OPTIONS[type].map((kind) => (
            <option key={kind} value={kind}>{t(`kinds.${type}.${kind}`)}</option>
          ))}
        </select>
        <span style={{ fontSize: '0.78rem', color: 'var(--text-light)' }}>{helpText}</span>
      </label>
    );
    return (
      <div className="admin-page-shell">
        <div className="admin-page-header">
          <div>
            <div className="admin-page-kicker">
              <Rss size={14} /> {t('kicker')}
            </div>
            <h1 className="admin-page-title">{heading}</h1>
            <p className="admin-page-subtitle">
              {isEditRoute ? t('form.editSubtitle') : t('form.createSubtitle')}
            </p>
          </div>
          <div className="admin-page-toolbar">
            <div className="admin-page-toolbar-meta">
              <span>{t('form.mode')}</span>
              <strong>{isEditRoute ? t('form.modeEditing') : t('form.modeCreating')}</strong>
            </div>
            <div className="admin-page-toolbar-meta">
              <span>{t('form.projects')}</span>
              <strong>{fmt(draft.project_ids.length)}</strong>
            </div>
          </div>
        </div>

        <ErrorNotice
          ref={formErrorRef}
          className="source-form-error"
          error={actionError}
          action={fieldErrors.url || fieldErrors.name ? t('form.errors.fixHighlighted') : undefined}
          context={t('errorContext.save')}
          onDismiss={() => setActionError('')}
        />

        <form
          className="glass-card admin-form-panel source-form"
          onSubmit={submit}
          noValidate
        >
          <div className="panel-header-tight">
            <strong style={{ fontSize: '1rem' }}>{heading}</strong>
            <span className="panel-chip">{isEditRoute ? t('form.chipEditing') : t('form.chipCreating')}</span>
          </div>

          <div style={{ display: 'grid', gap: 6 }}>
            <span style={FIELD_LABEL_STYLE}>{t('form.sourceType')}</span>
            <div className="source-type-tabs" role="tablist" aria-label={t('form.chooseSourceType')}>
              {SOURCE_TYPE_FORM_TABS.map((option) => {
                const isActive =
                  option.value === 'twitter' ? TWITTER_SOURCE_TYPES.has(draft.source_type) : draft.source_type === option.value;
                return (
                  <button
                    key={option.value}
                    type="button"
                    role="tab"
                    aria-selected={isActive}
                    className={`source-type-tab ${isActive ? 'active' : ''}`}
                    onClick={() =>
                      selectSourceType((prev) =>
                        option.value === 'twitter'
                          ? TWITTER_SOURCE_TYPES.has(prev.source_type)
                            ? prev.source_type
                            : 'hashtag'
                          : option.value
                      )
                    }
                  >
                    {t(`types.${option.value}`)}
                  </button>
                );
              })}
            </div>
          </div>
          {TWITTER_SOURCE_TYPES.has(draft.source_type) && (
            <label style={{ display: 'grid', gap: 6 }}>
              <span style={FIELD_LABEL_STYLE}>{t('form.twitterKind')}</span>
              <select
                className="filter-select"
                value={draft.source_type}
                onChange={(e) => {
                  const next = e.target.value;
                  selectSourceType(() => next);
                }}
              >
                {TWITTER_SUB_TYPE_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {t(`types.${option.value}`)}
                  </option>
                ))}
              </select>
            </label>
          )}
          {draft.source_type === 'reddit' && kindSelect(
            'reddit',
            'form.redditKind',
            draft.reddit_kind === 'subreddit_search' ? t('form.redditSubredditSearchHelp') : t('form.redditKindHelp'),
          )}
          {draft.source_type === 'linkedin' && kindSelect('linkedin', 'form.linkedinKind', t('form.requiresApify'))}
          {draft.source_type === 'threads' && kindSelect('threads', 'form.threadsKind', t('form.requiresApify'))}
          {draft.source_type === 'facebook' && kindSelect('facebook', 'form.facebookKind', t('form.facebookKindHelp'))}
          {draft.source_type === 'instagram' && kindSelect('instagram', 'form.instagramKind', t('form.requiresApify'))}
          {!TERM_SOURCE_TYPES.has(draft.source_type) && (
            // A div, not a wrapping <label>: the error message would otherwise
            // become part of the field's accessible name.
            <div style={{ display: 'grid', gap: 6 }}>
              <label htmlFor={urlFieldId} style={FIELD_LABEL_STYLE}>
                {t('form.sourceUrl')}
                <span aria-hidden="true" style={FIELD_MARKER_STYLE}>{t('form.required')}</span>
              </label>
              <input
                ref={urlInputRef}
                id={urlFieldId}
                name="url"
                type="text"
                required
                aria-invalid={fieldErrors.url ? 'true' : undefined}
                aria-describedby={fieldErrors.url ? `${urlFieldId}-error` : undefined}
                className="source-input"
                dir={URL_ONLY_SOURCE_TYPES.has(draft.source_type) ? 'ltr' : 'auto'}
                placeholder={
                  draft.source_type === 'reddit' && draft.reddit_kind === 'subreddit_search'
                    ? t('form.urlPlaceholders.redditSubredditSearch')
                    : t(URL_FIELD_PLACEHOLDERS[draft.source_type] || 'form.urlPlaceholders.default')
                }
                value={draft.url}
                onChange={(e) => {
                  clearFieldError('url');
                  setDraft((prev) => ({ ...prev, url: e.target.value }));
                }}
              />
              <FieldError id={`${urlFieldId}-error`} message={fieldErrors.url} />
            </div>
          )}
          <div style={{ display: 'grid', gap: 6 }}>
            <label htmlFor={nameFieldId} style={FIELD_LABEL_STYLE}>
              {t('form.displayName')}
              {TERM_SOURCE_TYPES.has(draft.source_type)
                ? <span aria-hidden="true" style={FIELD_MARKER_STYLE}>{t('form.required')}</span>
                : <span style={FIELD_MARKER_STYLE}>{t('form.optional')}</span>}
            </label>
            <input
              ref={nameInputRef}
              id={nameFieldId}
              name="name"
              type="text"
              required={TERM_SOURCE_TYPES.has(draft.source_type)}
              aria-invalid={fieldErrors.name ? 'true' : undefined}
              aria-describedby={fieldErrors.name ? `${nameFieldId}-error` : undefined}
              className="source-input"
              dir={draft.source_type === 'username' ? 'ltr' : 'auto'}
              placeholder={t(TERM_SOURCE_PLACEHOLDERS[draft.source_type] || 'form.termPlaceholders.default')}
              value={draft.name}
              onChange={(e) => {
                clearFieldError('name');
                setDraft((prev) => ({ ...prev, name: e.target.value }));
              }}
            />
            <FieldError id={`${nameFieldId}-error`} message={fieldErrors.name} />
          </div>
          <div className="source-toggle-row">
            <div className="source-toggle-copy">
              <strong style={{ display: 'block', fontSize: '0.9rem', color: 'var(--text-dark)' }}>{t('form.statusTitle')}</strong>
              <span style={{ display: 'block', marginTop: 4, fontSize: '0.82rem', color: 'var(--text-light)' }}>
                {t('form.statusHelp')}
              </span>
            </div>
            <button
              type="button"
              onClick={() => setDraft((prev) => ({ ...prev, enabled: !prev.enabled }))}
              className={`btn-secondary source-toggle-btn ${draft.enabled ? 'active' : ''}`}
              style={{
                background: draft.enabled ? 'var(--success-soft)' : 'var(--surface-muted)',
                borderColor: draft.enabled ? 'color-mix(in srgb, var(--success) 30%, transparent)' : 'var(--border)',
                color: draft.enabled ? 'var(--success)' : 'var(--text-muted)',
              }}
            >
              {draft.enabled ? <ToggleRight size={18} /> : <ToggleLeft size={18} />}
              {draft.enabled ? t('sourceStatus.enabled') : t('sourceStatus.disabled')}
            </button>
          </div>

          <div className="source-toggle-row">
            <div className="source-toggle-copy">
              <strong style={{ display: 'block', fontSize: '0.9rem', color: 'var(--text-dark)' }}>{t('form.reachTitle')}</strong>
              <span style={{ display: 'block', marginTop: 4, fontSize: '0.82rem', color: 'var(--text-light)' }}>
                {t('form.reachHelp')}
              </span>
            </div>
            <button
              type="button"
              onClick={() => setDraft((prev) => ({ ...prev, limited: !prev.limited }))}
              className={`btn-secondary source-toggle-btn ${draft.limited ? 'active' : ''}`}
              style={{
                background: draft.limited ? 'var(--signal-soft)' : 'var(--info-soft)',
                borderColor: draft.limited ? 'color-mix(in srgb, var(--signal) 35%, transparent)' : 'color-mix(in srgb, var(--info) 30%, transparent)',
                color: draft.limited ? 'var(--primary-color)' : 'var(--info)',
              }}
            >
              {draft.limited ? <ToggleLeft size={18} /> : <ToggleRight size={18} />}
              {draft.limited ? t('reach.limited') : t('reach.global')}
            </button>
          </div>

          <div className="assign-sources-panel">
            <div className="assign-sources-header">
              <div>
                <div className="assign-sources-kicker">{t('form.assignKicker')}</div>
                <strong className="assign-sources-title">{t('form.assignTitle')}</strong>
              </div>
              <div className="assign-sources-summary">
                <span className="panel-chip">{t('form.selectedCount', { count: draft.project_ids.length })}</span>
              </div>
            </div>

            <div className="assign-sources-toolbar">
              <label className="assign-sources-search">
                <Search size={14} />
                <input
                  type="text"
                  value={projectAssignQuery}
                  onChange={(e) => setProjectAssignQuery(e.target.value)}
                  // A filter box inside the form: Enter here shouldn't save the source.
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') e.preventDefault();
                  }}
                  dir="auto"
                  placeholder={t('form.filterProjects')}
                />
              </label>
            </div>

            <div className="assign-sources-list">
              {projects.length === 0 ? (
                <div className="admin-empty-state" style={{ padding: '16px 10px' }}>
                  <div className="admin-empty-state-icon" style={{ width: 36, height: 36 }}>
                    <Layers3 size={16} />
                  </div>
                  <strong>{t('form.noProjectsTitle')}</strong>
                  <span>{t('form.noProjectsHint')}</span>
                </div>
              ) : visibleAssignableProjects.length === 0 ? (
                <div className="admin-empty-state" style={{ padding: '16px 10px' }}>
                  <div className="admin-empty-state-icon" style={{ width: 36, height: 36 }}>
                    <Search size={16} />
                  </div>
                  <strong>{t('form.noMatchingProjectsTitle')}</strong>
                  <span>{t('form.noMatchingProjectsHint')}</span>
                </div>
              ) : (
                visibleAssignableProjects.map((project) => {
                  const isSelected = draft.project_ids.includes(Number(project.id));
                  return (
                    <label key={project.id} className={`assign-source-item ${isSelected ? 'selected' : ''}`}>
                      <input
                        type="checkbox"
                        checked={isSelected}
                        onChange={() => toggleProject(project.id)}
                      />
                      <div className="assign-source-copy">
                        <div className="assign-source-topline">
                          <strong className="assign-source-name" dir="auto">{project.name}</strong>
                          <span className="panel-chip">
                            {t(`projectStatus.${project.status || 'draft'}`, { defaultValue: project.status || 'draft' })}
                          </span>
                        </div>
                      </div>
                    </label>
                  );
                })
              )}
            </div>
          </div>

          <div className="source-form-actions">
            <button className="btn-primary" type="submit">
              {editingId ? (
                <>
                  <Check size={18} /> {buttonLabel}
                </>
              ) : (
                <>
                  <Plus size={18} /> {buttonLabel}
                </>
              )}
            </button>
            <button className="btn-secondary" type="button" onClick={handleCancel}>
              <X size={18} /> {t('common:actions.cancel')}
            </button>
          </div>
        </form>

        <ConfirmModal
          open={showCancelModal}
          title={t('form.discardTitle')}
          message={t('form.discardMessage')}
          confirmLabel={t('form.discardConfirm')}
          cancelLabel={t('form.keepEditing')}
          onClose={() => setShowCancelModal(false)}
          onConfirm={discardChanges}
        />
      </div>
    );
  }

  return (
    <div className="admin-page-shell">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker">
            <Rss size={14} /> {t('kicker')}
          </div>
          <h1 className="admin-page-title">{t('list.title')}</h1>
          <p className="admin-page-subtitle">
            {t('list.subtitle')}
          </p>
        </div>
        <div className="admin-page-toolbar">
          <div className="admin-page-toolbar-meta">
            <span>{t('list.dataSource')}</span>
            <strong className="ltr-isolate">postgres</strong>
          </div>
          <div className="admin-page-toolbar-meta">
            <span>{t('list.search')}</span>
            <strong>{t('list.matches', { count: total, formatted: fmt(total) })}</strong>
          </div>
          {canEdit && (
            <Link to={`${BASE_PATH}/new`} className="btn-primary" style={{ textDecoration: 'none' }}>
              <Plus size={16} /> {t('list.addSource')}
            </Link>
          )}
        </div>
      </div>

      <ErrorNotice error={actionError} context={t('errorContext.manage')} onDismiss={() => setActionError('')} />

      <div className="admin-stats-grid">
        <div className="admin-stat-card">
          <div className="admin-stat-icon">
            <Layers3 size={18} />
          </div>
          <div>
            <span>{t('list.stats.total')}</span>
            <strong>{fmt(stats.total)}</strong>
          </div>
        </div>
        <div className="admin-stat-card">
          <div className="admin-stat-icon" style={{ background: 'var(--success-soft)', color: 'var(--success)' }}>
            <CheckCircle2 size={18} />
          </div>
          <div>
            <span>{t('list.stats.enabled')}</span>
            <strong>{fmt(stats.enabled)}</strong>
          </div>
        </div>
        <div className="admin-stat-card">
          <div className="admin-stat-icon" style={{ background: 'var(--info-soft)', color: 'var(--secondary-color)' }}>
            <Link2 size={18} />
          </div>
          <div>
            <span>{t('list.stats.assigned')}</span>
            <strong>{fmt(stats.assigned)}</strong>
          </div>
        </div>
        <div className="admin-stat-card">
          <div className="admin-stat-icon" style={{ background: 'var(--signal-soft)', color: 'var(--primary-color)' }}>
            <Rss size={18} />
          </div>
          <div>
            <span>{t('list.stats.rss')}</span>
            <strong>{fmt(stats.rss)}</strong>
          </div>
        </div>
      </div>

      <div className="source-type-tabs" role="tablist" aria-label={t('list.filterByType')}>
        {SOURCE_TYPE_TABS.map((tab) => {
          const isActive = typeFilter === tab.value;
          return (
            <button
              key={tab.value}
              type="button"
              role="tab"
              aria-selected={isActive}
              className={`source-type-tab ${isActive ? 'active' : ''}`}
              onClick={() => changeTypeFilter(tab.value)}
            >
              {tab.value === 'all' ? t('status.all') : t(`types.${tab.value}`)}
              <span className="source-type-tab-count">{fmt(sourceTypeTabCounts[tab.value] || 0)}</span>
            </button>
          );
        })}
      </div>

      <div className="admin-toolbar-row">
        <label className="admin-search">
          <Search size={16} />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            dir="auto"
            placeholder={t('list.searchPlaceholder')}
          />
        </label>

        <select className="filter-select" value={statusFilter} onChange={(e) => changeStatusFilter(e.target.value)}>
          <option value="all">{t('list.statusFilter.all')}</option>
          <option value="enabled">{t('list.statusFilter.enabled')}</option>
          <option value="disabled">{t('list.statusFilter.disabled')}</option>
          <option value="assigned">{t('list.statusFilter.assigned')}</option>
          <option value="unassigned">{t('list.statusFilter.unassigned')}</option>
        </select>

        <select className="filter-select" value={reachFilter} onChange={(e) => changeReachFilter(e.target.value)}>
          <option value="all">{t('list.reachFilter.all')}</option>
          <option value="global">{t('list.reachFilter.global')}</option>
          <option value="limited">{t('list.reachFilter.limited')}</option>
        </select>

        <select
          className="filter-select"
          value={projectFilter}
          onChange={(e) => {
            changeProjectFilter(e.target.value);
            if (e.target.value !== 'all') onProjectChange(Number(e.target.value));
          }}
          aria-label={t('list.projectFilterAria')}
        >
          <option value="all">{t('list.allProjectsOption')}</option>
          {projects.map((project) => (
            <option key={project.id} value={String(project.id)}>
              {project.name}
            </option>
          ))}
        </select>

        <select className="filter-select" value={pageSize} onChange={(e) => changePageSize(Number(e.target.value))} aria-label={t('list.perPageAria')}>
          {PAGE_SIZES.map((size) => (
            <option key={size} value={size}>
              {t('list.perPageOption', { formatted: fmt(size) })}
            </option>
          ))}
        </select>
      </div>

      <div className="glass-card admin-list-panel">
        <div className="panel-header-tight">
          <strong style={{ fontSize: '1rem' }}>{t('list.trackedSources')}</strong>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            {isLoadingSources && <span style={{ fontSize: '0.72rem', color: 'var(--text-light)' }}>{t('status.loading')}</span>}
            <span className="panel-chip">{t('list.visibleCount', { count: total, formatted: fmt(total) })}</span>
          </div>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {pageError && !isLoadingSources && (
            <ErrorNotice
              error={pageError}
              context={t('errorContext.load')}
              onRetry={refreshSources}
            />
          )}

          {sources.length === 0 && !isLoadingSources && !pageError && (
            <div className="admin-empty-state">
              <div className="admin-empty-state-icon">
                <Rss size={18} />
              </div>
              <strong>{t('list.emptyTitle')}</strong>
              <span>{t('list.emptyHint')}</span>
              {canEdit && (
                <Link to={`${BASE_PATH}/new`} className="btn-primary" style={{ marginTop: 8, textDecoration: 'none' }}>
                  <Plus size={16} /> {t('list.addSource')}
                </Link>
              )}
            </div>
          )}

          {pageSources.map((source, index) => {
            const sourceProjects = projectsForSource(source);
            return (
              <motion.div
                key={source.id ?? source.url}
                initial={{ opacity: 0, y: 12 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: index * 0.03 }}
                className="admin-item-card"
              >
                <div className="admin-item-top">
                  <div style={{ minWidth: 0 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
                      <strong className="admin-item-title" dir="auto">{source.name || source.url?.replace('https://www.', '')}</strong>
                      <span className={`panel-chip ${source.enabled ? 'success' : 'muted'}`}>
                        {source.enabled ? t('sourceStatus.enabled') : t('sourceStatus.disabled')}
                      </span>
                      {source.limited && <span className="panel-chip warning">{t('reach.limited')}</span>}
                    </div>
                    <div className="admin-item-url ltr-isolate">{source.url}</div>
                    <div className="admin-item-meta">
                      <span>{sourceTypeLabel(t, source.source_type)}</span>
                      <span>
                        {t('list.projectCount', { count: sourceProjects.length })}
                      </span>
                    </div>
                  </div>

                  {canEdit && (
                    <div className="admin-item-actions">
                      <Link
                        className="btn-secondary"
                        to={`${BASE_PATH}/${source.id}/edit`}
                        style={{ padding: '8px 10px', fontSize: '0.8rem', textDecoration: 'none' }}
                      >
                        <Pencil size={14} /> {t('common:actions.edit')}
                      </Link>
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => setDeleteTarget(source)}
                        style={{ padding: '8px 10px', fontSize: '0.8rem', color: 'var(--danger)' }}
                      >
                        <Trash2 size={14} /> {t('common:actions.delete')}
                      </button>
                    </div>
                  )}
                </div>
                <div className="admin-item-chips">
                  {sourceProjects.length ? (
                    sourceProjects.slice(0, 4).map((project) => (
                      <span key={project.id} className="admin-tag" dir="auto">
                        {project.name}
                      </span>
                    ))
                  ) : (
                    <span className="admin-tag muted">{t('list.unassigned')}</span>
                  )}
                </div>
              </motion.div>
            );
          })}

          {!isLoadingSources && !pageError && total === 0 && sources.length > 0 && (
            <div className="admin-empty-state">
              <div className="admin-empty-state-icon">
                <Search size={18} />
              </div>
              <strong>{t('list.noMatchesTitle')}</strong>
              <span>{t('list.noMatchesHint')}</span>
            </div>
          )}
        </div>

        {total > 0 && (
          <div className="source-pagination">
            <div className="source-pagination-info">
              {t('pagination.showing', {
                from: fmt((safePage - 1) * pageSize + 1),
                to: fmt(Math.min(safePage * pageSize, total)),
                total: fmt(total),
              })}
            </div>
            <div className="source-pagination-controls">
              <button
                type="button"
                className="btn-secondary"
                onClick={() => setCurrentPage(Math.max(1, safePage - 1))}
                disabled={safePage <= 1}
                style={{ padding: '8px 10px', fontSize: '0.8rem' }}
              >
                {t('common:actions.previous')}
              </button>
              <span className="panel-chip">
                {t('pagination.page', { page: fmt(safePage), total: fmt(totalPages) })}
              </span>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => setCurrentPage(Math.min(totalPages, safePage + 1))}
                disabled={safePage >= totalPages}
                style={{ padding: '8px 10px', fontSize: '0.8rem' }}
              >
                {t('common:actions.next')}
              </button>
            </div>
          </div>
        )}

        <ConfirmModal
          open={Boolean(deleteTarget)}
          title={t('list.deleteTitle', { name: isolate(deleteTarget?.name || deleteTarget?.url || '') })}
          message={t('list.deleteMessage')}
          confirmLabel={t('list.deleteConfirm')}
          cancelLabel={t('list.keepSource')}
          confirmButtonStyle={{
            background: 'linear-gradient(135deg, #be123c, #e03131)',
            boxShadow: '0 4px 15px rgba(255, 71, 87, 0.28)',
          }}
          onClose={() => setDeleteTarget(null)}
          onConfirm={async () => {
            if (!deleteTarget) return;
            const target = deleteTarget;
            setDeleteTarget(null);
            await remove(target);
          }}
        />
      </div>
    </div>
  );
}
