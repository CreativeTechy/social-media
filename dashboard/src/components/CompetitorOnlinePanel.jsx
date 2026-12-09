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
import { Check, Globe2, Plus, Radar, Search, Sparkles, Trash2, X } from 'lucide-react';
import {
  addAccount,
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
import CollectionScheduleCard from './collection/CollectionScheduleCard.jsx';

const PLATFORMS = ['website', 'news', 'blog', 'x', 'linkedin', 'facebook', 'instagram', 'threads', 'youtube',
  'reddit', 'telegram', 'hashtag', 'keyword'];
const ACTIVE = new Set(['queued', 'running']);

function errorText(t, error) {
  const code = typeof error?.detail === 'string' ? error.detail : '';
  if (code === 'collection_disabled') return t('online.errors.collection_disabled');
  const known = ['profile_required', 'target_countries_required', 'cultural_analysis_failed', 'website_required',
    'account_url_invalid', 'account_platform_invalid'];
  const base = code.split(':')[0];
  if (known.includes(base)) return t(`online.errors.${base}`);
  if (error?.status === 403) return t('online.errors.forbidden');
  return error?.message || t('online.errors.generic');
}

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

function AccountsCard({ competitors, online, canManage, canRun }) {
  const { t } = useTranslation('competitors');
  const tracked = useMemo(() => competitors.filter((c) => c.status === 'tracked'), [competitors]);
  const [picked, setPicked] = useState('');
  const competitorId = picked || (tracked[0] ? String(tracked[0].id) : '');
  const [accounts, setAccounts] = useState([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [platform, setPlatform] = useState('x');
  const [value, setValue] = useState('');

  useEffect(() => {
    if (!competitorId) return undefined;
    let cancelled = false;
    listAccounts(competitorId)
      .then((result) => { if (!cancelled) { setAccounts(result.accounts || []); setError(''); } })
      .catch((caught) => { if (!cancelled) setError(errorText(t, caught)); });
    return () => { cancelled = true; };
  }, [competitorId, t]);

  const act = async (work) => {
    setBusy(true);
    setError('');
    try {
      await work();
      const result = await listAccounts(competitorId);
      setAccounts(result.accounts || []);
    } catch (caught) {
      setError(errorText(t, caught));
    } finally {
      setBusy(false);
    }
  };

  const add = (event) => {
    event.preventDefault();
    const text = value.trim();
    if (!text) return;
    const isUrl = /^https?:\/\//i.test(text) || (platform === 'website' || platform === 'news' || platform === 'blog');
    act(async () => {
      await addAccount(competitorId, {
        platform, validation_status: 'valid', ...(isUrl ? { url: text } : { handle: text.replace(/^@/, '') }),
      });
      setValue('');
    });
  };

  if (!tracked.length) {
    return (
      <section className="cs-panel" style={{ padding: 16 }}>
        <h3><Globe2 size={15} /> {t('online.accounts.title')}</h3>
        <p className="muted">{t('online.accounts.noTracked')}</p>
      </section>
    );
  }

  return (
    <section className="cs-panel" aria-labelledby="cs-accounts-title" style={{ padding: 16 }}>
      <h3 id="cs-accounts-title"><Globe2 size={15} /> {t('online.accounts.title')}</h3>
      <p className="muted">{t('online.accounts.hint')}</p>
      <label>
        {t('online.accounts.competitor')}{' '}
        <select value={competitorId} onChange={(event) => setPicked(event.target.value)}>
          {tracked.map((c) => <option key={c.id} value={c.id}>{c.display_name || c.name}</option>)}
        </select>
      </label>
      {online && canRun ? (
        <button type="button" className="btn" disabled={busy}
          onClick={() => act(() => discoverCompetitorAccounts(competitorId))}>
          <Search size={14} /> {t('online.accounts.find')}
        </button>
      ) : null}
      {accounts.length ? (
        <table className="cs-accounts-table">
          <thead>
            <tr>
              <th>{t('online.accounts.platform')}</th>
              <th>{t('online.accounts.channel')}</th>
              <th>{t('online.accounts.status')}</th>
              {canManage ? <th><span className="sr-only">{t('online.accounts.actions')}</span></th> : null}
            </tr>
          </thead>
          <tbody>
            {accounts.map((account) => (
              <tr key={account.id}>
                <td>{t(`online.platforms.${account.platform}`, { defaultValue: account.platform })}</td>
                <td dir="ltr">
                  {account.url ? <a href={account.url} target="_blank" rel="noreferrer noopener">{account.handle || account.url}</a>
                    : account.handle}
                </td>
                <td>{t(`online.accounts.statuses.${account.validation_status}`)}</td>
                {canManage ? (
                  <td>
                    {account.validation_status !== 'valid' ? (
                      <button type="button" className="btn btn-sm" disabled={busy}
                        aria-label={t('online.accounts.validateAria', { channel: account.handle || account.url })}
                        onClick={() => act(() => setAccountValidation(account.id, 'valid'))}>
                        <Check size={13} /> {t('online.accounts.validate')}
                      </button>
                    ) : null}
                    {account.validation_status !== 'rejected' ? (
                      <button type="button" className="btn btn-sm" disabled={busy}
                        aria-label={t('online.accounts.rejectAria', { channel: account.handle || account.url })}
                        onClick={() => act(() => setAccountValidation(account.id, 'rejected'))}>
                        <X size={13} /> {t('online.accounts.reject')}
                      </button>
                    ) : null}
                    <button type="button" className="btn btn-sm" disabled={busy}
                      aria-label={t('online.accounts.deleteAria', { channel: account.handle || account.url })}
                      onClick={() => act(() => deleteAccount(account.id))}>
                      <Trash2 size={13} />
                    </button>
                  </td>
                ) : null}
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p className="muted">{t('online.accounts.empty')}</p>}
      {canManage ? (
        <form onSubmit={add} style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 10 }}>
          <select aria-label={t('online.accounts.platform')} value={platform}
            onChange={(event) => setPlatform(event.target.value)}>
            {PLATFORMS.map((p) => <option key={p} value={p}>{t(`online.platforms.${p}`)}</option>)}
          </select>
          <input aria-label={t('online.accounts.urlOrHandle')} placeholder={t('online.accounts.urlOrHandle')}
            value={value} onChange={(event) => setValue(event.target.value)} dir="ltr" />
          <button type="submit" className="btn" disabled={busy || !value.trim()}>
            <Plus size={14} /> {t('online.accounts.add')}
          </button>
        </form>
      ) : null}
      {error ? <p className="error-text" role="alert">{error}</p> : null}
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
