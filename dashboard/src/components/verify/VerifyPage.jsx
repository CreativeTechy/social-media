import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  BadgeCheck,
  CheckCircle2,
  ChevronDown,
  CircleSlash,
  CloudUpload,
  FileText,
  Film,
  Image as ImageIcon,
  Info,
  Layers,
  Library,
  Link2,
  Loader2,
  Microscope,
  ScanSearch,
  Search,
  Sparkles,
  Upload,
  X,
} from 'lucide-react';
import { useAuth } from '../../auth/useAuth.js';
import { translateApiError } from '../../lib/apiError.js';
import { formatDateTime, formatNumber } from '../../lib/i18nFormat.js';
import { fetchCapabilities, listChecks, startClaimCheck, startMediaCheck } from '../../api/verifyApi.js';
import { VerdictBadge } from './verifyShared.jsx';
import { plannedProviders, providerName } from './verifyFormat.js';
import '../../styles/AdminUsers.css';
import '../../styles/Verify.css';

const LOCAL_ITEMS = [
  { key: 'forensics', icon: Microscope },
  { key: 'c2pa', icon: BadgeCheck },
  { key: 'ffmpeg', icon: Film },
  { key: 'local_articles', icon: Library },
  { key: 'llm', icon: Sparkles },
];
const EXTERNAL_ITEMS = [
  'sightengine', 'hive', 'google_vision', 'serpapi_lens', 'google_factcheck', 'serpapi_web', 'gdelt',
  'url_fetch', 'fxtwitter', 'ytdlp', 'page_fetch',
];
const ACCEPT = 'image/jpeg,image/png,image/webp,image/gif,image/bmp,image/tiff,video/mp4,video/quicktime,video/webm,video/x-matroska,video/x-msvideo';
const PAGE_SIZE = 15;

function ErrorLine({ error }) {
  const { t } = useTranslation('errors');
  if (!error) return null;
  return <p className="verify-error" role="alert">{translateApiError(t, error)}</p>;
}

function CapabilityRow({ name, description, on, icon: Icon, t }) {
  return (
    <li className={`verify-cap ${on ? 'verify-cap-on' : 'verify-cap-off'}`}>
      <span className="verify-cap-icon" aria-hidden="true">{Icon ? <Icon size={16} /> : <CloudUpload size={16} />}</span>
      <span className="verify-cap-text">
        <span className="verify-cap-name">{name}</span>
        <span className="verify-cap-desc">{description}</span>
      </span>
      <span className="verify-cap-status">
        {on ? <CheckCircle2 size={12} aria-hidden="true" /> : <CircleSlash size={12} aria-hidden="true" />}
        {on ? t('capabilities.on') : t('capabilities.off')}
      </span>
    </li>
  );
}

function CapabilityPanel({ caps, t, locale }) {
  if (!caps) return null;
  const local = caps.local || {};
  const providers = caps.providers || {};
  const localOn = LOCAL_ITEMS.filter((item) => local[item.key]).length;
  const externalOn = EXTERNAL_ITEMS.filter((name) => providers[name]).length;
  return (
    <details className="glass-card verify-caps">
      <summary>
        <span className="verify-caps-heading">
          <span className="verify-caps-badge" aria-hidden="true"><Layers size={16} /></span>
          <span>{t('capabilities.title')}</span>
        </span>
        <span className="verify-caps-summary">
          <span className="verify-chip verify-chip-ok">
            {t('capabilities.localSummary', { on: formatNumber(localOn, locale), total: formatNumber(LOCAL_ITEMS.length, locale) })}
          </span>
          <span className={`verify-chip ${caps.external_enabled ? 'verify-chip-warn' : ''}`}>
            {caps.external_enabled
              ? t('capabilities.externalSummary', { on: formatNumber(externalOn, locale) })
              : t('capabilities.externalOffShort')}
          </span>
          <ChevronDown size={16} className="verify-caps-chevron" aria-hidden="true" />
        </span>
      </summary>
      <div className="verify-caps-body">
        <div className="verify-caps-groups">
          <section className="verify-caps-group" aria-labelledby="verify-caps-local">
            <h3 id="verify-caps-local" className="verify-caps-group-title">
              <Microscope size={14} aria-hidden="true" />
              <span>{t('capabilities.localTitle')}</span>
            </h3>
            <p className="verify-hint verify-cap-group-note">{t('capabilities.localNote')}</p>
            <ul className="verify-caps-list">
              {LOCAL_ITEMS.map(({ key, icon }) => (
                <CapabilityRow
                  key={key}
                  name={t(`capabilities.local.${key}`)}
                  description={t(`capabilities.localDesc.${key}`)}
                  on={Boolean(local[key])}
                  icon={icon}
                  t={t}
                />
              ))}
            </ul>
          </section>
          <section className="verify-caps-group" aria-labelledby="verify-caps-external">
            <h3 id="verify-caps-external" className="verify-caps-group-title">
              <CloudUpload size={14} aria-hidden="true" />
              <span>{t('capabilities.externalTitle')}</span>
            </h3>
            <p className="verify-hint verify-cap-group-note">
              {caps.external_enabled ? t('capabilities.externalOn') : t('capabilities.externalOff')}
            </p>
            <ul className="verify-caps-list">
              {EXTERNAL_ITEMS.map((name) => (
                <CapabilityRow
                  key={name}
                  name={<span className="ltr-isolate">{providerName(name, t)}</span>}
                  description={t(`sends.${caps.sends?.[name] || 'media'}`)}
                  on={Boolean(providers[name])}
                  t={t}
                />
              ))}
            </ul>
          </section>
        </div>
        <p className="verify-caps-note">
          <Info size={14} aria-hidden="true" />
          <span>{t('capabilities.missingNote')}</span>
        </p>
      </div>
    </details>
  );
}

/**
 * The explicit, per-check opt-in. Off by default; lists by name every
 * provider that would receive material from this check, and what it would
 * receive. With nothing applicable it says so and offers no checkbox.
 */
export function ExternalOptIn({ caps, kind, hasUrl, checked, onChange, t }) {
  const planned = plannedProviders(caps, kind, hasUrl);
  if (!caps?.external_enabled) {
    return (
      <div className="verify-external">
        <span className="verify-hint"><Info size={13} aria-hidden="true" /> {t('external.disabled')}</span>
      </div>
    );
  }
  if (!planned.length) {
    return (
      <div className="verify-external">
        <span className="verify-hint"><Info size={13} aria-hidden="true" /> {t('external.none')}</span>
      </div>
    );
  }
  return (
    <div className={`verify-external${checked ? ' verify-external-on' : ''}`}>
      <label>
        <input type="checkbox" checked={checked} onChange={(event) => onChange(event.target.checked)} />
        <span>{t('external.label')}</span>
      </label>
      <span className="verify-hint">{t('external.hint')}</span>
      <ul aria-label={t('external.listLabel')}>
        {planned.map((name) => (
          <li key={name}>
            <strong className="ltr-isolate">{providerName(name, t)}</strong> - {t(`sends.${caps.sends?.[name] || 'media'}`)}
          </li>
        ))}
      </ul>
      <span className="verify-hint">{t('external.never')}</span>
    </div>
  );
}

function ProjectSelect({ projects, value, onChange, t, id }) {
  if (!projects?.length) return null;
  return (
    <label className="verify-field" htmlFor={id}>
      <span className="verify-label">{t('project.label')}</span>
      <select id={id} value={value || ''} onChange={(event) => onChange(event.target.value || null)}>
        <option value="">{t('project.none')}</option>
        {projects.map((project) => (
          <option key={project.id} value={project.id}>{project.name}</option>
        ))}
      </select>
    </label>
  );
}

function MediaForm({ caps, projects, defaultProjectId, onStarted, t, locale }) {
  const [file, setFile] = useState(null);
  const [url, setUrl] = useState('');
  const [projectId, setProjectId] = useState(defaultProjectId || null);
  const [external, setExternal] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const inputRef = useRef(null);
  const maxMb = caps?.limits?.max_upload_mb ?? 50;
  const urlAllowed = Boolean(caps?.url_fetch);
  const hasUrl = !file && Boolean(url.trim());

  const pick = (picked) => {
    if (!picked) return;
    if (picked.size > maxMb * 1024 * 1024) {
      const tooLarge = new Error('too large');
      tooLarge.code = 'verify.file_too_large';
      tooLarge.params = { limit_mb: maxMb };
      setError(tooLarge);
      return;
    }
    setError(null);
    setFile(picked);
    setUrl('');
  };

  const submit = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body = await startMediaCheck({ file, url: file ? null : url.trim(), projectId, useExternalProviders: external });
      onStarted(body.id);
    } catch (err) {
      setError(err);
      setBusy(false);
    }
  };

  const FileIcon = file?.type?.startsWith('video/') ? Film : ImageIcon;
  // A link is only ever fetched with the opt-in (the backend refuses it otherwise).
  const blocked = hasUrl && !external;

  return (
    <form className="verify-form" onSubmit={submit}>
      <ErrorLine error={error} />
      <div
        className={`verify-drop${dragging ? ' verify-drop-active' : ''}${file ? ' verify-drop-filled' : ''}`}
        role="button"
        tabIndex={0}
        aria-label={t('media.dropTitle')}
        onClick={() => inputRef.current?.click()}
        onKeyDown={(event) => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            inputRef.current?.click();
          }
        }}
        onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          pick(event.dataTransfer.files?.[0]);
        }}
      >
        <input
          ref={inputRef}
          type="file"
          accept={ACCEPT}
          hidden
          data-testid="verify-file-input"
          onChange={(event) => { pick(event.target.files?.[0]); event.target.value = ''; }}
        />
        {file ? (
          <div className="verify-drop-file">
            <FileIcon size={22} aria-hidden="true" />
            <span className="ltr-isolate">{t('media.selected', { name: file.name })}</span>
            <button
              type="button"
              className="verify-icon-btn"
              aria-label={t('media.clear')}
              title={t('media.clear')}
              onClick={(event) => { event.stopPropagation(); setFile(null); }}
            >
              <X size={16} />
            </button>
          </div>
        ) : (
          <>
            <Upload size={26} aria-hidden="true" />
            <strong>{t('media.dropTitle')}</strong>
            <span className="verify-muted">
              {t('media.dropHint', {
                mb: formatNumber(maxMb, locale),
                seconds: formatNumber(caps?.limits?.max_video_seconds ?? 180, locale),
              })}
            </span>
          </>
        )}
      </div>

      {urlAllowed ? (
        <>
          <div className="verify-or"><span>{t('media.or')}</span></div>
          <label className="verify-field">
            <span className="verify-label"><Link2 size={13} aria-hidden="true" /> {t('media.urlLabel')}</span>
            <input
              type="url"
              dir="ltr"
              value={url}
              disabled={!!file}
              placeholder={t('media.urlPlaceholder')}
              onChange={(event) => setUrl(event.target.value)}
            />
            <span className="verify-hint">{t('media.urlHint')}</span>
          </label>
        </>
      ) : null}

      <ProjectSelect id="verify-media-project" projects={projects} value={projectId} onChange={setProjectId} t={t} />
      <ExternalOptIn caps={caps} kind="media" hasUrl={hasUrl} checked={external} onChange={setExternal} t={t} />
      {blocked ? <p className="verify-hint" role="status">{t('media.urlNeedsOptIn')}</p> : null}

      <div className="verify-actions">
        <button type="submit" className="btn-primary" disabled={busy || (!file && !url.trim()) || blocked}>
          {busy ? <Loader2 size={16} className="verify-spin" /> : <ScanSearch size={16} />}
          {busy ? t('submitting') : t('media.submit')}
        </button>
      </div>
    </form>
  );
}

function ClaimForm({ caps, projects, defaultProjectId, initialText, sourceUrl, articleId, onStarted, t, locale }) {
  const [text, setText] = useState(initialText || '');
  const [projectId, setProjectId] = useState(defaultProjectId || null);
  const [external, setExternal] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const min = caps?.limits?.claim_min_chars ?? 10;
  const max = caps?.limits?.claim_max_chars ?? 5000;
  const length = text.trim().length;

  const submit = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body = await startClaimCheck({
        text: text.trim(), projectId, articleId, sourceUrl, useExternalProviders: external,
      });
      onStarted(body.id);
    } catch (err) {
      setError(err);
      setBusy(false);
    }
  };

  return (
    <form className="verify-form" onSubmit={submit}>
      <ErrorLine error={error} />
      <label className="verify-field">
        <span className="verify-label">{t('claim.label')}</span>
        <textarea
          rows={6}
          dir="auto"
          value={text}
          maxLength={max}
          placeholder={t('claim.placeholder')}
          onChange={(event) => setText(event.target.value)}
        />
        <span className="verify-hint">
          {t('claim.hint', { min: formatNumber(min, locale), max: formatNumber(max, locale) })}{' '}
          <span className="ltr-isolate">({formatNumber(length, locale)}/{formatNumber(max, locale)})</span>
        </span>
      </label>
      {articleId ? (
        <p className="verify-source-line">
          <FileText size={13} aria-hidden="true" /> {t('claim.fromArticle')}:{' '}
          <Link to={`/articles/${articleId}`} className="ltr-isolate">#{articleId}</Link>
        </p>
      ) : null}
      {sourceUrl ? (
        <p className="verify-source-line">
          <FileText size={13} aria-hidden="true" /> {t('claim.sourceLabel')}:{' '}
          <a href={sourceUrl} target="_blank" rel="noopener noreferrer" className="ltr-isolate">{sourceUrl}</a>
        </p>
      ) : null}
      <ProjectSelect id="verify-claim-project" projects={projects} value={projectId} onChange={setProjectId} t={t} />
      <span className="verify-hint">{t('project.hint')}</span>
      <ExternalOptIn caps={caps} kind="claim" hasUrl={false} checked={external} onChange={setExternal} t={t} />
      <div className="verify-actions">
        <button type="submit" className="btn-primary" disabled={busy || length < min}>
          {busy ? <Loader2 size={16} className="verify-spin" /> : <ScanSearch size={16} />}
          {busy ? t('submitting') : t('claim.submit')}
        </button>
      </div>
    </form>
  );
}

function HistoryList({ t, locale }) {
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [kind, setKind] = useState('');
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const fetchPage = useCallback(
    (offset) => listChecks({ kind: kind || undefined, search: query || undefined, limit: PAGE_SIZE, offset }),
    [kind, query],
  );

  useEffect(() => {
    let active = true;
    fetchPage(0)
      .then((body) => {
        if (!active) return;
        setItems(body.items || []);
        setTotal(body.total || 0);
        setError(null);
      })
      .catch((err) => { if (active) setError(err); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [fetchPage]);

  const loadMore = () => {
    setLoading(true);
    fetchPage(items.length)
      .then((body) => {
        setItems((prev) => [...prev, ...(body.items || [])]);
        setTotal(body.total || 0);
      })
      .catch(setError)
      .finally(() => setLoading(false));
  };

  return (
    <section className="glass-card verify-history" aria-labelledby="verify-history-title">
      <header className="verify-history-head">
        <h2 id="verify-history-title">{t('history.title')}</h2>
        <form
          className="verify-history-filters"
          onSubmit={(event) => { event.preventDefault(); setLoading(true); setQuery(search.trim()); }}
        >
          <select value={kind} onChange={(event) => { setLoading(true); setKind(event.target.value); }} aria-label={t('history.allKinds')}>
            <option value="">{t('history.allKinds')}</option>
            <option value="media">{t('kinds.media')}</option>
            <option value="claim">{t('kinds.claim')}</option>
          </select>
          <div className="verify-search">
            <Search size={14} aria-hidden="true" />
            <input
              type="search"
              value={search}
              placeholder={t('history.search')}
              aria-label={t('history.search')}
              onChange={(event) => setSearch(event.target.value)}
            />
          </div>
        </form>
      </header>

      <ErrorLine error={error} />

      {!loading && !items.length && !error ? <p className="verify-muted verify-empty">{t('history.empty')}</p> : null}

      <ul className="verify-history-list">
        {items.map((item) => {
          const KindIcon = item.kind === 'claim' ? FileText : item.media_type === 'video' ? Film : ImageIcon;
          const label = item.kind === 'claim' ? item.input_text : item.input_ref;
          return (
            <li key={item.id}>
              <Link to={`/under-scope/${item.id}`} className="verify-history-item">
                <span className="verify-history-icon"><KindIcon size={16} aria-hidden="true" /></span>
                <span className="verify-history-main">
                  <span className="verify-history-label" dir="auto">{label || `#${item.id}`}</span>
                  <span className="verify-muted verify-history-meta">
                    {formatDateTime(item.created_at, locale)}
                    {item.username ? ` · ${t('history.by', { user: item.username })}` : ''}
                    {item.cached_from ? ` · ${t('history.cached')}` : ''}
                    {item.use_external_providers ? ` · ${t('history.external')}` : ''}
                  </span>
                </span>
                <span className="verify-history-status">
                  {item.status === 'success' ? (
                    <>
                      <VerdictBadge verdict={item.review_verdict || item.verdict} />
                      {item.review_verdict ? <span className="verify-chip">{t('history.reviewed')}</span> : null}
                    </>
                  ) : (
                    <span className={`verify-chip verify-status-${item.status}`}>
                      {item.status === 'running' || item.status === 'queued' ? <Loader2 size={12} className="verify-spin" /> : null}
                      {t(`status.${item.status}`)}
                    </span>
                  )}
                </span>
              </Link>
            </li>
          );
        })}
      </ul>

      {items.length < total ? (
        <div className="verify-actions">
          <button type="button" className="btn-secondary" disabled={loading} onClick={loadMore}>
            {loading ? <Loader2 size={14} className="verify-spin" /> : null} {t('history.loadMore')}
          </button>
        </div>
      ) : null}
    </section>
  );
}

export default function VerifyPage({ projects = [], projectId = null }) {
  const { t, i18n } = useTranslation('verify');
  const locale = i18n.language;
  const { hasPermission } = useAuth();
  const canRun = hasPermission('verify.run');
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [caps, setCaps] = useState(null);
  const [capsError, setCapsError] = useState(null);

  const prefill = useMemo(() => ({
    tab: params.get('tab') === 'claim' ? 'claim' : 'media',
    claim: params.get('claim') || '',
    sourceUrl: params.get('source_url') || '',
    articleId: params.get('article_id') || null,
    projectId: params.get('project_id') || projectId || null,
  }), [params, projectId]);
  const [tab, setTab] = useState(prefill.tab);

  useEffect(() => {
    let active = true;
    fetchCapabilities()
      .then((body) => { if (active) setCaps(body); })
      .catch((err) => { if (active) setCapsError(err); });
    return () => { active = false; };
  }, []);

  const onStarted = (id) => navigate(`/under-scope/${id}`);
  const quota = caps?.limits;

  return (
    <div className="admin-page-shell verify-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker"><ScanSearch size={14} /> {t('kicker')}</div>
          <h1 className="admin-page-title">{t('title')}</h1>
          <p className="admin-page-subtitle">{t('subtitle')}</p>
        </div>
        {quota?.daily_quota > 0 && !quota?.quota_exempt ? (
          <div className="admin-page-toolbar">
            <span className="verify-chip">
              {t('quota', { used: formatNumber(quota.used_today, locale), limit: formatNumber(quota.daily_quota, locale) })}
            </span>
          </div>
        ) : null}
      </div>

      <ErrorLine error={capsError} />
      <CapabilityPanel caps={caps} t={t} locale={locale} />

      {canRun ? (
        <section className="glass-card verify-start">
          <div className="verify-tabs" role="tablist" aria-label={t('title')}>
            {['media', 'claim'].map((key) => (
              <button
                key={key}
                type="button"
                role="tab"
                id={`verify-tab-${key}`}
                aria-selected={tab === key}
                aria-controls={`verify-panel-${key}`}
                className={`verify-tab${tab === key ? ' verify-tab-active' : ''}`}
                onClick={() => setTab(key)}
              >
                {key === 'media' ? <ImageIcon size={15} aria-hidden="true" /> : <FileText size={15} aria-hidden="true" />}
                {t(`tabs.${key}`)}
              </button>
            ))}
          </div>
          <div role="tabpanel" id={`verify-panel-${tab}`} aria-labelledby={`verify-tab-${tab}`}>
            {tab === 'media' ? (
              <MediaForm caps={caps} projects={projects} defaultProjectId={prefill.projectId} onStarted={onStarted} t={t} locale={locale} />
            ) : (
              <ClaimForm
                caps={caps}
                projects={projects}
                defaultProjectId={prefill.projectId}
                initialText={prefill.claim}
                sourceUrl={prefill.sourceUrl}
                articleId={prefill.articleId}
                onStarted={onStarted}
                t={t}
                locale={locale}
              />
            )}
          </div>
        </section>
      ) : null}

      <HistoryList t={t} locale={locale} />
    </div>
  );
}
