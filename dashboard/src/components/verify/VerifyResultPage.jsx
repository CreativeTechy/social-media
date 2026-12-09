import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  ArrowLeft,
  CalendarClock,
  CloudUpload,
  Copy,
  ExternalLink,
  FileText,
  History,
  Info,
  Loader2,
  Quote,
  ScanSearch,
  ShieldCheck,
  Trash2,
} from 'lucide-react';
import ConfirmModal from '../ConfirmModal';
import { translateApiError } from '../../lib/apiError.js';
import { formatDate, formatDateTime, formatNumber, formatTime } from '../../lib/i18nFormat.js';
import { ACTIVE_STATUSES, deleteCheck, fetchCheck, reviewCheck, thumbnailUrl, translateCheck } from '../../api/verifyApi.js';
import { ConfidenceMeter, VerdictBadge } from './verifyShared.jsx';
import {
  CLAIM_VERDICTS,
  MEDIA_VERDICTS,
  hostOf,
  interfaceLanguage,
  knownProviderError,
  localizedTexts,
  percent,
  providerLabel,
  providerName,
  reasoningCode,
  verdictTone,
} from './verifyFormat.js';
import '../../styles/AdminUsers.css';
import '../../styles/Verify.css';

const POLL_MS = 2000;
const MEDIA_STAGES = ['ingest', 'forensics', 'detect', 'trace', 'verdict', 'explain'];
const CLAIM_STAGES = ['decompose', 'evidence', 'judge', 'explain'];

function ErrorLine({ error }) {
  const { t } = useTranslation('errors');
  if (!error) return null;
  return <p className="verify-error" role="alert">{translateApiError(t, error)}</p>;
}

function formatBytes(bytes, locale) {
  if (!bytes) return '—';
  const unit = { style: 'unit', unitDisplay: 'short' };
  if (bytes < 1024 * 1024) return formatNumber(bytes / 1024, locale, { ...unit, unit: 'kilobyte', maximumFractionDigits: 0 });
  return formatNumber(bytes / (1024 * 1024), locale, { ...unit, unit: 'megabyte', maximumFractionDigits: 1 });
}

// A progress line in the viewer's language; lines carry a `code` (+ params)
// from services/verify/jobs.py, the English message is the fallback.
function logText(entry, t) {
  if (!entry.code) return entry.message;
  return t(`logs.${entry.code}`, { ...(entry.params || {}), defaultValue: entry.message });
}

function providerError(text, fallbackKey, t) {
  const known = knownProviderError(text);
  return known ? t(`mediaResult.providerErrors.${known}`) : t(fallbackKey, { error: text });
}

function SignalDetailValue({ name, value, t, locale }) {
  if (name === 'score') return <span className="ltr-isolate">{percent(value)}</span>;
  if (typeof value === 'boolean') return <span>{t(value ? 'values.yes' : 'values.no')}</span>;
  if (typeof value === 'number') return <span>{formatNumber(value, locale)}</span>;
  if (name === 'provider') return <span className="ltr-isolate">{providerLabel(value)}</span>;
  if (name === 'taken_at') {
    const formatted = formatDateTime(value, locale);
    if (formatted) return <span>{formatted}</span>;
  }
  return <span className="ltr-isolate">{Array.isArray(value) ? value.join(', ') : String(value)}</span>;
}

function Progress({ check, t, locale }) {
  const stages = check.kind === 'media' ? MEDIA_STAGES : CLAIM_STAGES;
  const current = stages.indexOf(check.stage);
  const logs = check.logs || [];
  return (
    <section className="glass-card verify-progress" aria-live="polite">
      <h2><Loader2 size={18} className="verify-spin" /> {t('result.running')}</h2>
      <ol className="verify-steps">
        {stages.map((stage, index) => (
          <li key={stage} className={index < current ? 'verify-step-done' : index === current ? 'verify-step-active' : ''}>
            {t(`stages.${stage}`)}
          </li>
        ))}
      </ol>
      {logs.length ? (
        <details className="verify-logs">
          <summary>{t('result.progress')}</summary>
          <ul>
            {logs.slice(-12).map((entry, index) => (
              <li key={`${entry.ts}-${index}`}>
                <span className="verify-muted ltr-isolate">{formatTime(entry.ts, locale, { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</span>{' '}
                {logText(entry, t)}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  );
}

function SummaryText({ check, texts, translation, t }) {
  if (texts.summary) return <p className="verify-summary" dir="auto">{texts.summary}</p>;
  if (translation === 'pending') {
    return <p className="verify-summary verify-muted"><Loader2 size={14} className="verify-spin" aria-hidden="true" /> {t('result.translating')}</p>;
  }
  const original = check.result?.summary;
  if (original) {
    return (
      <>
        <p className="verify-summary" dir="auto">{original}</p>
        <p className="verify-muted"><Info size={13} aria-hidden="true" /> {t('result.translationUnavailable')}</p>
      </>
    );
  }
  return <p className="verify-summary">{t('result.noSummary')}</p>;
}

// Which external providers this check actually sent material to (names and
// what kind of material, recorded by the backend - never the payloads).
function ExternalUseLine({ check, t }) {
  const calls = check.external_calls || [];
  if (!calls.length) {
    return <p className="verify-muted"><ShieldCheck size={13} aria-hidden="true" /> {t('result.localOnly')}</p>;
  }
  const seen = [];
  for (const call of calls) {
    const name = providerName(call.provider, t);
    const label = `${name} (${t(`sends.${call.sent}`, { defaultValue: call.sent })})`;
    if (!seen.includes(label)) seen.push(label);
  }
  return (
    <div className="verify-flag">
      <CloudUpload size={15} aria-hidden="true" /> {t('result.externalSent')}
      <ul className="verify-plain-list">
        {seen.map((label) => <li key={label} className="ltr-isolate">{label}</li>)}
      </ul>
    </div>
  );
}

function VerdictBanner({ check, texts, translation, t, locale }) {
  const result = check.result || {};
  const decision = result.decision || {};
  const shown = check.review_verdict || check.verdict;
  const unavailable = (result.unavailable || []).map((key) => t(`unavailableSignals.${key}`, { defaultValue: key }));
  return (
    <section className={`glass-card verify-banner verify-tone-${verdictTone(shown)}-soft`} aria-labelledby="verify-verdict-label">
      <p id="verify-verdict-label" className="verify-verdict-label">{t('result.verdictLabel')}</p>
      <div className="verify-banner-head">
        <VerdictBadge verdict={shown} size="lg" />
        {check.review_verdict ? (
          <span className="verify-chip"><ShieldCheck size={12} aria-hidden="true" /> {t('review.automated', { verdict: t(`verdicts.${check.verdict}`) })}</span>
        ) : null}
        {!check.review_verdict ? <ConfidenceMeter value={check.confidence} level={check.confidence_level} /> : null}
      </div>
      <p className="verify-banner-help">{t(`verdictHelp.${shown}`, { defaultValue: '' })}</p>
      <p className="verify-hint">{t('result.verdictDistinct')}</p>
      {check.review_verdict && check.review_note ? (
        <blockquote className="verify-review-note" dir="auto">{check.review_note}</blockquote>
      ) : null}
      {check.review_verdict ? (
        <p className="verify-muted">{t('review.by', { user: check.reviewed_by_username || '?', date: formatDateTime(check.reviewed_at, locale) })}</p>
      ) : null}

      <h3 className="verify-subtitle">{t('result.summary')}</h3>
      <SummaryText check={check} texts={texts} translation={translation} t={t} />

      {decision.context_flag ? (
        <p className="verify-flag"><CalendarClock size={15} aria-hidden="true" /> {t(`mediaResult.contextFlag.${decision.context_flag.type}`, { days: formatNumber(decision.context_flag.days, locale) })}</p>
      ) : null}
      {decision.conflicting_signals ? <p className="verify-flag">{t('result.conflict')}</p> : null}
      {check.cached_from ? <p className="verify-muted"><History size={13} aria-hidden="true" /> {t('result.cached')}</p> : null}
      {unavailable.length ? <p className="verify-muted"><Info size={13} aria-hidden="true" /> {t('result.unavailable', { list: unavailable.join(locale === 'ar' ? '، ' : ', ') })}</p> : null}
      <ExternalUseLine check={check} t={t} />
      <p className="verify-disclaimer">{t('result.disclaimer')}</p>
    </section>
  );
}

function SignalList({ signals, t, locale }) {
  if (!signals?.length) return <p className="verify-muted">{t('mediaResult.noSignals')}</p>;
  return (
    <ul className="verify-signals">
      {signals.map((signal) => {
        const details = Object.entries(signal.detail || {}).filter(([, value]) => value !== null && value !== undefined && value !== '' && !(Array.isArray(value) && !value.length));
        return (
          <li key={signal.key} className={`verify-signal verify-signal-${signal.direction}`}>
            <div className="verify-signal-head">
              <strong>{t(`signals.${signal.key}`, { defaultValue: signal.key })}</strong>
              <span className="verify-chip">{t(`direction.${signal.direction}`)} · {t(`strength.${signal.strength}`)}</span>
            </div>
            {details.length ? (
              <div className="verify-signal-detail">
                {details.map(([key, value]) => (
                  <span key={key} className="verify-kv">
                    <span className="verify-muted">{t(`signalDetail.${key}`, { defaultValue: key })}</span>{' '}
                    <SignalDetailValue name={key} value={value} t={t} locale={locale} />
                  </span>
                ))}
              </div>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

function MediaDetails({ check, t, locale }) {
  const result = check.result || {};
  const media = result.media || {};
  const detector = result.detector;
  const prov = result.provenance || {};
  const origin = result.origin;
  const c2pa = result.forensics?.c2pa || {};
  const metadata = result.forensics?.metadata || result.forensics?.video;
  const [thumbFailed, setThumbFailed] = useState(false);

  return (
    <>
      <div className="verify-grid">
        <section className="glass-card">
          <h2 className="verify-section-title">{t('mediaResult.preview')}</h2>
          {media.has_thumbnail && !thumbFailed ? (
            <img className="verify-thumb" src={thumbnailUrl(check.id)} alt="" onError={() => setThumbFailed(true)} />
          ) : (
            <div className="verify-thumb verify-thumb-empty">{t('mediaResult.noPreview')}</div>
          )}
          <dl className="verify-facts">
            {media.filename ? (<><dt>{t('mediaResult.file')}</dt><dd className="ltr-isolate">{media.filename}</dd></>) : null}
            <dt>{t('mediaResult.type')}</dt><dd className="ltr-isolate">{media.mime || '—'}</dd>
            <dt>{t('mediaResult.size')}</dt><dd>{formatBytes(media.size_bytes, locale)}</dd>
            {media.width ? (<><dt>{t('mediaResult.dimensions')}</dt><dd className="ltr-isolate">{media.width}×{media.height}</dd></>) : null}
            {media.duration ? (<><dt>{t('mediaResult.duration')}</dt><dd>{t('mediaResult.seconds', { n: formatNumber(Math.round(media.duration), locale) })}</dd></>) : null}
            {media.frames?.length ? (<><dt>{t('mediaResult.frames')}</dt><dd>{formatNumber(media.frames.length, locale)}</dd></>) : null}
          </dl>
          {origin && (origin.post_url || origin.page_url) ? (
            <div className="verify-origin">
              <h3 className="verify-subtitle">{t('mediaResult.origin')}</h3>
              {origin.author ? <p>{t('mediaResult.postedBy', { author: origin.author })}</p> : null}
              {origin.posted_at ? <p className="verify-muted">{t('mediaResult.postedAt', { date: formatDate(origin.posted_at, locale) })}</p> : null}
              {origin.text ? <p className="verify-origin-text" dir="auto">{origin.text.slice(0, 400)}</p> : null}
              <a href={origin.post_url || origin.page_url} target="_blank" rel="noopener noreferrer" className="verify-link">
                {t('mediaResult.openPost')} <ExternalLink size={12} aria-hidden="true" />
              </a>
            </div>
          ) : null}
        </section>

        <section className="glass-card">
          <h2 className="verify-section-title">{t('mediaResult.signals')}</h2>
          <SignalList signals={result.signals} t={t} locale={locale} />
          {detector ? (
            <div className="verify-detector">
              <h3 className="verify-subtitle">{t('mediaResult.detector')} <span className="verify-muted ltr-isolate">({providerLabel(detector.provider)})</span></h3>
              {detector.error ? (
                <p className="verify-flag">{providerError(detector.error, 'mediaResult.detectorError', t)}</p>
              ) : (
                <dl className="verify-facts">
                  <dt>{t('mediaResult.aiScore')}</dt><dd className="ltr-isolate">{percent(detector.ai_score)}</dd>
                  {detector.deepfake_score != null ? (<><dt>{t('mediaResult.deepfakeScore')}</dt><dd className="ltr-isolate">{percent(detector.deepfake_score)}</dd></>) : null}
                  {detector.generator ? (<><dt>{t('mediaResult.generator')}</dt><dd className="ltr-isolate">{detector.generator}</dd></>) : null}
                  {detector.frame_scores?.length ? (<><dt>{t('mediaResult.frameScores')}</dt><dd className="ltr-isolate">{detector.frame_scores.map(percent).join(' · ')}</dd></>) : null}
                </dl>
              )}
            </div>
          ) : null}
        </section>
      </div>

      {prov.available ? (
        <section className="glass-card">
          <h2 className="verify-section-title">{t('mediaResult.source')}</h2>
          {prov.best_guess?.length ? <p className="verify-muted">{t('mediaResult.bestGuess', { labels: prov.best_guess.join(', ') })}</p> : null}
          <h3 className="verify-subtitle">{t('mediaResult.earliest')}</h3>
          {prov.earliest ? (
            <div className="verify-earliest">
              <a href={prov.earliest.url} target="_blank" rel="noopener noreferrer" className="verify-link" dir="auto">
                {prov.earliest.title || hostOf(prov.earliest.url)} <ExternalLink size={12} aria-hidden="true" />
              </a>
              <span className="verify-muted">
                <span className="ltr-isolate">{prov.earliest.domain}</span> · {formatDate(prov.earliest.date, locale)}
                {prov.earliest.trusted ? ` · ${t('mediaResult.trusted')}` : ''}
              </span>
              <p className="verify-hint">{t('mediaResult.earliestNote')}</p>
            </div>
          ) : (
            <p className="verify-muted">{t('mediaResult.noEarliest')}</p>
          )}
          <h3 className="verify-subtitle">{t('mediaResult.appearances', { n: formatNumber(prov.appearances?.length || 0, locale) })}</h3>
          {prov.appearances?.length ? (
            <ol className="verify-timeline">
              {prov.appearances.map((item) => (
                <li key={item.url} className={item.trusted ? 'verify-timeline-trusted' : ''}>
                  <span className="verify-timeline-date">{item.date ? formatDate(item.date, locale) : t('mediaResult.undated')}</span>
                  <span className="verify-timeline-body">
                    <a href={item.url} target="_blank" rel="noopener noreferrer" className="verify-link" dir="auto">
                      {item.title || hostOf(item.url)}
                    </a>
                    <span className="verify-muted">
                      <span className="ltr-isolate">{item.domain}</span> · {t(`mediaResult.match.${item.match}`, { defaultValue: item.match })}
                      {item.trusted ? ` · ${t('mediaResult.trusted')}` : ''}
                    </span>
                  </span>
                </li>
              ))}
            </ol>
          ) : (
            <p className="verify-muted">{prov.error ? providerError(prov.error, 'mediaResult.traceError', t) : t('mediaResult.noAppearances')}</p>
          )}
        </section>
      ) : null}

      {result.previous_checks?.length ? (
        <section className="glass-card">
          <h2 className="verify-section-title">{t('mediaResult.previous')}</h2>
          <ul className="verify-plain-list">
            {result.previous_checks.map((prev) => (
              <li key={prev.id}>
                <Link to={`/under-scope/${prev.id}`} className="verify-link">
                  {t('mediaResult.previousItem', { id: prev.id, date: formatDate(prev.created_at, locale) })}
                </Link>{' '}
                <VerdictBadge verdict={prev.verdict} />
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <details className="glass-card verify-raw">
        <summary>{t('mediaResult.metadata')}</summary>
        <h3 className="verify-subtitle">{t('mediaResult.c2pa')}</h3>
        {c2pa.present ? (
          <dl className="verify-facts">
            {c2pa.claim_generator ? (<><dt>{t('mediaResult.c2paGenerator')}</dt><dd className="ltr-isolate">{c2pa.claim_generator}</dd></>) : null}
            {c2pa.issuer ? (<><dt>{t('mediaResult.c2paIssuer')}</dt><dd className="ltr-isolate">{c2pa.issuer}</dd></>) : null}
            {c2pa.valid === false ? (<><dt>{t('mediaResult.c2paSignature')}</dt><dd>{t('mediaResult.c2paInvalid')}</dd></>) : null}
          </dl>
        ) : (
          <p className="verify-muted">{c2pa.present === null ? t('mediaResult.c2paUnknown') : t('mediaResult.c2paNone')}</p>
        )}
        {metadata ? <pre dir="ltr" className="verify-pre">{JSON.stringify(metadata, null, 2)}</pre> : null}
      </details>
    </>
  );
}

function claimReasoning(claim, index, texts, t) {
  const code = reasoningCode(claim);
  if (code) return t(`claimResult.reasoningCode.${code}`);
  return texts.reasonings?.[index] || claim.reasoning;
}

// A local article opens on its own page; everything else is an outside link.
function EvidenceLink({ item, children }) {
  if (item.type === 'local_article' && item.article_id) {
    return <Link to={`/articles/${item.article_id}`} className="verify-link" dir="auto">{children}</Link>;
  }
  return (
    <a href={item.url} target="_blank" rel="noopener noreferrer" className="verify-link" dir="auto">
      {children} <ExternalLink size={11} aria-hidden="true" />
    </a>
  );
}

function ClaimDetails({ check, texts, t, locale }) {
  const result = check.result || {};
  return (
    <>
      <section className="glass-card">
        <h2 className="verify-section-title">{t('claimResult.input')}</h2>
        <p className="verify-input-text" dir="auto">{check.input_text}</p>
        {check.article_id ? (
          <p className="verify-source-line">
            <FileText size={13} aria-hidden="true" /> {t('claim.fromArticle')}:{' '}
            <Link to={`/articles/${check.article_id}`} className="ltr-isolate">#{check.article_id}</Link>
          </p>
        ) : null}
        {check.input_ref ? (
          <p className="verify-source-line">
            <FileText size={13} aria-hidden="true" /> {t('claimResult.sourceArticle')}:{' '}
            <a href={check.input_ref} target="_blank" rel="noopener noreferrer" className="ltr-isolate">{check.input_ref}</a>
          </p>
        ) : null}
      </section>

      <h2 className="verify-section-heading">{t('claimResult.claims')}</h2>
      {(result.claims || []).map((claim, index) => {
        const byId = Object.fromEntries((claim.evidence || []).map((item) => [item.id, item]));
        return (
          <section key={index} className={`glass-card verify-claim verify-tone-${verdictTone(claim.verdict)}-edge`}>
            <div className="verify-claim-head">
              <span className="verify-muted">{t('claimResult.claimN', { n: formatNumber(index + 1, locale) })}</span>
              <VerdictBadge verdict={claim.verdict} />
              <ConfidenceMeter value={claim.confidence} level={claim.confidence_level} />
            </div>
            <p className="verify-claim-text" dir="auto">{claim.claim}</p>
            {claim.reasoning ? (
              <p><strong>{t('claimResult.reasoning')}:</strong> <span dir="auto">{claimReasoning(claim, index, texts, t)}</span></p>
            ) : null}

            <h3 className="verify-subtitle">{t('claimResult.citations')}</h3>
            {claim.citations?.length ? (
              <ul className="verify-citations">
                {claim.citations.map((cite, citeIndex) => {
                  const item = byId[cite.evidence_id] || {};
                  return (
                    <li key={`${cite.evidence_id}-${citeIndex}`} className={`verify-citation verify-stance-${cite.stance}`}>
                      <span className="verify-chip">{t(`claimResult.stance.${cite.stance}`)}</span>
                      {cite.quote ? <blockquote dir="auto"><Quote size={12} aria-hidden="true" /> {cite.quote}</blockquote> : null}
                      {item.rating ? <span className="verify-rating">{t('claimResult.rating', { rating: item.rating })}</span> : null}
                      <EvidenceLink item={item}>{item.publisher || item.domain || hostOf(item.url)} — {item.title}</EvidenceLink>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p className="verify-muted">{t('claimResult.noCitations')}</p>
            )}

            <details className="verify-evidence">
              <summary>{t('claimResult.evidence', { n: formatNumber(claim.evidence?.length || 0, locale) })}</summary>
              {claim.evidence?.length ? (
                <ul>
                  {claim.evidence.map((item) => (
                    <li key={item.id}>
                      <span className="verify-chip">{t(`claimResult.evidenceType.${item.type}`, { defaultValue: item.type })}</span>
                      {item.trusted ? <span className="verify-chip verify-chip-ok">{t('mediaResult.trusted')}</span> : null}
                      <EvidenceLink item={item}>{item.title || hostOf(item.url)}</EvidenceLink>
                      <span className="verify-muted"> · <span className="ltr-isolate">{item.domain}</span>{item.date ? ` · ${formatDate(item.date, locale)}` : ''}</span>
                      {item.rating ? <span className="verify-rating"> {t('claimResult.rating', { rating: item.rating })}</span> : null}
                      {item.snippet ? <p className="verify-snippet" dir="auto">{item.snippet}</p> : null}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="verify-muted">{t('claimResult.noEvidence')}</p>
              )}
            </details>
          </section>
        );
      })}
    </>
  );
}

function verdictName(verdict, t) {
  return verdict ? t(`verdicts.${verdict}`, { defaultValue: verdict }) : t('review.automatedShort');
}

// The append-only override trail: every reviewer change, oldest first.
export function ReviewHistory({ history, t, locale }) {
  return (
    <section className="glass-card" aria-labelledby="verify-review-history">
      <h2 id="verify-review-history" className="verify-section-title"><History size={16} aria-hidden="true" /> {t('review.historyTitle')}</h2>
      {history?.length ? (
        <ol className="verify-history-trail">
          {history.map((entry) => (
            <li key={entry.id}>
              <span>
                {t('review.historyItem', {
                  user: entry.reviewer_name || '?',
                  from: verdictName(entry.previous_verdict, t),
                  to: verdictName(entry.new_verdict, t),
                })}
              </span>
              <span className="verify-muted"> · {formatDateTime(entry.created_at, locale)}</span>
              {entry.note ? <blockquote className="verify-review-note" dir="auto">{entry.note}</blockquote> : null}
            </li>
          ))}
        </ol>
      ) : (
        <p className="verify-muted">{t('review.historyEmpty')}</p>
      )}
    </section>
  );
}

function ReviewPanel({ check, onSaved, t }) {
  const options = check.kind === 'media' ? MEDIA_VERDICTS : CLAIM_VERDICTS;
  const [verdict, setVerdict] = useState(check.review_verdict || '');
  const [note, setNote] = useState(check.review_note || '');
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState(null);

  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const body = await reviewCheck(check.id, { verdict, note });
      onSaved(body);
      setSaved(true);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="glass-card verify-review" onSubmit={save}>
      <h2 className="verify-section-title"><ShieldCheck size={16} aria-hidden="true" /> {t('review.title')}</h2>
      <p className="verify-hint">{t('review.hint')}</p>
      <ErrorLine error={error} />
      <label className="verify-field">
        <span className="verify-label">{t('review.verdict')}</span>
        <select value={verdict} onChange={(event) => { setVerdict(event.target.value); setSaved(false); }}>
          <option value="">{t('review.keep')}</option>
          {options.map((option) => <option key={option} value={option}>{t(`verdicts.${option}`)}</option>)}
        </select>
      </label>
      <label className="verify-field">
        <span className="verify-label">{t('review.note')}</span>
        <textarea rows={3} dir="auto" value={note} disabled={!verdict} placeholder={t('review.notePlaceholder')} onChange={(event) => setNote(event.target.value)} />
      </label>
      <div className="verify-actions">
        {saved ? <span className="verify-muted" role="status">{t('review.saved')}</span> : null}
        <button type="submit" className="btn-primary" disabled={busy}>
          {busy ? <Loader2 size={14} className="verify-spin" /> : null} {t('review.save')}
        </button>
      </div>
    </form>
  );
}

// Keyed by id, so opening another check starts from a clean slate.
export default function VerifyResultPage() {
  const { verificationId } = useParams();
  return <VerifyResultView key={verificationId} verificationId={verificationId} />;
}

function VerifyResultView({ verificationId }) {
  const { t, i18n } = useTranslation('verify');
  const locale = i18n.language;
  const lang = interfaceLanguage(i18n);
  const [translations, setTranslations] = useState({});
  const requested = useRef(new Set());
  const navigate = useNavigate();
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [copied, setCopied] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);
  const check = detail?.verification || null;

  // Polls while the check is queued/running, then stops.
  useEffect(() => {
    let active = true;
    let timer = null;
    const tick = () => {
      fetchCheck(verificationId)
        .then((body) => {
          if (!active) return;
          setDetail(body);
          setError(null);
          if (ACTIVE_STATUSES.has(body.verification.status)) timer = setTimeout(tick, POLL_MS);
        })
        .catch((err) => { if (active) setError(err); });
    };
    tick();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [verificationId, reloadToken]);

  // The summary and claim reasonings are written in one language at check
  // time; reading the check in another language fills them in once.
  const texts = localizedTexts(check, lang);
  const needsTexts = check?.status === 'success' && !texts.complete;
  useEffect(() => {
    const asked = requested.current;
    if (!needsTexts || asked.has(lang)) return undefined;
    asked.add(lang);
    let active = true;
    Promise.resolve()
      .then(() => {
        if (!active) return null;
        setTranslations((prev) => ({ ...prev, [lang]: 'pending' }));
        return translateCheck(verificationId, lang);
      })
      .then((body) => {
        if (!active || !body) return;
        setDetail((prev) => ({ ...prev, verification: body.verification }));
        setTranslations((prev) => ({ ...prev, [lang]: 'done' }));
      })
      .catch(() => { if (active) setTranslations((prev) => ({ ...prev, [lang]: 'failed' })); });
    return () => {
      active = false;
      asked.delete(lang);
    };
  }, [needsTexts, lang, verificationId]);

  const reload = () => setReloadToken((value) => value + 1);

  const remove = async () => {
    setDeleting(true);
    try {
      await deleteCheck(check.id);
      navigate('/under-scope', { replace: true });
    } catch (err) {
      setError(err);
      setDeleting(false);
      setConfirmDelete(false);
    }
  };

  const copyLink = async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard blocked (insecure context); nothing useful to report.
    }
  };

  const failed = check?.status === 'failed';

  return (
    <div className="admin-page-shell verify-page">
      <div className="admin-page-header">
        <div>
          <Link to="/under-scope" className="verify-back"><ArrowLeft size={14} className="icon-flip-rtl" /> {t('result.back')}</Link>
          <div className="admin-page-kicker"><ScanSearch size={14} /> {t('title')} · <span className="ltr-isolate">#{verificationId}</span></div>
          {check ? (
            <p className="admin-page-subtitle">
              {t(`kinds.${check.kind}`)} · {t('result.checkedBy', { user: check.username || '?', date: formatDateTime(check.created_at, locale) })}
            </p>
          ) : null}
        </div>
        {check ? (
          <div className="admin-page-toolbar">
            <button type="button" className="btn-secondary" onClick={copyLink}>
              <Copy size={14} /> {copied ? t('result.copied') : t('result.copyLink')}
            </button>
            <Link to="/under-scope" className="btn-secondary" style={{ textDecoration: 'none' }}>
              <ScanSearch size={14} /> {t('result.newCheck')}
            </Link>
            {detail?.can_delete ? (
              <button type="button" className="btn-secondary verify-danger-btn" onClick={() => setConfirmDelete(true)}>
                <Trash2 size={14} /> {t('result.delete')}
              </button>
            ) : null}
          </div>
        ) : null}
      </div>

      {error ? (
        <div>
          <ErrorLine error={error} />
          <button type="button" className="btn-secondary" onClick={reload}>{t('result.retry')}</button>
        </div>
      ) : null}

      {!check && !error ? (
        <div className="verify-loading" aria-busy="true"><Loader2 size={20} className="verify-spin" /></div>
      ) : null}

      {check && ACTIVE_STATUSES.has(check.status) ? <Progress check={check} t={t} locale={locale} /> : null}

      {failed ? (
        <section className="glass-card" role="alert">
          <h2 className="verify-section-title">{t('result.failedTitle')}</h2>
          <p className="verify-error">{t(`failure.${check.error_code || 'failed'}`, { defaultValue: t('failure.failed') })}</p>
        </section>
      ) : null}

      {check?.status === 'success' ? (
        <>
          <VerdictBanner check={check} texts={texts} translation={translations[lang]} t={t} locale={locale} />
          {check.kind === 'media'
            ? <MediaDetails check={check} t={t} locale={locale} />
            : <ClaimDetails check={check} texts={texts} t={t} locale={locale} />}
          {detail.can_review ? (
            <ReviewPanel check={check} t={t} onSaved={(body) => setDetail(body)} />
          ) : null}
          {detail.can_review || detail.review_history?.length ? (
            <ReviewHistory history={detail.review_history} t={t} locale={locale} />
          ) : null}
        </>
      ) : null}

      <ConfirmModal
        open={confirmDelete}
        title={t('result.deleteTitle')}
        message={t('result.deleteMessage')}
        confirmLabel={t('result.delete')}
        busy={deleting}
        onConfirm={remove}
        onClose={() => setConfirmDelete(false)}
      />
    </div>
  );
}
