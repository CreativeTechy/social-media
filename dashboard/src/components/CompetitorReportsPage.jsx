/**
 * A competitor study's reports (`/competitors/:studyId/reports`), reached from
 * the study page's Reports button: every finding as a card grid or a list,
 * filtered by impact, text, date range or analysis run.
 *
 * Each card answers the same three questions in the same order, so the eye learns
 * the shape once: what they're up to, how it affects us, what to do. Cards are
 * ordered by impact then competitor size, because the point of the screen is to
 * put the thing worth acting on first rather than the most recent thing.
 *
 * Clicking a card opens the full report. The card is a genuine <button> so it is
 * keyboard-reachable, since the whole surface is the click target.
 *
 * A run started on the study page lands here with its outcome in the route
 * state (`notice`), shown the same way as a run started from this page.
 */

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import {
  Activity, AlertTriangle, Check, ChevronRight, Download, Languages, Layers, LayoutGrid, Lightbulb, List,
  Search, Sparkles, Target, X,
} from 'lucide-react';
import {
  IMPACT_LABELS, SIZE_TIER_LABELS, avatarGradient, exportAnalysisRunReportPdf, getStudy, initials,
  listCompetitors, listFindings,
} from '../api/competitorApi.js';
import { formatDate, formatRelativeTime, formatTime } from '../lib/i18nFormat.js';
import {
  DEFAULT_LOCALE, LOCALE_NATIVE_NAMES, SUPPORTED_LOCALES, isRtlLocale, isSupportedLocale,
} from '../i18n/locales.js';
import {
  RunAnalysisButton, RunAnalysisChoiceModal, RunAnalysisLog,
} from './CompetitorRunAnalysis.jsx';
import { useRunAnalysis } from '../useRunAnalysis.js';
import { rejectionReasonsList, runNotice, skipReasonText } from '../lib/competitorAnalysisLog.js';
import { formatStoredMessage } from '../lib/storedMessage.js';
import '../styles/Competitors.css';

function impactLabel(t, level) {
  return t(`labels.impact.${level}`, { defaultValue: IMPACT_LABELS[level] || level });
}

function sizeTierLabel(t, tier) {
  return t(`labels.sizeTier.${tier}`, { defaultValue: SIZE_TIER_LABELS[tier] || tier });
}

/** Localized replacement for useRunAnalysis.js's analysisRunTitle() - same
 *  shape ("Analysis #N: <date> <time>"), but translated and using the shared
 *  locale-aware date formatters instead of an implicit browser locale. */
function analysisRunTitle(t, locale, run) {
  const value = run?.finished_at || run?.started_at;
  const date = value ? new Date(value) : null;
  if (!date || Number.isNaN(date.getTime())) return t('workspace.analysisRunFallback');
  const formatted = `${formatDate(date, locale, { month: 'short', day: 'numeric' })} ${formatTime(date, locale)}`;
  return t('workspace.analysisRunLabel', { number: run?.sequence_number ?? '?', date: formatted });
}

function FindingCard({ finding, onOpen, t, locale }) {
  const competitorName = finding.competitor_display_name || finding.competitor_name;
  const actions = Array.isArray(finding.actions) ? finding.actions : [];
  const signals = Array.isArray(finding.signals) ? finding.signals : [];
  const evidence = Array.isArray(finding.evidence) ? finding.evidence : [];

  return (
    <button type="button" className="cs-card" onClick={() => onOpen(finding.id)}>
      <span className={`cs-card-spine cs-card-spine-${finding.impact_level}`} aria-hidden="true" />
      <div className="cs-card-body">
        <div className="cs-card-top">
          <div className="cs-card-competitor">
            <span className="cs-avatar" style={{ background: avatarGradient(finding.competitor_name) }} aria-hidden="true">
              {initials(competitorName)}
            </span>
            <div style={{ minWidth: 0 }}>
              <p className="cs-card-name" dir="auto">{competitorName}</p>
              <p className="cs-card-domain" dir="auto">
                {finding.competitor_domain || '-'}
                {finding.size_tier ? ` · ${sizeTierLabel(t, finding.size_tier)}` : ''}
              </p>
            </div>
          </div>
          <span className={`cs-pill cs-pill-${finding.impact_level}`}>
            {impactLabel(t, finding.impact_level)}
          </span>
        </div>

        <h3 className="cs-card-headline" dir="auto">{finding.headline}</h3>

        <div className="cs-answer">
          <span className="cs-answer-label"><Activity size={11} /> {t('shared.whatTheyreUpTo')}</span>
          <p className="cs-answer-text cs-answer-clamp" dir="auto">{finding.whats_up}</p>
        </div>

        <div className="cs-answer">
          <span className="cs-answer-label"><Target size={11} /> {t('shared.howItAffectsUs')}</span>
          <p className="cs-answer-text cs-answer-clamp" dir="auto">{finding.impact}</p>
        </div>

        {actions.length ? (
          <div className="cs-answer">
            <span className="cs-answer-label"><Lightbulb size={11} /> {t('shared.suggestedActions')}</span>
            <ul className="cs-actions-preview">
              {actions.slice(0, 2).map((item, index) => (
                <li key={index} dir="auto">{item.action}</li>
              ))}
            </ul>
            {actions.length > 2 ? (
              <span style={{ fontSize: '0.79rem', color: 'var(--text-light)', paddingLeft: 17 }}>
                {t('workspace.moreActions', { count: actions.length - 2 })}
              </span>
            ) : null}
          </div>
        ) : null}

        {signals.length ? (
          <div className="cs-pills">
            {signals.slice(0, 4).map((signal) => (
              <span key={signal} className="cs-pill cs-pill-signal" dir="auto">{signal}</span>
            ))}
          </div>
        ) : null}

        <div className="cs-card-foot">
          <span>
            {t('workspace.sourceCount', { count: finding.story_count })}
            {evidence.length ? ` · ${t('workspace.citedCount', { count: evidence.length })}` : ''}
            {finding.generated_at ? ` · ${formatRelativeTime(finding.generated_at, locale)}` : ''}
          </span>
          <span className="cs-card-foot-open">{t('workspace.fullReport')} <ChevronRight size={13} className="rtl-mirror" /></span>
        </div>
      </div>
    </button>
  );
}

function FindingRow({ finding, onOpen, t, locale }) {
  const competitorName = finding.competitor_display_name || finding.competitor_name;
  const evidence = Array.isArray(finding.evidence) ? finding.evidence : [];

  return (
    <button type="button" className="cs-finding-row" onClick={() => onOpen(finding.id)}>
      <span className={`cs-pill cs-pill-${finding.impact_level}`}>
        {impactLabel(t, finding.impact_level)}
      </span>
      <span className="cs-avatar cs-finding-row-avatar" style={{ background: avatarGradient(finding.competitor_name) }} aria-hidden="true">
        {initials(competitorName)}
      </span>
      <span className="cs-finding-row-main">
        <span className="cs-finding-row-name" dir="auto">{competitorName}</span>
        <span className="cs-finding-row-headline" dir="auto">{finding.headline}</span>
      </span>
      <span className="cs-finding-row-meta">
        {t('workspace.sourceCount', { count: finding.story_count })}
        {evidence.length ? ` · ${t('workspace.citedCount', { count: evidence.length })}` : ''}
        {finding.generated_at ? ` · ${formatRelativeTime(finding.generated_at, locale)}` : ''}
      </span>
      <ChevronRight size={15} className="cs-finding-row-chevron rtl-mirror" />
    </button>
  );
}

export default function CompetitorReportsPage() {
  const { t, i18n } = useTranslation('competitors');
  const { t: tErrors } = useTranslation('errors');
  const locale = i18n.language;
  const { studyId } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  // The findings' own output-language choice - deliberately separate state
  // from the interface locale. Defaults to the interface locale at mount, but
  // doesn't silently follow it afterwards.
  const [reportLocale, setReportLocale] = useState(
    () => (isSupportedLocale(i18n.language) ? i18n.language : DEFAULT_LOCALE),
  );

  const IMPACT_FILTERS = [
    { key: '', label: t('workspace.impactFilters.all') },
    { key: 'high', label: t('workspace.impactFilters.high') },
    { key: 'medium', label: t('workspace.impactFilters.medium') },
    { key: 'low', label: t('workspace.impactFilters.low') },
  ];

  const VIEW_MODES = [
    { value: 'card', label: t('shared.viewModes.card'), icon: LayoutGrid },
    { value: 'list', label: t('shared.viewModes.list'), icon: List },
  ];

  const [study, setStudy] = useState(null);
  const [trackedCount, setTrackedCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState(() => location.state?.notice || null);
  const [findings, setFindings] = useState([]);
  const [impact, setImpact] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [search, setSearch] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  // Filters the reports by which analysis run generated the evidence. Not
  // defaulted to the latest run: opening the list shows everything on file
  // until the user asks to narrow it.
  const [findingsRunId, setFindingsRunId] = useState(null);
  const [findingsLoading, setFindingsLoading] = useState(false);
  const [findingsError, setFindingsError] = useState('');
  const [exportingRunReport, setExportingRunReport] = useState(false);
  const [exportRunReportError, setExportRunReportError] = useState('');
  const [viewMode, setViewMode] = useState(() => {
    try {
      return window.localStorage.getItem('competitors-view-mode') === 'list' ? 'list' : 'card';
    } catch {
      return 'card';
    }
  });

  // A run's notice arrives once, through the route state; drop it from the
  // history entry so a reload or a back-navigation doesn't show it again.
  const hasStateNotice = Boolean(location.state?.notice);
  useEffect(() => {
    if (hasStateNotice) navigate(location.pathname, { replace: true, state: null });
  }, [hasStateNotice, location.pathname, navigate]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError('');
      try {
        const [detail, competitorList] = await Promise.all([getStudy(studyId), listCompetitors(studyId)]);
        if (cancelled) return;
        setStudy(detail.study);
        setTrackedCount((competitorList.competitors || []).filter((item) => item.status === 'tracked').length);
      } catch (caught) {
        if (!cancelled) setError(caught.message);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // Refetch on a language switch: the study's display_name is translated.
  }, [studyId, i18n.language]);

  // Debounce the free-text search, so every keystroke doesn't fire a request.
  useEffect(() => {
    const timer = setTimeout(() => setSearch(searchInput.trim()), 250);
    return () => clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    if (!studyId) return undefined;
    let cancelled = false;
    (async () => {
      setFindingsLoading(true);
      setFindingsError('');
      try {
        const result = await listFindings(studyId, {
          impact: impact || undefined,
          search: search || undefined,
          // Mutually exclusive on the server too: a specific run already
          // names a fixed set of evidence.
          date_from: findingsRunId ? undefined : (dateFrom || undefined),
          date_to: findingsRunId ? undefined : (dateTo || undefined),
          analysis_run_id: findingsRunId || undefined,
          locale: reportLocale,
        });
        if (!cancelled) setFindings(result.findings || []);
      } catch (caught) {
        if (!cancelled) setFindingsError(caught.message);
      } finally {
        if (!cancelled) setFindingsLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [studyId, impact, search, dateFrom, dateTo, findingsRunId, reportLocale]);

  const hasFindingFilters = Boolean(impact || search || dateFrom || dateTo || findingsRunId);

  const clearFindingFilters = () => {
    setImpact('');
    setSearchInput('');
    setSearch('');
    setDateFrom('');
    setDateTo('');
    setFindingsRunId(null);
  };

  const handleExportRunReport = async () => {
    if (!findingsRunId || exportingRunReport) return;
    setExportingRunReport(true);
    setExportRunReportError('');
    try {
      const blob = await exportAnalysisRunReportPdf(studyId, findingsRunId);
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = `competitor-analysis-${findingsRunId}-consolidated.pdf`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (caught) {
      setExportRunReportError(caught.message);
    } finally {
      setExportingRunReport(false);
    }
  };

  const changeViewMode = (mode) => {
    setViewMode(mode);
    try {
      window.localStorage.setItem('competitors-view-mode', mode);
    } catch {
      // ignore - persistence is a nicety, not a requirement
    }
  };

  const run = useRunAnalysis(studyId, {
    onSuccess: (result) => {
      setFindings(result.findings || []);
      setNotice(runNotice(result));
      clearFindingFilters();
    },
    // A run's stored error is a coded message (lib/storedMessage.js).
    onError: (message) => setError(formatStoredMessage(tErrors, message, { language: i18n.language })),
  });

  const openReport = (id) => navigate(`/competitors/${studyId}/reports/${id}`, { state: { reportLocale } });

  if (loading) {
    return (
      <div className="cs-page">
        <div className="cs-skeleton" style={{ height: 34, width: 280, marginBottom: 12 }} />
        <div className="cs-skeleton" style={{ height: 18, width: 460, marginBottom: 28 }} />
        <div className="cs-card-grid">
          {[0, 1, 2].map((key) => (
            <div key={key} className="cs-skeleton" style={{ height: 300 }} />
          ))}
        </div>
      </div>
    );
  }

  const studyName = (study?.display_name || study?.name) || t('shared.competitorStudyFallback');

  return (
    <div className="cs-page">
      <div className="cs-head">
        <div>
          <Link to={`/competitors/${studyId}`} className="cs-link-back">
            <ChevronRight size={14} className="rtl-mirror" style={{ transform: 'rotate(180deg)' }} /> {t('studyNav.backToStudy')}
          </Link>
          <h1 dir="auto">{studyName} — {t('shared.reports')}</h1>
          <p>{t('workspace.reports.hint')}</p>
        </div>
        <div className="cs-head-actions">
          <RunAnalysisButton run={run} label={t('runAnalysis.runAnalysisLabel')} />
        </div>
      </div>

      <RunAnalysisLog run={run} />

      {error ? (
        <div className="cs-alert cs-alert-error">
          <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 1 }} /> <span dir="auto">{error}</span>
        </div>
      ) : null}

      {exportRunReportError ? (
        <div className="cs-alert cs-alert-error">
          <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 1 }} /> <span dir="auto">{exportRunReportError}</span>
        </div>
      ) : null}

      {findingsError ? (
        <div className="cs-alert cs-alert-error">
          <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 1 }} /> <span dir="auto">{findingsError}</span>
        </div>
      ) : null}

      {notice ? (
        <div className="cs-alert cs-alert-info">
          <Check size={16} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>
            {t('workspace.notice.reportsGenerated', { count: notice.generated })}{' '}
            {t('workspace.notice.fromArticles', { count: notice.scanned })}
            {notice.documentCount ? ` ${t('workspace.notice.acrossDocuments', { count: notice.documentCount })}` : ''}.
            {Object.keys(notice.reasons || {}).length ? (
              <>
                {' '}{t('workspace.notice.filteredOutPrefix')}{' '}
                {rejectionReasonsList(t, Object.entries(notice.reasons).map(([reason, count]) => ({ reason, count })))}
                .
              </>
            ) : null}
            {notice.skipped?.length ? (
              <> {t('workspace.notice.skipped', { count: notice.skipped.length })} —{' '}
                {notice.skipped.map((item) => `${item.display_name || item.name}: ${skipReasonText(t, item)}`).join(' ')}</>
            ) : null}
          </span>
        </div>
      ) : null}

      {(findings.length > 0 || hasFindingFilters) ? (
        <>
          <div className="cs-panel cs-findings-toolbar">
            <label className="cs-search-field">
              <Search size={16} />
              <input
                type="text"
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
                placeholder={t('workspace.searchPlaceholder')}
              />
            </label>

            <select className="cs-select" value={impact} onChange={(event) => setImpact(event.target.value)}
              aria-label={t('workspace.filterByImpactAria')}>
              {IMPACT_FILTERS.map((option) => (
                <option key={option.key} value={option.key}>{option.label}</option>
              ))}
            </select>

            <div className="filter-tabs-shell" style={{ margin: 0 }}>
              <div className="filter-tab-buttons filter-mode-toggle" role="tablist" aria-label={t('workspace.filterReportsByAria')}>
                <button type="button" role="tab" aria-selected={!findingsRunId}
                  className={`source-type-tab ${!findingsRunId ? 'active' : ''}`}
                  onClick={() => setFindingsRunId(null)}>
                  {t('workspace.dateRangeTab')}
                </button>
                {run.analysisRuns.length > 0 ? (
                  <button type="button" role="tab" aria-selected={!!findingsRunId}
                    className={`source-type-tab ${findingsRunId ? 'active' : ''}`}
                    onClick={() => setFindingsRunId(findingsRunId || run.analysisRuns[0].id)}>
                    {t('workspace.analysisRunTab')}
                  </button>
                ) : null}
              </div>
            </div>

            {findingsRunId ? (
              run.analysisRuns.length > 3 ? (
                <select className="cs-select filter-run-select" value={findingsRunId}
                  onChange={(event) => setFindingsRunId(event.target.value)}
                  aria-label={t('workspace.filterByAnalysisRunAria')}>
                  {run.analysisRuns.map((analysisRun) => (
                    <option key={analysisRun.id} value={analysisRun.id}>{analysisRunTitle(t, locale, analysisRun)}</option>
                  ))}
                </select>
              ) : (
                <div className="filter-tab-buttons scrollable" role="tablist" aria-label={t('workspace.filterByAnalysisRunAria')}>
                  {run.analysisRuns.map((analysisRun, index) => (
                    <span key={analysisRun.id} className="filter-tab-run-item">
                      {index > 0 ? <ChevronRight size={14} className="filter-tab-arrow rtl-mirror" aria-hidden="true" /> : null}
                      <button type="button" role="tab" aria-selected={findingsRunId === analysisRun.id}
                        className={`source-type-tab ${findingsRunId === analysisRun.id ? 'active' : ''}`}
                        onClick={() => setFindingsRunId(analysisRun.id)}>
                        {analysisRunTitle(t, locale, analysisRun)}
                      </button>
                    </span>
                  ))}
                </div>
              )
            ) : (
              <div className="cs-date-range">
                <input type="date" className="cs-input" value={dateFrom}
                  onChange={(event) => setDateFrom(event.target.value)} aria-label={t('workspace.fromDateAria')} />
                <span>{t('shared.to')}</span>
                <input type="date" className="cs-input" value={dateTo}
                  onChange={(event) => setDateTo(event.target.value)} aria-label={t('workspace.toDateAria')} />
              </div>
            )}

            {findingsRunId ? (
              <button type="button" className="cs-btn cs-btn-sm" onClick={handleExportRunReport}
                disabled={exportingRunReport} aria-busy={exportingRunReport}
                title={t('workspace.exportRunReport.title')}>
                <Download size={13} className={exportingRunReport ? 'spin' : ''} />
                {exportingRunReport ? t('workspace.exportRunReport.preparing') : t('workspace.exportRunReport.button')}
              </button>
            ) : null}

            {hasFindingFilters ? (
              <button type="button" className="cs-btn cs-btn-sm" onClick={clearFindingFilters}>
                <X size={13} /> {t('shared.clearFilters')}
              </button>
            ) : null}

            <div className="cs-view-tabs" role="tablist" aria-label={t('workspace.switchReportViewAria')}>
              {VIEW_MODES.map((mode) => {
                const Icon = mode.icon;
                const isActive = viewMode === mode.value;
                return (
                  <button key={mode.value} type="button" role="tab" aria-selected={isActive}
                    className={`cs-view-tab${isActive ? ' active' : ''}`} onClick={() => changeViewMode(mode.value)}>
                    <Icon size={14} /> {mode.label}
                  </button>
                );
              })}
            </div>

            <div
              className="language-switcher"
              role="group"
              aria-label={t('outputLanguage.label')}
              title={findingsLoading ? t('outputLanguage.translating') : t('outputLanguage.hint')}
              aria-busy={findingsLoading}
            >
              <Languages size={14} aria-hidden="true" className={`language-switcher-icon${findingsLoading ? ' spin' : ''}`} />
              {SUPPORTED_LOCALES.map((code) => (
                <button
                  key={code}
                  type="button"
                  lang={code}
                  dir={isRtlLocale(code) ? 'rtl' : 'ltr'}
                  className={`language-switcher-option${code === reportLocale ? ' is-active' : ''}`}
                  aria-pressed={code === reportLocale}
                  disabled={findingsLoading}
                  onClick={() => setReportLocale(code)}
                >
                  {LOCALE_NATIVE_NAMES[code]}
                </button>
              ))}
            </div>
          </div>

          <div style={{ opacity: findingsLoading ? 0.6 : 1, transition: 'opacity 0.15s ease' }}>
            {findings.length ? (
              viewMode === 'list' ? (
                <div className="cs-finding-list">
                  {findings.map((finding) => (
                    <FindingRow key={finding.id} finding={finding} t={t} locale={locale} onOpen={openReport} />
                  ))}
                </div>
              ) : (
                <div className="cs-card-grid">
                  {findings.map((finding) => (
                    <FindingCard key={finding.id} finding={finding} t={t} locale={locale} onOpen={openReport} />
                  ))}
                </div>
              )
            ) : (
              <div className="cs-empty">
                <div className="cs-empty-icon"><Search size={20} /></div>
                <h3>{t('workspace.noMatchTitle')}</h3>
                <p>{t('workspace.noMatchBody')}</p>
                <button type="button" className="cs-btn" onClick={clearFindingFilters}>
                  <X size={15} /> {t('shared.clearFilters')}
                </button>
              </div>
            )}
          </div>
        </>
      ) : findingsLoading ? (
        <div className="cs-skeleton" style={{ height: 200 }} />
      ) : (
        <div className="cs-empty">
          <div className="cs-empty-icon"><Sparkles size={20} /></div>
          <h3>{t('workspace.emptyTitle')}</h3>
          <p>{trackedCount ? t('workspace.emptyTrackedBody') : t('workspace.emptyNoCompetitorsBody')}</p>
          <div style={{ display: 'flex', gap: 10, justifyContent: 'center', flexWrap: 'wrap' }}>
            {trackedCount ? (
              <RunAnalysisButton run={run} label={t('runAnalysis.runAnalysisLabel')} />
            ) : (
              <Link to={`/competitors/${studyId}/manage`} className="cs-btn cs-btn-primary">
                <Layers size={15} /> {t('workspace.goToCompetitors')}
              </Link>
            )}
          </div>
        </div>
      )}

      <RunAnalysisChoiceModal run={run} lastRunAt={study?.last_run_at} />
    </div>
  );
}
