// Competitor accounts (channels) as one source list - shared by the study
// page's KPIs and distribution chart, and the Competitors page.

import { PLATFORM_LABELS } from '../api/competitorApi.js';
import { competitorName } from './competitorText.js';

export function sourceTypeLabel(t, platform) {
  const key = String(platform || '').toLowerCase();
  if (!key) return t('platforms.unknown');
  return t(`platforms.${key}`, {
    defaultValue: PLATFORM_LABELS[key] || `${key.charAt(0).toUpperCase()}${key.slice(1)}`,
  });
}

/** Every competitor's accounts as one list, each row carrying its competitor. */
export function flattenSources(competitors) {
  return (competitors || []).flatMap((competitor) => (competitor.accounts || []).map((account) => ({
    ...account,
    competitor_id: competitor.id,
    competitor_name: competitor.name,
    competitor_display_name: competitorName(competitor),
  })));
}

/** Source types present, ranked by count (highest first). */
export function countSourceTypes(sources, t, locale) {
  const counts = new Map();
  for (const source of sources) {
    const key = String(source.platform || '').toLowerCase();
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return Array.from(counts.entries())
    .map(([platform, count]) => ({ platform, label: sourceTypeLabel(t, platform), count }))
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label, locale));
}
