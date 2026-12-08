// Newspaper helpers shared by the page and its tests.

const CHECKABLE_ORDER = ['confirmed', 'likely', 'unverified'];

/**
 * A news point's certainty from the articles it cites (each article carries
 * its current `certainty` level in the edition's article index): disputed
 * when any of them is disputed, else the strongest checkable level among them
 * (one confirmed report backs the point), not_checkable when every level is,
 * null when none of them has a level. The same rule as the backend's
 * services/reports/newspaper.py point_certainty(), which the PDF uses.
 */
export function pointCertainty(evidenceIds, articles) {
  const levels = (evidenceIds || [])
    .map((id) => articles?.[String(id)]?.certainty)
    .filter(Boolean);
  if (!levels.length) return null;
  if (levels.includes('disputed')) return 'disputed';
  const strongest = CHECKABLE_ORDER.find((level) => levels.includes(level));
  if (strongest) return strongest;
  return levels.includes('not_checkable') ? 'not_checkable' : null;
}
