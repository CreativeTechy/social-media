import { describe, expect, it } from 'vitest';
import {
  MAX_DAYS, addDays, clampDay, dateBucket, dominantEventType, placeJumps, selectedInWindow, pointsInWindow, timelineDays, windowRange, windowTotal,
} from './mapTimeline.js';

const day = (count, sentiment = {}, approximate = 0) => ({
  count, approximate, sentiment: { positive: 0, negative: 0, neutral: 0, mixed: 0, ...sentiment },
});

const POINTS = [
  {
    place_key: 'sanaa', label: 'Sanaa', article_count: 6,
    daily: {
      '2026-11-01': day(1, { positive: 1 }),
      '2026-11-03': day(1, { negative: 1 }),
      '2026-11-04': day(4, { negative: 3, positive: 1 }, 1),
    },
    top_articles: [{ id: 9, day: '2026-11-04' }, { id: 8, day: '2026-11-03' }, { id: 7, day: '2026-11-01' }],
  },
  {
    place_key: 'aden', label: 'Aden', article_count: 2,
    daily: { '2026-11-04': day(1, {}, 1), '2026-11-02': day(1, { mixed: 1 }) },
  },
];

describe('days', () => {
  it('adds days across month ends in UTC', () => {
    expect(addDays('2026-10-31', 1)).toBe('2026-11-01');
    expect(addDays('2026-03-01', -1)).toBe('2026-02-28');
    expect(addDays('nonsense', 1)).toBeNull();
  });

  it('walks every calendar day, empty ones included', () => {
    expect(timelineDays('2026-10-30', '2026-11-02')).toEqual(['2026-10-30', '2026-10-31', '2026-11-01', '2026-11-02']);
    expect(timelineDays('2026-11-02', '2026-11-01')).toEqual([]);
    expect(timelineDays(null, '2026-11-01')).toEqual([]);
  });

  it('keeps the newest days when the span is over the cap', () => {
    // One stray 2001 article must not cut off this year's coverage.
    const days = timelineDays('2001-03-01', '2026-11-05');
    expect(days).toHaveLength(MAX_DAYS);
    expect(days[days.length - 1]).toBe('2026-11-05');
    expect(days[0]).toBe(addDays('2026-11-05', -(MAX_DAYS - 1)));
    expect(clampDay('2026-11-04', days)).toBe('2026-11-04');
  });

  it('builds the trailing window and its date bucket', () => {
    expect(windowRange('2026-11-04', 3)).toEqual(['2026-11-02', '2026-11-04']);
    expect(windowRange('2026-11-04', 1)).toEqual(['2026-11-04', '2026-11-04']);
    expect(dateBucket('2026-11-04', '2026-11-04')).toBe('2026-11-04');
    expect(dateBucket('2026-11-02', '2026-11-04')).toBe('2026-11-02..2026-11-04');
  });
});

describe('pointsInWindow', () => {
  it('sums the fallback names of the window too', () => {
    const point = {
      place_key: 'taiz', label: 'Taiz', article_count: 4,
      daily: {
        '2026-11-01': { ...day(2, {}, 2), approximate_names: { Shumaila: 2 } },
        '2026-11-02': { ...day(1, {}, 1), approximate_names: { Shumaila: 1, 'Old Quarter': 1 } },
        '2026-11-05': { ...day(1, {}, 1), approximate_names: { Hawdh: 1 } },
      },
    };
    const [windowed] = pointsInWindow([point], '2026-11-01', '2026-11-02');
    expect(windowed.approximate_names).toEqual([
      { name: 'Shumaila', article_count: 3 }, { name: 'Old Quarter', article_count: 1 },
    ]);
    expect(windowed.approximate).toBe(true);
  });

  it('recomputes the event types, and so the icon, for the window', () => {
    const point = {
      place_key: 'taiz', label: 'Taiz', article_count: 4,
      daily: {
        '2026-11-01': { ...day(2), event_types: { protest: 2 } },
        '2026-11-02': { ...day(1), event_types: { airstrike_shelling: 1 } },
        '2026-11-03': { ...day(1), event_types: { airstrike_shelling: 1 } },
      },
    };
    const [windowed] = pointsInWindow([point], '2026-11-02', '2026-11-03');
    expect(windowed.event_types).toEqual({ airstrike_shelling: 2 });
    expect(windowed.dominant_event_type).toBe('airstrike_shelling');
    expect(pointsInWindow([point], '2026-11-01', '2026-11-01')[0].dominant_event_type).toBe('protest');
  });

  it('breaks event-type ties alphabetically, like the backend', () => {
    expect(dominantEventType({ protest: 2, armed_clash: 2, crime: 1 })).toBe('armed_clash');
    expect(dominantEventType({})).toBeNull();
    expect(dominantEventType({ protest: 0 })).toBeNull();
  });

  it('sums each point over the window and drops empty ones', () => {
    const [sanaa, ...rest] = pointsInWindow(POINTS, '2026-11-03', '2026-11-04');
    expect(sanaa.article_count).toBe(5);
    expect(sanaa.sentiment).toEqual({ positive: 1, negative: 4, neutral: 0, mixed: 0 });
    expect(sanaa.dominant_sentiment).toBe('negative');
    expect(sanaa.approximate).toBe(false);
    expect(sanaa.top_articles.map((article) => article.id)).toEqual([9, 8]);
    expect(rest.map((point) => [point.place_key, point.article_count, point.approximate, point.dominant_sentiment]))
      .toEqual([['aden', 1, true, null]]);
    expect(pointsInWindow(POINTS, '2026-10-01', '2026-10-02')).toEqual([]);
  });

  it('leaves the points alone with no window', () => {
    expect(pointsInWindow(POINTS, null, null)).toBe(POINTS);
  });

  it('totals the timeline over a window', () => {
    expect(windowTotal({ '2026-11-01': 2, '2026-11-03': 1, '2026-11-04': 5 }, '2026-11-02', '2026-11-04')).toBe(6);
  });
});

describe('placeJumps', () => {
  it('flags places new on the day, and counts that at least doubled by two or more', () => {
    const jumps = placeJumps(POINTS, '2026-11-04');
    expect(jumps.get('sanaa')).toEqual({ kind: 'jump', today: 4, yesterday: 1 });
    expect(jumps.get('aden')).toEqual({ kind: 'new', today: 1, yesterday: 0 });
  });

  it('ignores places that held steady or went quiet', () => {
    const steady = [{ place_key: 'x', daily: { '2026-11-03': day(3), '2026-11-04': day(4) } }];
    expect(placeJumps(steady, '2026-11-04').size).toBe(0);
    expect(placeJumps(POINTS, '2026-11-05').size).toBe(0);
  });
});

describe('clampDay', () => {
  it('pulls a day inside the timeline, or turns it off with none', () => {
    const days = ['2026-11-01', '2026-11-02', '2026-11-03'];
    expect(clampDay('2026-10-01', days)).toBe('2026-11-01');
    expect(clampDay('2026-12-01', days)).toBe('2026-11-03');
    expect(clampDay('2026-11-02', days)).toBe('2026-11-02');
    expect(clampDay('', days)).toBe('');
    expect(clampDay('2026-11-02', [])).toBe('');
  });
});

describe('selectedInWindow', () => {
  const window = pointsInWindow(POINTS, '2026-11-02', '2026-11-02');

  it('is the full-period point showing all dates', () => {
    expect(selectedInWindow({ key: 'sanaa', basePoints: POINTS })).toBe(POINTS[0]);
    expect(selectedInWindow({ key: 'gone', basePoints: POINTS })).toBeNull();
  });

  it('prefers the fetched window point, else the summed one without full-period incidents', () => {
    const detail = [{ place_key: 'aden', article_count: 1, incidents: [{ incident_key: 'inc-1' }] }];
    expect(selectedInWindow({ key: 'aden', basePoints: POINTS, windowPoints: window, detailPoints: detail })).toBe(detail[0]);
    const summed = selectedInWindow({ key: 'aden', basePoints: POINTS, windowPoints: window });
    expect([summed.article_count, summed.incidents]).toEqual([1, []]);
  });

  it('stays open at zero on a day the place has nothing', () => {
    const quiet = selectedInWindow({ key: 'sanaa', basePoints: POINTS, windowPoints: window });
    expect([quiet.place_key, quiet.article_count, quiet.top_articles]).toEqual(['sanaa', 0, []]);
  });
});
