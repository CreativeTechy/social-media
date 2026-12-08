import { useTranslation } from 'react-i18next';
import { Link2, X } from 'lucide-react';
import { EVIDENCE_DIMENSIONS, HAS_FLAGS, parseHas, readPublishedDate } from '../../lib/evidenceLinks.js';
import { categoryLabel } from '../../lib/articleHelpers.jsx';
import { useDemographicLabels } from '../../lib/demographicLabels.js';
import { formatDate, formatLanguageName } from '../../lib/i18nFormat.js';
import { eventTypeLabel, useEventTypes } from '../../lib/eventTypes.js';

const PERIOD_LABEL_KEYS = { '7d': 'dashboard:periods.last7d', '30d': 'dashboard:periods.last30d', all: 'dashboard:periods.allTime' };

function dimensionValueLabel(t, locale, key, value, bucketLabel, evidence) {
  switch (key) {
    case 'language': {
      if (value === 'unknown') return t('dashboard:distributions.language.unknown');
      const name = formatLanguageName(value, locale);
      return name ? `${name} (${value.toUpperCase()})` : value.toUpperCase();
    }
    case 'category': return categoryLabel(t, value);
    case 'trust': return t(`sources:trustTier.${value}`, value);
    case 'emotion': return t(`dashboard:emotionAxis.${value}`, value);
    case 'event_type': return eventTypeLabel(t, value);
    // One day, or "start..end" (the news map's playback window, or the
    // Articles page's published range - whose ends may be open).
    case 'date': {
      const day = (text) => formatDate(text, locale, { month: 'short', day: 'numeric', year: 'numeric' }) || text;
      const { from, to } = readPublishedDate(value);
      if (from && to) return from === to ? day(from) : `${day(from)} – ${day(to)}`;
      if (from) return t('articles:evidence.dateFrom', { date: day(from) });
      return t('articles:evidence.dateUntil', { date: day(to) });
    }
    case 'actor': return evidence.actor_label || value;
    case 'theme': return evidence.theme_label || value;
    // The dashboard's "From <name>'s view": the sentiment chip counts the
    // project's point-of-view reading.
    case 'sentiment_view':
      return value === 'pov'
        ? t('articles:evidence.sentimentViewPov', { name: evidence.sentiment_view_label || '' })
        : t('articles:evidence.sentimentViewGeneral');
    case 'has': {
      const parsed = parseHas(value);
      return HAS_FLAGS.filter((flag) => typeof parsed[flag] === 'boolean')
        .map((flag) => t(`articles:evidence.has.${flag}.${parsed[flag] ? 'yes' : 'no'}`))
        .join(' · ');
    }
    case 'platform': return t(`dashboard:platforms.${value}`, value);
    // A map point's own label, carried in the link; the raw gazetteer key
    // only if the link didn't carry one.
    case 'place': return evidence.place_label || value;
    case 'alignment':
      return value === 'unassigned' ? t('articles:evidence.alignmentUnassigned') : (evidence.alignment_label || value);
    // A concept key is "refers_to|actor_key|neutral word".
    case 'wording': return evidence.wording_label || value.split('|').pop();
    // An incident's title, carried in the link like a place's label.
    case 'incident': return evidence.incident_label || value;
    // Region/gender/age_range/segment - the same labels the dashboard's
    // distribution legends use, so the chip reads exactly like the slice
    // that was clicked.
    default: return bucketLabel(value);
  }
}

function Chip({ label, value, onRemove, removeLabel }) {
  return (
    <span className="panel-chip articles-evidence-chip">
      <span className="articles-evidence-chip-label">{label}</span>
      <strong dir="auto">{value}</strong>
      <button type="button" onClick={onRemove} aria-label={removeLabel} title={removeLabel}>
        <X size={12} />
      </button>
    </span>
  );
}

/**
 * Every filter narrowing the list, as removable chips: a dashboard/report
 * evidence link's scope (period or analysis run) and the chart bucket it was
 * opened from, the page's own project filters (which live in the same
 * evidence params), sentiment, and `extraChips` - the page's plain column
 * filters ({ key, label, value, onRemove }). A reader can see why the list is
 * what it is and widen it one step at a time. Renders nothing when no filter
 * is active.
 */
export default function EvidenceFilterBar({ evidence, sentiment, run, onRemove, onRemoveSentiment, onClear, extraChips = [] }) {
  const { t, i18n } = useTranslation(['articles', 'dashboard', 'sources']);
  useEventTypes(); // re-render once custom event type labels load
  const locale = i18n.language;
  const dimensions = EVIDENCE_DIMENSIONS.filter((key) => evidence[key]);
  const bucketLabel = useDemographicLabels(['region', 'gender', 'age_range', 'segment'].map((key) => evidence[key]).filter(Boolean));
  const hasScope = Boolean(evidence.run_id || evidence.period);
  const hasSentiment = Boolean(sentiment && sentiment !== 'all');
  if (!hasScope && !dimensions.length && !hasSentiment && !extraChips.length) return null;

  const runLabel = run?.sequence_number != null
    ? t('dashboard:runLabel.short', { number: run.sequence_number })
    : t('evidence.runFallback');

  return (
    <div className="glass-card articles-evidence-bar" role="region" aria-label={t('evidence.ariaLabel')}>
      <span className="articles-evidence-title"><Link2 size={14} /> {t('evidence.title')}</span>
      <div className="articles-evidence-chips">
        {evidence.run_id ? (
          <Chip label={t('evidence.scope')} value={runLabel} onRemove={() => onRemove('run_id')} removeLabel={t('evidence.remove', { label: runLabel })} />
        ) : null}
        {evidence.period ? (
          <Chip label={t('evidence.scope')} value={t(PERIOD_LABEL_KEYS[evidence.period])} onRemove={() => onRemove('period')} removeLabel={t('evidence.remove', { label: t(PERIOD_LABEL_KEYS[evidence.period]) })} />
        ) : null}
        {extraChips.map((chip) => (
          <Chip key={chip.key} label={chip.label} value={chip.value} onRemove={chip.onRemove} removeLabel={t('evidence.remove', { label: chip.value })} />
        ))}
        {hasSentiment ? (
          <Chip label={t('evidence.dimensions.sentiment')} value={t(`sentiment.${sentiment}`, sentiment)} onRemove={onRemoveSentiment} removeLabel={t('evidence.remove', { label: t(`sentiment.${sentiment}`, sentiment) })} />
        ) : null}
        {dimensions.map((key) => {
          const value = dimensionValueLabel(t, locale, key, evidence[key], bucketLabel, evidence);
          return <Chip key={key} label={t(`evidence.dimensions.${key}`)} value={value} onRemove={() => onRemove(key)} removeLabel={t('evidence.remove', { label: value })} />;
        })}
      </div>
      <button type="button" className="articles-evidence-clear" onClick={onClear}>{t('evidence.clear')}</button>
      {evidence.run_id ? <p className="articles-evidence-note">{t('evidence.runNote', { run: runLabel })}</p> : null}
    </div>
  );
}
