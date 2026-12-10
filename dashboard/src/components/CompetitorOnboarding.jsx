/**
 * Competitor study onboarding (the same flow as strata-scraper's wizard).
 *
 *   1. Your business  - name + website. The website is what makes the rest work,
 *                       so it is asked for first and its read is shown honestly.
 *                       With online collection off the site is not fetched: the
 *                       context is derived from the typed name/description.
 *   2. Market context - the AI's reading of the business, editable. Shown rather
 *                       than hidden because everything downstream is judged
 *                       against it. "Re-run analysis" re-derives it from scratch.
 *   3. Cultural analysis - optional; needs target countries from step 1. An AI
 *                       assessment of how the business would fare there.
 *                       Continuing without running it is the skip path.
 *   4. Competitors    - manual-first: add competitors and their sources directly
 *                       (valid immediately), import a JSONL list, or "Suggest
 *                       with AI" (online only). Track the ones that matter.
 *   5. Channels       - every channel found for a tracked competitor is listed
 *                       here, included by default; discard the wrong ones or add
 *                       one before moving on (finding channels is online only).
 *   6. Schedule       - how often the study's sources are collected again.
 *   7. Documents      - optional, unified-only: upload files to build the
 *                       evidence a report is written from (this app's offline
 *                       path). Skippable - it can be done later from the
 *                       workspace.
 *
 * Online steps (website read, AI suggestions, channel finding) need operator-
 * enabled collection; with it off the wizard still completes by hand.
 * Long steps run tens of seconds, so each shows staged progress instead of an
 * indeterminate spinner.
 */

import { useMemo, useState, useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { Trans, useTranslation } from 'react-i18next';
import {
  AlertTriangle, ArrowLeft, ArrowRight, Building2, CalendarClock, Check, CheckCircle2, ChevronDown, ChevronRight,
  FileText, Globe, Link2, Loader2, Plus, Radar, Search, Sparkles, Trash2, Upload, Users, X,
} from 'lucide-react';
import {
  PLATFORM_LABELS, SIZE_TIER_LABELS, addAccount, addCompetitorManual, avatarGradient, buildProfile,
  createStudy, getProfile, getStudy, getStudySchedule, importCompetitors, initials, listAccounts,
  listCompetitors, listStudies, pollDiscoveryRun, runCulturalAnalysis, saveProfile, saveStudySchedule,
  scrapeProfile, setAccountValidation, setCompetitorStatus, startAccountsDiscovery, startDiscovery,
} from '../api/competitorApi.js';
import i18n from '../i18n/index.js';
import { analysisLogText } from '../lib/competitorAnalysisLog.js';
import {
  competitorName, generatedLanguageNeedsRefresh, generatedTextDirection, translateDiscoveryLog,
  translateRejectionReason,
} from '../lib/competitorText.js';
import { SCRAPE_STAGES } from '../constants/competitorStages.js';
import { countryLabel, localizedCountries } from '../constants/countries.js';
import { AddCompetitorForm, AddSourceRow } from './CompetitorSourceEditor.jsx';
import { DocumentsPanel } from './CompetitorDocuments.jsx';
import RunAutomaticallyCard from './project-wizard/RunAutomaticallyCard.jsx';
import { scheduleFormFrom, schedulePayloadFrom, scheduleFormValid } from './project-wizard/scheduleForm.js';
import '../styles/Competitors.css';

// `labelKey` is translated at render time (competitorOnboarding namespace).
const STEPS = [
  { id: 1, labelKey: 'steps.business', icon: Building2 },
  { id: 2, labelKey: 'steps.marketContext', icon: Sparkles },
  { id: 3, labelKey: 'steps.culturalAnalysis', icon: Users },
  { id: 4, labelKey: 'steps.competitors', icon: Radar },
  { id: 5, labelKey: 'steps.channels', icon: Link2 },
  { id: 6, labelKey: 'steps.schedule', icon: CalendarClock },
  { id: 7, labelKey: 'steps.documents', icon: FileText },
];
const LAST_STEP = STEPS[STEPS.length - 1].id;

// Discovery only asks the model for names and ranks them; channels are a
// separate step. Every stage list holds fully-qualified i18n keys.
const DISCOVERY_STAGES = [
  'competitorOnboarding:stages.discovery.compareProfile',
  'competitorOnboarding:stages.discovery.nameCandidates',
  'competitorOnboarding:stages.discovery.filterDuplicates',
  'competitorOnboarding:stages.discovery.rankBySize',
];
// One synchronous LLM call against the already-derived business profile.
const CULTURAL_STAGES = [
  'competitorOnboarding:stages.cultural.readContext',
  'competitorOnboarding:stages.cultural.weighFit',
  'competitorOnboarding:stages.cultural.workOutFactors',
  'competitorOnboarding:stages.cultural.writeSummary',
];
const CHANNEL_STAGES = [
  'competitorOnboarding:stages.channels.checkFeeds',
  'competitorOnboarding:stages.channels.searchAccounts',
  'competitorOnboarding:stages.channels.askModel',
  'competitorOnboarding:stages.channels.searchReviews',
  'competitorOnboarding:stages.channels.linkSources',
];

const formatNumber = (value) => new Intl.NumberFormat(i18n.language).format(Number(value) || 0);

/** Real-time progress lines from an analysis run's `logs` (see
 *  competitorApi.js's pollAnalysisRun `onUpdate`) — each poll can add more, so
 *  this auto-scrolls to keep the latest line in view. Styled like a checklist
 *  (a checkmark per finished line, a spinner on the most recent one while the
 *  run is still active). Renders nothing until there's at least one line, and
 *  stays visible after the run finishes so the trail can still be reviewed.
 *  Exported so CompetitorRunAnalysis.jsx can reuse it, the same way
 *  CompetitorEditPage.jsx reuses ListEditor from this file. */
export function DiscoveryLog({ logs, active }) {
  const { t, i18n } = useTranslation(['competitors', 'errors']);
  const boxRef = useRef(null);
  const [now, setNow] = useState(null);

  useEffect(() => {
    if (boxRef.current) boxRef.current.scrollTop = boxRef.current.scrollHeight;
  }, [logs?.length]);

  // The backend can go quiet for a while on a single slow step (an LLM call
  // has no sub-progress to report) - without this, the last line just sits
  // there and reads as stuck. Ticking a counter next to it at least shows
  // time is passing, not that the run died. `Date.now()` only ever runs here,
  // inside an effect, never during render.
  useEffect(() => {
    if (!active) return undefined;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active, logs?.length]);

  if (!logs?.length) return null;

  const lastTs = new Date(logs[logs.length - 1].ts).getTime();
  const elapsed = now ? Math.max(0, Math.round((now - lastTs) / 1000)) : 0;

  return (
    <div className="cs-panel cs-discovery-log" style={{ marginTop: 14, background: 'var(--surface)' }}>
      <div className="cs-progress" ref={boxRef}>
        {logs.map((entry, index) => {
          const isCurrent = active && index === logs.length - 1;
          return (
            <div
              key={index}
              className={`cs-progress-row${isCurrent ? ' cs-progress-row-active' : ' cs-progress-row-done'}`}
            >
              {isCurrent ? <span className="cs-spinner" /> : <CheckCircle2 size={15} />}
              {/* A coded line is rendered in the UI's language, so it takes the
                  UI's direction - `auto` would pick LTR off a leading Latin
                  competitor name ("Costa Coffee: ...") and misplace the
                  Arabic punctuation. Uncoded lines are the backend's English. */}
              <span dir={entry.code ? i18n.dir() : 'auto'}>
                {analysisLogText(t, entry)}
                {isCurrent && elapsed >= 4 ? t('onboarding.discoveryLog.stillWorking', { elapsed }) : ''}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function ListEditor({ label, hint, values, onChange, placeholder }) {
  const { t } = useTranslation('competitors');
  const [draft, setDraft] = useState('');
  const items = Array.isArray(values) ? values : [];

  const add = () => {
    const value = draft.trim();
    if (!value || items.includes(value)) {
      setDraft('');
      return;
    }
    onChange([...items, value]);
    setDraft('');
  };

  return (
    <div className="cs-field">
      <label className="cs-label">
        {label}
        {hint ? <span className="cs-label-hint">{hint}</span> : null}
      </label>
      <div className="cs-pills" style={{ marginBottom: items.length ? 9 : 0 }}>
        {items.map((item) => (
          <span key={item} className="cs-pill" dir="auto">
            {item}
            <button
              type="button"
              onClick={() => onChange(items.filter((value) => value !== item))}
              aria-label={t('onboarding.listEditor.removeAria', { item })}
              style={{ border: 'none', background: 'none', cursor: 'pointer', padding: 0, display: 'flex', color: 'inherit' }}
            >
              <X size={11} />
            </button>
          </span>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 8 }}>
        <input
          className="cs-input"
          value={draft}
          placeholder={placeholder}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') {
              event.preventDefault();
              add();
            }
          }}
        />
        <button type="button" className="cs-btn" onClick={add} disabled={!draft.trim()}>
          <Plus size={14} /> {t('common:actions.add')}
        </button>
      </div>
    </div>
  );
}

/** Staged feedback for a slow request. Advances on a timer purely so the wait
 *  reads as progress; it never claims the work finished - that is driven by the
 *  response, which replaces this component entirely. Rendered only while a
 *  request is in flight, so each run mounts it fresh at stage zero. */
export function StageList({ stages }) {
  // Stages are fully-qualified i18n keys (e.g. 'common:competitorStages.fetchWebsite').
  const { t } = useTranslation();
  const [activeIndex, setActiveIndex] = useState(0);

  useEffect(() => {
    const timer = setInterval(() => {
      setActiveIndex((current) => Math.min(current + 1, stages.length - 1));
    }, 2600);
    return () => clearInterval(timer);
  }, [stages.length]);

  return (
    <div className="cs-progress">
      {stages.map((stage, i) => {
        const done = i < activeIndex;
        const active = i === activeIndex;
        return (
          <div
            key={stage}
            className={`cs-progress-row${active ? ' cs-progress-row-active' : ''}${done ? ' cs-progress-row-done' : ''}`}
          >
            {done ? <CheckCircle2 size={15} /> : active ? <span className="cs-spinner" /> : <span style={{ width: 15 }} />}
            <span>{t(stage)}</span>
          </div>
        );
      })}
    </div>
  );
}

/** Live progress lines from a competitor/channel discovery run's `logs`: a
 *  checkmark per finished line, a spinner on the latest while the run is
 *  active. Fixed backend messages are translated (`translateDiscoveryLog`);
 *  anything unrecognised stays as the backend's English text. */
function DiscoveryRunLog({ logs, active }) {
  const { t } = useTranslation('competitorOnboarding');
  const boxRef = useRef(null);
  const [now, setNow] = useState(null);

  useEffect(() => {
    if (boxRef.current) boxRef.current.scrollTop = boxRef.current.scrollHeight;
  }, [logs?.length]);

  // A single slow step (an LLM call) reports no sub-progress; ticking a
  // counter next to the last line shows time passing rather than a dead run.
  useEffect(() => {
    if (!active) return undefined;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active, logs?.length]);

  if (!logs?.length) return null;

  const lastTs = new Date(logs[logs.length - 1].ts).getTime();
  const elapsed = now ? Math.max(0, Math.round((now - lastTs) / 1000)) : 0;

  return (
    <div className="cs-panel cs-discovery-log" style={{ marginTop: 14, background: 'var(--surface-sunken)' }}>
      <div className="cs-progress" ref={boxRef}>
        {logs.map((entry, index) => {
          const isCurrent = active && index === logs.length - 1;
          const display = translateDiscoveryLog(entry, t);
          return (
            <div
              key={index}
              className={`cs-progress-row${isCurrent ? ' cs-progress-row-active' : ' cs-progress-row-done'}`}
            >
              {isCurrent ? <span className="cs-spinner" /> : <CheckCircle2 size={15} />}
              <span dir={display.translated ? undefined : 'auto'}>
                {display.text}
                {isCurrent && elapsed >= 4 ? t('discoveryLog.stillWorking', { duration: `${elapsed}s` }) : ''}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** Fixed-list country multi-select: type to filter, click a match to add,
 *  selected countries render as removable pills. Free text would let "USA"
 *  and "United States" reach the discovery prompt as different values. */
export function CountryPicker({ label, hint, values, onChange }) {
  const { t } = useTranslation('competitorOnboarding');
  const [query, setQuery] = useState('');
  const selected = Array.isArray(values) ? values : [];
  // Matches the name in the UI language, the English name, or the ISO code,
  // so "Germany", "ألمانيا", and "DE" all find the same country.
  const needle = query.trim().toLocaleLowerCase();
  const matches = needle
    ? localizedCountries().filter(
      (c) => !selected.includes(c.code)
        && (c.name.toLocaleLowerCase().includes(needle)
          || c.englishName.toLowerCase().includes(needle)
          || c.code.toLowerCase() === needle),
    ).slice(0, 8)
    : [];

  const add = (code) => {
    if (!selected.includes(code)) onChange([...selected, code]);
    setQuery('');
  };

  return (
    <div className="cs-field">
      <label className="cs-label">
        {label}
        {hint ? <span className="cs-label-hint">{hint}</span> : null}
      </label>
      <div className="cs-pills" style={{ marginBottom: selected.length ? 9 : 0 }}>
        {selected.map((code) => (
          <span key={code} className="cs-pill">
            {countryLabel(code)}
            <button
              type="button"
              onClick={() => onChange(selected.filter((value) => value !== code))}
              aria-label={t('countryPicker.remove', { country: countryLabel(code) })}
              style={{ border: 'none', background: 'none', cursor: 'pointer', padding: 0, display: 'flex', color: 'inherit' }}
            >
              <X size={11} />
            </button>
          </span>
        ))}
      </div>
      <div style={{ position: 'relative' }}>
        <input
          className="cs-input"
          dir="auto"
          value={query}
          placeholder={t('countryPicker.searchPlaceholder')}
          onChange={(event) => setQuery(event.target.value)}
        />
        {matches.length ? (
          <div className="cs-dropdown">
            {matches.map((c) => (
              <button key={c.code} type="button" className="cs-dropdown-item" onClick={() => add(c.code)}>
                {c.name}
              </button>
            ))}
          </div>
        ) : null}
      </div>
    </div>
  );
}

/** An API error as one line of text: the known backend codes in the UI's
 *  language, else the server's own message. */
function wizardErrorText(t, caught) {
  if (typeof caught === 'string') return caught;
  const code = typeof caught?.detail === 'string' ? caught.detail.split(':')[0] : '';
  const known = ['collection_disabled', 'profile_required', 'target_countries_required', 'cultural_analysis_failed',
    'website_required', 'account_url_invalid', 'account_platform_invalid'];
  if (known.includes(code)) return t(`competitors:online.errors.${code}`);
  if (caught?.status === 403) return t('competitors:online.errors.forbidden');
  return caught?.message || t('competitors:online.errors.generic');
}

export default function CompetitorOnboarding({ onStudyCreated }) {
  const { t, i18n } = useTranslation('competitorOnboarding');
  const language = i18n.resolvedLanguage || i18n.language;
  const navigate = useNavigate();
  const [step, setStep] = useState(1);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [step1Mode, setStep1Mode] = useState(null); // 'ai' | 'manual' | 'existing' while the business step is busy
  const showError = (caught) => setError(wizardErrorText(t, caught));

  const [studyName, setStudyName] = useState('');
  const [studyId, setStudyId] = useState(null);
  // Whether the operator enabled online collection (GET /studies/{id}.online).
  // Known once the study exists; the website read, AI suggestions and channel
  // finding are only offered when it is on.
  const [online, setOnline] = useState(null);
  const onlineRef = useRef(false);

  const [business, setBusiness] = useState({ name: '', website: '', description: '' });
  const [targetCountries, setTargetCountries] = useState([]);
  const [profile, setProfile] = useState(null);
  const [scrape, setScrape] = useState(null);
  const [siteNotRead, setSiteNotRead] = useState(false);
  const [culturalAnalysis, setCulturalAnalysis] = useState(null);
  const [culturalBusy, setCulturalBusy] = useState(false);
  // Re-running step 2's context derivation without leaving the step, distinct
  // from `busy` which covers saving/continuing.
  const [contextBusy, setContextBusy] = useState(false);

  // 'new' builds a fresh business profile; 'existing' reuses one already
  // derived for a past study, skipping both the read and the model call.
  const [businessMode, setBusinessMode] = useState('new');
  const [existingBusinesses, setExistingBusinesses] = useState([]);
  const [loadingBusinesses, setLoadingBusinesses] = useState(false);
  const [businessSearch, setBusinessSearch] = useState('');
  const [selectedBusinessId, setSelectedBusinessId] = useState(null);
  const [selectedBusinessProfile, setSelectedBusinessProfile] = useState(null);

  const [competitors, setCompetitors] = useState([]);
  const [rejected, setRejected] = useState([]);
  const [addingManual, setAddingManual] = useState(false);
  const [importingCompetitors, setImportingCompetitors] = useState(false);
  const importInputRef = useRef(null);
  const [discovering, setDiscovering] = useState(false);
  const [findingChannels, setFindingChannels] = useState(false);
  const [discoveryLogs, setDiscoveryLogs] = useState([]);

  const [expandedChannels, setExpandedChannels] = useState(() => new Set());
  // Rows start collapsed (name + track button only): the list gets long enough to push Continue off-screen.
  const [expandedCompetitors, setExpandedCompetitors] = useState(() => new Set());
  const [accountsByCompetitor, setAccountsByCompetitor] = useState({});
  const [sourceBusy, setSourceBusy] = useState({});
  const [trackingBusy, setTrackingBusy] = useState({});
  const [trackingAllBusy, setTrackingAllBusy] = useState(false);

  // The study's collection schedule (same card as the project wizard's).
  const [scheduleForm, setScheduleForm] = useState(null);
  const [scheduleDirty, setScheduleDirty] = useState(false);

  const canLeaveStep1 = business.name.trim().length > 0;
  const trackedCompetitors = useMemo(
    () => competitors.filter((competitor) => competitor.status === 'tracked'),
    [competitors],
  );
  const untrackedCompetitors = useMemo(
    () => competitors.filter((competitor) => competitor.status !== 'tracked'),
    [competitors],
  );
  // Only counts competitors whose accounts have already loaded (undefined
  // means "not fetched yet", not "found nothing").
  const channellessTracked = useMemo(
    () => trackedCompetitors.filter((competitor) => accountsByCompetitor[competitor.id]?.length === 0).length,
    [trackedCompetitors, accountsByCompetitor],
  );
  const filteredExistingBusinesses = useMemo(() => {
    const query = businessSearch.trim().toLowerCase();
    if (!query) return existingBusinesses;
    return existingBusinesses.filter(
      (b) => (b.business_name || '').toLowerCase().includes(query)
        || (b.business_website || '').toLowerCase().includes(query),
    );
  }, [existingBusinesses, businessSearch]);

  const refreshCompetitors = async (id = studyId) => {
    const result = await listCompetitors(id);
    setCompetitors(result.competitors || []);
  };

  const ensureStudy = async () => {
    if (studyId) return studyId;
    const fallbackName = business.name.trim()
      ? t('study.defaultName', { name: business.name.trim() })
      : t('study.untitled');
    const created = await createStudy({ name: studyName.trim() || fallbackName });
    const id = created.study.id;
    setStudyId(id);
    // A study is a competitor-mode project created through this wizard's own
    // API, so App's shared project list never learns of it on its own.
    onStudyCreated?.();
    try {
      const { online: status } = await getStudy(id);
      onlineRef.current = Boolean(status?.collection_enabled);
    } catch {
      onlineRef.current = false;
    }
    setOnline(onlineRef.current);
    return id;
  };

  // Reads the website when collection is on and a site was given, else derives
  // the context from the typed name/description alone (offline).
  const deriveProfile = async (id) => {
    const body = { ...business, target_countries: targetCountries };
    const readSite = onlineRef.current && business.website.trim();
    if (readSite) {
      const result = await scrapeProfile(id, body);
      return { result, readSite: true };
    }
    return { result: await buildProfile(id, body), readSite: false };
  };

  // Step 1 -> 2: create the study, read the site, derive the market context.
  const submitBusiness = async () => {
    setError('');
    setBusy(true);
    setStep1Mode('ai');
    try {
      const id = await ensureStudy();
      const { result, readSite } = await deriveProfile(id);
      setProfile(result.profile);
      setScrape(result.scrape || null);
      setSiteNotRead(!readSite);
      if (!result.ai_derived) setError(t('errors.contextNotGenerated'));
      setStep(2);
    } catch (caught) {
      showError(caught);
    } finally {
      setBusy(false);
      setStep1Mode(null);
    }
  };

  // Businesses that already have a derived profile from a past study, deduped
  // by website (falling back to name) so the same company twice isn't two picks.
  const loadExistingBusinesses = async () => {
    setLoadingBusinesses(true);
    try {
      const { studies } = await listStudies();
      const seen = new Set();
      const businesses = [];
      for (const study of studies || []) {
        if (!study.business_name) continue;
        const key = (study.business_website || study.business_name).trim().toLowerCase();
        if (!key || seen.has(key)) continue;
        seen.add(key);
        businesses.push(study);
      }
      setExistingBusinesses(businesses);
    } catch (caught) {
      showError(caught);
    } finally {
      setLoadingBusinesses(false);
    }
  };

  const switchBusinessMode = (mode) => {
    if (mode === businessMode) return;
    setError('');
    setBusinessMode(mode);
    // Lazy-load only once the user asks to reuse a business - most studies
    // create a new one and never need the list.
    if (mode === 'existing' && !existingBusinesses.length && !loadingBusinesses) loadExistingBusinesses();
    setSelectedBusinessId(null);
    setSelectedBusinessProfile(null);
    setBusiness({ name: '', website: '', description: '' });
    setTargetCountries([]);
  };

  const chooseExistingBusiness = async (study) => {
    setError('');
    setSelectedBusinessId(study.id);
    setSelectedBusinessProfile(null);
    try {
      const { profile: sourceProfile } = await getProfile(study.id);
      if (!sourceProfile) {
        setError(t('errors.profileLoadFailed'));
        return;
      }
      setBusiness({
        name: sourceProfile.name || '',
        website: sourceProfile.website || '',
        description: sourceProfile.description || '',
      });
      setTargetCountries(sourceProfile.target_countries || []);
      setSelectedBusinessProfile(sourceProfile);
    } catch (caught) {
      showError(caught);
    }
  };

  // Step 1 -> 2, reusing a business: no read, no model call - copy the
  // already-derived profile onto this study, still editable on the next step.
  const continueWithExistingBusiness = async () => {
    if (!selectedBusinessProfile) return;
    setError('');
    setBusy(true);
    setStep1Mode('existing');
    try {
      const id = await ensureStudy();
      const saved = await saveProfile(id, { ...selectedBusinessProfile, target_countries: targetCountries });
      setProfile(saved.profile);
      setScrape(null);
      setSiteNotRead(false);
      setStep(2);
    } catch (caught) {
      showError(caught);
    } finally {
      setBusy(false);
      setStep1Mode(null);
    }
  };

  // Step 1 -> 2, no AI: persist exactly what was typed, so step 2 opens
  // ready to fill in by hand.
  const submitBusinessManually = async () => {
    setError('');
    setBusy(true);
    setStep1Mode('manual');
    try {
      const id = await ensureStudy();
      const saved = await saveProfile(id, {
        name: business.name.trim(),
        website: business.website.trim(),
        description: business.description.trim(),
        target_countries: targetCountries,
      });
      setProfile(saved.profile);
      setScrape(null);
      setSiteNotRead(false);
      setStep(2);
    } catch (caught) {
      showError(caught);
    } finally {
      setBusy(false);
      setStep1Mode(null);
    }
  };

  // Step 2: re-read the business and re-derive the market context from
  // scratch, overwriting whatever is on screen (including hand edits).
  const rerunContext = async () => {
    setError('');
    setContextBusy(true);
    try {
      const { result, readSite } = await deriveProfile(studyId);
      setScrape(result.scrape || null);
      setSiteNotRead(!readSite);
      if (!result.ai_derived) {
        setError(t('errors.contextNotGenerated'));
        return;
      }
      setProfile(result.profile);
    } catch (caught) {
      showError(caught);
    } finally {
      setContextBusy(false);
    }
  };

  // Step 2 -> 3: save any edits and move on.
  const submitContext = async () => {
    setError('');
    setBusy(true);
    try {
      const saved = await saveProfile(studyId, profile);
      setProfile(saved.profile);
      await refreshCompetitors();
      setStep(3);
    } catch (caught) {
      showError(caught);
    } finally {
      setBusy(false);
    }
  };

  // Step 3: optional - assess cultural fit for the target countries chosen in
  // step 1. Continuing without running this is the "skip" path.
  const runCultural = async () => {
    setError('');
    setCulturalBusy(true);
    try {
      const result = await runCulturalAnalysis(studyId);
      setCulturalAnalysis(result.cultural_analysis);
    } catch (caught) {
      showError(caught);
    } finally {
      setCulturalBusy(false);
    }
  };

  const handleAddManualCompetitor = async (payload) => {
    setError('');
    setAddingManual(true);
    try {
      const result = await addCompetitorManual(studyId, payload);
      await refreshCompetitors();
      // Only pre-seed the cache when there is something to show: an empty
      // array reads as "already fetched, found nothing" and would hide
      // channels that discovery finds for this competitor later.
      if (result.accounts?.length) {
        setAccountsByCompetitor((current) => ({ ...current, [result.competitor.id]: result.accounts }));
      }
    } catch (caught) {
      showError(caught);
    } finally {
      setAddingManual(false);
    }
  };

  // The tracked-competitors JSONL exported by the scraper app
  // (`GET /api/competitors/export`), so a confirmed list isn't re-typed.
  const handleImportFile = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || importingCompetitors) return;
    setError('');
    setImportingCompetitors(true);
    try {
      await importCompetitors(studyId, file);
      await refreshCompetitors();
    } catch (caught) {
      showError(caught);
    } finally {
      setImportingCompetitors(false);
    }
  };

  const runAiSuggest = async () => {
    setError('');
    setDiscovering(true);
    setDiscoveryLogs([]);
    try {
      const queued = await startDiscovery(studyId, { limit: 12, with_accounts: false });
      const run = await pollDiscoveryRun(studyId, queued.run_id, (r) => setDiscoveryLogs(r?.logs || []));
      if (run?.status === 'failed') {
        setError(run.error || run.message || t('errors.discoveryFailed'));
        return;
      }
      await refreshCompetitors();
      setRejected(run?.rejected || []);
    } catch (caught) {
      showError(caught);
    } finally {
      setDiscovering(false);
    }
  };

  // Runs the bulk "find channels for tracked competitors without any" job and
  // waits for it. Online only; resolves quietly with nothing to do.
  const runChannelDiscovery = async () => {
    const queued = await startAccountsDiscovery(studyId);
    if (queued.run_id) {
      await pollDiscoveryRun(studyId, queued.run_id, (r) => setDiscoveryLogs(r?.logs || []));
    }
  };

  // Step 4 -> 5: before showing the channels review step, find channels for
  // whichever competitors the user chose to track - best-effort, since a
  // failure here shouldn't block moving on (channels can still be found later
  // from the workspace, and the review step shows whatever came back).
  const continueToChannels = async () => {
    setError('');
    if (online) {
      setFindingChannels(true);
      setDiscoveryLogs([]);
      try {
        await runChannelDiscovery();
        await refreshCompetitors();
      } catch {
        // best-effort - see above.
      } finally {
        setFindingChannels(false);
      }
    }
    setStep(5);
  };

  // Step 5's own "Find more channels" - same bulk job, but stays on this step
  // and, as an explicit action, surfaces a failure instead of swallowing it.
  // Re-fetches each competitor's account list afterwards, since accounts are
  // only lazy-loaded once per competitor.
  const findMoreChannels = async () => {
    setError('');
    setFindingChannels(true);
    setDiscoveryLogs([]);
    try {
      await runChannelDiscovery();
      await refreshCompetitors();
      const results = await Promise.allSettled(
        trackedCompetitors.map((competitor) => listAccounts(competitor.id)),
      );
      setAccountsByCompetitor((current) => {
        const next = { ...current };
        results.forEach((result, index) => {
          if (result.status === 'fulfilled') next[trackedCompetitors[index].id] = result.value.accounts || [];
        });
        return next;
      });
    } catch (caught) {
      showError(caught);
    } finally {
      setFindingChannels(false);
    }
  };

  const toggleTracking = async (competitor) => {
    const nextStatus = competitor.status === 'tracked' ? 'ignored' : 'tracked';
    setTrackingBusy((current) => ({ ...current, [competitor.id]: true }));
    try {
      await setCompetitorStatus(competitor.id, nextStatus);
      await refreshCompetitors();
    } catch (caught) {
      showError(caught);
    } finally {
      setTrackingBusy((current) => ({ ...current, [competitor.id]: false }));
    }
  };

  // Tracks every not-yet-tracked competitor in one go, in parallel, and keeps
  // going even if one of them fails.
  const trackAllCompetitors = async () => {
    const targets = untrackedCompetitors;
    if (!targets.length) return;
    setTrackingAllBusy(true);
    setTrackingBusy((current) => ({
      ...current,
      ...Object.fromEntries(targets.map((competitor) => [competitor.id, true])),
    }));
    try {
      const results = await Promise.allSettled(
        targets.map((competitor) => setCompetitorStatus(competitor.id, 'tracked')),
      );
      const failed = results.filter((result) => result.status === 'rejected').length;
      if (failed) {
        setError(t('errors.trackAllPartial', {
          count: targets.length,
          tracked: targets.length - failed,
          failed,
        }));
      }
      await refreshCompetitors();
    } finally {
      setTrackingBusy((current) => ({
        ...current,
        ...Object.fromEntries(targets.map((competitor) => [competitor.id, false])),
      }));
      setTrackingAllBusy(false);
    }
  };

  const toggleCompetitor = (competitorId) => {
    setExpandedCompetitors((current) => {
      const next = new Set(current);
      if (next.has(competitorId)) next.delete(competitorId);
      else next.add(competitorId);
      return next;
    });
  };

  const toggleChannels = async (competitorId) => {
    setExpandedChannels((current) => {
      const next = new Set(current);
      if (next.has(competitorId)) next.delete(competitorId);
      else next.add(competitorId);
      return next;
    });
    if (accountsByCompetitor[competitorId]) return;
    try {
      const result = await listAccounts(competitorId);
      setAccountsByCompetitor((current) => ({ ...current, [competitorId]: result.accounts || [] }));
    } catch (caught) {
      showError(caught);
    }
  };

  const decideAccount = async (competitorId, accountId, status) => {
    try {
      const result = await setAccountValidation(accountId, status);
      setAccountsByCompetitor((current) => ({
        ...current,
        [competitorId]: (current[competitorId] || []).map((account) =>
          account.id === accountId ? result.account : account,
        ),
      }));
      await refreshCompetitors();
    } catch (caught) {
      showError(caught);
    }
  };

  const addSourceToCompetitor = async (competitorId, source) => {
    setSourceBusy((current) => ({ ...current, [competitorId]: true }));
    try {
      const result = await addAccount(competitorId, { ...source, validation_status: 'valid', confidence: 1 });
      setAccountsByCompetitor((current) => ({
        ...current,
        [competitorId]: [...(current[competitorId] || []), result.account],
      }));
      await refreshCompetitors();
    } catch (caught) {
      showError(caught);
    } finally {
      setSourceBusy((current) => ({ ...current, [competitorId]: false }));
    }
  };

  // Step 5 shows every tracked competitor's channels at once instead of the
  // per-competitor drawer step 4 uses, so make sure they're all loaded the
  // moment this step is reached rather than waiting for a click.
  useEffect(() => {
    if (step !== 5) return;
    trackedCompetitors
      .filter((competitor) => !accountsByCompetitor[competitor.id])
      .forEach((competitor) => {
        listAccounts(competitor.id)
          .then((result) => {
            setAccountsByCompetitor((current) => ({ ...current, [competitor.id]: result.accounts || [] }));
          })
          .catch(() => {});
      });
  }, [step, trackedCompetitors, accountsByCompetitor]);

  // Step 6: load the study's schedule once, when it is first reached.
  useEffect(() => {
    if (step < 6 || !studyId || scheduleForm) return undefined;
    let cancelled = false;
    getStudySchedule(studyId)
      .then(({ schedule }) => { if (!cancelled) setScheduleForm(scheduleFormFrom(schedule)); })
      .catch((caught) => { if (!cancelled) showError(caught); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, studyId, scheduleForm]);

  // Step 6 -> 7: save the schedule if it was edited.
  const continueFromSchedule = async () => {
    if (scheduleForm && !scheduleFormValid(scheduleForm)) return;
    setError('');
    setBusy(true);
    try {
      if (scheduleForm && scheduleDirty) {
        await saveStudySchedule(studyId, schedulePayloadFrom(scheduleForm));
        setScheduleDirty(false);
      }
      setStep(7);
    } catch (caught) {
      showError(caught);
    } finally {
      setBusy(false);
    }
  };

  const finish = () => navigate(`/competitors/${studyId}`);

  const rowAccounts = (competitor, accounts, { deletable }) => (
    <>
      {!accounts ? (
        <div className="cs-row-desc" style={{ padding: '8px 0' }}>{t(deletable ? 'competitors.loadingSources' : 'channels.loading')}</div>
      ) : (
        <>
          {!deletable && !accounts.length ? (
            <div className="cs-row-desc" style={{ padding: '8px 0' }}>{t('channels.none')}</div>
          ) : null}
          {accounts.map((account) => (
            <div key={account.id} className="cs-row">
              <div className="cs-row-main">
                <div className="cs-row-name">
                  {t(`platforms.${account.platform}`, { defaultValue: PLATFORM_LABELS[account.platform] || account.platform })}
                  {account.handle ? <>{' '}<span className="ltr-isolate" style={{ fontWeight: 400, color: 'var(--text-light)' }}>@{account.handle}</span></> : null}
                </div>
                <div className="cs-row-desc ltr-isolate">{account.url}</div>
              </div>
              <div className="cs-row-side">
                <span className={`cs-pill cs-pill-${account.validation_status}`}>
                  {t(`validationStatus.${account.validation_status}`, { defaultValue: account.validation_status })}
                </span>
                {account.validation_status !== 'rejected' ? (
                  <button
                    type="button"
                    className="cs-btn cs-btn-sm cs-btn-danger"
                    onClick={() => decideAccount(competitor.id, account.id, 'rejected')}
                  >
                    <Trash2 size={13} /> {t('channels.notTheirs')}
                  </button>
                ) : null}
              </div>
            </div>
          ))}
        </>
      )}
      <AddSourceRow
        busy={Boolean(sourceBusy[competitor.id])}
        onSubmit={(source) => addSourceToCompetitor(competitor.id, source)}
      />
    </>
  );

  return (
    <div className="cs-page cs-wizard">
      <div className="cs-head">
        <div>
          <h1>{t('page.title')}</h1>
          <p>{t('page.intro')}</p>
        </div>
      </div>

      <div className="cs-steps" role="list">
        {STEPS.map((item, index) => {
          const state = step === item.id ? ' cs-step-active' : step > item.id ? ' cs-step-done' : '';
          const Icon = item.icon;
          // Only steps already completed can be jumped back to - their data is
          // already loaded. A step not yet reached stays inert.
          const clickable = step > item.id;
          return (
            <div key={item.id} style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <button
                type="button"
                className={`cs-step${state}${clickable ? ' cs-step-clickable' : ''}`}
                role="listitem"
                aria-current={step === item.id}
                onClick={clickable ? () => setStep(item.id) : undefined}
                disabled={!clickable}
                title={clickable ? t('steps.backTo', { step: t(item.labelKey) }) : undefined}
              >
                <span className="cs-step-num">
                  {step > item.id ? <Check size={12} /> : formatNumber(index + 1)}
                </span>
                <Icon size={14} />
                <span>{t(item.labelKey)}</span>
              </button>
              {index < STEPS.length - 1 ? <ChevronRight size={14} className="cs-step-sep rtl-mirror" /> : null}
            </div>
          );
        })}
      </div>

      {error ? (
        <div className="cs-alert cs-alert-error" role="alert">
          <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 1 }} />
          <span dir="auto" style={{ flex: 1 }}>{error}</span>
          <button
            type="button"
            className="cs-btn cs-btn-sm cs-btn-ghost"
            onClick={() => setError('')}
            aria-label={t('common:actions.dismiss', { defaultValue: 'Dismiss' })}
          >
            <X size={13} />
          </button>
        </div>
      ) : null}

      {/* ---------------- Step 1: your business ---------------- */}
      {step === 1 ? (
        <div className="cs-panel">
          <h2 className="cs-panel-title"><Building2 size={16} /> {t('business.title')}</h2>
          <p className="cs-panel-hint">{t('business.hint')}</p>

          <div className="cs-field">
            <label className="cs-label">{t('business.label')}</label>
            <div className="cs-view-tabs" style={{ marginInline: 0, marginBottom: 4 }}>
              <button
                type="button"
                className={`cs-view-tab${businessMode === 'new' ? ' active' : ''}`}
                onClick={() => switchBusinessMode('new')}
              >
                <Plus size={13} /> {t('business.createNew')}
              </button>
              <button
                type="button"
                className={`cs-view-tab${businessMode === 'existing' ? ' active' : ''}`}
                onClick={() => switchBusinessMode('existing')}
              >
                <Search size={13} /> {t('business.chooseExisting')}
              </button>
            </div>
          </div>

          {businessMode === 'existing' ? (
            <div className="cs-field">
              <div style={{ position: 'relative' }}>
                <div className="cs-search-field">
                  <Search size={14} />
                  <input
                    value={businessSearch}
                    dir="auto"
                    placeholder={t('business.searchPlaceholder')}
                    onChange={(event) => setBusinessSearch(event.target.value)}
                  />
                </div>
                {filteredExistingBusinesses.length ? (
                  <div className="cs-dropdown" style={{ position: 'static', marginTop: 8 }}>
                    {filteredExistingBusinesses.map((item) => (
                      <button
                        key={item.id}
                        type="button"
                        className="cs-dropdown-item"
                        style={selectedBusinessId === item.id
                          ? { background: 'var(--surface-sunken)', fontWeight: 600 } : undefined}
                        onClick={() => chooseExistingBusiness(item)}
                      >
                        <bdi>{item.business_name}</bdi>
                        {item.business_website ? (
                          <span className="ltr-isolate" style={{ marginInlineStart: 8, fontWeight: 400, color: 'var(--text-light)' }}>
                            {item.business_website}
                          </span>
                        ) : null}
                      </button>
                    ))}
                  </div>
                ) : null}
              </div>

              {loadingBusinesses ? (
                <p className="cs-panel-hint"><Loader2 size={13} className="cs-spin" /> {t('business.loadingPast')}</p>
              ) : null}
              {!loadingBusinesses && !existingBusinesses.length ? (
                <p className="cs-panel-hint">{t('business.noPast')}</p>
              ) : null}
              {selectedBusinessProfile ? (
                <>
                  <div className="cs-alert cs-alert-info" style={{ marginTop: 10 }}>
                    <CheckCircle2 size={16} style={{ flexShrink: 0 }} />
                    <span>
                      <Trans
                        t={t}
                        i18nKey="business.reusing"
                        values={{ name: selectedBusinessProfile.name }}
                        components={{ strong: <strong dir="auto" /> }}
                      />
                    </span>
                  </div>
                  <CountryPicker
                    label={t('business.targetCountries')}
                    hint={t('business.targetCountriesCarriedHint')}
                    values={targetCountries}
                    onChange={setTargetCountries}
                  />
                </>
              ) : null}
            </div>
          ) : null}

          {businessMode === 'new' ? (
            <>
              <div className="cs-field">
                <label className="cs-label" htmlFor="cs-biz-name">{t('business.name')}</label>
                <input
                  id="cs-biz-name"
                  className="cs-input"
                  dir="auto"
                  value={business.name}
                  placeholder={t('business.namePlaceholder')}
                  onChange={(event) => setBusiness({ ...business, name: event.target.value })}
                />
              </div>

              <div className="cs-field">
                <label className="cs-label" htmlFor="cs-biz-site">
                  {t('business.website')}<span className="cs-label-hint">{t('business.websiteHint')}</span>
                </label>
                <input
                  id="cs-biz-site"
                  className="cs-input"
                  dir="ltr"
                  value={business.website}
                  placeholder="northwind.com"
                  onChange={(event) => setBusiness({ ...business, website: event.target.value })}
                />
              </div>

              <div className="cs-field">
                <label className="cs-label" htmlFor="cs-biz-desc">
                  {t('business.description')}<span className="cs-label-hint">{t('business.optional')}</span>
                </label>
                <textarea
                  id="cs-biz-desc"
                  className="cs-textarea"
                  dir="auto"
                  value={business.description}
                  placeholder={t('business.descriptionPlaceholder')}
                  onChange={(event) => setBusiness({ ...business, description: event.target.value })}
                />
              </div>

              <CountryPicker
                label={t('business.targetCountries')}
                hint={t('business.targetCountriesHint')}
                values={targetCountries}
                onChange={setTargetCountries}
              />
            </>
          ) : null}

          <div className="cs-field">
            <label className="cs-label" htmlFor="cs-study-name">
              {t('study.name')}<span className="cs-label-hint">{t('study.nameHint')}</span>
            </label>
            <input
              id="cs-study-name"
              className="cs-input"
              dir="auto"
              value={studyName}
              placeholder={business.name ? t('study.defaultName', { name: business.name }) : t('study.namePlaceholder')}
              onChange={(event) => setStudyName(event.target.value)}
            />
          </div>

          {busy && businessMode === 'new' && step1Mode === 'ai' ? (
            <div className="cs-panel" style={{ marginTop: 18, background: 'var(--surface-sunken)' }}>
              <StageList stages={SCRAPE_STAGES} />
            </div>
          ) : null}

          <div className="cs-wizard-foot">
            <div style={{ display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap' }}>
              <button type="button" className="cs-btn cs-btn-ghost" onClick={() => navigate('/competitors')} disabled={busy}>
                <ArrowLeft size={15} className="rtl-mirror" /> {t('common:actions.back')}
              </button>
              <span style={{ fontSize: '0.8rem', color: 'var(--text-light)' }}>
                {businessMode === 'existing' ? t('business.footReuse') : t('business.footRead')}
              </span>
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              {businessMode === 'existing' ? (
                <button
                  type="button"
                  className="cs-btn cs-btn-primary"
                  onClick={continueWithExistingBusiness}
                  disabled={!selectedBusinessProfile || busy}
                >
                  {busy ? <Loader2 size={15} className="cs-spin" /> : <ArrowRight size={15} className="rtl-mirror" />}
                  {busy ? t('common:actions.saving') : t('business.continueExisting')}
                </button>
              ) : (
                <>
                  <button type="button" className="cs-btn" onClick={submitBusinessManually} disabled={!canLeaveStep1 || busy}>
                    {busy && step1Mode === 'manual' ? <Loader2 size={15} className="cs-spin" /> : <Building2 size={15} />}
                    {t('business.writeManually')}
                  </button>
                  <button type="button" className="cs-btn cs-btn-primary" onClick={submitBusiness} disabled={!canLeaveStep1 || busy}>
                    {busy && step1Mode === 'ai' ? <Loader2 size={15} className="cs-spin" /> : <ArrowRight size={15} className="rtl-mirror" />}
                    {busy && step1Mode === 'ai' ? t('business.readingSite') : t('business.readWithAi')}
                  </button>
                </>
              )}
            </div>
          </div>
        </div>
      ) : null}

      {/* ---------------- Step 2: market context ---------------- */}
      {step === 2 && profile ? (
        <>
          {scrape?.status === 'success' ? (
            <div className="cs-alert cs-alert-info">
              <Globe size={16} style={{ flexShrink: 0 }} />
              <span>{t('context.readPages', { count: scrape.pages.length, chars: formatNumber(scrape.chars) })}</span>
            </div>
          ) : scrape ? (
            <div className="cs-alert cs-alert-warn" role="status">
              <AlertTriangle size={16} style={{ flexShrink: 0 }} />
              <span dir="auto">{scrape.error || t('errors.websiteUnreadable')}</span>
            </div>
          ) : siteNotRead ? (
            <div className="cs-alert cs-alert-info" role="status">
              <Globe size={16} style={{ flexShrink: 0 }} />
              <span>{t('business.offlineNote')}</span>
            </div>
          ) : null}

          <div className="cs-panel">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
              <div>
                <h2 className="cs-panel-title" style={{ marginBottom: 4 }}><Sparkles size={16} /> {t('context.title')}</h2>
                <p className="cs-panel-hint" style={{ marginBottom: 0 }}>{t('context.hint')}</p>
              </div>
              <button
                type="button"
                className="cs-btn"
                onClick={rerunContext}
                disabled={!business.name.trim() || contextBusy || busy}
              >
                {contextBusy ? <span className="cs-spinner" /> : <Sparkles size={15} />}
                {contextBusy ? t('business.readingSite') : t('context.rerun')}
              </button>
            </div>

            {contextBusy ? (
              <div className="cs-panel" style={{ marginTop: 14, background: 'var(--surface-sunken)' }}>
                <StageList stages={SCRAPE_STAGES} />
              </div>
            ) : null}

            {!contextBusy && generatedLanguageNeedsRefresh(profile, language) ? (
              <div className="cs-alert cs-alert-warn" role="status" style={{ marginTop: 14 }}>
                {t('context.languageMismatch')}
              </div>
            ) : null}

            <div className="cs-grid-2">
              <div className="cs-field">
                <label className="cs-label" htmlFor="cs-industry">{t('context.industry')}</label>
                <input id="cs-industry" className="cs-input" dir={generatedTextDirection(profile.generated_language)} value={profile.industry || ''}
                  onChange={(event) => setProfile({ ...profile, industry: event.target.value })} />
              </div>
              <div className="cs-field">
                <label className="cs-label" htmlFor="cs-market">{t('context.market')}</label>
                <input id="cs-market" className="cs-input" dir={generatedTextDirection(profile.generated_language)} value={profile.market || ''}
                  onChange={(event) => setProfile({ ...profile, market: event.target.value })} />
              </div>
            </div>

            <div className="cs-field">
              <label className="cs-label" htmlFor="cs-positioning">{t('context.positioning')}</label>
              <input id="cs-positioning" className="cs-input" dir={generatedTextDirection(profile.generated_language)} value={profile.positioning || ''}
                onChange={(event) => setProfile({ ...profile, positioning: event.target.value })} />
            </div>

            <ListEditor label={t('context.offerings')} values={profile.offerings}
              placeholder={t('context.offeringsPlaceholder')}
              onChange={(offerings) => setProfile({ ...profile, offerings })} />
            <ListEditor label={t('context.audience')} values={profile.audience}
              placeholder={t('context.audiencePlaceholder')}
              onChange={(audience) => setProfile({ ...profile, audience })} />
            <ListEditor label={t('context.differentiators')} hint={t('context.differentiatorsHint')}
              values={profile.differentiators} placeholder={t('context.differentiatorsPlaceholder')}
              onChange={(differentiators) => setProfile({ ...profile, differentiators })} />

            <div className="cs-field">
              <label className="cs-label" htmlFor="cs-context">{t('context.summary')}</label>
              <textarea id="cs-context" className="cs-textarea" dir={generatedTextDirection(profile.generated_language)} style={{ minHeight: 110 }}
                value={profile.context_summary || ''}
                onChange={(event) => setProfile({ ...profile, context_summary: event.target.value })} />
            </div>

            <div className="cs-wizard-foot">
              <button type="button" className="cs-btn cs-btn-ghost" onClick={() => setStep(1)} disabled={busy || contextBusy}>
                <ArrowLeft size={15} className="rtl-mirror" /> {t('common:actions.back')}
              </button>
              <button type="button" className="cs-btn cs-btn-primary" onClick={submitContext} disabled={busy || contextBusy}>
                {busy ? <span className="cs-spinner" /> : <ArrowRight size={15} className="rtl-mirror" />}
                {busy ? t('common:actions.saving') : t('context.continueCultural')}
              </button>
            </div>
          </div>
        </>
      ) : null}

      {/* ---------------- Step 3: cultural analysis ---------------- */}
      {step === 3 ? (
        <div className="cs-panel">
          <h2 className="cs-panel-title"><Users size={16} /> {t('cultural.title')}</h2>
          <p className="cs-panel-hint">{t('cultural.hint')}</p>

          {!targetCountries.length ? (
            <p className="cs-panel-hint" role="note">{t('cultural.needsCountries')}</p>
          ) : null}

          <button type="button" className="cs-btn cs-btn-primary" onClick={runCultural} disabled={culturalBusy || !targetCountries.length}>
            {culturalBusy ? <span className="cs-spinner" /> : <Sparkles size={15} />}
            {culturalBusy ? t('cultural.analyzing') : culturalAnalysis ? t('context.rerun') : t('cultural.run')}
          </button>

          {culturalBusy ? (
            <div className="cs-panel" style={{ marginTop: 14, background: 'var(--surface-sunken)' }}>
              <StageList stages={CULTURAL_STAGES} />
            </div>
          ) : null}

          {!culturalBusy && culturalAnalysis ? (
            culturalAnalysis.status === 'success' || culturalAnalysis.summary ? (
              <div style={{ marginTop: 18, display: 'flex', flexDirection: 'column', gap: 16 }}>
                {generatedLanguageNeedsRefresh(culturalAnalysis, language) ? (
                  <div className="cs-alert cs-alert-warn" role="status">
                    {t('cultural.languageMismatch')}
                  </div>
                ) : null}
                <div className="cs-field" style={{ marginBottom: 0 }}>
                  <label className="cs-label">{t('cultural.summary')}</label>
                  <p dir={generatedTextDirection(culturalAnalysis.generated_language)} style={{ margin: 0, fontSize: '0.88rem', lineHeight: 1.55 }}>{culturalAnalysis.summary}</p>
                </div>
                {[
                  ['cultural.successFactors', culturalAnalysis.success_factors],
                  ['cultural.benefits', culturalAnalysis.benefits],
                  ['cultural.challenges', culturalAnalysis.challenges],
                  ['cultural.insights', culturalAnalysis.insights],
                ].map(([labelKey, items]) => (
                  Array.isArray(items) && items.length ? (
                    <div key={labelKey} className="cs-field" style={{ marginBottom: 0 }}>
                      <label className="cs-label">{t(labelKey)}</label>
                      <ul style={{ margin: 0, paddingInlineStart: 20, fontSize: '0.86rem', lineHeight: 1.6 }}>
                        {items.map((item, index) => <li key={index} dir={generatedTextDirection(culturalAnalysis.generated_language)}>{item}</li>)}
                      </ul>
                    </div>
                  ) : null
                ))}
              </div>
            ) : (
              <div className="cs-alert cs-alert-error" role="alert" style={{ marginTop: 14 }}>
                <AlertTriangle size={16} style={{ flexShrink: 0 }} />
                <span dir="auto">{culturalAnalysis.error || t('errors.analysisNotGenerated')}</span>
              </div>
            )
          ) : null}

          <div className="cs-wizard-foot">
            <button type="button" className="cs-btn cs-btn-ghost" onClick={() => setStep(2)} disabled={busy || culturalBusy}>
              <ArrowLeft size={15} className="rtl-mirror" /> {t('common:actions.back')}
            </button>
            <button type="button" className="cs-btn cs-btn-primary" onClick={() => setStep(4)} disabled={culturalBusy}>
              <ArrowRight size={15} className="rtl-mirror" /> {culturalAnalysis ? t('common:actions.continue') : t('cultural.skip')}
            </button>
          </div>
        </div>
      ) : null}

      {/* ---------------- Step 4: competitors ---------------- */}
      {step === 4 ? (
        <>
          <div className="cs-panel">
            <h2 className="cs-panel-title"><Building2 size={16} /> {t('competitors.addTitle')}</h2>
            <p className="cs-panel-hint">{t('competitors.addHint')}</p>
            <AddCompetitorForm onSubmit={handleAddManualCompetitor} busy={addingManual} />
            <div className="cs-field" style={{ marginTop: 14, marginBottom: 0 }}>
              <input
                ref={importInputRef}
                type="file"
                accept=".jsonl,.ndjson,application/x-ndjson"
                onChange={handleImportFile}
                style={{ display: 'none' }}
              />
              <button
                type="button"
                className="cs-btn cs-btn-sm"
                onClick={() => importInputRef.current?.click()}
                disabled={importingCompetitors}
                title={t('competitors:shared.importJsonlTitle')}
              >
                {importingCompetitors ? <Loader2 size={14} className="cs-spin" /> : <Upload size={14} />}
                {importingCompetitors ? t('competitors:shared.importingEllipsis') : t('competitors:onboarding.step1.importJsonl')}
              </button>
            </div>
          </div>

          <div className="cs-panel">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
              <div>
                <h2 className="cs-panel-title" style={{ marginBottom: 4 }}>
                  <Sparkles size={16} /> {t('competitors.suggestTitle')}
                </h2>
                <p className="cs-panel-hint" style={{ marginBottom: 0 }}>{t('competitors.suggestHint')}</p>
              </div>
              {online ? (
                <button type="button" className="cs-btn" onClick={runAiSuggest} disabled={discovering}>
                  {discovering ? <span className="cs-spinner" /> : <Sparkles size={15} />}
                  {discovering ? t('competitors.suggesting') : t('competitors.suggest')}
                </button>
              ) : null}
            </div>
            {!online ? (
              <p className="cs-panel-hint" role="note" style={{ marginTop: 10, marginBottom: 0 }}>
                {t('competitors:online.offNotice')}
              </p>
            ) : null}

            {discovering ? (
              <div className="cs-panel" style={{ marginTop: 14, background: 'var(--surface-sunken)' }}>
                <StageList stages={DISCOVERY_STAGES} />
              </div>
            ) : null}
            {discovering ? <DiscoveryRunLog logs={discoveryLogs} active={discovering} /> : null}

            {rejected.length ? (
              <details style={{ marginTop: 16 }}>
                <summary style={{ cursor: 'pointer', fontSize: '0.82rem', color: 'var(--text-light)' }}>
                  {t('competitors.rejectedSummary', { count: rejected.length })}
                </summary>
                <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 6 }}>
                  {rejected.map((item) => (
                    <div key={item.name} style={{ fontSize: '0.81rem', color: 'var(--text-light)' }}>
                      <strong dir="auto" style={{ color: 'var(--text-dark)' }}>{competitorName(item)}</strong>
                      {' - '}
                      <bdi>{translateRejectionReason(item, t)}</bdi>
                    </div>
                  ))}
                </div>
              </details>
            ) : null}
          </div>

          <div className="cs-panel">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
              <div>
                <h2 className="cs-panel-title" style={{ marginBottom: 4 }}><Radar size={16} /> {t('competitors.listTitle')}</h2>
                <p className="cs-panel-hint" style={{ marginBottom: 0 }}>
                  <Trans
                    t={t}
                    i18nKey="competitors.trackedSummary"
                    values={{ tracked: formatNumber(trackedCompetitors.length) }}
                    components={{ strong: <strong /> }}
                  />
                </p>
              </div>
              {competitors.length > 1 ? (
                <button
                  type="button"
                  className="cs-btn cs-btn-sm"
                  onClick={() => setExpandedCompetitors(
                    expandedCompetitors.size ? new Set() : new Set(competitors.map((c) => c.id)),
                  )}
                >
                  <ChevronDown size={13} /> {expandedCompetitors.size ? t('competitors.collapseAll') : t('competitors.expandAll')}
                </button>
              ) : null}
              {untrackedCompetitors.length ? (
                <button type="button" className="cs-btn cs-btn-sm" onClick={trackAllCompetitors} disabled={trackingAllBusy}>
                  {trackingAllBusy ? <span className="cs-spinner" /> : <Check size={13} />}
                  {trackingAllBusy
                    ? t('competitors.trackingAll')
                    : t('competitors.trackAll', { total: formatNumber(untrackedCompetitors.length) })}
                </button>
              ) : null}
            </div>

            {!competitors.length ? (
              <div className="cs-empty">
                <div className="cs-empty-icon"><Search size={20} /></div>
                <h3>{t('competitors.emptyTitle')}</h3>
                <p>{t('competitors.emptyHint')}</p>
              </div>
            ) : (
              <div className="cs-rows">
                {competitors.map((competitor) => {
                  const channelsOpen = expandedChannels.has(competitor.id);
                  const detailsOpen = expandedCompetitors.has(competitor.id);
                  const accounts = accountsByCompetitor[competitor.id];
                  const isManual = competitor.discovery_source === 'manual';
                  const tracked = competitor.status === 'tracked';
                  return (
                    <div key={competitor.id}>
                      <div className={`cs-row${tracked ? ' cs-row-selected' : ''}`}>
                        <button
                          type="button"
                          className="cs-btn cs-btn-sm"
                          onClick={() => toggleCompetitor(competitor.id)}
                          aria-expanded={detailsOpen}
                          aria-label={detailsOpen ? t('competitors.collapse') : t('competitors.expand')}
                          title={detailsOpen ? t('competitors.collapse') : t('competitors.expand')}
                          style={{ padding: 4 }}
                        >
                          {detailsOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} className="rtl-mirror" />}
                        </button>
                        <span className="cs-row-rank">{competitor.size_rank != null ? formatNumber(competitor.size_rank) : '-'}</span>
                        <div
                          className="cs-avatar"
                          style={{ background: avatarGradient(competitor.name), width: 30, height: 30, fontSize: '0.72rem' }}
                          aria-hidden="true"
                        >
                          {initials(competitorName(competitor))}
                        </div>
                        <div className="cs-row-main">
                          <div className="cs-row-name" dir="auto">{competitorName(competitor)}</div>
                          {detailsOpen ? (
                            <div className="cs-row-desc" dir={generatedTextDirection(competitor.generated_language)}>
                              {competitor.description || competitor.size_signals?.why_competitor || competitor.domain || '-'}
                            </div>
                          ) : null}
                          {generatedLanguageNeedsRefresh(competitor, language) ? (
                            <div className="cs-row-desc" style={{ color: 'var(--warning)' }}>
                              {t('competitors.languageMismatch')}
                            </div>
                          ) : null}
                        </div>
                        <div className="cs-row-side">
                          {detailsOpen ? (
                            <>
                              <span className={`cs-pill ${isManual ? 'cs-pill-manual' : 'cs-pill-ai'}`}>
                                {isManual ? t('competitors.origin.manual') : t('competitors.origin.ai')}
                              </span>
                              {competitor.country ? (
                                <span className="cs-pill cs-pill-signal" title={t('competitors.basedInTitle')}>
                                  {t('competitors.basedIn', { country: countryLabel(competitor.country) })}
                                </span>
                              ) : null}
                              {Array.isArray(competitor.operates_in_countries) && competitor.operates_in_countries.length ? (
                                <span className="cs-pill cs-pill-signal" title={t('competitors.competesInTitle')}>
                                  {t('competitors.competesIn', {
                                    countries: new Intl.ListFormat(language, { style: 'long', type: 'conjunction' })
                                      .format(competitor.operates_in_countries.map(countryLabel)),
                                  })}
                                </span>
                              ) : null}
                              {competitor.size_tier ? (
                                <span className={`cs-pill cs-pill-${competitor.size_tier}`}>
                                  {t(`sizeTiers.${competitor.size_tier}`, {
                                    defaultValue: SIZE_TIER_LABELS[competitor.size_tier] || competitor.size_tier,
                                  })}
                                </span>
                              ) : null}
                              <button type="button" className="cs-btn cs-btn-sm" onClick={() => toggleChannels(competitor.id)}>
                                <Link2 size={13} /> {channelsOpen ? t('competitors.hideSources') : t('competitors.sources')}
                              </button>
                            </>
                          ) : null}
                          <button
                            type="button"
                            className={`cs-btn cs-btn-sm${tracked ? ' cs-btn-primary' : ''}`}
                            onClick={() => toggleTracking(competitor)}
                            disabled={Boolean(trackingBusy[competitor.id])}
                          >
                            {trackingBusy[competitor.id] ? (
                              <span className="cs-spinner" />
                            ) : tracked ? (
                              <><Check size={13} /> {t('competitors.tracking')}</>
                            ) : (
                              t('competitors.track')
                            )}
                          </button>
                        </div>
                      </div>

                      {detailsOpen && channelsOpen ? (
                        <div className="cs-rows" style={{ marginInlineStart: 30, marginBottom: 14 }}>
                          {rowAccounts(competitor, accounts, { deletable: true })}
                        </div>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            )}

            {findingChannels ? (
              <div className="cs-panel" style={{ marginTop: 14, background: 'var(--surface-sunken)' }}>
                <StageList stages={CHANNEL_STAGES} />
              </div>
            ) : null}
            {findingChannels ? <DiscoveryRunLog logs={discoveryLogs} active={findingChannels} /> : null}

            <div className="cs-wizard-foot">
              <button type="button" className="cs-btn cs-btn-ghost" onClick={() => setStep(3)} disabled={busy}>
                <ArrowLeft size={15} className="rtl-mirror" /> {t('common:actions.back')}
              </button>
              <button
                type="button"
                className="cs-btn cs-btn-primary"
                onClick={continueToChannels}
                disabled={busy || findingChannels || !trackedCompetitors.length}
              >
                {findingChannels ? <Loader2 size={15} className="cs-spin" /> : <ArrowRight size={15} className="rtl-mirror" />}
                {findingChannels
                  ? t('competitors.findingChannels')
                  : t('competitors.continueWith', { count: trackedCompetitors.length })}
              </button>
            </div>
          </div>
        </>
      ) : null}

      {/* ---------------- Step 5: review channels ---------------- */}
      {step === 5 ? (
        <div className="cs-panel">
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
            <div>
              <h2 className="cs-panel-title" style={{ marginBottom: 4 }}><Link2 size={16} /> {t('channels.title')}</h2>
              <p className="cs-panel-hint" style={{ marginBottom: 0 }}>{t('channels.hint')}</p>
            </div>
            {online && channellessTracked > 0 ? (
              <button type="button" className="cs-btn cs-btn-sm" onClick={findMoreChannels} disabled={findingChannels}>
                {findingChannels ? <span className="cs-spinner" /> : <Search size={13} />}
                {findingChannels
                  ? t('channels.finding')
                  : t('channels.findMore', { total: formatNumber(channellessTracked) })}
              </button>
            ) : null}
          </div>
          {!online ? (
            <p className="cs-panel-hint" role="note" style={{ marginTop: 10, marginBottom: 0 }}>
              {t('competitors:online.offNotice')}
            </p>
          ) : null}

          {findingChannels ? (
            <div className="cs-panel" style={{ marginTop: 14, background: 'var(--surface-sunken)' }}>
              <StageList stages={CHANNEL_STAGES} />
            </div>
          ) : null}
          {findingChannels ? <DiscoveryRunLog logs={discoveryLogs} active={findingChannels} /> : null}

          {!findingChannels && !trackedCompetitors.length ? (
            <div className="cs-empty">
              <div className="cs-empty-icon"><Link2 size={20} /></div>
              <h3>{t('channels.emptyTitle')}</h3>
              <p>{t('channels.emptyHint')}</p>
            </div>
          ) : null}

          {!findingChannels ? trackedCompetitors.map((competitor) => (
            <div key={competitor.id} style={{ marginBottom: 20 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
                <div
                  className="cs-avatar"
                  style={{ background: avatarGradient(competitor.name), width: 26, height: 26, fontSize: '0.68rem' }}
                  aria-hidden="true"
                >
                  {initials(competitorName(competitor))}
                </div>
                <strong dir="auto" style={{ fontSize: '0.88rem' }}>{competitorName(competitor)}</strong>
              </div>
              <div className="cs-rows" style={{ marginInlineStart: 30 }}>
                {rowAccounts(competitor, accountsByCompetitor[competitor.id], { deletable: false })}
              </div>
            </div>
          )) : null}

          <div className="cs-wizard-foot">
            <button type="button" className="cs-btn cs-btn-ghost" onClick={() => setStep(4)} disabled={busy}>
              <ArrowLeft size={15} className="rtl-mirror" /> {t('common:actions.back')}
            </button>
            <button type="button" className="cs-btn cs-btn-primary" onClick={() => setStep(6)} disabled={busy}>
              <ArrowRight size={15} className="rtl-mirror" /> {t('common:actions.continue')}
            </button>
          </div>
        </div>
      ) : null}

      {/* ---------------- Step 6: schedule ---------------- */}
      {step === 6 ? (
        <div className="cs-panel">
          <h2 className="cs-panel-title"><CalendarClock size={16} /> {t('schedule.title')}</h2>
          <p className="cs-panel-hint">{t('schedule.hint', { count: trackedCompetitors.length })}</p>
          {!online ? (
            <p className="cs-panel-hint" role="note">{t('competitors:online.scheduleOffNote')}</p>
          ) : null}
          {scheduleForm ? (
            <RunAutomaticallyCard
              form={scheduleForm}
              onChange={(next) => { setScheduleForm(next); setScheduleDirty(true); }}
              disabled={busy}
            />
          ) : (
            <div className="cs-skeleton" style={{ height: 120 }} />
          )}

          <div className="cs-wizard-foot">
            <button type="button" className="cs-btn cs-btn-ghost" onClick={() => setStep(5)} disabled={busy}>
              <ArrowLeft size={15} className="rtl-mirror" /> {t('common:actions.back')}
            </button>
            <button
              type="button"
              className="cs-btn cs-btn-primary"
              onClick={continueFromSchedule}
              disabled={busy || (scheduleForm != null && !scheduleFormValid(scheduleForm))}
            >
              {busy ? <span className="cs-spinner" /> : <ArrowRight size={15} className="rtl-mirror" />}
              {t('schedule.continueDocuments')}
            </button>
          </div>
        </div>
      ) : null}

      {/* ---------------- Step 7: documents (optional) ---------------- */}
      {step === LAST_STEP ? (
        <>
          <div className="cs-panel" style={{ marginBottom: 0 }}>
            <h2 className="cs-panel-title">
              <FileText size={16} /> {t('competitors:onboarding.step3.heading')}
              <span className="cs-label-hint" style={{ marginInlineStart: 6 }}>{t('competitors:onboarding.step3.optionalBadge')}</span>
            </h2>
            <p className="cs-panel-hint" style={{ marginBottom: 0 }}>{t('competitors:onboarding.step3.hint')}</p>
          </div>
          <DocumentsPanel studyId={studyId} />
          <div className="cs-wizard-foot">
            <button type="button" className="cs-btn cs-btn-ghost" onClick={() => setStep(6)}>
              <ArrowLeft size={15} className="rtl-mirror" /> {t('common:actions.back')}
            </button>
            <button type="button" className="cs-btn cs-btn-primary" onClick={finish}>
              <CheckCircle2 size={15} /> {t('competitors:onboarding.step3.finish')}
            </button>
          </div>
        </>
      ) : null}
    </div>
  );
}
