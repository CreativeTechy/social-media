/**
 * Full competitor report — what a card expands into.
 *
 * Same three answers as the card, unclamped, plus the things a card has no room
 * for: every action with its rationale, the evidence each claim came from, and the
 * articles that were *filtered out* with the reason.
 *
 * That last part is deliberate. These reports are read as input to real decisions,
 * so the population behind the numbers has to be inspectable — a silently dropped
 * article and a silently included irrelevant one are both ways a report misleads.
 */

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useLocation, useParams } from 'react-router-dom';
import {
  Activity, AlertTriangle, Calendar, Check, ChevronRight, Download, ExternalLink, FileText,
  Filter, Info, Languages, Lightbulb, ShieldCheck, Sparkles, Target, ThumbsDown,
} from 'lucide-react';
import {
  EFFORT_LABELS, IMPACT_LABELS, SIZE_TIER_LABELS, URGENCY_LABELS, avatarGradient,
  exportFindingReportPdf, getFinding, initials, validateFinding,
} from '../api/competitorApi.js';
import { formatDate, formatRelativeTime } from '../lib/i18nFormat.js';
import {
  DEFAULT_LOCALE, LOCALE_NATIVE_NAMES, SUPPORTED_LOCALES, isRtlLocale, isSupportedLocale,
} from '../i18n/locales.js';
import '../styles/Competitors.css';

// Sanitized the same way the backend names the file (competitor_api.py's
// export_finding_report_pdf) - not load-bearing for correctness (the
// Content-Disposition header already names it), just avoids a flash of the
// browser's default download name before that header is read.
function safeFileFragment(value) {
  return String(value || '').trim().replace(/[^A-Za-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || 'competitor';
}

function impactLabel(t, level) {
  return t(`labels.impact.${level}`, { defaultValue: IMPACT_LABELS[level] || level });
}
function sizeTierLabel(t, tier) {
  return t(`labels.sizeTier.${tier}`, { defaultValue: SIZE_TIER_LABELS[tier] || tier });
}
function urgencyLabel(t, urgency) {
  return t(`labels.urgency.${urgency}`, { defaultValue: URGENCY_LABELS[urgency] || urgency });
}
function effortLabel(t, effort) {
  return t(`labels.effort.${effort}`, { defaultValue: EFFORT_LABELS[effort] || effort });
}
function validationStatusLabel(t, status) {
  return t(`labels.validationStatus.${status}`, { defaultValue: status });
}

// Where a cited article came from (an uploaded document or online
// collection), which scope it was cited under and its review state at the
// time - recorded on the finding when it was written. Older findings carry
// none of it and show nothing extra.
function CitationProvenance({ item, t }) {
  const origin = item.origin?.kind;
  const scope = Array.isArray(item.scope?.kinds) ? item.scope.kinds : [];
  const review = item.review || {};
  if (!origin && !scope.length) return null;
  const badges = [];
  if (origin) badges.push(t(`reportPage.provenance.origin.${origin}`, { defaultValue: origin }));
  scope.filter((kind) => kind !== origin).forEach((kind) => {
    badges.push(t(`reportPage.provenance.alsoIn.${kind}`, { defaultValue: kind }));
  });
  if (review.document_status) {
    badges.push(t(`reportPage.provenance.documentStatus.${review.document_status}`, { defaultValue: review.document_status }));
  }
  if (review.relevance_override) {
    badges.push(t(`reportPage.provenance.relevance.${review.relevance_override}`, { defaultValue: review.relevance_override }));
  }
  return (
    <div className="cs-evidence-meta cs-evidence-provenance">
      {badges.map((badge) => <span key={badge} className="cs-evidence-badge">{badge}</span>)}
    </div>
  );
}

export default function CompetitorReportPage() {
  const { t, i18n } = useTranslation('competitors');
  const locale = i18n.language;
  const { studyId, findingId } = useParams();
  const location = useLocation();
  const backTo = location.state?.from || `/competitors/${studyId}/reports`;
  const backLabel = location.state?.fromLabel || t('reportPage.backToWorkspace');
  // The report's own output-language choice - deliberately separate state from
  // the interface locale, same reasoning as VariationFromLastRun's
  // narrativeLocale. Seeded from whatever was picked on the workspace card
  // grid (if any), else the interface locale at mount.
  const [reportLocale, setReportLocale] = useState(() => {
    const seeded = location.state?.reportLocale;
    if (isSupportedLocale(seeded)) return seeded;
    return isSupportedLocale(i18n.language) ? i18n.language : DEFAULT_LOCALE;
  });
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState(null);

  // Fetch inside the effect with a cancel guard, so navigating away mid-request
  // does not resolve into state for a report that is no longer on screen.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError('');
      try {
        const result = await getFinding(findingId, { locale: reportLocale });
        if (!cancelled) setData(result);
      } catch (caught) {
        if (!cancelled) setError(caught.message);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [findingId, reportLocale]);

  const decide = async (status) => {
    setSaving(true);
    try {
      const result = await validateFinding(findingId, status);
      setData((current) => ({ ...current, finding: { ...current.finding, ...result.finding } }));
    } catch (caught) {
      setError(caught.message);
    } finally {
      setSaving(false);
    }
  };

  const handleExportReport = async () => {
    if (exporting) return;
    setExporting(true);
    setExportError(null);
    try {
      const blob = await exportFindingReportPdf(findingId);
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      const dateFragment = new Date().toISOString().slice(0, 10);
      anchor.href = objectUrl;
      anchor.download = `${safeFileFragment(data?.finding?.competitor_name)}-report-${dateFragment}.pdf`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (caught) {
      console.error('Failed to export the competitor report', caught);
      setExportError({ detail: caught?.detail || null });
    } finally {
      setExporting(false);
    }
  };

  if (loading) {
    return (
      <div className="cs-page cs-report">
        <div className="cs-skeleton" style={{ height: 150, marginBottom: 18 }} />
        <div className="cs-skeleton" style={{ height: 200, marginBottom: 16 }} />
        <div className="cs-skeleton" style={{ height: 240 }} />
      </div>
    );
  }

  if (error || !data?.finding) {
    return (
      <div className="cs-page cs-report">
        <Link to={backTo} className="cs-link-back">
          <ChevronRight size={14} className="rtl-mirror" style={{ transform: 'rotate(180deg)' }} /> {backLabel}
        </Link>
        <div className="cs-alert cs-alert-error">
          <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 1 }} />
          <span dir="auto">{error || t('reportPage.notFound')}</span>
        </div>
      </div>
    );
  }

  const { finding, rejected_evidence: rejectedEvidence = [], history = [] } = data;
  const competitorName = finding.competitor_display_name || finding.competitor_name;
  const actions = Array.isArray(finding.actions) ? finding.actions : [];
  const signals = Array.isArray(finding.signals) ? finding.signals : [];
  const evidence = Array.isArray(finding.evidence) ? finding.evidence : [];

  return (
    <div className="cs-page cs-report">
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
        <Link to={backTo} className="cs-link-back">
          <ChevronRight size={14} className="rtl-mirror" style={{ transform: 'rotate(180deg)' }} /> {backLabel}
        </Link>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <div
            className="language-switcher"
            role="group"
            aria-label={t('outputLanguage.label')}
            title={t('outputLanguage.hint')}
          >
            <Languages size={14} aria-hidden="true" className="language-switcher-icon" />
            {SUPPORTED_LOCALES.map((code) => (
              <button
                key={code}
                type="button"
                lang={code}
                dir={isRtlLocale(code) ? 'rtl' : 'ltr'}
                className={`language-switcher-option${code === reportLocale ? ' is-active' : ''}`}
                aria-pressed={code === reportLocale}
                onClick={() => setReportLocale(code)}
              >
                {LOCALE_NATIVE_NAMES[code]}
              </button>
            ))}
          </div>
          <button
            type="button"
            className="cs-btn cs-btn-sm"
            onClick={handleExportReport}
            disabled={exporting}
            aria-busy={exporting}
            title={t('reportPage.export.title')}
          >
            <Download size={13} className={exporting ? 'spin' : ''} />
            {exporting ? t('reportPage.export.preparing') : t('reportPage.export.button')}
          </button>
        </div>
      </div>

      {exportError ? (
        <p className="cs-alert cs-alert-error" role="alert" style={{ marginTop: 10 }}>
          <AlertTriangle size={14} style={{ flexShrink: 0, marginTop: 1 }} />
          <span dir="auto">
            {t('reportPage.export.failed')}
            {exportError.detail ? <span dir="auto"> {exportError.detail}</span> : null}
          </span>
        </p>
      ) : null}

      <div className="cs-report-hero">
        <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 16, flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
            <span className="cs-avatar" style={{ background: avatarGradient(finding.competitor_name), width: 42, height: 42, fontSize: '0.95rem' }} aria-hidden="true">
              {initials(competitorName)}
            </span>
            <div>
              <div style={{ fontSize: '1.02rem', fontWeight: 640, color: 'var(--text-dark)' }} dir="auto">
                {competitorName}
              </div>
              {finding.competitor_website ? (
                <a href={finding.competitor_website} target="_blank" rel="noreferrer"
                  style={{ fontSize: '0.8rem', color: 'var(--text-light)', textDecoration: 'none', display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  <span dir="ltr">{finding.competitor_domain || finding.competitor_website}</span> <ExternalLink size={11} />
                </a>
              ) : null}
            </div>
          </div>
          <div className="cs-pills">
            <span className={`cs-pill cs-pill-${finding.impact_level}`}>
              {impactLabel(t, finding.impact_level)}
            </span>
            {finding.size_tier ? (
              <span className={`cs-pill cs-pill-${finding.size_tier}`}>
                {sizeTierLabel(t, finding.size_tier)}
              </span>
            ) : null}
            {finding.size_rank ? <span className="cs-pill cs-pill-signal">{t('reportPage.sizeRank', { rank: finding.size_rank })}</span> : null}
            <span className={`cs-pill cs-pill-${finding.validation_status === 'validated' ? 'valid' : finding.validation_status}`}>
              {validationStatusLabel(t, finding.validation_status)}
            </span>
          </div>
        </div>

        <h1 dir="auto">{finding.headline}</h1>

        {signals.length ? (
          <div className="cs-pills">
            {signals.map((signal) => (
              <span key={signal} className="cs-pill cs-pill-signal" dir="auto">{signal}</span>
            ))}
          </div>
        ) : null}

        <div className="cs-report-meta">
          <span>{t('reportPage.storyCount', { count: finding.story_count })}</span>
          <span>{t('reportPage.articleCountUsed', { count: finding.article_count })}</span>
          {finding.period_start ? (
            <span>{t('reportPage.period', {
              start: formatDate(finding.period_start, locale),
              end: formatDate(finding.period_end, locale),
            })}</span>
          ) : null}
          <span>{t('reportPage.generated', { time: formatRelativeTime(finding.generated_at, locale) })}</span>
          {finding.confidence != null ? (
            <span>{t('reportPage.confidenceLabel')} <strong>{t('reportPage.confidencePercent', { percent: Math.round(Number(finding.confidence) * 100) })}</strong></span>
          ) : <span>{t('reportPage.confidenceLabel')} <strong>{t('reportPage.notAssessed')}</strong></span>}
        </div>

        {/* A bare percentage doesn't tell you whether to act on it. "Low
            because every source is the competitor's own press release" and
            "low because there are only two mentions" call for different
            responses. Absent on findings generated before the model was
            asked for it. */}
        {finding.confidence_reason ? (
          <p className="cs-report-confidence-reason" dir="auto">
            <Info size={13} /> {finding.confidence_reason}
          </p>
        ) : null}
      </div>

      <div className="cs-report-cols">
        <div>
          <div className="cs-answer-block">
            <h2><Activity size={13} /> {t('shared.whatTheyreUpTo')}</h2>
            <p dir="auto">{finding.whats_up}</p>
          </div>

          <div className="cs-answer-block">
            <h2><Target size={13} /> {t('shared.howItAffectsUs')}</h2>
            <p dir="auto">{finding.impact}</p>
          </div>

          <div className="cs-answer-block">
            <h2><Lightbulb size={13} /> {t('shared.suggestedActions')}</h2>
            {actions.length ? (
              <div className="cs-action-list">
                {actions.map((item, index) => (
                  <div key={index} className="cs-action">
                    <span className="cs-action-num">{index + 1}</span>
                    <div className="cs-action-body">
                      <p className="cs-action-text" dir="auto">{item.action}</p>
                      {item.rationale ? <p className="cs-action-why" dir="auto">{item.rationale}</p> : null}
                      <div className="cs-pills">
                        {item.urgency ? (
                          <span className={`cs-pill ${item.urgency === 'now' ? 'cs-pill-high' : 'cs-pill-signal'}`}>
                            {urgencyLabel(t, item.urgency)}
                          </span>
                        ) : null}
                        {item.effort ? (
                          <span className="cs-pill cs-pill-signal">{effortLabel(t, item.effort)}</span>
                        ) : null}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <p style={{ color: 'var(--text-light)', fontSize: '0.88rem' }}>
                {t('reportPage.noActions')}
              </p>
            )}
          </div>

          <div className="cs-answer-block">
            <h2><FileText size={13} /> {t('reportPage.evidenceHeading')}</h2>
            {Number.isInteger(finding.independent_origins) && evidence.length ? (
              <p className="cs-evidence-origins">
                {t('reportPage.provenance.independentOrigins', { count: finding.independent_origins })}
              </p>
            ) : null}
            {evidence.length ? (
              <div className="cs-evidence">
                {evidence.map((item, index) => (
                  <a key={index} className="cs-evidence-item" href={item.url} target="_blank" rel="noreferrer">
                    <p className="cs-evidence-title" dir="auto">{item.title || item.url}</p>
                    <div className="cs-evidence-meta">
                      <span dir="auto">{item.source || t('reportPage.unknownSource')}</span>
                      {item.published_at ? <span>{formatDate(item.published_at, locale)}</span> : null}
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 3 }}>
                        {t('reportPage.openLink')} <ExternalLink size={10} />
                      </span>
                    </div>
                    <CitationProvenance item={item} t={t} />
                    {item.excerpt ? <p className="cs-evidence-excerpt" dir="auto">{item.excerpt}</p> : null}
                  </a>
                ))}
              </div>
            ) : (
              <p style={{ color: 'var(--text-light)', fontSize: '0.88rem' }}>{t('reportPage.noEvidence')}</p>
            )}
          </div>

          {rejectedEvidence.length ? (
            <div className="cs-answer-block">
              <h2><Filter size={13} /> {t('reportPage.filteredOutHeading', { count: rejectedEvidence.length })}</h2>
              <p style={{ fontSize: '0.85rem', color: 'var(--text-light)', marginBottom: 13, lineHeight: 1.6 }}>
                {t('reportPage.filteredOutHint', { name: competitorName })}
              </p>
              <div className="cs-evidence">
                {rejectedEvidence.map((item) => (
                  <a key={item.id} className="cs-evidence-item" href={item.url} target="_blank" rel="noreferrer">
                    <p className="cs-evidence-title" style={{ color: 'var(--text-light)' }} dir="auto">
                      {item.title || item.url}
                    </p>
                    <div className="cs-evidence-meta">
                      <span className="cs-pill cs-pill-rejected">
                        {item.rejected_reason ? String(item.rejected_reason).replace(/_/g, ' ') : t('reportPage.excludedFallback')}
                      </span>
                      <span dir="auto">{item.source || t('reportPage.unknownSource')}</span>
                      {item.dated ? <span>{formatDate(item.dated, locale)}</span> : null}
                    </div>
                  </a>
                ))}
              </div>
            </div>
          ) : null}
        </div>

        <aside>
          <div className="cs-side-panel">
            <h3><ShieldCheck size={12} /> {t('reportPage.reviewHeading')}</h3>
            <p style={{ fontSize: '0.83rem', color: 'var(--text-light)', lineHeight: 1.6, margin: '0 0 13px' }}>
              {t('reportPage.reviewHint')}
            </p>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className={`cs-btn cs-btn-sm${finding.validation_status === 'validated' ? ' cs-btn-primary' : ''}`}
                onClick={() => decide('validated')} disabled={saving}>
                <Check size={13} /> {t('reportPage.validatedBtn')}
              </button>
              <button type="button" className="cs-btn cs-btn-sm cs-btn-danger"
                onClick={() => decide('rejected')} disabled={saving}>
                <ThumbsDown size={13} /> {t('reportPage.rejectBtn')}
              </button>
            </div>
          </div>

          <div className="cs-side-panel">
            <h3><Sparkles size={12} /> {t('reportPage.builtHeading')}</h3>
            <div className="cs-stat-row">
              <span>{t('reportPage.stats.independentStories')}</span><span className="cs-stat-value">{finding.story_count}</span>
            </div>
            <div className="cs-stat-row">
              <span>{t('reportPage.stats.articlesUsed')}</span><span className="cs-stat-value">{finding.article_count}</span>
            </div>
            <div className="cs-stat-row">
              <span>{t('reportPage.stats.filteredOut')}</span><span className="cs-stat-value">{rejectedEvidence.length}</span>
            </div>
            {finding.analysis_model ? (
              <div className="cs-stat-row">
                <span>{t('reportPage.stats.model')}</span>
                <span className="cs-stat-value" style={{ fontSize: '0.8rem' }} dir="ltr">{finding.analysis_model}</span>
              </div>
            ) : null}
          </div>


          {history.length > 1 ? (
            <div className="cs-side-panel">
              <h3><Calendar size={12} /> {t('reportPage.earlierReportsHeading')}</h3>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 9 }}>
                {history
                  .filter((item) => item.id !== finding.id)
                  .slice(0, 6)
                  .map((item) => (
                    <Link key={item.id} to={`/competitors/${studyId}/reports/${item.id}`} state={location.state}
                      style={{ fontSize: '0.83rem', textDecoration: 'none', color: 'var(--text-light)' }}>
                      <span style={{ display: 'block', color: 'var(--text-dark)', fontWeight: 550, lineHeight: 1.4 }} dir="auto">
                        {item.headline}
                      </span>
                      {formatRelativeTime(item.generated_at, locale)}
                    </Link>
                  ))}
              </div>
            </div>
          ) : null}
        </aside>
      </div>
    </div>
  );
}
