/**
 * The study workspace's online competitor workflow (ported from
 * strata-scraper): competitor discovery, each competitor's channels
 * (accounts) with validate / reject / add, and the cultural analysis.
 *
 * Online collection is opt-in: when the study reports
 * `online.collection_enabled = false` the discovery and channel-finding
 * controls are replaced by a plain "online features are off" note, while the
 * accounts list, adding channels by hand and the cultural analysis (which
 * reads only the business profile) keep working.
 *
 * State is only ever set from promise callbacks or event handlers, never
 * synchronously inside an effect.
 */

import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AlertTriangle, Check, ExternalLink, Globe2, Plus, Radar, Search, Sparkles, Trash2, X,
} from 'lucide-react';
import {
  addAccount,
  avatarGradient,
  initials,
  deleteAccount,
  discoverCompetitorAccounts,
  getLatestDiscovery,
  getStudySchedule,
  listAccounts,
  pollDiscoveryRun,
  runCulturalAnalysis,
  saveStudySchedule,
  setAccountValidation,
  startDiscovery,
} from '../api/competitorApi.js';
import { useAuth } from '../auth/useAuth.js';
import { PLATFORMS, PLATFORM_ICONS, channelBody, channelErrorText as errorText } from '../lib/competitorChannels.js';
import { formatNumber, formatPercent } from '../lib/i18nFormat.js';
import CollectionScheduleCard from './collection/CollectionScheduleCard.jsx';

const ACTIVE = new Set(['queued', 'running']);

function DiscoveryCard({ studyId, online, canRun, hasProfile, onDone }) {
  const { t } = useTranslation('competitors');
  const [run, setRun] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    getLatestDiscovery(studyId)
      .then(({ run: latest }) => {
        if (cancelled) return;
        setRun(latest || null);
        if (latest && ACTIVE.has(latest.status)) {
          setBusy(true);
          pollDiscoveryRun(studyId, latest.id, (next) => { if (!cancelled) setRun(next); })
            .then(() => { if (!cancelled) { setBusy(false); onDone?.(); } })
            .catch((caught) => { if (!cancelled) { setBusy(false); setError(errorText(t, caught)); } });
        }
      })
      .catch(() => {});
    return () => { cancelled = true; };
    // onDone is a reload callback; re-subscribing on its identity would re-poll.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [studyId]);

  const start = async () => {
    setBusy(true);
    setError('');
    try {
      const started = await startDiscovery(studyId, { with_accounts: true });
      setRun(started.run);
      const finished = await pollDiscoveryRun(studyId, started.run_id, setRun);
      if (finished?.status === 'failed') setError(t('online.discovery.failed'));
      onDone?.();
    } catch (caught) {
      setError(errorText(t, caught));
    } finally {
      setBusy(false);
    }
  };

  const rejected = Array.isArray(run?.rejected) ? run.rejected : [];
  return (
    <section className="cs-panel" aria-labelledby="cs-discovery-title" style={{ padding: 16 }}>
      <h3 id="cs-discovery-title"><Radar size={15} /> {t('online.discovery.title')}</h3>
      <p className="muted">{t('online.discovery.hint')}</p>
      {online ? (
        <button type="button" className="btn btn-primary" onClick={start}
          disabled={!canRun || !hasProfile || busy}>
          <Search size={14} /> {busy ? t('online.discovery.running') : t('online.discovery.start')}
        </button>
      ) : null}
      {online && !hasProfile ? <p className="muted">{t('online.errors.profile_required')}</p> : null}
      {run ? (
        <p role="status">
          {t(`online.discovery.status.${run.status}`, { defaultValue: run.status })}
          {run.status === 'success' ? ` - ${t('online.discovery.found', { count: run.discovered || 0 })}` : ''}
        </p>
      ) : null}
      {rejected.length ? (
        <details>
          <summary>{t('online.discovery.rejected', { count: rejected.length })}</summary>
          <ul>
            {rejected.map((item) => (
              <li key={item.name} dir="auto">
                {item.name} - {t(`online.discovery.reasons.${item.reason_code}`, { defaultValue: item.reason || '' })}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {error ? <p className="error-text" role="alert">{error}</p> : null}
    </section>
  );
}

/** A tracked competitor's channels: find, validate/reject, add, delete. Also
 *  the Competitors page's "Sources & channels" tab; `onChanged` runs after
 *  every change so the caller can refresh its counts.
 *
 *  Tracked competitors are listed on the side with how many of their channels
 *  are confirmed and how many still need review, so the ones waiting on a
 *  decision stand out; the picked one's channels show to-review first. */
const STATUS_ORDER = { pending: 0, valid: 1, rejected: 2 };
const CHANNEL_FILTERS = ['', 'pending', 'valid', 'rejected'];

export function AccountsCard({ competitors, online, canManage, canRun, onChanged }) {
  const { t, i18n } = useTranslation('competitors');
  const locale = i18n.language;
  const tracked = useMemo(() => competitors.filter((c) => c.status === 'tracked'), [competitors]);
  const [picked, setPicked] = useState('');
  const competitorId = tracked.some((c) => String(c.id) === picked)
    ? picked : (tracked[0] ? String(tracked[0].id) : '');
  const current = tracked.find((c) => String(c.id) === competitorId) || null;
  const [accounts, setAccounts] = useState([]);
  const [loadedFor, setLoadedFor] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [finding, setFinding] = useState(false);
  const [filter, setFilter] = useState('');
  const [platform, setPlatform] = useState('x');
  const [value, setValue] = useState('');

  useEffect(() => {
    if (!competitorId) return undefined;
    let cancelled = false;
    listAccounts(competitorId)
      .then((result) => {
        if (cancelled) return;
        setAccounts(result.accounts || []);
        setLoadedFor(competitorId);
        setError('');
      })
      .catch((caught) => { if (!cancelled) { setLoadedFor(competitorId); setError(errorText(t, caught)); } });
    return () => { cancelled = true; };
  }, [competitorId, t]);

  const act = async (work) => {
    setBusy(true);
    setError('');
    try {
      await work();
      const result = await listAccounts(competitorId);
      setAccounts(result.accounts || []);
      onChanged?.();
    } catch (caught) {
      setError(errorText(t, caught));
    } finally {
      setBusy(false);
    }
  };

  const findChannels = async () => {
    setFinding(true);
    await act(() => discoverCompetitorAccounts(competitorId));
    setFinding(false);
  };

  const add = (event) => {
    event.preventDefault();
    const text = value.trim();
    if (!text) return;
    act(async () => {
      await addAccount(competitorId, { ...channelBody(platform, text), validation_status: 'valid' });
      setValue('');
    });
  };

  const pickCompetitor = (id) => {
    setPicked(id);
    setFilter('');
  };

  const shown = useMemo(() => (loadedFor === competitorId ? accounts : []), [loadedFor, competitorId, accounts]);
  const counts = useMemo(() => ({
    '': shown.length,
    pending: shown.filter((a) => a.validation_status === 'pending').length,
    valid: shown.filter((a) => a.validation_status === 'valid').length,
    rejected: shown.filter((a) => a.validation_status === 'rejected').length,
  }), [shown]);
  const visible = useMemo(
    () => shown
      .filter((a) => !filter || a.validation_status === filter)
      .sort((a, b) => (STATUS_ORDER[a.validation_status] ?? 3) - (STATUS_ORDER[b.validation_status] ?? 3)),
    [shown, filter],
  );
  const loading = Boolean(competitorId) && loadedFor !== competitorId;

  if (!tracked.length) {
    return (
      <section className="cs-panel" aria-labelledby="cs-accounts-title">
        <h2 id="cs-accounts-title" className="cs-panel-title"><Globe2 size={16} /> {t('online.accounts.title')}</h2>
        <div className="cs-empty">
          <div className="cs-empty-icon"><Globe2 size={20} /></div>
          <p>{t('online.accounts.noTracked')}</p>
        </div>
      </section>
    );
  }

  const name = (c) => c.display_name || c.name;
  const channelName = (account) => (account.handle ? `@${account.handle}` : account.url);

  return (
    <section className="cs-panel" aria-labelledby="cs-accounts-title">
      <h2 id="cs-accounts-title" className="cs-panel-title"><Globe2 size={16} /> {t('online.accounts.title')}</h2>
      <p className="cs-panel-hint">{t('online.accounts.hint')}</p>

      <div className="cs-channels-layout">
        <nav className="cs-channel-picker" aria-label={t('online.accounts.competitor')}>
          {tracked.map((c) => {
            const active = String(c.id) === competitorId;
            const pending = c.pending_account_count || 0;
            return (
              <button key={c.id} type="button" aria-current={active ? 'true' : undefined}
                className={`cs-channel-picker-item${active ? ' active' : ''}`} onClick={() => pickCompetitor(String(c.id))}>
                <span className="cs-avatar" style={{ background: avatarGradient(c.name), width: 28, height: 28, fontSize: '0.68rem' }}
                  aria-hidden="true">
                  {initials(name(c))}
                </span>
                <span className="cs-channel-picker-main">
                  <span className="cs-channel-picker-name" dir="auto">{name(c)}</span>
                  <span className="cs-channel-picker-meta">
                    {t('online.accounts.confirmedCount', {
                      valid: formatNumber(c.valid_account_count || 0, locale),
                      total: formatNumber(c.account_count || 0, locale),
                    })}
                  </span>
                </span>
                {pending ? (
                  <span className="cs-pill cs-pill-pending" title={t('online.accounts.toReview', { count: formatNumber(pending, locale) })}>
                    {formatNumber(pending, locale)}
                  </span>
                ) : null}
              </button>
            );
          })}
        </nav>

        <div className="cs-channels-pane">
          <div className="cs-channels-pane-head">
            <div className="cs-card-competitor">
              <span className="cs-avatar" style={{ background: avatarGradient(current?.name) }} aria-hidden="true">
                {initials(current ? name(current) : '')}
              </span>
              <div style={{ minWidth: 0 }}>
                <p className="cs-card-name" dir="auto">{current ? name(current) : ''}</p>
                {current?.domain ? <p className="cs-card-domain"><bdi dir="ltr">{current.domain}</bdi></p> : null}
              </div>
            </div>
            {online && canRun ? (
              <button type="button" className="cs-btn" disabled={busy} onClick={findChannels}>
                {finding ? <span className="cs-spinner" /> : <Sparkles size={15} />}
                {finding ? t('online.accounts.finding') : t('online.accounts.find')}
              </button>
            ) : null}
          </div>

          {!online ? <p className="cs-panel-hint" role="note">{t('online.accounts.findOff')}</p> : null}

          <div className="cs-view-tabs cs-channel-filters" role="tablist" aria-label={t('online.accounts.status')}>
            {CHANNEL_FILTERS.map((key) => (
              <button key={key || 'all'} type="button" role="tab" aria-selected={filter === key}
                className={`cs-view-tab${filter === key ? ' active' : ''}`} onClick={() => setFilter(key)}>
                {key ? t(`online.accounts.statuses.${key}`) : t('online.accounts.all')}
                <span className="cs-channel-filter-count">{formatNumber(counts[key], locale)}</span>
              </button>
            ))}
          </div>

          {error ? (
            <div className="cs-alert cs-alert-error" role="alert">
              <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 1 }} /> <span dir="auto">{error}</span>
            </div>
          ) : null}

          {loading ? (
            <div className="cs-skeleton" style={{ height: 120 }} />
          ) : visible.length ? (
            <div className="cs-rows" style={{ opacity: busy ? 0.6 : 1, transition: 'opacity 0.15s ease' }}>
              {visible.map((account) => {
                const Icon = PLATFORM_ICONS[account.platform] || Globe2;
                const label = channelName(account);
                return (
                  <div key={account.id} className="cs-row">
                    <span className="cs-channel-icon" aria-hidden="true"><Icon size={15} /></span>
                    <div className="cs-row-main">
                      <div className="cs-row-name">
                        {account.handle ? <bdi dir="ltr">@{account.handle}</bdi>
                          : <span>{t(`online.platforms.${account.platform}`, { defaultValue: account.platform })}</span>}
                        <span style={{ fontWeight: 400, color: 'var(--text-light)' }}>
                          {' '}· {t(`online.platforms.${account.platform}`, { defaultValue: account.platform })}
                        </span>
                      </div>
                      {account.url ? (
                        <div className="cs-row-desc">
                          <a href={account.url} target="_blank" rel="noreferrer noopener"
                            style={{ color: 'inherit', display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                            <bdi dir="ltr">{account.url}</bdi> <ExternalLink size={11} />
                          </a>
                        </div>
                      ) : null}
                    </div>
                    <div className="cs-row-side">
                      {typeof account.confidence === 'number' ? (
                        <span className="cs-pill cs-pill-signal">
                          {t('workspace.sources.confidence', { percent: formatPercent(account.confidence, locale) })}
                        </span>
                      ) : null}
                      <span className={`cs-pill cs-pill-${account.validation_status}`}>
                        {t(`online.accounts.statuses.${account.validation_status}`)}
                      </span>
                      {canManage ? (
                        <>
                          {account.validation_status !== 'valid' ? (
                            <button type="button" className="cs-btn cs-btn-sm" disabled={busy}
                              aria-label={t('online.accounts.validateAria', { channel: account.handle || account.url })}
                              onClick={() => act(() => setAccountValidation(account.id, 'valid'))}>
                              <Check size={13} /> {t('online.accounts.validate')}
                            </button>
                          ) : null}
                          {account.validation_status !== 'rejected' ? (
                            <button type="button" className="cs-btn cs-btn-sm" disabled={busy}
                              aria-label={t('online.accounts.rejectAria', { channel: account.handle || account.url })}
                              onClick={() => act(() => setAccountValidation(account.id, 'rejected'))}>
                              <X size={13} /> {t('online.accounts.reject')}
                            </button>
                          ) : null}
                          <button type="button" className="cs-btn cs-btn-sm cs-btn-ghost" disabled={busy}
                            aria-label={t('online.accounts.deleteAria', { channel: account.handle || account.url })}
                            title={t('online.accounts.deleteAria', { channel: label })}
                            style={{ color: 'var(--negative)' }}
                            onClick={() => act(() => deleteAccount(account.id))}>
                            <Trash2 size={13} />
                          </button>
                        </>
                      ) : null}
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="cs-empty">
              <div className="cs-empty-icon"><Globe2 size={20} /></div>
              <h3>{filter ? t('online.accounts.noMatch') : t('online.accounts.empty')}</h3>
              {!filter && canManage ? <p>{t('online.accounts.emptyHint')}</p> : null}
            </div>
          )}

          {canManage ? (
            <form className="cs-channel-add" onSubmit={add}>
              <span className="cs-label">{t('online.accounts.addTitle')}</span>
              <div className="cs-channel-add-row">
                <select className="cs-select" aria-label={t('online.accounts.platform')} value={platform}
                  onChange={(event) => setPlatform(event.target.value)}>
                  {PLATFORMS.map((p) => <option key={p} value={p}>{t(`online.platforms.${p}`)}</option>)}
                </select>
                <input className="cs-input" aria-label={t('online.accounts.urlOrHandle')}
                  placeholder={t('online.accounts.urlOrHandle')}
                  value={value} onChange={(event) => setValue(event.target.value)} dir="ltr" />
                <button type="submit" className="cs-btn cs-btn-primary" disabled={busy || !value.trim()}>
                  <Plus size={15} /> {t('online.accounts.add')}
                </button>
              </div>
            </form>
          ) : null}
        </div>
      </div>
    </section>
  );
}

function CulturalCard({ studyId, initial, canRun }) {
  const { t } = useTranslation('competitors');
  const [analysis, setAnalysis] = useState(initial || null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const generate = async () => {
    setBusy(true);
    setError('');
    try {
      const result = await runCulturalAnalysis(studyId);
      setAnalysis(result.cultural_analysis);
    } catch (caught) {
      setError(errorText(t, caught));
    } finally {
      setBusy(false);
    }
  };

  const lists = ['success_factors', 'benefits', 'challenges', 'insights'];
  return (
    <section className="cs-panel" aria-labelledby="cs-cultural-title" style={{ padding: 16 }}>
      <h3 id="cs-cultural-title"><Sparkles size={15} /> {t('online.cultural.title')}</h3>
      <p className="muted">{t('online.cultural.hint')}</p>
      {analysis?.summary ? <p dir="auto">{analysis.summary}</p> : <p className="muted">{t('online.cultural.empty')}</p>}
      {lists.map((key) => (Array.isArray(analysis?.[key]) && analysis[key].length ? (
        <div key={key}>
          <h4>{t(`online.cultural.${key}`)}</h4>
          <ul>{analysis[key].map((item) => <li key={item} dir="auto">{item}</li>)}</ul>
        </div>
      ) : null))}
      {canRun ? (
        <button type="button" className="btn" onClick={generate} disabled={busy}>
          <Sparkles size={14} /> {busy ? t('online.cultural.running') : (analysis?.summary
            ? t('online.cultural.regenerate') : t('online.cultural.generate'))}
        </button>
      ) : null}
      {error ? <p className="error-text" role="alert">{error}</p> : null}
    </section>
  );
}

// The study's collection schedule: the same settings and card as a
// project's Collection page, through the competitor routes.
const loadStudySchedule = (id) => getStudySchedule(id).then((p) => p.schedule);
const storeStudySchedule = (id, body) => saveStudySchedule(id, body).then((p) => p.schedule);

/** `online` is GET /studies/{id}'s `online` block ({collection_enabled, ...}). */
export default function CompetitorOnlinePanel({ studyId, online: onlineStatus, profile, culturalAnalysis,
  competitors, onCompetitorsChanged }) {
  const { t } = useTranslation('competitors');
  const { hasPermission } = useAuth();
  const online = Boolean(onlineStatus?.collection_enabled);
  const canManage = hasPermission('competitors.manage');
  const canRun = hasPermission('competitors.analyze');

  return (
    <div className="cs-online" style={{ display: 'grid', gap: 14, marginBottom: 20 }}>
      {!online ? (
        <p className="cs-panel muted" role="note" style={{ padding: 12 }}>{t('online.offNotice')}</p>
      ) : null}
      <DiscoveryCard studyId={studyId} online={online} canRun={canRun} hasProfile={Boolean(profile?.name)}
        onDone={onCompetitorsChanged} />
      <AccountsCard competitors={competitors || []} online={online} canManage={canManage} canRun={canRun} />
      <CulturalCard key={studyId} studyId={studyId} initial={culturalAnalysis} canRun={canRun} />
      <CollectionScheduleCard
        projectId={studyId}
        canEdit={canManage}
        load={loadStudySchedule}
        save={storeStudySchedule}
        note={online ? null : t('online.scheduleOffNote')}
      />
    </div>
  );
}
