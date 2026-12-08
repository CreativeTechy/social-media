import { describe, expect, it } from 'vitest';
import {
  monthRange, parseDay, periodLabel, resolvePeriod, shiftPeriod, weekRange,
} from './incidentPeriods.js';

describe('incident periods', () => {
  it('parses only real days', () => {
    expect(parseDay('2026-11-09')).not.toBeNull();
    expect(parseDay('2026-02-31')).toBeNull();
    expect(parseDay('yesterday')).toBeNull();
  });

  it('snaps a week to Monday..Sunday', () => {
    expect(weekRange('2026-11-09')).toEqual({ from: '2026-11-09', to: '2026-11-15' }); // a Monday
    expect(weekRange('2026-11-15')).toEqual({ from: '2026-11-09', to: '2026-11-15' }); // a Sunday
    expect(weekRange('2026-12-31')).toEqual({ from: '2026-12-28', to: '2027-01-03' });
  });

  it('snaps a month to its first and last day', () => {
    expect(monthRange('2028-02-10')).toEqual({ from: '2028-02-01', to: '2028-02-29' });
    expect(monthRange('2026-12-31')).toEqual({ from: '2026-12-01', to: '2026-12-31' });
  });

  it('steps weeks and months across year boundaries', () => {
    expect(shiftPeriod('week', '2026-12-28', 1)).toEqual({ from: '2027-01-04', to: '2027-01-10' });
    expect(shiftPeriod('month', '2026-01-31', -1)).toEqual({ from: '2025-12-01', to: '2025-12-31' });
    expect(shiftPeriod('month', '2026-01-31', 1)).toEqual({ from: '2026-02-01', to: '2026-02-28' });
  });

  it('resolves the URL state', () => {
    expect(resolvePeriod('week', '2026-11-12')).toEqual({ period: 'week', from: '2026-11-09', to: '2026-11-15' });
    expect(resolvePeriod('custom', '2026-11-20', '2026-11-01'))
      .toEqual({ period: 'custom', from: '2026-11-01', to: '2026-11-20' });
    expect(resolvePeriod('custom', 'nope', '2026-11-01')).toEqual({ period: 'custom', from: '', to: '2026-11-01' });
    expect(resolvePeriod('bogus', '2026-11-01')).toEqual({ period: 'all', from: '', to: '' });
  });

  it('labels a month by name and a week by its days', () => {
    const fmt = (date, locale, options) => new Intl.DateTimeFormat('en-US', options || { month: 'short', day: 'numeric' }).format(date);
    expect(periodLabel({ period: 'month', from: '2026-11-01', to: '2026-11-30' }, fmt, 'en')).toBe('November 2026');
    expect(periodLabel({ period: 'week', from: '2026-11-09', to: '2026-11-15' }, fmt, 'en')).toBe('Nov 9 – Nov 15');
  });
});
