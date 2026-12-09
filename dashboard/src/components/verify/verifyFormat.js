// Pure helpers shared by the Under Scope components (kept out of the
// component files so React fast refresh keeps working). Ported from
// strata-scraper; provider names follow backend services/verify/providers.py.

import { SUPPORTED_LOCALES, DEFAULT_LOCALE } from '../../i18n/locales.js';

// Colour family per verdict, so the history list, the result banner and the
// review chip always agree.
const TONES = {
  likely_ai_generated: 'danger',
  refuted: 'danger',
  manipulated: 'warn',
  misleading: 'warn',
  mixed: 'warn',
  likely_authentic: 'ok',
  supported: 'ok',
  inconclusive: 'neutral',
  unverified: 'neutral',
};

export const MEDIA_VERDICTS = ['likely_ai_generated', 'manipulated', 'likely_authentic', 'inconclusive'];
export const CLAIM_VERDICTS = ['supported', 'refuted', 'misleading', 'mixed', 'unverified'];

export function verdictTone(verdict) {
  return TONES[verdict] || 'neutral';
}

export function percent(value) {
  if (value == null) return '—';
  return `${Math.round(value * 100)}%`;
}

// Provider ids the API returns are brand names: shown as-is, never translated.
// The link fetchers aren't brands; they have translated names (verify.json
// `providers.*`), so providerName() takes `t`.
const PROVIDER_LABELS = {
  sightengine: 'Sightengine',
  hive: 'Hive',
  google_vision: 'Google Vision',
  serpapi: 'SerpApi',
  serpapi_lens: 'SerpApi (Google Lens)',
  serpapi_web: 'SerpApi (web search)',
  google_factcheck: 'Google Fact Check Tools',
  gdelt: 'GDELT',
  fxtwitter: 'FxTwitter',
  ytdlp: 'yt-dlp',
};

export function providerLabel(id) {
  return PROVIDER_LABELS[id] || id;
}

export function providerName(id, t) {
  if (PROVIDER_LABELS[id]) return PROVIDER_LABELS[id];
  return t(`providers.${id}`, { defaultValue: id });
}

// The providers a check of this kind would send material to, if the user opts
// in (capabilities.planned, computed by the backend from its settings).
export function plannedProviders(caps, kind, hasUrl) {
  const planned = caps?.planned || {};
  if (kind === 'claim') return planned.claim || [];
  return (hasUrl ? planned.media_url : planned.media_upload) || [];
}

// Mirrors backend services/verify/claims fallback reasonings: reasonings the
// code writes itself carry `reasoning_code`.
const LEGACY_REASONING_CODES = {
  'No evidence about this claim could be found.': 'no_evidence',
  'The evidence could not be assessed.': 'not_assessed',
};

export function reasoningCode(claim) {
  return claim?.reasoning_code || LEGACY_REASONING_CODES[(claim?.reasoning || '').trim()] || null;
}

// Fixed messages the backend itself writes onto a detector / reverse-search
// result. Anything else in those `error` fields is the provider's own text.
const KNOWN_PROVIDER_ERRORS = {
  'No frame could be analyzed.': 'noFrame',
  "Google Lens search needs a public image URL; uploads can't be searched with this provider.": 'lensNeedsUrl',
};

export function knownProviderError(text) {
  return KNOWN_PROVIDER_ERRORS[(text || '').trim()] || null;
}

export function interfaceLanguage(i18n) {
  const code = (i18n?.resolvedLanguage || i18n?.language || '').split('-')[0];
  return SUPPORTED_LOCALES.includes(code) ? code : DEFAULT_LOCALE;
}

function baseLanguage(check) {
  const result = check?.result || {};
  if (result.summary_language) return result.summary_language;
  return result.cached ? null : check?.language || null;
}

// The model-written texts of a finished check in `lang`: the summary, and per
// claim the judge's reasoning (English at the source, translated for any
// other language). `complete` is false when something still has to be written
// by POST /api/verify/{id}/translations.
export function localizedTexts(check, lang) {
  const result = check?.result || {};
  const claims = result.claims || [];
  const stored = result.translations?.[lang] || null;
  let summary = stored?.summary || null;
  if (!summary && baseLanguage(check) === lang) summary = result.summary || null;
  const reasonings = lang === 'en'
    ? claims.map((claim) => claim.reasoning || null)
    : (Array.isArray(stored?.reasonings) ? stored.reasonings : null);
  const needsReasonings = check?.kind === 'claim' && lang !== 'en'
    && claims.some((claim) => claim.reasoning && !reasoningCode(claim));
  return { summary, reasonings, complete: Boolean(summary) && (!needsReasonings || Boolean(reasonings)) };
}

export function hostOf(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return url;
  }
}
