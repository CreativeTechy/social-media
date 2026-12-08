import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import NewsDetailsPanel from './NewsDetailsPanel.jsx';
import '../../i18n/index.js';

describe('NewsDetailsPanel', () => {
  it('shows the event, figures, actors and attributed claims', () => {
    render(<NewsDetailsPanel article={{
      event: { what: 'An airstrike hit a town in south Lebanon', event_date: '2026-09' },
      figures: [{ label: 'killed', value: '11' }],
      actors: [{ name: 'Health ministry', type: 'government', role: 'gave the toll' }],
      claims: [{ claim: 'Eleven people were killed', attributed_to: 'the health ministry' }],
    }} />);
    expect(screen.getByText('An airstrike hit a town in south Lebanon')).toBeInTheDocument();
    expect(screen.getByText('Happened 2026-09')).toBeInTheDocument();
    expect(screen.getByText('11')).toBeInTheDocument();
    expect(screen.getByText('Government')).toBeInTheDocument();
    expect(screen.getByText('the health ministry')).toBeInTheDocument();
  });

  it('lists what the article says is still to come', () => {
    render(<NewsDetailsPanel article={{
      upcoming: [
        { what: 'Parliament will vote on the budget', date: '', date_text: 'next week', actor: 'Parliament', kind: 'session' },
        { what: 'An envoy is due', date: '2026-12', date_text: '', actor: '', kind: 'unknown_kind' },
      ],
    }} />);
    expect(screen.getByText('Coming up')).toBeInTheDocument();
    expect(screen.getByText('Parliament will vote on the budget')).toBeInTheDocument();
    expect(screen.getByText('next week · Parliament')).toBeInTheDocument();
    expect(screen.getByText('Session')).toBeInTheDocument();
    expect(screen.getByText('2026-12')).toBeInTheDocument();
  });

  it('shows the event type and how a casualty figure was read, with its source', () => {
    render(<NewsDetailsPanel article={{
      event: { what: 'A strike hit a market', event_date: '', type: 'airstrike_shelling' },
      figures: [
        { label: 'killed', value: 'at least 30', attributed_to: 'civil defence', kind: 'killed', min: 30, max: null, approximate: true },
        { label: 'injured', value: '10-15', attributed_to: '', kind: 'injured', min: 10, max: 15, approximate: false },
        { label: 'fuel price', value: '$98', attributed_to: '', kind: 'other', min: null, max: null, approximate: false },
      ],
    }} />);
    expect(screen.getByText('Airstrike / shelling')).toBeInTheDocument();
    expect(screen.getByText('≥ 30')).toBeInTheDocument();
    expect(screen.getByText('10–15')).toBeInTheDocument();
    expect(screen.getByText('per civil defence')).toBeInTheDocument();
    expect(screen.getByText('$98').closest('li').querySelector('.news-figure-count')).toBeNull();
  });

  it('names a registry actor by its canonical name, with the written spelling on hover', () => {
    render(<NewsDetailsPanel article={{
      actors: [{
        name: 'Hizbullah', actor_key: 'hezbollah', label: 'Hezbollah', name_en: 'Hezbollah', name_ar: 'حزب الله',
        type: 'armed_group', role: 'fired rockets',
      }],
    }} />);
    expect(screen.getByText('Hezbollah')).toHaveAttribute('title', 'Hizbullah');
  });

  it('renders nothing for an article without news fields', () => {
    const { container } = render(<NewsDetailsPanel article={{ actors: [], claims: [], figures: [] }} />);
    expect(container).toBeEmptyDOMElement();
  });
});
