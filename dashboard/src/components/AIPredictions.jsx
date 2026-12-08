import { useEffect, useId, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import {
  AlertCircle, AlertTriangle, CalendarRange, Check, ChevronDown, History, Languages, Loader2, ShieldCheck, Sparkles,
} from 'lucide-react';
import {
  getReportPredictionGeneration,
  getReportPredictions,
  startReportPredictions,
  translateReportPredictions,
} from '../api/projectsApi.js';
import { formatDate, formatDateTime, formatNumber } from '../lib/i18nFormat.js';
import { DEFAULT_LOCALE, LOCALE_NATIVE_NAMES, SUPPORTED_LOCALES, isRtlLocale, isSupportedLocale } from '../i18n/locales.js';
import {
  DEFAULT_PREDICTION_HORIZON,
  PREDICTION_HORIZONS,
  PREDICTION_POLL_INTERVAL_MS,
  predictionScopeKey,
} from '../lib/predictions.js';

// Forecast and evidence dates are plain calendar dates (resolved in the
// report timezone server-side), so they're formatted in UTC - a local-time
// parse would shift them a day back anywhere west of UTC.
const DAY_OPTIONS = { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' };

function day(value, locale) {
  return value ? formatDate(value, locale, DAY_OPTIONS) || value : null;
}

// What the stepper shows before the backend has planned the steps (the
// generation is still queued or collecting).
const DEFAULT_STEPS = ['collecting', 'forecasting'];
// After this long the progress panel adds a note that slow local models are
// expected to take minutes, so a quiet step doesn't read as stuck.
const SLOW_HINT_AFTER_SECONDS = 45;

function formatElapsed(seconds, locale) {
  const unit = (value, name) => formatNumber(value, locale, { style: 'unit', unit: name, unitDisplay: 'narrow' });
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${unit(minutes, 'minute')} ${unit(seconds % 60, 'second')}` : unit(seconds, 'second');
}

function useElapsedSeconds(startedAt) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!startedAt) return undefined;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [startedAt]);
  const started = startedAt ? Date.parse(startedAt) : NaN;
  return Number.isFinite(started) ? Math.max(0, Math.floor((now - started) / 1000)) : null;
}

// The saved version with a cached translation's text laid over it - the
// ids, dates and strengths always come from the version itself.
function displayedVersion(version, translated) {
  if (!version) return null;
  if (!translated || translated.versionId !== version.id || !translated.output) return version;
  return {
    ...version,
    predictions: translated.output.predictions || version.predictions,
    insufficient_reason: translated.output.insufficient_reason ?? version.insufficient_reason,
    translation: translated.translation,
  };
}

/**
 * The Reports page's AI Predictions section: a few plausible, checkable
 * developments from the summaries in the report's scope, each with its
 * evidence and uncertainty. The saved version for this scope and horizon is
 * read first; when there is none or it is stale, a background generation
 * starts on its own (the backend also refreshes the default view after each
 * analysis run), and "Generate predictions" forces a new one. Either way it
 * is polled until it finishes.
 *
 * Every result is tagged with the selection it was asked for (project,
 * scope, horizon, language), so a response that arrives after the selection
 * changed is dropped instead of showing another scope's forecast.
 * `onVersionChange({ scopeKey, versionId, stale })` tells the page which
 * saved version is on screen, so the PDF export can include that exact one.
 */
export default function AIPredictions({ projectId, period = '30d', runId = null, number = '02', id, onVersionChange }) {
  const { t, i18n } = useTranslation('reports');
  const locale = i18n.language;
  const headingId = useId();
  const [horizon, setHorizon] = useState(DEFAULT_PREDICTION_HORIZON);
  // The predictions' own output language, separate from the interface
  // language like the other AI sections on this page.
  const [outputLocale, setOutputLocale] = useState(
    () => (isSupportedLocale(i18n.language) ? i18n.language : DEFAULT_LOCALE),
  );
  const scope = predictionScopeKey(projectId, period, runId);
  const requestKey = `${scope}|${horizon}|${outputLocale}`;
  const requestKeyRef = useRef(requestKey);
  useEffect(() => { requestKeyRef.current = requestKey; }, [requestKey]);

  const [loaded, setLoaded] = useState({ key: null, data: null, error: null });
  const [reloadNonce, setReloadNonce] = useState(0);
  // A generation this component started or is polling, tagged like `loaded`.
  const [generation, setGeneration] = useState({ key: null, value: null, error: null });
  const [starting, setStarting] = useState(null);
  const [translated, setTranslated] = useState({ key: null, versionId: null, output: null, translation: null });
  // Ids of the versions produced by generations this component watched
  // finish (a generation's id is its version's id). The auto-start below
  // never chains off one of them: while an analysis run is still landing
  // articles, every fresh version is already stale by the time it reloads,
  // and pipeline.py refreshes the default view itself once the run ends.
  const watchedVersionsRef = useRef(new Set());

  useEffect(() => {
    if (projectId == null) return undefined;
    const key = requestKey;
    const controller = new AbortController();
    getReportPredictions(projectId, {
      period: runId ? undefined : period,
      run_id: runId || undefined,
      horizon_days: horizon,
      locale: outputLocale,
    }, controller.signal)
      .then((data) => setLoaded({ key, data, error: null }))
      .catch((err) => {
        if (err?.name === 'AbortError') return;
        console.error('Failed to load AI predictions', err);
        setLoaded((current) => ({ key, data: current.key === key ? current.data : null, error: err?.message || 'error' }));
      });
    return () => controller.abort();
  }, [projectId, period, runId, horizon, outputLocale, requestKey, reloadNonce]);

  const data = loaded.key === requestKey ? loaded.data : null;
  const loadError = loaded.key === requestKey ? loaded.error : null;
  const ownGeneration = generation.key === requestKey ? generation : { value: null, error: null };
  const running = ownGeneration.value?.status === 'running'
    ? ownGeneration.value
    : (!ownGeneration.value && data?.generation?.status === 'running' ? data.generation : null);
  const runningId = running?.id ?? null;

  useEffect(() => {
    if (projectId == null || runningId == null) return undefined;
    const key = requestKey;
    let timer;
    const controller = new AbortController();
    const poll = async () => {
      try {
        const next = await getReportPredictionGeneration(projectId, runningId, controller.signal);
        if (controller.signal.aborted) return;
        setGeneration({ key, value: next, error: null });
        if (next.status === 'running') {
          timer = setTimeout(poll, PREDICTION_POLL_INTERVAL_MS);
        } else {
          if (next.status === 'success') watchedVersionsRef.current.add(next.id);
          setReloadNonce((n) => n + 1);
        }
      } catch (err) {
        if (err?.name === 'AbortError' || controller.signal.aborted) return;
        console.error('Failed to check the prediction generation', err);
        setGeneration({ key, value: null, error: err?.message || 'error' });
      }
    };
    timer = setTimeout(poll, PREDICTION_POLL_INTERVAL_MS);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [projectId, runningId, requestKey]);

  const version = data?.version || null;
  const needsTranslation = Boolean(version) && version.translation?.status === 'missing';
  useEffect(() => {
    if (projectId == null || !needsTranslation || !version) return undefined;
    const key = requestKey;
    const versionId = version.id;
    const controller = new AbortController();
    translateReportPredictions(projectId, versionId, outputLocale, controller.signal)
      .then((result) => setTranslated({ key, versionId, output: result.output, translation: result.translation }))
      .catch((err) => {
        if (err?.name === 'AbortError') return;
        console.error('Failed to translate the AI predictions', err);
        setTranslated({ key, versionId, output: null, translation: { locale: DEFAULT_LOCALE, status: 'fallback' } });
      });
    return () => controller.abort();
    // version.id is what matters - the object identity changes on every reload.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, needsTranslation, version?.id, outputLocale, requestKey]);

  const ownTranslation = translated.key === requestKey ? translated : null;
  const translating = needsTranslation && !(ownTranslation && ownTranslation.versionId === version?.id);
  const shown = displayedVersion(version, ownTranslation);
  const freshness = data?.freshness || null;

  useEffect(() => {
    if (!onVersionChange) return;
    onVersionChange(version
      ? { scopeKey: scope, versionId: version.id, stale: Boolean(freshness?.stale) }
      : { scopeKey: scope, versionId: null, stale: false });
  }, [onVersionChange, scope, version?.id, freshness?.stale]); // eslint-disable-line react-hooks/exhaustive-deps

  const generate = async () => {
    if (projectId == null || starting === requestKey || running) return;
    const key = requestKey;
    setStarting(key);
    setGeneration({ key, value: null, error: null });
    try {
      const result = await startReportPredictions(projectId, {
        period: runId ? undefined : period,
        run_id: runId || undefined,
        horizon_days: horizon,
        locale: outputLocale,
      });
      if (requestKeyRef.current !== key) return;
      setGeneration({ key, value: result?.generation || null, error: null });
    } catch (err) {
      console.error('Failed to start generating AI predictions', err);
      if (requestKeyRef.current === key) setGeneration({ key, value: null, error: err?.message || 'error' });
    } finally {
      setStarting((current) => (current === key ? null : current));
    }
  };

  const busy = Boolean(running) || starting === requestKey;
  const finishedFailure = ownGeneration.value?.status === 'failed' ? ownGeneration.value : null;
  const failure = finishedFailure || (!running ? data?.last_failure : null);

  // Like the executive summary, keep the section current without a click:
  // when this selection has no saved version, or its version is stale, start
  // one generation. Once per (selection, version), and never after a failure
  // newer than the version - a broken model must not be retried on every load
  // - nor off a version a generation watched here just produced, which would
  // otherwise loop for as long as the evidence keeps changing.
  const autoStartedRef = useRef(new Set());
  const autoKey = data && !running && !failure && !ownGeneration.error && (!version || freshness?.stale)
    ? `${requestKey}|${version?.id ?? 'none'}`
    : null;
  useEffect(() => {
    if (!autoKey || autoStartedRef.current.has(autoKey)) return;
    if (version && watchedVersionsRef.current.has(version.id)) return;
    autoStartedRef.current.add(autoKey);
    generate();
  }, [autoKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const loading = projectId != null && !data && !loadError;

  return (
    <section id={id} className="report-brief-section report-predictions-section" aria-labelledby={headingId}>
      <header>
        <span>{number}</span>
        <h3 id={headingId}>{t('predictions.title')}</h3>
        <span className="report-trend-actions">
          <button
            type="button"
            className="btn-secondary toolbar-button report-predictions-generate-btn"
            onClick={generate}
            disabled={busy || loading || projectId == null}
            aria-busy={busy}
          >
            {busy ? <Loader2 size={14} className="spin" aria-hidden="true" /> : <Sparkles size={14} aria-hidden="true" />}
            {busy ? t('predictions.generating') : version ? t('predictions.regenerate') : t('predictions.generate')}
          </button>
        </span>
      </header>

      <div className="report-variation-toolbar">
        <div className="report-variation-toolbar-group">
          <CalendarRange size={14} aria-hidden="true" className="report-variation-toolbar-icon" />
          <span className="report-variation-toolbar-label" id={`${headingId}-horizon`}>{t('predictions.horizonLabel')}</span>
          <div className="language-switcher" role="group" aria-labelledby={`${headingId}-horizon`}>
            {PREDICTION_HORIZONS.map((days) => (
              <button
                key={days}
                type="button"
                className={`language-switcher-option${days === horizon ? ' is-active' : ''}`}
                aria-pressed={days === horizon}
                onClick={() => setHorizon(days)}
              >
                {t('predictions.horizonDays', { count: days, days: formatNumber(days, locale) })}
              </button>
            ))}
          </div>
        </div>
        <div className="report-variation-toolbar-group">
          <div className="language-switcher" role="group" aria-label={t('outputLanguage.label')} title={t('outputLanguage.hint')}>
            <Languages size={14} aria-hidden="true" className="language-switcher-icon" />
            {SUPPORTED_LOCALES.map((code) => (
              <button
                key={code}
                type="button"
                lang={code}
                dir={isRtlLocale(code) ? 'rtl' : 'ltr'}
                className={`language-switcher-option${code === outputLocale ? ' is-active' : ''}`}
                aria-pressed={code === outputLocale}
                onClick={() => setOutputLocale(code)}
              >
                {LOCALE_NATIVE_NAMES[code]}
              </button>
            ))}
          </div>
        </div>
      </div>

      <p className="report-predictions-disclaimer">{t('predictions.disclaimer')}</p>

      {busy ? <GenerationProgress generation={running} hasPrevious={Boolean(version)} /> : null}
      <div role="status" aria-live="polite">
        {translating ? (
          <p className="report-trend-summary-status report-predictions-inline-status">
            <Loader2 size={13} className="spin" aria-hidden="true" /> {t('predictions.translating')}
          </p>
        ) : null}
      </div>

      {ownGeneration.error ? (
        <p className="report-trend-summary-status report-trend-summary-error" role="alert">
          <AlertCircle size={13} aria-hidden="true" /> {t('predictions.startError')}
          <span dir="auto"> {ownGeneration.error}</span>
        </p>
      ) : null}
      {!busy && failure ? (
        <p className="report-trend-summary-status report-trend-summary-error" role="alert">
          <AlertCircle size={13} aria-hidden="true" />{' '}
          {version ? t('predictions.failedKeptPrevious') : t('predictions.failed')}
          {failure.error ? <span dir="auto"> {failure.error}</span> : null}
        </p>
      ) : null}

      {loadError && !data ? (
        <div className="report-trend-summary-status report-trend-summary-error" role="alert">
          <AlertCircle size={13} aria-hidden="true" /> {t('predictions.loadError')}
          <button type="button" className="btn-secondary report-predictions-retry" onClick={() => setReloadNonce((n) => n + 1)}>
            {t('predictions.retry')}
          </button>
        </div>
      ) : loading ? (
        <PredictionSkeleton label={t('predictions.loading')} />
      ) : !shown ? (
        busy ? <PredictionSkeleton /> : (
          <div className="report-predictions-empty">
            <Sparkles size={20} aria-hidden="true" />
            <p>{t('predictions.empty')}</p>
          </div>
        )
      ) : (
        <div className={busy ? 'report-predictions-refreshing' : undefined}>
          <PredictionVersion version={shown} freshness={freshness} />
        </div>
      )}
    </section>
  );
}

/**
 * A running generation as a stepper: the steps the backend planned for it
 * (collect, condense, forecast, check, translate - only the ones this
 * generation takes), each with its own bar. The current step's bar fills by
 * done/total when it has countable parts (digest batches, theme forecasts,
 * reviewed predictions) and sweeps otherwise.
 */
function GenerationProgress({ generation, hasPrevious }) {
  const { t, i18n } = useTranslation('reports');
  const locale = i18n.language;
  const progress = generation?.progress || {};
  const steps = progress.steps?.length ? progress.steps : DEFAULT_STEPS;
  const stage = generation?.stage || 'queued';
  const currentIndex = stage === 'queued' ? -1 : stage === 'done' ? steps.length : steps.indexOf(stage);
  const counted = Number.isFinite(progress.total) && progress.total > 0;
  const elapsed = useElapsedSeconds(generation?.started_at);

  const scopeText = progress.items
    ? (progress.themes > 1
      ? t('predictions.progressScopeThemes', {
        items: formatNumber(progress.items, locale), themes: formatNumber(progress.themes, locale),
      })
      : t('predictions.progressScope', { count: progress.items, items: formatNumber(progress.items, locale) }))
    : null;
  const countText = counted
    ? t(`predictions.progressCount.${stage}`, {
      done: formatNumber(progress.done || 0, locale),
      total: formatNumber(progress.total, locale),
      defaultValue: '',
    })
    : '';
  const meta = [scopeText, elapsed != null ? t('predictions.elapsed', { time: formatElapsed(elapsed, locale) }) : null]
    .filter(Boolean).join(' · ');

  return (
    <div className="report-predictions-progress">
      <ol className="report-predictions-steps" aria-label={t('predictions.progressLabel')}>
        {steps.map((step, index) => {
          const state = index < currentIndex ? 'done' : index === currentIndex ? 'current' : 'upcoming';
          const fill = state === 'done' ? 100
            : state === 'current' && counted ? Math.round(((progress.done || 0) / progress.total) * 100) : 0;
          return (
            <li key={step} className={`report-predictions-step is-${state}`} aria-current={state === 'current' ? 'step' : undefined}>
              <span className="report-predictions-step-label">
                <span className="report-predictions-step-icon" aria-hidden="true">
                  {state === 'done' ? <Check size={11} strokeWidth={3} />
                    : state === 'current' ? <Loader2 size={11} className="spin" />
                      : formatNumber(index + 1, locale)}
                </span>
                {t(`predictions.steps.${step}`, { defaultValue: step })}
                <span className="sr-only"> ({t(`predictions.stepState.${state}`)})</span>
              </span>
              <span
                className={`report-predictions-step-bar${state === 'current' && !counted ? ' is-indeterminate' : ''}`}
                aria-hidden="true"
              >
                <span style={{ width: `${fill}%` }} />
              </span>
            </li>
          );
        })}
      </ol>
      <div role="status" aria-live="polite" className="report-predictions-progress-text">
        <strong>{t(`predictions.stages.${stage}`, { defaultValue: t('predictions.generating') })}</strong>
        {countText ? <span className="report-predictions-progress-count">{countText}</span> : null}
      </div>
      {meta || hasPrevious ? (
        <p className="report-predictions-progress-meta">
          {meta}
          {hasPrevious ? <span> {t('predictions.previousStillShown')}</span> : null}
        </p>
      ) : null}
      {elapsed != null && elapsed >= SLOW_HINT_AFTER_SECONDS ? (
        <p className="report-predictions-progress-hint">{t('predictions.slowHint')}</p>
      ) : null}
    </div>
  );
}

function PredictionSkeleton({ label }) {
  return (
    <div className="report-predictions-skeleton" aria-busy="true">
      {label ? <p className="sr-only" role="status">{label}</p> : null}
      {[0, 1, 2].map((index) => (
        <div key={index} className="report-predictions-skeleton-card" aria-hidden="true">
          <span className="intelligence-skeleton-bar" style={{ width: `${78 - index * 12}%`, height: 14 }} />
          <span className="intelligence-skeleton-bar" style={{ width: '34%', height: 10 }} />
          <span className="intelligence-skeleton-bar" style={{ width: '92%', height: 9 }} />
          <span className="intelligence-skeleton-bar" style={{ width: '64%', height: 9 }} />
        </div>
      ))}
    </div>
  );
}

// The fine print of a version - de-duplication, selection, themes, the
// review's verdicts, the model - folded away so the predictions lead.
function BuildNotes({ version }) {
  const { t, i18n } = useTranslation('reports');
  const locale = i18n.language;
  const coverage = version.coverage || {};
  const review = version.validation?.review;
  const themes = version.validation?.themes || [];
  return (
    <details className="report-predictions-about">
      <summary>{t('predictions.about')} <ChevronDown size={14} aria-hidden="true" /></summary>
      <ul>
        <li>
          {t('predictions.coverageDetail', {
            duplicates: formatNumber(coverage.duplicates_collapsed || 0, locale),
            undated: formatNumber(coverage.undated_supplied || 0, locale),
            old: formatNumber(coverage.old_supplied || 0, locale),
          })}
        </li>
        {coverage.selection?.strategy === 'sentiment_round_robin_recent' ? (
          <li>{t('predictions.selectionNote', { omitted: formatNumber(coverage.selection.omitted_groups || 0, locale) })}</li>
        ) : null}
        {themes.length ? (
          <li dir="auto">
            {t('predictions.themesSummary', { labels: themes.map((theme) => theme.label).join(t('predictions.reasonSeparator')) })}
          </li>
        ) : null}
        {review?.reviewed ? (
          <li>{t('predictions.reviewSummary', {
            kept: formatNumber(review.kept || 0, locale),
            revised: formatNumber(review.revised || 0, locale),
            dropped: formatNumber(review.dropped || 0, locale),
          })}</li>
        ) : null}
        {version.validation?.rejected_count ? (
          <li>{t('predictions.rejectedNote', { count: version.validation.rejected_count })}</li>
        ) : null}
        {version.model ? <li>{t('predictions.modelUsed', { model: version.model })}</li> : null}
      </ul>
    </details>
  );
}

function PredictionVersion({ version, freshness }) {
  const { t, i18n } = useTranslation('reports');
  const locale = i18n.language;
  const coverage = version.coverage || {};
  const evidence = new Map((version.evidence || []).map((item) => [item.id, item]));
  const anchor = day(version.forecast_anchor, locale);

  return (
    <div className="report-predictions-version">
      <dl className="report-predictions-facts">
        <div><dt>{t('predictions.facts.window')}</dt><dd>{t('predictions.dateRange', { start: day(version.forecast_start, locale), end: day(version.forecast_end, locale) })}</dd></div>
        <div><dt>{t('predictions.facts.anchor')}</dt><dd>{anchor}</dd></div>
        <div>
          <dt>{t('predictions.facts.evidenceRange')}</dt>
          <dd>{version.evidence_cutoff
            ? t('predictions.dateRange', { start: day(version.evidence_start, locale), end: day(version.evidence_cutoff, locale) })
            : t('predictions.unknownDates')}</dd>
        </div>
        <div><dt>{t('predictions.facts.generated')}</dt><dd>{formatDateTime(version.generated_at, locale) || '-'}</dd></div>
        <div>
          <dt>{t('predictions.facts.coverage')}</dt>
          <dd>{t('predictions.coverage', {
            groups: formatNumber(coverage.supplied_groups || 0, locale),
            articles: formatNumber(coverage.supplied_articles || 0, locale),
            usable: formatNumber(coverage.usable_articles || 0, locale),
          })}</dd>
        </div>
      </dl>
      <BuildNotes version={version} />

      {version.is_run_snapshot ? (
        <p className="report-predictions-notice">
          <History size={14} aria-hidden="true" />
          {version.is_historical ? t('predictions.historical', { date: anchor }) : t('predictions.snapshot', { date: anchor })}
        </p>
      ) : null}
      {freshness?.stale ? (
        <p className="report-predictions-notice is-stale">
          <AlertTriangle size={14} aria-hidden="true" />
          {t('predictions.stale', {
            reasons: (freshness.reasons || []).map((reason) => t(`predictions.staleReasons.${reason}`, { defaultValue: reason })).join(t('predictions.reasonSeparator')),
          })}
        </p>
      ) : null}
      {version.translation?.status === 'fallback' ? (
        <p className="report-trend-summary-status">{t('predictions.translationFallback')}</p>
      ) : null}

      {version.outcome === 'insufficient_evidence' ? (
        <div className="report-predictions-insufficient">
          <strong>{t('predictions.insufficientTitle')}</strong>
          <p dir="auto">{version.insufficient_reason || t('predictions.insufficientDefault', { min: 3 })}</p>
        </div>
      ) : (
        <ol className="report-predictions-list">
          {(version.predictions || []).map((prediction, index) => (
            <PredictionCard
              key={`${version.id}-${index}`}
              index={index}
              prediction={prediction}
              evidence={evidence}
            />
          ))}
        </ol>
      )}
    </div>
  );
}

function EvidenceLinks({ ids, evidence }) {
  const { t, i18n } = useTranslation('reports');
  if (!ids?.length) return null;
  return (
    <ul className="report-predictions-evidence">
      {ids.map((articleId) => {
        const item = evidence.get(articleId) || {};
        return (
          <li key={articleId}>
            <Link to={`/articles/${articleId}`} dir="auto" state={{ backTo: '/reports', backLabel: t('backToReports') }}>
              <span className="report-predictions-ref">#{articleId}</span> {item.title || t('predictions.untitled')}
            </Link>
            <span className="report-predictions-evidence-meta">
              {item.published ? day(item.published, i18n.language) : t('predictions.undated')}
              {item.group_size > 1 ? ` · ${t('predictions.groupSize', { count: item.group_size })}` : ''}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function PredictionCard({ prediction, index, evidence }) {
  const { t, i18n } = useTranslation('reports');
  const locale = i18n.language;
  const strength = prediction.evidence_strength;
  const supportCount = prediction.evidence_ids?.length || 0;
  const contraCount = prediction.contradicting_evidence_ids?.length || 0;
  return (
    <li className={`report-prediction-card is-${strength}`}>
      <div className="report-prediction-head">
        <span className="report-prediction-index" aria-hidden="true">{formatNumber(index + 1, locale)}</span>
        <h4 dir="auto">{prediction.statement}</h4>
      </div>
      <p className="report-prediction-meta">
        <span className={`report-prediction-strength is-${strength}`} title={t('predictions.strengthHint')}>
          <ShieldCheck size={12} aria-hidden="true" /> {t(`predictions.strength.${strength}`, { defaultValue: strength })}
        </span>
        <span className="report-prediction-chip">
          <CalendarRange size={12} aria-hidden="true" />{' '}
          {t('predictions.timeframe', { range: t('predictions.dateRange', { start: day(prediction.timeframe_start, locale), end: day(prediction.timeframe_end, locale) }) })}
        </span>
        {prediction.theme ? (
          <span className="report-prediction-chip report-prediction-theme" dir="auto" title={t('predictions.themeHint')}>
            {t('predictions.theme', { theme: prediction.theme })}
          </span>
        ) : null}
        <span className="report-prediction-chip">{t('predictions.evidenceCount', { count: supportCount })}</span>
        {contraCount ? (
          <span className="report-prediction-chip is-contra">{t('predictions.contradictingCount', { count: contraCount })}</span>
        ) : null}
      </p>
      <div className="report-prediction-body">
        <p dir="auto"><strong>{t('predictions.fields.reasoning')}</strong> {prediction.reasoning}</p>
        <div>
          <strong>{t('predictions.fields.evidence')}</strong>
          <EvidenceLinks ids={prediction.evidence_ids} evidence={evidence} />
        </div>
        {contraCount ? (
          <div>
            <strong>{t('predictions.fields.contradicting')}</strong>
            <EvidenceLinks ids={prediction.contradicting_evidence_ids} evidence={evidence} />
          </div>
        ) : null}
      </div>
      <details className="report-prediction-details">
        <summary>
          <span className="report-prediction-details-show">{t('predictions.showDetails')}</span>
          <span className="report-prediction-details-hide">{t('predictions.hideDetails')}</span>
          <ChevronDown size={14} aria-hidden="true" />
        </summary>
        <div className="report-prediction-body">
          <p dir="auto"><strong>{t('predictions.fields.strength')}</strong> {prediction.strength_explanation}</p>
          {prediction.assumptions?.length ? (
            <div>
              <strong>{t('predictions.fields.assumptions')}</strong>
              <ul>{prediction.assumptions.map((text) => <li key={text} dir="auto">{text}</li>)}</ul>
            </div>
          ) : null}
          <p dir="auto"><strong>{t('predictions.fields.alternative')}</strong> {prediction.alternative_outcome}</p>
          {prediction.supporting_signals?.length || prediction.weakening_signals?.length ? (
            <div className="report-prediction-signals">
              {prediction.supporting_signals?.length ? (
                <div>
                  <strong>{t('predictions.fields.supporting')}</strong>
                  <ul>{prediction.supporting_signals.map((text) => <li key={text} dir="auto">{text}</li>)}</ul>
                </div>
              ) : null}
              {prediction.weakening_signals?.length ? (
                <div>
                  <strong>{t('predictions.fields.weakening')}</strong>
                  <ul>{prediction.weakening_signals.map((text) => <li key={text} dir="auto">{text}</li>)}</ul>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      </details>
    </li>
  );
}
