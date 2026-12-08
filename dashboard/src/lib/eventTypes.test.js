import { describe, expect, it } from 'vitest';
import { BUILTIN_EVENT_TYPES, eventTypesLine, figureCountLabel } from './eventTypes.js';
import {
  CUSTOM_EVENT_TYPE_ICON, EVENT_TYPE_ICONS, eventTypeIcon, eventTypeIconSvg,
} from './eventTypeIcons.js';

describe('event type icons', () => {
  it('gives every built-in type its own icon', () => {
    expect(Object.keys(EVENT_TYPE_ICONS).sort()).toEqual([...BUILTIN_EVENT_TYPES].sort());
    expect(new Set(Object.values(EVENT_TYPE_ICONS)).size).toBe(BUILTIN_EVENT_TYPES.length);
    expect(Object.values(EVENT_TYPE_ICONS)).not.toContain(CUSTOM_EVENT_TYPE_ICON);
  });

  it('shares one icon across custom types and draws none without a type', () => {
    expect(eventTypeIcon('flood_relief')).toBe(CUSTOM_EVENT_TYPE_ICON);
    expect(eventTypeIcon('')).toBeNull();
    expect(eventTypeIconSvg('')).toBe('');
  });

  it('renders a map marker icon as an inline svg', () => {
    const svg = eventTypeIconSvg('airstrike_shelling');
    expect(svg).toMatch(/^<svg[^>]*aria-hidden="true"/);
    expect(eventTypeIconSvg('airstrike_shelling')).toBe(svg);
    expect(eventTypeIconSvg('protest')).not.toBe(svg);
  });
});

describe('eventTypesLine', () => {
  const t = (key, { defaultValue } = {}) => ({ 'common:eventTypes.protest': 'Protest' }[key] || defaultValue);

  it('lists the busiest types and sums the rest', () => {
    expect(eventTypesLine(t, { crime: 1, protest: 3, health: 1, election: 1 })).toBe('Protest 3 · crime 1 · election 1 · +1');
    expect(eventTypesLine(t, {})).toBe('');
    expect(eventTypesLine(t, undefined)).toBe('');
  });
});

describe('figureCountLabel', () => {
  const figure = (min, max, approximate = false, kind = 'killed') => ({ kind, min, max, approximate });

  it('reads exact, approximate, ranged and open-ended counts', () => {
    expect(figureCountLabel(figure(11, 11))).toBe('11');
    expect(figureCountLabel(figure(40, 40, true))).toBe('~40');
    expect(figureCountLabel(figure(10, 15))).toBe('10–15');
    expect(figureCountLabel(figure(30, null, true))).toBe('≥ 30');
    expect(figureCountLabel(figure(null, 50, true))).toBe('≤ 50');
  });

  it('says nothing for other figures or a count with no number', () => {
    expect(figureCountLabel(figure(98, 98, false, 'other'))).toBe('');
    expect(figureCountLabel(figure(null, null))).toBe('');
    expect(figureCountLabel({ label: 'killed', value: '11' })).toBe('');
  });
});
