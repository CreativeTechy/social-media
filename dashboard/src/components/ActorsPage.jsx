import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Bar, BarChart, CartesianGrid, Tooltip } from 'recharts';
import {
  AlertTriangle, ArrowLeft, BookCheck, ChevronDown, ChevronLeft, ChevronRight, Loader2, Merge, Search, Split, Undo2,
  UsersRound,
} from 'lucide-react';
import { useAuth } from '../auth/useAuth.js';
import {
  listProjectActors, mergeActor, restoreActorVariant, splitActorVariant, unmergeActor,
} from '../api/actorsApi.js';
import { XAxis, YAxis } from './ChartAxes.jsx';
import ResponsiveChartContainer from './ResponsiveChartContainer.jsx';
import { useActorNames } from '../lib/actorLabels.js';
import { getPageNumbers } from '../lib/articleHelpers.jsx';
import { useDirectionalMargin } from '../lib/chartDirection.js';
import { formatNumber } from '../lib/i18nFormat.js';
import '../styles/IntelligenceDashboard.css';
import '../styles/Articles.css';

const CHART_TOP_N = 12;
// Actors listed per page. The whole list still loads at once - the chart's
// top actors and the merge picker need every actor in the project - so the
// pages and the search are both client-side.
export const ACTORS_PAGE_SIZE = 25;
const EMPTY_LIST = [];
const CHART_MARGIN = { top: 4, right: 24, bottom: 4, left: 8 };

const smallButton = { padding: '4px 8px', fontSize: '0.72rem', flexShrink: 0 };

// A project's actors after resolution against the backend's actor registry
// (services/actors/): "Hezbollah", "Hizbullah" and "حزب الله" are one row,
// counted once per article. Each row lists the spellings it was found under,
// which is where an operator merges two actors the registry doesn't connect,
// splits a spelling off one it connected wrongly, or undoes either. Overrides
// are global - the same spelling is the same actor in every project - so the
// page says so where a correction is made. A global page with a project
// picker, like Sources.
export default function ActorsPage({ projectId = null, projects = [] }) {
  const { t, i18n } = useTranslation(['actors', 'articles', 'common']);
  const locale = i18n.language;
  const [searchParams, setSearchParams] = useSearchParams();
  const [pickedProjectId, setSelectedProjectId] = useState(() => (
    searchParams.get('project_id') || (projectId != null ? String(projectId?.id ?? projectId) : '')
  ));
  // Falls back to the first project for whoever opens this from the sidebar
  // with nothing selected yet.
  const selectedProjectId = pickedProjectId || (projects[0] ? String(projects[0].id) : '');
  const project = useMemo(
    () => projects.find((item) => String(item.id) === String(selectedProjectId)) || null,
    [projects, selectedProjectId],
  );

  // Keep the pick in the URL's `project_id`, like the other section pages:
  // App.jsx carries it from there into the app-wide selection, so the next
  // section opened from the sidebar shows the same project.
  const urlProjectId = searchParams.get('project_id') || '';
  useEffect(() => {
    if (!selectedProjectId || selectedProjectId === urlProjectId) return;
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.set('project_id', selectedProjectId);
      return next;
    }, { replace: true });
  }, [selectedProjectId, urlProjectId, setSearchParams]);

  const [reloadToken, setReloadToken] = useState(0);
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(1);
  const listTopRef = useRef(null);
  const [expandedKey, setExpandedKey] = useState(null);
  const [mergeSource, setMergeSource] = useState(null);
  const [mergeTarget, setMergeTarget] = useState('');
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState('');

  const { hasPermission } = useAuth();
  const canEdit = hasPermission('projects.update');

  // State is only set from the request's callbacks; "loading" is a result
  // that doesn't match the current request yet. A reload after a correction
  // keeps showing the project's list until the new one arrives.
  const requestKey = selectedProjectId ? `${selectedProjectId}|${reloadToken}` : '';
  const [result, setResult] = useState({ key: '', projectId: '', actors: [], registry: [], error: '' });
  useEffect(() => {
    if (!requestKey) return undefined;
    const controller = new AbortController();
    const requestedProjectId = selectedProjectId;
    listProjectActors(requestedProjectId, controller.signal)
      .then((payload) => setResult({
        key: requestKey,
        projectId: requestedProjectId,
        actors: Array.isArray(payload?.actors) ? payload.actors : [],
        registry: Array.isArray(payload?.registry) ? payload.registry : [],
        error: '',
      }))
      .catch((err) => {
        if (err?.name === 'AbortError') return;
        setResult({
          key: requestKey, projectId: requestedProjectId, actors: [], registry: [],
          error: err?.message || t('actors:empty.loadError'),
        });
      });
    return () => controller.abort();
  }, [requestKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const current = result.projectId === selectedProjectId ? result : null;
  const loading = Boolean(requestKey) && result.key !== requestKey;
  const actors = current?.actors || EMPTY_LIST;
  const registry = current?.registry || EMPTY_LIST;
  const error = current?.error || '';
  const nameFor = useActorNames([...actors, ...registry], { projectId: selectedProjectId || undefined });

  const visible = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    if (!needle) return actors;
    return actors.filter((actor) => [nameFor(actor), actor.label, ...actor.variants.flatMap((v) => v.spellings)]
      .some((text) => String(text || '').toLocaleLowerCase().includes(needle)));
  }, [actors, query, nameFor]);

  // A correction can shrink the list under the page being shown, so the page
  // is clamped rather than trusted.
  const totalPages = Math.max(1, Math.ceil(visible.length / ACTORS_PAGE_SIZE));
  const currentPage = Math.min(page, totalPages);
  const pageStart = (currentPage - 1) * ACTORS_PAGE_SIZE;
  const pageActors = visible.slice(pageStart, pageStart + ACTORS_PAGE_SIZE);
  const pageNumbers = useMemo(() => getPageNumbers(currentPage, totalPages), [currentPage, totalPages]);
  const goToPage = (next) => {
    setPage(Math.min(Math.max(1, next), totalPages));
    listTopRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
  };

  const chartRows = useMemo(
    () => actors.slice(0, CHART_TOP_N).map((actor) => ({ key: actor.actor_key, name: nameFor(actor), count: actor.article_count })),
    [actors, nameFor],
  );
  const chartMargin = useDirectionalMargin(CHART_MARGIN);

  const run = useCallback(async (action) => {
    setBusy(true);
    setActionError('');
    try {
      await action();
      setMergeSource(null);
      setReloadToken((token) => token + 1);
    } catch (err) {
      setActionError(err?.message || t('actors:edit.genericError'));
    } finally {
      setBusy(false);
    }
  }, [t]);

  // Merge targets: the project's other actors, then registry actors it
  // hasn't seen yet.
  const mergeTargets = useMemo(() => {
    if (!mergeSource) return { project: [], registry: [] };
    const inProject = new Set(actors.map((actor) => actor.actor_key));
    return {
      project: actors.filter((actor) => actor.actor_key !== mergeSource.actor_key),
      registry: registry.filter((actor) => !inProject.has(actor.actor_key)),
    };
  }, [actors, registry, mergeSource]);

  const typeLabel = (type) => t(`articles:news.actorTypes.${type}`, { defaultValue: type });

  return (
    <div className="admin-page-shell articles-page-shell">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker"><UsersRound size={14} /> {t('actors:page.kicker')}</div>
          <h1 className="admin-page-title">{t('actors:page.title')}</h1>
          <p className="admin-page-subtitle">
            {project ? <span dir="auto">{project.display_name || project.name}</span> : null}
            {project ? ' — ' : ''}
            {t('actors:page.subtitle')}
          </p>
        </div>
        <div className="admin-page-toolbar">
          <Link to="/dashboard" className="btn-secondary" style={{ textDecoration: 'none' }}>
            <ArrowLeft size={16} className="rtl-mirror" /> {t('actors:page.backToDashboard')}
          </Link>
        </div>
      </div>

      <div className="glass-card" style={{ marginBottom: 18, display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <label htmlFor="actors-project-select" style={{ fontSize: '0.82rem', fontWeight: 600, color: 'var(--text-light)' }}>
          {t('actors:toolbar.projectLabel')}
        </label>
        <select
          id="actors-project-select"
          value={selectedProjectId}
          onChange={(event) => { setSelectedProjectId(event.target.value); setExpandedKey(null); setMergeSource(null); setPage(1); }}
          className="filter-select"
          style={{ maxWidth: 320 }}
        >
          {projects.length === 0 && <option value="">{t('actors:toolbar.noProjectsYet')}</option>}
          {projects.map((item) => (
            <option key={item.id} value={item.id} dir="auto">{item.display_name || item.name}</option>
          ))}
        </select>
        <label style={{ display: 'flex', alignItems: 'center', gap: 6, marginInlineStart: 'auto' }}>
          <Search size={14} style={{ opacity: 0.6 }} />
          <input
            type="search"
            value={query}
            onChange={(event) => { setQuery(event.target.value); setPage(1); }}
            placeholder={t('actors:toolbar.searchPlaceholder')}
            aria-label={t('actors:toolbar.searchPlaceholder')}
            className="filter-select"
          />
        </label>
      </div>

      {!selectedProjectId ? (
        <div className="glass-card admin-empty-state">
          <div className="admin-empty-state-icon"><UsersRound size={18} /></div>
          <strong>{t('actors:empty.pickProjectTitle')}</strong>
        </div>
      ) : loading && !actors.length ? (
        <div className="glass-card run-detail-fallback"><Loader2 size={14} className="spin" /> {t('actors:empty.loading')}</div>
      ) : error ? (
        <div className="glass-card admin-empty-state">
          <div className="admin-empty-state-icon"><AlertTriangle size={18} /></div>
          <strong>{t('actors:empty.loadErrorTitle')}</strong>
          <span dir="auto">{error}</span>
        </div>
      ) : actors.length === 0 ? (
        <div className="glass-card admin-empty-state">
          <div className="admin-empty-state-icon"><UsersRound size={18} /></div>
          <strong>{t('actors:empty.noActorsTitle')}</strong>
          <span>{t('actors:empty.noActorsBody')}</span>
        </div>
      ) : (
        <>
          <section className="glass-card" style={{ marginBottom: 18 }} aria-labelledby="actors-chart-heading">
            <h3 id="actors-chart-heading" style={{ margin: '0 0 4px' }}>{t('actors:chart.title')}</h3>
            <p style={{ margin: '0 0 10px', fontSize: '0.8rem', color: 'var(--text-light)' }}>{t('actors:chart.subtitle')}</p>
            <ResponsiveChartContainer width="100%" height={Math.max(160, chartRows.length * 30 + 30)}>
              <BarChart data={chartRows} layout="vertical" margin={chartMargin}>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(15,23,42,.09)" horizontal={false} />
                <XAxis type="number" allowDecimals={false} tickFormatter={(value) => formatNumber(value, locale)} />
                <YAxis type="category" dataKey="name" width={180} interval={0} tick={{ fontSize: 12 }} />
                <Tooltip formatter={(value) => [t('actors:row.articleCount', { count: value, formatted: formatNumber(value, locale) }), '']} />
                <Bar dataKey="count" fill="var(--secondary-color)" radius={[0, 4, 4, 0]} />
              </BarChart>
            </ResponsiveChartContainer>
          </section>

          <p ref={listTopRef} style={{ margin: '0 0 12px', fontSize: '0.82rem', color: 'var(--text-light)', scrollMarginTop: 16 }}>
            {totalPages > 1
              ? t('actors:summary.range', {
                count: visible.length,
                first: formatNumber(pageStart + 1, locale),
                last: formatNumber(pageStart + pageActors.length, locale),
                formatted: formatNumber(visible.length, locale),
              })
              : t('actors:summary.count', { count: visible.length, formatted: formatNumber(visible.length, locale) })}
          </p>
          {actionError ? <p role="alert" style={{ color: 'var(--negative)', fontSize: '0.82rem' }} dir="auto">{actionError}</p> : null}

          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            {pageActors.map((actor) => {
              const isExpanded = expandedKey === actor.actor_key;
              const shown = nameFor(actor);
              return (
                <div key={actor.actor_key} className="glass-card" style={{ padding: 0, overflow: 'hidden' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '14px 16px' }}>
                    <button
                      type="button"
                      onClick={() => setExpandedKey(isExpanded ? null : actor.actor_key)}
                      aria-expanded={isExpanded}
                      style={{ display: 'flex', alignItems: 'center', gap: 12, flex: 1, minWidth: 0, background: 'none', border: 'none', cursor: 'pointer', textAlign: 'start', padding: 0 }}
                    >
                      <div style={{ minWidth: 0, flex: 1 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                          <strong className="project-detail-break-text" dir="auto">{shown}</strong>
                          <span className="panel-chip muted" style={{ textTransform: 'none', letterSpacing: 0 }}>{typeLabel(actor.type)}</span>
                          {actor.in_registry ? (
                            <span className="panel-chip success" style={{ textTransform: 'none', letterSpacing: 0 }} title={t('actors:row.inRegistryHint')}>
                              <BookCheck size={12} /> {t('actors:row.inRegistry')}
                            </span>
                          ) : (
                            <span className="panel-chip warning" style={{ textTransform: 'none', letterSpacing: 0 }} title={t('actors:row.unknownHint')}>
                              {t('actors:row.unknown')}
                            </span>
                          )}
                        </div>
                        <div style={{ fontSize: '0.78rem', color: 'var(--text-light)', marginTop: 2 }}>
                          {t('actors:row.articleCount', { count: actor.article_count, formatted: formatNumber(actor.article_count, locale) })}
                          {' · '}
                          {t('actors:row.spellingCount', { count: actor.variants.length })}
                        </div>
                      </div>
                      <ChevronDown size={16} style={{ flexShrink: 0, transform: isExpanded ? 'rotate(180deg)' : 'none', transition: 'transform 0.15s' }} />
                    </button>
                    {canEdit ? (
                      <button
                        type="button"
                        className="btn-secondary"
                        style={smallButton}
                        onClick={() => {
                          setMergeSource(mergeSource?.actor_key === actor.actor_key ? null : actor);
                          setMergeTarget('');
                          setActionError('');
                        }}
                      >
                        <Merge size={12} /> {t('actors:edit.mergeInto')}
                      </button>
                    ) : null}
                  </div>

                  {mergeSource?.actor_key === actor.actor_key ? (
                    <div style={{ padding: '0 16px 14px', display: 'flex', flexDirection: 'column', gap: 8 }}>
                      <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: '0.78rem', fontWeight: 600, color: 'var(--text-light)' }}>
                        {t('actors:edit.mergeTargetLabel', { name: shown })}
                        <select value={mergeTarget} onChange={(event) => setMergeTarget(event.target.value)} className="filter-select">
                          <option value="">{t('actors:edit.chooseTarget')}</option>
                          <optgroup label={t('actors:edit.projectActors')}>
                            {mergeTargets.project.map((target) => (
                              <option key={target.actor_key} value={target.actor_key} dir="auto">{nameFor(target)}</option>
                            ))}
                          </optgroup>
                          {mergeTargets.registry.length ? (
                            <optgroup label={t('actors:edit.registryActors')}>
                              {mergeTargets.registry.map((target) => (
                                <option key={target.actor_key} value={target.actor_key} dir="auto">{nameFor(target)}</option>
                              ))}
                            </optgroup>
                          ) : null}
                        </select>
                      </label>
                      <span style={{ fontSize: '0.76rem', color: 'var(--text-light)' }}>{t('actors:edit.globalNote')}</span>
                      <div style={{ display: 'flex', gap: 8 }}>
                        <button
                          type="button"
                          className="btn-primary"
                          disabled={busy || !mergeTarget}
                          onClick={() => run(() => mergeActor(selectedProjectId, actor.actor_key, mergeTarget))}
                        >
                          {busy ? t('common:status.saving') : t('actors:edit.merge')}
                        </button>
                        <button type="button" className="btn-secondary" onClick={() => setMergeSource(null)} disabled={busy}>
                          {t('common:actions.cancel')}
                        </button>
                      </div>
                    </div>
                  ) : null}

                  {isExpanded ? (
                    <div style={{ padding: '0 16px 14px', display: 'flex', flexDirection: 'column', gap: 8 }}>
                      {actor.merged_from.map((source) => (
                        <div key={source.actor_key} style={variantRowStyle}>
                          <span dir="auto">{t('actors:variant.mergedFrom', { name: source.label })}</span>
                          {canEdit ? (
                            <button type="button" className="btn-secondary" style={smallButton} disabled={busy}
                              onClick={() => run(() => unmergeActor(selectedProjectId, source.actor_key))}>
                              <Undo2 size={12} /> {t('actors:edit.unmerge')}
                            </button>
                          ) : null}
                        </div>
                      ))}
                      {actor.variants.map((variant) => (
                        <div key={variant.name} style={variantRowStyle}>
                          <span style={{ minWidth: 0 }}>
                            <span className="project-detail-break-text" dir="auto">{variant.spellings.join(' · ')}</span>
                            <span style={{ display: 'block', fontSize: '0.74rem', color: 'var(--text-light)' }}>
                              {t('actors:row.articleCount', { count: variant.article_count, formatted: formatNumber(variant.article_count, locale) })}
                              {' · '}
                              {t(`actors:match.${variant.merged_from ? 'merged' : variant.match}`, { defaultValue: variant.match })}
                            </span>
                          </span>
                          {canEdit ? (
                            <span style={{ display: 'flex', gap: 6, flexShrink: 0 }}>
                              {variant.can_split ? (
                                <button type="button" className="btn-secondary" style={smallButton} disabled={busy}
                                  title={t('actors:edit.splitHint')}
                                  onClick={() => run(() => splitActorVariant(selectedProjectId, variant.name))}>
                                  <Split size={12} /> {t('actors:edit.split')}
                                </button>
                              ) : null}
                              {variant.overridden ? (
                                <button type="button" className="btn-secondary" style={smallButton} disabled={busy}
                                  title={t('actors:edit.restoreHint')}
                                  onClick={() => run(() => restoreActorVariant(selectedProjectId, variant.name))}>
                                  <Undo2 size={12} /> {t('actors:edit.restore')}
                                </button>
                              ) : null}
                            </span>
                          ) : null}
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>

          {totalPages > 1 ? (
            <nav className="articles-pagination" aria-label={t('actors:pagination.ariaLabel')}>
              <button type="button" className="btn-secondary" onClick={() => goToPage(currentPage - 1)} disabled={currentPage === 1}>
                <ChevronLeft size={16} className="rtl-mirror" /> {t('common:actions.previous')}
              </button>
              {pageNumbers.map((number, index) => (number === '...' ? (
                <span key={`ellipsis-${index}`} className="articles-page-ellipsis">&hellip;</span>
              ) : (
                <button
                  key={number}
                  type="button"
                  className={`articles-page-btn ${number === currentPage ? 'active' : ''}`}
                  onClick={() => goToPage(number)}
                  aria-current={number === currentPage ? 'page' : undefined}
                >
                  {formatNumber(number, locale)}
                </button>
              )))}
              <button type="button" className="btn-secondary" onClick={() => goToPage(currentPage + 1)} disabled={currentPage === totalPages}>
                {t('common:actions.next')} <ChevronRight size={16} className="rtl-mirror" />
              </button>
            </nav>
          ) : null}
        </>
      )}
    </div>
  );
}

const variantRowStyle = {
  display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10,
  padding: '8px 10px', borderRadius: 8, background: 'rgb(var(--ink-rgb) / 0.02)', fontSize: '0.82rem',
};
