import { describe, expect, it } from 'vitest';
import {
  articlesEvidencePath, evidenceApiParams, incidentEvidencePath, isLinkableBucket, placeEvidencePath, readEvidenceParams, removeEvidenceKey,
} from './evidenceLinks.js';

describe('articlesEvidencePath', () => {
  it('carries project, period and the selected bucket', () => {
    expect(articlesEvidencePath({ projectId: 3, period: '7d', filters: { sentiment: 'negative' } }))
      .toBe('/articles?project_id=3&period=7d&sentiment=negative');
  });

  it('prefers a run over the period, as the dashboard does', () => {
    expect(articlesEvidencePath({ projectId: 3, period: '7d', runId: 'r1', filters: { platform: 'X' } }))
      .toBe('/articles?project_id=3&run_id=r1&platform=X');
  });

  it('drops blank filters and encodes values', () => {
    expect(articlesEvidencePath({ projectId: 3, period: 'all', filters: { region: 'Gulf & Levant', gender: '', age_range: null } }))
      .toBe('/articles?project_id=3&period=all&region=Gulf+%26+Levant');
  });
});

describe('readEvidenceParams', () => {
  it('reads scope and dimensions, ignoring unrelated params', () => {
    const params = new URLSearchParams('project_id=3&period=30d&platform=X&search=ev&date=2026-09-01');
    expect(readEvidenceParams(params)).toEqual({ period: '30d', platform: 'X', date: '2026-09-01' });
  });

  it('drops an unknown period and lets a run replace the period', () => {
    expect(readEvidenceParams(new URLSearchParams('period=90d'))).toEqual({});
    expect(readEvidenceParams(new URLSearchParams('period=7d&run_id=r1'))).toEqual({ run_id: 'r1' });
  });
});

describe('isLinkableBucket', () => {
  it('refuses the folded "other" slice and blanks', () => {
    expect(isLinkableBucket('other')).toBe(false);
    expect(isLinkableBucket('')).toBe(false);
    expect(isLinkableBucket('unknown')).toBe(true);
  });
});

describe('news-map place evidence', () => {
  it('links a map point with its roles and readable label', () => {
    expect(placeEvidencePath({ projectId: 3, period: '30d', placeKey: 'osm:n200', roles: 'event_site', label: 'Hadda, Sanaa' }))
      .toBe('/articles?project_id=3&period=30d&place=osm%3An200&place_roles=event_site&place_label=Hadda%2C+Sanaa');
  });

  it('reads the place companions only together with a place', () => {
    expect(readEvidenceParams(new URLSearchParams('place=osm:n200&place_roles=all&place_label=Hadda')))
      .toEqual({ place: 'osm:n200', place_roles: 'all', place_label: 'Hadda' });
    expect(readEvidenceParams(new URLSearchParams('place_roles=all&place_label=Hadda'))).toEqual({});
  });

  it('removes the companions with the place, and only the place takes them', () => {
    const evidence = { period: '7d', place: 'osm:n200', place_roles: 'all', place_label: 'Hadda' };
    expect(removeEvidenceKey(evidence, 'place')).toEqual({ period: '7d' });
    expect(removeEvidenceKey(evidence, 'period')).toEqual({ place: 'osm:n200', place_roles: 'all', place_label: 'Hadda' });
  });

  it('keeps the display-only label out of API params', () => {
    expect(evidenceApiParams({ place: 'osm:n200', place_roles: 'all', place_label: 'Hadda' }))
      .toEqual({ place: 'osm:n200', place_roles: 'all' });
  });
});

describe('incident evidence', () => {
  it('opens exactly one incident, with no period scope', () => {
    expect(incidentEvidencePath({ projectId: 3, incidentKey: 'inc-4', label: 'Strike in Haddah' }))
      .toBe('/articles?project_id=3&incident=inc-4&incident_label=Strike+in+Haddah');
  });

  it('reads the label only with an incident, sends only the key, and removes both together', () => {
    const evidence = readEvidenceParams(new URLSearchParams('incident=inc-4&incident_label=Strike'));
    expect(evidence).toEqual({ incident: 'inc-4', incident_label: 'Strike' });
    expect(readEvidenceParams(new URLSearchParams('incident_label=Strike'))).toEqual({});
    expect(evidenceApiParams(evidence)).toEqual({ incident: 'inc-4' });
    expect(removeEvidenceKey(evidence, 'incident')).toEqual({});
  });
});

describe('has and published-date helpers', () => {
  it('round-trips the has flags, dropping unknown ones', async () => {
    const { parseHas, formatHas } = await import('./evidenceLinks.js')
    expect(parseHas('event,-located,bogus')).toEqual({ event: true, located: false })
    expect(formatHas({ located: false, event: true })).toBe('event,-located')
    expect(formatHas({})).toBe('')
  })

  it('fills an open end of a published range and reads it back as open', async () => {
    const { publishedDateBucket, readPublishedDate } = await import('./evidenceLinks.js')
    expect(publishedDateBucket('2026-01-01', '')).toBe('2026-01-01..9999-12-31')
    expect(publishedDateBucket('', '')).toBe('')
    expect(readPublishedDate('0001-01-01..2026-02-01')).toEqual({ from: '', to: '2026-02-01' })
    expect(readPublishedDate('2026-03-04')).toEqual({ from: '2026-03-04', to: '2026-03-04' })
  })
})
