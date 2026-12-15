/**
 * Competitors (`/competitors/:studyId/manage`) - every competitor of a study,
 * each with its sources (channels), on one page. At the top: import a
 * competitors list and discover competitors with AI (as on strata-scraper's
 * competitors list). Per competitor: track/untrack, edit (name, website,
 * country, other names, description), delete, and its sources - validate or
 * reject a suggested one, edit, delete, add one by hand, or find them with AI.
 *
 * Discovery and finding channels need online collection (and discovery a
 * saved business profile); the page says which is missing. Every change
 * reloads the list, so counts and sources always come from the server.
 */

import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useParams } from 'react-router-dom';
import {
  AlertTriangle, Check, ChevronRight, ExternalLink, FileText, Globe2, Languages, Layers, Pencil, Plus, Radar,
  Sparkles, Trash2, Upload, X,
} from 'lucide-react';
import {
  SIZE_TIER_LABELS, addAccount, avatarGradient, deleteAccount, deleteCompetitor, discoverCompetitorAccounts,
  getStudy, importCompetitors, initials, listCompetitors, pollDiscoveryRun, setAccountValidation,
  setCompetitorStatus, startDiscovery, updateAccount, updateCompetitor,
} from '../api/competitorApi.js';
import { countryLabel, localizedCountries } from '../constants/countries.js';
import {
  DEFAULT_LOCALE, LOCALE_NATIVE_NAMES, SUPPORTED_LOCALES, isRtlLocale, isSupportedLocale,
} from '../i18n/locales.js';
import { useAuth } from '../auth/useAuth.js';
import {
  PLATFORMS, PLATFORM_ICONS, channelBody, channelErrorText, channelInputValue,
} from '../lib/competitorChannels.js';
import { formatPercent } from '../lib/i18nFormat.js';
import ConfirmModal from './ConfirmModal.jsx';
import { DiscoveryLog } from './CompetitorOnboarding.jsx';
import '../styles/Competitors.css';

// Discovery's coded failures (error.detail) worded through the online panel's
// strings; anything else keeps the request's own message.
const DISCOVERY_ERROR_CODES = ['collection_disabled', 'profile_required'];

function discoveryErrorText(t, error) {
  const code = typeof error?.detail === 'string' ? error.detail.split(':')[0] : '';
  if (DISCOVERY_ERROR_CODES.includes(code)) return t(`online.errors.${code}`);
  if (error?.status === 403) return t('online.errors.forbidden');
  return error?.message || t('competitorsPage.discovery.failed');
}

function sizeTierLabel(t, tier) {
  return t(`labels.sizeTier.${tier}`, { defaultValue: SIZE_TIER_LABELS[tier] || tier });
}

function platformLabel(t, platform) {
  return t(`online.platforms.${platform}`, { defaultValue: platform });
}

// A competitor's sources, the ones waiting on a decision first.
const STATUS_ORDER = { pending: 0, valid: 1, rejected: 2 };

function sortedChannels(accounts) {
  return [...(accounts || [])].sort(
    (a, b) => (STATUS_ORDER[a.validation_status] ?? 3) - (STATUS_ORDER[b.validation_status] ?? 3),
  );
}

/** Edits a competitor's name, website, country, other names and description.
 *  `onSave` gets only the changed fields and throws on failure. */
function CompetitorEditForm({ competitor, onSave, onCancel }) {
  const { t } = useTranslation(['competitors', 'common']);
  const initial = {
    name: competitor.name || '',
    website: competitor.website || '',
    country: competitor.country || '',
    aliases: (Array.isArray(competitor.aliases) ? competitor.aliases : []).join(', '),
    description: competitor.description || '',
  };
  const [values, setValues] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const set = (field) => (event) => setValues((current) => ({ ...current, [field]: event.target.value }));
  const idFor = (field) => `cs-competitor-${competitor.id}-${field}`;

  const submit = async (event) => {
    event.preventDefault();
    if (!values.name.trim()) {
      setError(t('online.errors.competitor_name_required'));
      return;
    }
    const changes = {};
    for (const field of ['name', 'website', 'country', 'description']) {
      if (values[field].trim() !== initial[field].trim()) changes[field] = values[field].trim();
    }
    if (values.aliases !== initial.aliases) {
      changes.aliases = values.aliases.split(',').map((item) => item.trim()).filter(Boolean);
    }
    if (!Object.keys(changes).length) {
      onCancel();
      return;
    }
    setBusy(true);
    setError('');
    try {
      await onSave(changes);
    } catch (caught) {
      setError(channelErrorText(t, caught));
      setBusy(false);
    }
  };

  return (
    <form className="cs-competitor-edit" onSubmit={submit} aria-label={t('competitorsPage.edit.formLabel')}>
      <div className="cs-competitor-edit-grid">
        <div className="cs-field">
          <label className="cs-label" htmlFor={idFor('name')}>{t('competitorsPage.edit.name')}</label>
          <input id={idFor('name')} className="cs-input" value={values.name} onChange={set('name')} dir="auto" required />
        </div>
        <div className="cs-field">
          <label className="cs-label" htmlFor={idFor('website')}>{t('competitorsPage.edit.website')}</label>
          <input id={idFor('website')} className="cs-input" value={values.website} onChange={set('website')}
            placeholder="https://example.com" dir="ltr" />
        </div>
        <div className="cs-field">
          <label className="cs-label" htmlFor={idFor('country')}>{t('competitorsPage.edit.country')}</label>
          <select id={idFor('country')} className="cs-select" value={values.country} onChange={set('country')}>
            <option value="">{t('competitorsPage.edit.noCountry')}</option>
            {localizedCountries().map((country) => (
              <option key={country.code} value={country.code}>{country.name}</option>
            ))}
          </select>
        </div>
        <div className="cs-field">
          <label className="cs-label" htmlFor={idFor('aliases')}>{t('competitorsPage.aliasEditor.label')}</label>
          <input id={idFor('aliases')} className="cs-input" value={values.aliases} onChange={set('aliases')}
            placeholder={t('competitorsPage.aliasEditor.placeholder')} dir="auto" />
          <small className="cs-row-desc">{t('competitorsPage.aliasEditor.hint')}</small>
        </div>
      </div>
      <div className="cs-field">
        <label className="cs-label" htmlFor={idFor('description')}>{t('competitorsPage.edit.description')}</label>
        <textarea id={idFor('description')} className="cs-input" rows={2} value={values.description}
          onChange={set('description')} dir="auto" />
      </div>
      {error ? <p className="error-text" role="alert">{error}</p> : null}
      <div className="cs-competitor-edit-actions">
        <button type="button" className="cs-btn cs-btn-sm" onClick={onCancel} disabled={busy}>
          {t('common:actions.cancel')}
        </button>
        <button type="submit" className="cs-btn cs-btn-sm cs-btn-primary" disabled={busy}>
          {busy ? <span className="cs-spinner" /> : <Check size={13} />} {t('common:actions.save')}
        </button>
      </div>
    </form>
  );
}

/** Platform + "link or handle", for adding a source or editing one. */
function ChannelForm({ initialPlatform = 'x', initialValue = '', submitLabel, submitIcon: SubmitIcon, onSubmit,
  onCancel, busy, idPrefix }) {
  const { t } = useTranslation(['competitors', 'common']);
  const [platform, setPlatform] = useState(initialPlatform);
  const [value, setValue] = useState(initialValue);

  const submit = async (event) => {
    event.preventDefault();
    if (!value.trim()) return;
    const saved = await onSubmit(channelBody(platform, value));
    if (saved && !onCancel) setValue('');
  };

  return (
    <form className="cs-channel-add-row" onSubmit={submit}>
      <select id={`${idPrefix}-platform`} className="cs-select" aria-label={t('online.accounts.platform')}
        value={platform} onChange={(event) => setPlatform(event.target.value)}>
        {PLATFORMS.map((p) => <option key={p} value={p}>{platformLabel(t, p)}</option>)}
      </select>
      <input id={`${idPrefix}-value`} className="cs-input" aria-label={t('online.accounts.urlOrHandle')}
        placeholder={t('online.accounts.urlOrHandle')} value={value}
        onChange={(event) => setValue(event.target.value)} dir="ltr" />
      <button type="submit" className="cs-btn cs-btn-sm cs-btn-primary" disabled={busy || !value.trim()}>
        <SubmitIcon size={13} /> {submitLabel}
      </button>
      {onCancel ? (
        <button type="button" className="cs-btn cs-btn-sm" onClick={onCancel} disabled={busy}>
          {t('common:actions.cancel')}
        </button>
      ) : null}
    </form>
  );
}

/** One source of a competitor: what it is, its status and (with manage
 *  permission) validate / reject / edit / delete. */
function ChannelRow({ account, canManage, busy, onAct, onDelete }) {
  const { t, i18n } = useTranslation(['competitors', 'common']);
  const [editing, setEditing] = useState(false);
  const Icon = PLATFORM_ICONS[account.platform] || Globe2;
  const channel = account.handle ? `@${account.handle}` : account.url;

  if (editing) {
    return (
      <div className="cs-row cs-channel-row">
        <span className="cs-channel-icon" aria-hidden="true"><Icon size={15} /></span>
        <div className="cs-row-main">
          <ChannelForm
            idPrefix={`cs-edit-channel-${account.id}`}
            initialPlatform={account.platform}
            initialValue={channelInputValue(account)}
            submitLabel={t('common:actions.save')}
            submitIcon={Check}
            busy={busy}
            onCancel={() => setEditing(false)}
            onSubmit={async (body) => {
              const saved = await onAct(() => updateAccount(account.id, body));
              if (saved) setEditing(false);
              return saved;
            }}
          />
        </div>
      </div>
    );
  }

  return (
    <div className="cs-row cs-channel-row">
      <span className="cs-channel-icon" aria-hidden="true"><Icon size={15} /></span>
      <div className="cs-row-main">
        <div className="cs-row-name">
          {account.handle ? <bdi dir="ltr">@{account.handle}</bdi> : <span>{platformLabel(t, account.platform)}</span>}
          <span style={{ fontWeight: 400, color: 'var(--text-light)' }}> · {platformLabel(t, account.platform)}</span>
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
            {t('workspace.sources.confidence', { percent: formatPercent(account.confidence, i18n.language) })}
          </span>
        ) : null}
        <span className={`cs-pill cs-pill-${account.validation_status}`}>
          {t(`online.accounts.statuses.${account.validation_status}`, { defaultValue: account.validation_status })}
        </span>
        {canManage ? (
          <>
            {account.validation_status !== 'valid' ? (
              <button type="button" className="cs-btn cs-btn-sm" disabled={busy}
                aria-label={t('online.accounts.validateAria', { channel })}
                onClick={() => onAct(() => setAccountValidation(account.id, 'valid'))}>
                <Check size={13} /> {t('online.accounts.validate')}
              </button>
            ) : null}
            {account.validation_status !== 'rejected' ? (
              <button type="button" className="cs-btn cs-btn-sm" disabled={busy}
                aria-label={t('online.accounts.rejectAria', { channel })}
                onClick={() => onAct(() => setAccountValidation(account.id, 'rejected'))}>
                <X size={13} /> {t('online.accounts.reject')}
              </button>
            ) : null}
            <button type="button" className="cs-btn cs-btn-sm cs-btn-ghost" disabled={busy}
              aria-label={t('competitorsPage.channels.editAria', { channel })}
              title={t('competitorsPage.channels.editAria', { channel })}
              onClick={() => setEditing(true)}>
              <Pencil size={13} />
            </button>
            <button type="button" className="cs-btn cs-btn-sm cs-btn-ghost" disabled={busy}
              aria-label={t('online.accounts.deleteAria', { channel })}
              title={t('online.accounts.deleteAria', { channel })}
              style={{ color: 'var(--negative)' }}
              onClick={() => onDelete(account)}>
              <Trash2 size={13} />
            </button>
          </>
        ) : null}
      </div>
    </div>
  );
}

/** A competitor's card: who it is, its controls, then its sources. */
function CompetitorCard({
  competitor, online, canManage, canFindChannels, trackingBusy, onToggleTracking, onSaveCompetitor,
  onDeleteCompetitor, onChanged, onDeleteChannel,
}) {
  const { t } = useTranslation(['competitors', 'common']);
  const [editing, setEditing] = useState(false);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [finding, setFinding] = useState(false);
  const [error, setError] = useState('');
  const name = competitor.display_name || competitor.name;
  const channels = sortedChannels(competitor.accounts);
  const tracked = competitor.status === 'tracked';

  // Runs one source change, then reloads the page's list. Resolves true on
  // success; a failure is shown on this card.
  const act = async (work) => {
    setBusy(true);
    setError('');
    try {
      await work();
      await onChanged();
      return true;
    } catch (caught) {
      setError(channelErrorText(t, caught));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const findChannels = async () => {
    setFinding(true);
    await act(() => discoverCompetitorAccounts(competitor.id));
    setFinding(false);
  };

  return (
    <article className="cs-panel cs-competitor-card" aria-labelledby={`cs-competitor-${competitor.id}-title`}>
      <div className="cs-row cs-competitor-card-head">
        <span className="cs-row-rank">{competitor.size_rank ?? '-'}</span>
        <div className="cs-avatar" style={{ background: avatarGradient(competitor.name), width: 30, height: 30, fontSize: '0.72rem' }} aria-hidden="true">
          {initials(name)}
        </div>
        <div className="cs-row-main">
          <h3 id={`cs-competitor-${competitor.id}-title`} className="cs-row-name" dir="auto">{name}</h3>
          <div className="cs-row-desc">
            {competitor.domain ? <><bdi dir="ltr">{competitor.domain}</bdi> · </> : null}
            {competitor.finding_count
              ? t('competitorsPage.reportCount', { count: competitor.finding_count })
              : t('competitorsPage.noReportYet')}
            {competitor.aliases?.length ? (
              <span dir="auto"> · {t('competitorsPage.alsoKnownAs', { aliases: competitor.aliases.join(', ') })}</span>
            ) : ''}
          </div>
        </div>
        <div className="cs-row-side">
          {competitor.country ? (
            <span className="cs-pill cs-pill-signal" title={t('competitorsPage.basedInTitle')}>
              {t('competitorsPage.basedIn', { country: countryLabel(competitor.country) })}
            </span>
          ) : null}
          {Array.isArray(competitor.operates_in_countries) && competitor.operates_in_countries.length ? (
            <span className="cs-pill cs-pill-signal" title={t('competitorsPage.competesInTitle')}>
              {t('competitorsPage.competesIn', { countries: competitor.operates_in_countries.map(countryLabel).join(', ') })}
            </span>
          ) : null}
          <span className={`cs-pill cs-pill-${competitor.size_tier}`}>{sizeTierLabel(t, competitor.size_tier)}</span>
          {canManage ? (
            <>
              <button
                type="button"
                className={`cs-btn cs-btn-sm${tracked ? ' cs-btn-primary' : ''}`}
                onClick={() => onToggleTracking(competitor)}
                disabled={trackingBusy}
              >
                {trackingBusy ? <span className="cs-spinner" />
                  : tracked ? <><Check size={13} /> {t('shared.trackingLabel')}</> : t('shared.trackLabel')}
              </button>
              <button type="button" className="cs-btn cs-btn-sm" onClick={() => setEditing((value) => !value)}
                aria-expanded={editing} aria-label={t('competitorsPage.edit.editAria', { name })}>
                <Pencil size={13} /> {t('common:actions.edit')}
              </button>
              <button type="button" className="cs-btn cs-btn-sm cs-btn-ghost" style={{ color: 'var(--negative)' }}
                aria-label={t('competitorsPage.delete.aria', { name })} title={t('competitorsPage.delete.aria', { name })}
                onClick={() => onDeleteCompetitor(competitor)}>
                <Trash2 size={13} />
              </button>
            </>
          ) : (
            <span className={`cs-pill cs-pill-${tracked ? 'valid' : 'signal'}`}>
              {tracked ? t('shared.trackingLabel') : t(`competitorsPage.status.${competitor.status}`, { defaultValue: competitor.status })}
            </span>
          )}
        </div>
      </div>

      {editing ? (
        <CompetitorEditForm
          competitor={competitor}
          onCancel={() => setEditing(false)}
          onSave={async (changes) => {
            await onSaveCompetitor(competitor.id, changes);
            setEditing(false);
          }}
        />
      ) : null}

      <div className="cs-competitor-channels">
        <div className="cs-competitor-channels-head">
          <span className="cs-label" style={{ margin: 0 }}>
            {t('competitorsPage.channels.title', { count: channels.length })}
          </span>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {canFindChannels && online && tracked ? (
              <button type="button" className="cs-btn cs-btn-sm" disabled={busy} onClick={findChannels}>
                {finding ? <span className="cs-spinner" /> : <Sparkles size={13} />}
                {finding ? t('online.accounts.finding') : t('online.accounts.find')}
              </button>
            ) : null}
            {canManage && !adding ? (
              <button type="button" className="cs-btn cs-btn-sm" onClick={() => setAdding(true)}>
                <Plus size={13} /> {t('online.accounts.add')}
              </button>
            ) : null}
          </div>
        </div>

        {error ? (
          <div className="cs-alert cs-alert-error" role="alert" style={{ marginBottom: 8 }}>
            <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 1 }} /> <span dir="auto">{error}</span>
          </div>
        ) : null}

        {channels.length ? (
          <div className="cs-rows" style={{ opacity: busy ? 0.6 : 1, transition: 'opacity 0.15s ease' }}>
            {channels.map((account) => (
              <ChannelRow key={account.id} account={account} canManage={canManage} busy={busy} onAct={act}
                onDelete={onDeleteChannel} />
            ))}
          </div>
        ) : (
          <p className="cs-panel-hint" style={{ margin: '4px 0 0' }}>{t('competitorsPage.channels.empty')}</p>
        )}

        {adding ? (
          <div className="cs-channel-add">
            <span className="cs-label">{t('online.accounts.addTitle')}</span>
            <ChannelForm
              idPrefix={`cs-add-channel-${competitor.id}`}
              submitLabel={t('online.accounts.add')}
              submitIcon={Plus}
              busy={busy}
              onCancel={() => setAdding(false)}
              onSubmit={async (body) => {
                const saved = await act(() => addAccount(competitor.id, { ...body, validation_status: 'valid' }));
                if (saved) setAdding(false);
                return saved;
              }}
            />
          </div>
        ) : null}
      </div>
    </article>
  );
}

export default function CompetitorsPage() {
  const { t, i18n } = useTranslation(['competitors', 'common']);
  const { studyId } = useParams();
  const { hasPermission } = useAuth();
  const canManage = hasPermission('competitors.manage');
  const canDiscover = hasPermission('competitors.analyze');

  const [study, setStudy] = useState(null);
  const [profile, setProfile] = useState(null);
  const [online, setOnline] = useState(false);
  const [discovering, setDiscovering] = useState(false);
  const [discoveryLogs, setDiscoveryLogs] = useState([]);
  const [discoveryNotice, setDiscoveryNotice] = useState(null);
  const [competitors, setCompetitors] = useState([]);
  const [studyLoading, setStudyLoading] = useState(true);
  const [competitorsLoaded, setCompetitorsLoaded] = useState(false);
  const [namesLoading, setNamesLoading] = useState(false);
  const [error, setError] = useState('');
  // The competitor names' own language. Until it's touched it follows the
  // interface language; once picked it stays put when the interface language
  // changes. `nonce` makes every pick a fresh, forced request (translate
  // what's still missing now, even right after a provider failure).
  const [nameChoice, setNameChoice] = useState({ locale: null, nonce: 0 });
  const interfaceLocale = isSupportedLocale(i18n.language) ? i18n.language : DEFAULT_LOCALE;
  const nameLocale = nameChoice.locale || interfaceLocale;
  const [notice, setNotice] = useState(null);
  const [trackingBusy, setTrackingBusy] = useState({});
  const [importingCompetitors, setImportingCompetitors] = useState(false);
  // What the delete dialog is about: { kind: 'competitor' | 'channel', item }.
  const [pendingDelete, setPendingDelete] = useState(null);
  const importInputRef = useRef(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setStudyLoading(true);
      setError('');
      try {
        const detail = await getStudy(studyId);
        if (!cancelled) {
          setStudy(detail.study);
          setProfile(detail.profile || null);
          setOnline(Boolean(detail.online?.collection_enabled));
        }
      } catch (caught) {
        if (!cancelled) setError(caught.message);
      } finally {
        if (!cancelled) setStudyLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // Refetch on a language switch: the study's display_name is translated.
  }, [studyId, i18n.language]);

  // Separate from the study load so the name language switch re-reads only
  // the competitors, in place, rather than reloading the whole page.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      setNamesLoading(true);
      try {
        const result = await listCompetitors(studyId, {
          locale: nameLocale, force: nameChoice.nonce > 0, includeAccounts: true,
        });
        if (!cancelled) setCompetitors(result.competitors || []);
      } catch (caught) {
        if (!cancelled) setError(caught.message);
      } finally {
        if (!cancelled) {
          setNamesLoading(false);
          setCompetitorsLoaded(true);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [studyId, nameLocale, nameChoice.nonce]);

  const refreshCompetitors = async () => {
    const result = await listCompetitors(studyId, { locale: nameLocale, includeAccounts: true });
    setCompetitors(result.competitors || []);
  };

  const refreshOrReport = async () => {
    try {
      await refreshCompetitors();
    } catch (caught) {
      setError(caught.message);
    }
  };

  // Queues a discovery job (a second click while one runs attaches to it)
  // and follows its log until it ends. Channels aren't looked for here, as
  // on strata-scraper's list: only the competitors themselves.
  const runDiscovery = async () => {
    setError('');
    setDiscoveryNotice(null);
    setDiscoveryLogs([]);
    setDiscovering(true);
    try {
      const queued = await startDiscovery(studyId, { with_accounts: false });
      const finished = await pollDiscoveryRun(studyId, queued.run_id, (next) => setDiscoveryLogs(next?.logs || []));
      if (finished?.status === 'failed') {
        throw new Error(finished.error || finished.message || t('competitorsPage.discovery.failed'));
      }
      await refreshCompetitors();
      setDiscoveryNotice({
        discovered: finished?.discovered || 0,
        rejected: Array.isArray(finished?.rejected) ? finished.rejected : [],
      });
    } catch (caught) {
      setError(discoveryErrorText(t, caught));
    } finally {
      setDiscovering(false);
    }
  };

  const discoveryBlocked = !online ? t('online.errors.collection_disabled')
    : !profile?.name ? t('competitorsPage.discovery.needsProfile') : '';

  // Throws on failure, so the edit form can show the reason and stay open.
  const saveCompetitor = async (competitorId, changes) => {
    await updateCompetitor(competitorId, changes);
    await refreshOrReport();
  };

  // A study built by scraping hands its tracked-competitor list over as JSONL
  // via the scraper app's `GET /api/competitors/export` - importing it here
  // saves re-guessing that list with an LLM pass or re-typing it by hand.
  const handleImportFile = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || importingCompetitors) return;

    setImportingCompetitors(true);
    setError('');
    try {
      const result = await importCompetitors(studyId, file);
      await refreshCompetitors();
      setNotice({ imported: result.saved || 0, skipped: result.skipped || 0 });
    } catch (caught) {
      setError(caught.message);
    } finally {
      setImportingCompetitors(false);
    }
  };

  const toggleTracking = async (competitor) => {
    const nextStatus = competitor.status === 'tracked' ? 'ignored' : 'tracked';
    setTrackingBusy((current) => ({ ...current, [competitor.id]: true }));
    try {
      await setCompetitorStatus(competitor.id, nextStatus);
      await refreshCompetitors();
    } catch (caught) {
      setError(caught.message);
    } finally {
      setTrackingBusy((current) => ({ ...current, [competitor.id]: false }));
    }
  };

  const confirmDelete = async () => {
    if (!pendingDelete) return;
    setError('');
    try {
      if (pendingDelete.kind === 'competitor') await deleteCompetitor(pendingDelete.item.id);
      else await deleteAccount(pendingDelete.item.id);
      await refreshCompetitors();
    } catch (caught) {
      setError(channelErrorText(t, caught));
    } finally {
      setPendingDelete(null);
    }
  };

  if ((studyLoading && !study) || !competitorsLoaded) {
    return (
      <div className="cs-page">
        <div className="cs-skeleton" style={{ height: 34, width: 280, marginBottom: 12 }} />
        <div className="cs-skeleton" style={{ height: 200 }} />
      </div>
    );
  }

  const deleteTarget = pendingDelete?.kind === 'competitor'
    ? (pendingDelete.item.display_name || pendingDelete.item.name)
    : (pendingDelete?.item.handle ? `@${pendingDelete.item.handle}` : pendingDelete?.item.url);

  return (
    <div className="cs-page">
      <div className="cs-head">
        <div>
          <Link to={`/competitors/${studyId}`} className="cs-link-back">
            <ChevronRight size={14} className="rtl-mirror" style={{ transform: 'rotate(180deg)' }} /> {t('studyNav.backToStudy')}
          </Link>
          <h1 dir="auto">{(study?.display_name || study?.name) || t('shared.competitorStudyFallback')} — {t('competitorsPage.titleSuffix')}</h1>
          <p>{t('competitorsPage.subtitle')}</p>
        </div>
        <div className="cs-head-actions">
          {canManage ? (
            <>
              <input
                ref={importInputRef}
                type="file"
                accept=".jsonl,.ndjson,application/x-ndjson"
                onChange={handleImportFile}
                style={{ display: 'none' }}
                data-testid="import-competitors-input"
              />
              <button
                type="button"
                className="cs-btn"
                onClick={() => importInputRef.current?.click()}
                disabled={importingCompetitors}
                title={t('shared.importJsonlTitle')}
              >
                {importingCompetitors ? <span className="cs-spinner" /> : <Upload size={15} />}
                {importingCompetitors ? t('shared.importingEllipsis') : t('competitorsPage.importCompetitorsBtn')}
              </button>
            </>
          ) : null}
          {canDiscover ? (
            <button type="button" className="cs-btn cs-btn-primary" onClick={runDiscovery}
              disabled={discovering || Boolean(discoveryBlocked)} title={discoveryBlocked || undefined}>
              {discovering ? <span className="cs-spinner" /> : <Radar size={15} />}
              {discovering ? t('competitorsPage.discovery.running') : t('competitorsPage.discovery.button')}
            </button>
          ) : null}
        </div>
      </div>

      {discovering ? <DiscoveryLog logs={discoveryLogs} active={discovering} /> : null}

      {canDiscover && discoveryBlocked ? (
        <p className="cs-panel-hint" role="note">{discoveryBlocked}</p>
      ) : null}

      {error ? (
        <div className="cs-alert cs-alert-error">
          <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 1 }} /> <span dir="auto">{error}</span>
        </div>
      ) : null}

      {discoveryNotice ? (
        <div className="cs-alert cs-alert-info">
          <Sparkles size={16} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>
            {t('competitorsPage.discovery.discovered', { count: discoveryNotice.discovered })}
            {discoveryNotice.rejected.length
              ? ` ${t('competitorsPage.discovery.dropped', { count: discoveryNotice.rejected.length })}`
              : ''}
          </span>
        </div>
      ) : null}

      {notice ? (
        <div className="cs-alert cs-alert-info">
          <Check size={16} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>
            {t('competitorsPage.notice.imported', { count: notice.imported })}
            {notice.skipped ? ` ${t('competitorsPage.notice.rowsSkipped', { count: notice.skipped })}` : ''}
          </span>
        </div>
      ) : null}

      <div className="cs-panel-head" style={{ marginBottom: 12 }}>
        <h2 className="cs-panel-title"><Layers size={16} /> {t('competitorsPage.competitorCount', { count: competitors.length })}</h2>
        <div className="cs-panel-head-side">
          {namesLoading ? (
            <span className="cs-panel-hint" role="status">{t('outputLanguage.translating')}</span>
          ) : null}
          <div
            className="language-switcher"
            role="group"
            aria-label={t('competitorsPage.nameLanguage.label')}
            title={namesLoading ? t('outputLanguage.translating') : t('competitorsPage.nameLanguage.hint')}
            aria-busy={namesLoading}
          >
            <Languages size={14} aria-hidden="true" className={`language-switcher-icon${namesLoading ? ' spin' : ''}`} />
            {SUPPORTED_LOCALES.map((code) => (
              <button
                key={code}
                type="button"
                lang={code}
                dir={isRtlLocale(code) ? 'rtl' : 'ltr'}
                className={`language-switcher-option${code === nameLocale ? ' is-active' : ''}`}
                aria-pressed={code === nameLocale}
                disabled={namesLoading}
                onClick={() => setNameChoice((current) => ({ locale: code, nonce: current.nonce + 1 }))}
              >
                {LOCALE_NATIVE_NAMES[code]}
              </button>
            ))}
          </div>
        </div>
      </div>

      {competitors.length === 0 ? (
        <div className="cs-panel cs-empty">
          <div className="cs-empty-icon"><FileText size={20} /></div>
          <h3>{t('competitorsPage.emptyTitle')}</h3>
          <p>{t('competitorsPage.emptyBody')}</p>
        </div>
      ) : (
        <div className="cs-competitor-cards" style={{ opacity: namesLoading ? 0.6 : 1, transition: 'opacity 0.15s ease' }}>
          {competitors.map((competitor) => (
            <CompetitorCard
              key={competitor.id}
              competitor={competitor}
              online={online}
              canManage={canManage}
              canFindChannels={canDiscover}
              trackingBusy={Boolean(trackingBusy[competitor.id])}
              onToggleTracking={toggleTracking}
              onSaveCompetitor={saveCompetitor}
              onDeleteCompetitor={(item) => setPendingDelete({ kind: 'competitor', item })}
              onDeleteChannel={(item) => setPendingDelete({ kind: 'channel', item })}
              onChanged={refreshCompetitors}
            />
          ))}
        </div>
      )}

      <ConfirmModal
        open={Boolean(pendingDelete)}
        title={pendingDelete?.kind === 'competitor'
          ? t('competitorsPage.delete.competitorTitle', { name: deleteTarget })
          : t('competitorsPage.delete.channelTitle', { channel: deleteTarget })}
        message={pendingDelete?.kind === 'competitor'
          ? t('competitorsPage.delete.competitorMessage')
          : t('competitorsPage.delete.channelMessage')}
        confirmLabel={t('competitorsPage.delete.confirm')}
        confirmButtonStyle={{
          background: 'linear-gradient(135deg, #be123c, #e03131)',
          boxShadow: '0 4px 15px rgba(255, 71, 87, 0.28)',
        }}
        onClose={() => setPendingDelete(null)}
        onConfirm={confirmDelete}
      />
    </div>
  );
}
