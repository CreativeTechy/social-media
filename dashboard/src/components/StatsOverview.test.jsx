import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import StatsOverview from './StatsOverview.jsx';
import { getReportPredictions, getTrendSummary, startReportPredictions } from '../api/projectsApi.js';
import { listDocuments } from '../api/projectDocumentsApi.js';
import { useAuth } from '../auth/useAuth.js';

vi.mock('../api/projectsApi.js', () => ({
  getKeywordExistence: vi.fn(),
  getProjectIntelligence: vi.fn(),
  getReportVariation: vi.fn(),
  getTrendSummary: vi.fn(),
  getReportPredictions: vi.fn(),
  getReportPredictionGeneration: vi.fn(),
  startReportPredictions: vi.fn(),
  translateReportPredictions: vi.fn(),
}));
vi.mock('../api/projectDocumentsApi.js', () => ({ listDocuments: vi.fn() }));
vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }));

const INTELLIGENCE = {
  total: 10,
  positive: 6,
  negative: 2,
  neutral: 2,
  mixed: 0,
  net_sentiment: 40,
};

describe('StatsOverview sentiment score', () => {
  beforeEach(() => {
    getTrendSummary.mockResolvedValue({ ok: true, data: {} });
    getReportPredictions.mockResolvedValue({ version: null, generation: null, freshness: null });
    startReportPredictions.mockResolvedValue({ generation: null, deduplicated: false });
    listDocuments.mockResolvedValue({ documents: [] });
    useAuth.mockReturnValue({ hasPermission: () => true });
  });

  it('shows the net sentiment score in the Sentiment analysis section', () => {
    render(
      <MemoryRouter>
        <StatsOverview intelligence={INTELLIGENCE} project={{ id: 1, name: 'Acme', keywords: [] }} />
      </MemoryRouter>,
    );

    const section = screen.getByRole('heading', { name: 'Sentiment analysis' }).closest('section');
    expect(section).toHaveTextContent('+40');
    expect(section).toHaveTextContent('net sentiment');
    expect(screen.getByLabelText('Net sentiment score: +40 out of 100')).toBeInTheDocument();
  });

  it('renders a negative score with the negative tone', () => {
    render(
      <MemoryRouter>
        <StatsOverview
          intelligence={{ ...INTELLIGENCE, positive: 1, negative: 6, neutral: 3, net_sentiment: -50 }}
          project={{ id: 1, name: 'Acme', keywords: [] }}
        />
      </MemoryRouter>,
    );

    expect(screen.getByLabelText('Net sentiment score: -50 out of 100')).toHaveClass('negative');
  });

  it('places AI Predictions right after the executive summary', async () => {
    render(
      <MemoryRouter>
        <StatsOverview intelligence={INTELLIGENCE} project={{ id: 1, name: 'Acme', keywords: [] }} period="7d" />
      </MemoryRouter>,
    );

    const headings = screen.getAllByRole('heading', { level: 3 }).map((heading) => heading.textContent);
    expect(headings.slice(0, 2)).toEqual(['Executive summary', 'AI Predictions']);
    // No saved version for this scope, so the section starts one on its own.
    await vi.waitFor(() => expect(startReportPredictions).toHaveBeenCalled());
    expect(getReportPredictions).toHaveBeenCalledWith(
      1, { period: '7d', run_id: undefined, horizon_days: 30, locale: 'en' }, expect.any(AbortSignal),
    );
  });
});
