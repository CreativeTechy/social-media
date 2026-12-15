/**
 * Competitor study page (`/competitors/:studyId`), laid out like
 * strata-scraper's: the navigation to the study's other pages (Reports,
 * Competitors, Documents, Edit), the KPI tiles (tracked competitors, sources,
 * reports, last run), the cultural fit and the source-type distribution.
 *
 * The reports have their own page (CompetitorReportsPage); managing who's
 * tracked and their sources is the Competitors page; editing the study and its
 * business profile is the Edit page. A run started here opens the reports
 * with its outcome.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { Trans, useTranslation } from 'react-i18next';
import { Link, Navigate, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import {
  AlertTriangle, BarChart3, CalendarClock, ChevronDown, ChevronRight, ChevronUp, FileText, Layers, Link2,
  Pencil, Radar, ShieldCheck, Sparkles, Trash2, Upload, Users,
} from 'lucide-react';
import { deleteStudy, getStudy, listCompetitors, runCulturalAnalysis } from '../api/competitorApi.js';
import { countryLabel } from '../constants/countries.js';
import {
  generatedLanguageNeedsRefresh, generatedTextDirection,
} from '../lib/competitorText.js';
import { formatNumber, formatRelativeTime } from '../lib/i18nFormat.js';
import ConfirmModal from './ConfirmModal.jsx';
import { Pager } from './CompetitorPager.jsx';
import { countSourceTypes, flattenSources } from '../lib/competitorSources.js';
import { useAuth } from '../auth/useAuth.js';
import {
  RunAnalysisButton, RunAnalysisChoiceModal, RunAnalysisLog,
} from './CompetitorRunAnalysis.jsx';
import { useRunAnalysis } from '../useRunAnalysis.js';
import { runNotice } from '../lib/competitorAnalysisLog.js';
import '../styles/Competitors.css';
import { formatStoredMessage } from '../lib/storedMessage.js';

// The distribution chart lists every source type actually present, paged
// 4 rows at a time.
const DISTRIBUTION_PAGE_SIZE = 4;

// Every row is already text-labeled by type, so the bar only carries
// magnitude: one accent hue for every bar rather than a colour per platform.
const DISTRIBUTION_BAR_COLOR = 'var(--info)';

function formatCountryList(codes, locale) {
  const names = codes.map(countryLabel);
  try {
    return new Intl.ListFormat(locale, { style: 'long', type: 'conjunction' }).format(names);
  } catch {
    return names.join(', ');
  }
}

function StatTile({ icon: Icon, label, value, tone }) {
  return (
    <div className="cs-panel" style={{ padding: '15px 17px', flex: '1 1 150px', marginTop: 0 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 7, color: 'var(--text-light)', fontSize: '0.75rem', fontWeight: 600, letterSpacing: '0.04em', textTransform: 'uppercase' }}>
        <Icon size={13} style={{ flexShrink: 0 }} /> {label}
      </div>
      <div style={{ fontSize: '1.5rem', fontWeight: 680, marginTop: 6, color: tone || 'var(--text-dark)', letterSpacing: '-0.02em' }}>
        {value}
      </div>
    </div>
  );
}

/** Bar-per-source-type distribution, ranked by count, paged 4 at a time. */
function SourceDistributionChart({ rows, page, totalPages, onPageChange }) {
  const { t, i18n } = useTranslation('competitors');
  const locale = i18n.language;
  const max = Math.max(1, ...rows.map((row) => row.count));
  const paged = rows.slice((page - 1) * DISTRIBUTION_PAGE_SIZE, page * DISTRIBUTION_PAGE_SIZE);

  return (
    <div className="cs-panel" style={{ marginBottom: 20 }}>
      <h2 className="cs-panel-title"><BarChart3 size={16} /> {t('workspace.distribution.title')}</h2>
      <p className="cs-panel-hint">{t('workspace.distribution.hint')}</p>

      {rows.length ? (
        <>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginTop: 14 }}>
            {paged.map((row) => (
              <div key={row.platform} style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                <span style={{ width: 128, flexShrink: 0, fontSize: '0.8rem', color: 'var(--text-dark)', fontWeight: 560 }}>
                  {row.label}
                </span>
                <div style={{ flex: 1, height: 16, borderRadius: 8, background: 'var(--paper-sunken)', overflow: 'hidden' }}>
                  <div
                    style={{
                      height: '100%',
                      width: `${(row.count / max) * 100}%`,
                      minWidth: row.count ? 4 : 0,
                      borderRadius: 8,
                      background: DISTRIBUTION_BAR_COLOR,
                      transition: 'width 0.2s ease',
                    }}
                  />
                </div>
                <span style={{ width: 28, flexShrink: 0, textAlign: 'end', fontSize: '0.82rem', fontWeight: 650, color: 'var(--text-dark)' }}>
                  {formatNumber(row.count, locale)}
                </span>
              </div>
            ))}
          </div>

          <Pager t={t} locale={locale} style={{ marginTop: 14 }}
            info={t('workspace.distribution.typeCount', { count: rows.length })}
            page={page} totalPages={totalPages} onPageChange={onPageChange} />
        </>
      ) : (
        <p className="cs-panel-hint" style={{ marginTop: 12, marginBottom: 0 }}>
          {t('workspace.distribution.empty')}
        </p>
      )}
    </div>
  );
}

/** How well the business fits the culture(s) it targets. The generated result
 *  is the longest block on the page, so it starts collapsed and opens on
 *  request, or by itself right after a fresh run completes. */
function CulturalAnalysisPanel({ analysis, targetCountries, onRun, running, canRun, error }) {
  const { t, i18n } = useTranslation('competitors');
  const hasResult = analysis && analysis.status === 'success';
  const [collapsed, setCollapsed] = useState(true);
  const wasRunning = useRef(running);
  useEffect(() => {
    if (wasRunning.current && !running) setCollapsed(false);
    wasRunning.current = running;
  }, [running]);

  return (
    <div className="cs-panel" style={{ marginBottom: 20 }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
        <div>
          <h2 className="cs-panel-title" style={{ marginBottom: 4 }}>
            <Users size={16} /> {t('workspace.cultural.title')}
          </h2>
          <p className="cs-panel-hint" style={{ marginBottom: 0 }}>
            {t('workspace.cultural.targeting', { countries: formatCountryList(targetCountries, i18n.language) })}
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          {!running && hasResult ? (
            <button
              type="button"
              className="cs-btn"
              onClick={() => setCollapsed((value) => !value)}
              aria-expanded={!collapsed}
            >
              {collapsed ? <ChevronDown size={15} /> : <ChevronUp size={15} />}
              {collapsed ? t('workspace.cultural.showDetails') : t('workspace.cultural.hideDetails')}
            </button>
          ) : null}
          {canRun ? (
            <button type="button" className="cs-btn" onClick={onRun} disabled={running}>
              {running ? <span className="cs-spinner" /> : <Sparkles size={15} />}
              {running
                ? t('workspace.cultural.analyzing')
                : hasResult ? t('workspace.cultural.rerun') : t('workspace.cultural.run')}
            </button>
          ) : null}
        </div>
      </div>

      {!running && hasResult && !collapsed ? (
        <div style={{ marginTop: 16, display: 'flex', flexDirection: 'column', gap: 16 }}>
          {generatedLanguageNeedsRefresh(analysis, i18n.language) ? (
            <div className="cs-alert cs-alert-warn" role="status">
              {t('workspace.cultural.languageMismatch')}
            </div>
          ) : null}
          <div className="cs-field" style={{ marginBottom: 0 }}>
            <label className="cs-label">{t('workspace.cultural.summary')}</label>
            <p style={{ margin: 0, fontSize: '0.88rem', lineHeight: 1.55 }} dir={generatedTextDirection(analysis.generated_language)}>{analysis.summary}</p>
          </div>
          {[
            ['successFactors', analysis.success_factors],
            ['benefits', analysis.benefits],
            ['challenges', analysis.challenges],
            ['insights', analysis.insights],
          ].map(([labelKey, items]) => (
            Array.isArray(items) && items.length ? (
              <div key={labelKey} className="cs-field" style={{ marginBottom: 0 }}>
                <label className="cs-label">{t(`workspace.cultural.${labelKey}`)}</label>
                <ul style={{ margin: 0, paddingInlineStart: 20, fontSize: '0.86rem', lineHeight: 1.6 }}>
                  {items.map((item, index) => <li key={index} dir={generatedTextDirection(analysis.generated_language)}>{item}</li>)}
                </ul>
              </div>
            ) : null
          ))}
        </div>
      ) : null}

      {!running && (error || (analysis && analysis.status !== 'success')) ? (
        <div className="cs-alert cs-alert-error" style={{ marginTop: 12, marginBottom: 0 }}>
          <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 1 }} />
          <span dir="auto">{error || analysis.error || t('workspace.cultural.failed')}</span>
        </div>
      ) : null}

      {!running && !analysis && !error ? (
        <p className="cs-panel-hint" style={{ marginTop: 12, marginBottom: 0 }}>
          {t('workspace.cultural.notYet')}
        </p>
      ) : null}
    </div>
  );
}


export default function CompetitorWorkspace() {
  const { t, i18n } = useTranslation('competitors');
  const { t: tErrors } = useTranslation('errors');
  const locale = i18n.language;
  const { studyId } = useParams();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { hasPermission } = useAuth();
  const canManage = hasPermission('competitors.manage');
  const canAnalyze = hasPermission('competitors.analyze');

  const [study, setStudy] = useState(null);
  const [profile, setProfile] = useState(null);
  const [competitors, setCompetitors] = useState([]);
  const [culturalAnalysis, setCulturalAnalysis] = useState(null);
  const [runningCultural, setRunningCultural] = useState(false);
  const [culturalError, setCulturalError] = useState('');
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [distributionPage, setDistributionPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  // Fetch inside the effect with a cancel guard, so switching studies mid-request
  // cannot resolve into the newly-selected study's state.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError('');
      try {
        const [detail, competitorList] = await Promise.all([
          getStudy(studyId),
          listCompetitors(studyId, { includeAccounts: true }),
        ]);
        if (cancelled) return;
        setStudy(detail.study);
        setProfile(detail.profile);
        setCulturalAnalysis(detail.cultural_analysis || null);
        setCompetitors(competitorList.competitors || []);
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

  const run = useRunAnalysis(studyId, {
    onSuccess: (result) => navigate(`/competitors/${studyId}/reports`, { state: { notice: runNotice(result) } }),
    // A run's stored error is a coded message (lib/storedMessage.js).
    onError: (message) => setError(formatStoredMessage(tErrors, message, { language: i18n.language })),
  });

  const handleDeleteStudy = async () => {
    setDeleting(true);
    try {
      await deleteStudy(studyId);
      navigate('/competitors');
    } catch (caught) {
      setError(caught.message || t('workspace.deleteFailed'));
      setDeleting(false);
      setDeleteOpen(false);
    }
  };

  const rerunCultural = async () => {
    setCulturalError('');
    setRunningCultural(true);
    try {
      const result = await runCulturalAnalysis(studyId);
      setCulturalAnalysis(result.cultural_analysis);
    } catch (caught) {
      setCulturalError(caught.message || t('workspace.cultural.failed'));
    } finally {
      setRunningCultural(false);
    }
  };

  const stats = useMemo(() => ({
    tracked: competitors.filter((item) => item.status === 'tracked').length,
    pendingChannels: competitors.reduce((sum, item) => sum + (item.pending_account_count || 0), 0),
    reports: competitors.reduce((sum, item) => sum + (item.finding_count || 0), 0),
  }), [competitors]);

  // Every competitor carries its `accounts` (listCompetitors includeAccounts),
  // so every source across the study is already here.
  const allSources = useMemo(() => flattenSources(competitors), [competitors]);
  const sourceTypeCounts = useMemo(() => countSourceTypes(allSources, t, locale), [allSources, t, locale]);

  const distributionTotalPages = Math.max(1, Math.ceil(sourceTypeCounts.length / DISTRIBUTION_PAGE_SIZE));
  const distributionSafePage = Math.min(distributionPage, distributionTotalPages);
  const targetCountries = Array.isArray(profile?.target_countries) ? profile.target_countries : [];

  // The reports used to be a tab here; keep `?tab=reports` links working.
  if (searchParams.get('tab') === 'reports') {
    return <Navigate to={`/competitors/${studyId}/reports`} replace />;
  }

  if (loading) {
    return (
      <div className="cs-page">
        <div className="cs-skeleton" style={{ height: 34, width: 280, marginBottom: 12 }} />
        <div className="cs-skeleton" style={{ height: 18, width: 460, marginBottom: 28 }} />
        <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap' }}>
          {[0, 1, 2, 3].map((key) => (
            <div key={key} className="cs-skeleton" style={{ height: 80, flex: '1 1 150px' }} />
          ))}
        </div>
      </div>
    );
  }

  const navItems = [
    { to: `/competitors/${studyId}/reports`, icon: FileText, label: t('studyNav.reports') },
    { to: `/competitors/${studyId}/manage`, icon: Layers, label: t('studyNav.competitors') },
    ...(canManage ? [
      { to: `/competitors/${studyId}/documents`, icon: Upload, label: t('studyNav.documents') },
      { to: `/competitors/${studyId}/edit`, icon: Pencil, label: t('studyNav.edit') },
    ] : []),
  ];

  return (
    <div className="cs-page">
      <div className="cs-head">
        <div>
          <Link to="/competitors" className="cs-link-back">
            <ChevronRight size={14} className="rtl-mirror" style={{ transform: 'rotate(180deg)' }} /> {t('workspace.backToAllStudies')}
          </Link>
          <h1 dir="auto">{(study?.display_name || study?.name) || t('shared.competitorStudyFallback')}</h1>
          <p>
            {profile?.name ? (
              <Trans
                t={t}
                i18nKey={profile.market ? 'workspace.trackedAgainstInMarket' : 'workspace.trackedAgainst'}
                values={{ name: profile.name, market: profile.market }}
                components={{ strong: <strong dir="auto" /> }}
              />
            ) : (
              t('workspace.noProfile')
            )}
          </p>
        </div>
        <div className="cs-head-actions">
          <RunAnalysisButton run={run} label={t('runAnalysis.runAnalysisLabel')} />
          {canManage ? (
            <button type="button" className="cs-btn" onClick={() => setDeleteOpen(true)}
              style={{ color: 'var(--negative)' }}>
              <Trash2 size={15} /> {t('workspace.deleteStudy')}
            </button>
          ) : null}
        </div>
      </div>

      <RunAnalysisLog run={run} />

      {error ? (
        <div className="cs-alert cs-alert-error">
          <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 1 }} /> <span dir="auto">{error}</span>
        </div>
      ) : null}

      <nav className="cs-study-nav" aria-label={t('studyNav.label')}>
        {navItems.map((item) => {
          const Icon = item.icon;
          return (
            <Link key={item.to} to={item.to} className="cs-btn">
              <Icon size={15} /> {item.label}
            </Link>
          );
        })}
      </nav>

      {stats.pendingChannels > 0 ? (
        <div className="cs-alert cs-alert-warn">
          <ShieldCheck size={16} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>
            {t('workspace.pendingChannels', { count: stats.pendingChannels })}{' '}
            <Link to={`/competitors/${studyId}/manage`} style={{ fontWeight: 700 }}>
              {t('workspace.reviewThem')}
            </Link>
          </span>
        </div>
      ) : null}

      <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', marginBottom: 20 }}>
        <StatTile icon={Radar} label={t('workspace.stats.tracked')} value={formatNumber(stats.tracked, locale)} />
        <StatTile icon={Link2} label={t('workspace.stats.sources')} value={formatNumber(allSources.length, locale)} />
        <StatTile icon={FileText} label={t('workspace.stats.reports')} value={formatNumber(stats.reports, locale)} />
        <StatTile icon={CalendarClock} label={t('workspace.stats.lastRun')}
          value={study?.last_run_at ? formatRelativeTime(study.last_run_at, locale) : t('workspace.stats.never')} />
      </div>

      {targetCountries.length ? (
        <CulturalAnalysisPanel
          analysis={culturalAnalysis}
          targetCountries={targetCountries}
          onRun={rerunCultural}
          running={runningCultural}
          canRun={canAnalyze}
          error={culturalError}
        />
      ) : null}

      <SourceDistributionChart
        rows={sourceTypeCounts}
        page={distributionSafePage}
        totalPages={distributionTotalPages}
        onPageChange={setDistributionPage}
      />

      <RunAnalysisChoiceModal run={run} lastRunAt={study?.last_run_at} />

      <ConfirmModal
        open={deleteOpen}
        title={t('workspace.deleteConfirm.title', { name: study?.display_name || study?.name || '' })}
        message={t('workspace.deleteConfirm.message')}
        confirmLabel={deleting ? t('editPage.deletingEllipsis') : t('workspace.deleteConfirm.confirm')}
        cancelLabel={t('workspace.deleteConfirm.cancel')}
        confirmButtonStyle={{
          background: 'linear-gradient(135deg, #be123c, #e03131)',
          boxShadow: '0 4px 15px rgba(255, 71, 87, 0.28)',
        }}
        busy={deleting}
        onClose={() => setDeleteOpen(false)}
        onConfirm={handleDeleteStudy}
      />
    </div>
  );
}
