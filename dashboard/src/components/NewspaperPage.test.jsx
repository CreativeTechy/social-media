import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import i18n from '../i18n/index.js';
import NewspaperPage from './NewspaperPage.jsx';

const api = vi.hoisted(() => ({
  getNewspaper: vi.fn(),
  startNewspaper: vi.fn(),
  getNewspaperGeneration: vi.fn(),
  listNewspaperEditions: vi.fn(),
  translateNewspaper: vi.fn(),
  getNewspaperTranslation: vi.fn(),
  saveNewspaperSettings: vi.fn(),
  startNewspaperExport: vi.fn(),
  getNewspaperExport: vi.fn(),
  downloadNewspaperExport: vi.fn(),
}));
vi.mock('../api/newspaperApi.js', () => api);
const auth = vi.hoisted(() => ({ canUpdate: true }));
vi.mock('../auth/useAuth.js', () => ({
  useAuth: () => ({ hasPermission: (perm) => perm !== 'projects.update' || auth.canUpdate }),
}));

const PROJECTS = [{ id: 3, name: 'Region watch' }];
const EDITION = {
  id: 9,
  edition_date: '2026-11-16',
  generated_at: '2026-11-17T07:00:00Z',
  nation: null,
  coverage: { day_articles: 5 },
  translation: { status: 'canonical' },
  articles: {
    1: { id: 1, title: 'Strikes hit the south', summary: 'Two drone strikes hit border villages.', published: '2026-11-16', certainty: 'likely' },
    3: { id: 3, title: 'Houthis target a ship' },
    7: { id: 7, title: 'Port reopens', summary: 'The port reopened.', published: '2026-11-16T09:00:00', certainty: 'disputed' },
  },
  sections: {
    nation: { status: 'not_configured' },
    lebanon: {
      status: 'written', headline: 'Strikes in the south', summary: 'Two strikes were reported.',
      security_situation: 'Tense along the border.',
      points: [{ aspect: 'military', text: 'A drone strike hit a village.', evidence_ids: [1] }],
    },
    regional: {
      status: 'written',
      subsections: [
        { key: 'yemen', label: 'Yemen', status: 'limited', article_ids: [3], article_count: 1 },
        { key: 'hormuz', label: 'Strait of Hormuz', status: 'no_coverage' },
      ],
    },
    lebanon_impact: { status: 'failed' },
    scenarios: {
      status: 'written', outlook: 'Tension persists.', window_start: '2026-11-17', window_end: '2026-11-23',
      scenarios: [{
        kind: 'escalation', title: 'Wider strikes', narrative: 'More strikes.', likelihood: 'moderate',
        triggers: ['A cross-border raid'], indicators: [], lebanon_implications: 'Displacement.', evidence_ids: [1],
      }],
    },
  },
};

function view(overrides = {}) {
  return {
    edition_date: '2026-11-16', default_date: '2026-11-16', today: '2026-11-17', locale: 'en',
    nation: { configured: false, name_en: '', name_ar: '', country: '', aliases: [] },
    edition: null, freshness: null, generation: null, last_failure: null, ...overrides,
  };
}

function renderPage(path = '/newspaper') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <NewspaperPage projectId={null} projects={PROJECTS} />
    </MemoryRouter>,
  );
}

beforeEach(async () => {
  vi.clearAllMocks();
  auth.canUpdate = true;
  if (i18n.language !== 'en') await i18n.changeLanguage('en');
  api.listNewspaperEditions.mockResolvedValue({ editions: [] });
});

describe('NewspaperPage', () => {
  it('offers to write an edition when the day has none', async () => {
    api.getNewspaper.mockResolvedValue(view());
    api.startNewspaper.mockResolvedValue({
      generation: { id: 4, status: 'running', stage: 'collecting', progress: { steps: ['collecting', 'writing_lebanon'] } },
      deduplicated: false,
    });
    renderPage('/newspaper?date=2026-11-16');
    expect(await screen.findByText(/No edition for/)).toBeInTheDocument();
    expect(api.getNewspaper).toHaveBeenCalledWith('3', { date: '2026-11-16', locale: 'en', period: 'day' }, expect.anything());

    fireEvent.click(screen.getByRole('button', { name: /Write edition/ }));
    await waitFor(() => expect(api.startNewspaper).toHaveBeenCalledWith('3', { date: '2026-11-16', locale: 'en', period: 'day' }));
    expect(await screen.findByRole('list', { name: 'Writing progress' })).toBeInTheDocument();
  });

  it('renders the five sections with their statuses and citations', async () => {
    api.getNewspaper.mockResolvedValue(view({ edition: EDITION, freshness: { stale: true, reasons: ['evidence_changed'] } }));
    renderPage();
    expect(await screen.findByText('Strikes in the south')).toBeInTheDocument();
    expect(screen.getByText('Tense along the border.')).toBeInTheDocument();
    expect(screen.getByText(/Set the project's focus nation/)).toBeInTheDocument();
    // Too few reports: the article is listed instead of a summary.
    expect(screen.getAllByRole('link', { name: 'Houthis target a ship' })[0]).toHaveAttribute('href', '/articles/3');
    expect(screen.getByText(/couldn't be written/)).toBeInTheDocument();
    expect(screen.getByText('Wider strikes')).toBeInTheDocument();
    expect(screen.getByText(/Support in the evidence: moderate/)).toBeInTheDocument();
    const citations = screen.getAllByRole('link', { name: '#1' });
    expect(citations[0]).toHaveAttribute('href', '/articles/1');
    expect(screen.getByText(/the day's articles or their summaries changed/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Rewrite edition/ })).toBeInTheDocument();
    // Every article the edition used, cited or not.
    const used = screen.getByRole('table');
    expect(within(used).getByRole('link', { name: 'Port reopens' })).toHaveAttribute('href', '/articles/7');
    expect(within(used).getByText('Two drone strikes hit border villages.')).toBeInTheDocument();
    expect(within(used).getAllByRole('row')).toHaveLength(4);
    // Certainty beside the news point (from what it cites) and per article.
    const point = screen.getByText('A drone strike hit a village.').closest('li');
    expect(within(point).getByText('Likely')).toBeInTheDocument();
    expect(point).toHaveClass('is-certainty-likely');
    expect(within(used).getByRole('columnheader', { name: 'Certainty' })).toBeInTheDocument();
    expect(within(used).getByText('Disputed')).toBeInTheDocument();
  });

  it('steps the edition day back and forward, never past today', async () => {
    api.getNewspaper.mockResolvedValue(view());
    renderPage();
    await screen.findByText(/No edition for/);
    fireEvent.click(screen.getByRole('button', { name: 'Previous day' }));
    await waitFor(() => expect(api.getNewspaper).toHaveBeenLastCalledWith(
      '3', { date: '2026-11-15', locale: 'en', period: 'day' }, expect.anything(),
    ));
    api.getNewspaper.mockResolvedValue(view({ edition_date: '2026-11-17' }));
    fireEvent.change(screen.getByLabelText('Edition day'), { target: { value: '2026-11-17' } });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next day' })).toBeDisabled());
  });

  it('lists earlier editions as dated stubs with their article counts', async () => {
    api.getNewspaper.mockResolvedValue(view({ edition: EDITION }));
    api.listNewspaperEditions.mockResolvedValue({
      editions: [
        { id: 9, edition_date: '2026-11-16', period: 'day', articles: 12 },
        { id: 8, edition_date: '2026-11-15', period: 'day', articles: 1 },
        { id: 7, edition_date: '2026-11-14', period: 'day' },
      ],
    });
    renderPage();
    const strip = await screen.findByRole('navigation', { name: 'Earlier editions' });
    const stubs = within(strip).getAllByRole('button');
    expect(stubs).toHaveLength(3);
    expect(stubs[0]).toHaveAttribute('aria-current', 'date');
    expect(stubs[0]).toHaveAccessibleName(/Monday, November 16, 2026 · Latest · 12 articles/);
    expect(within(stubs[0]).getByText('16')).toBeInTheDocument();
    expect(within(stubs[0]).getByText('Nov')).toBeInTheDocument();
    expect(stubs[1]).toHaveAccessibleName(/1 article$/);
    expect(stubs[2]).not.toHaveAttribute('aria-current');
    expect(within(stubs[2]).queryByText(/article/)).toBeNull();
    fireEvent.click(stubs[1]);
    await waitFor(() => expect(api.getNewspaper).toHaveBeenLastCalledWith(
      '3', { date: '2026-11-15', locale: 'en', period: 'day' }, expect.anything(),
    ));
  });

  it('translates an edition that has no cached translation and shows it', async () => {
    await i18n.changeLanguage('ar');
    api.getNewspaper.mockResolvedValue(view({ locale: 'ar', edition: { ...EDITION, translation: { status: 'missing' } } }));
    const translatedSections = {
      ...EDITION.sections,
      lebanon: { ...EDITION.sections.lebanon, headline: 'غارات في الجنوب' },
    };
    api.translateNewspaper.mockResolvedValue({
      edition_id: 9,
      output: {
        sections: translatedSections,
        articles: { 1: { id: 1, title: 'غارات تضرب الجنوب', summary: 'ضربت غارتان قرى حدودية.' } },
      },
      translation: { status: 'translated' },
    });
    renderPage();
    expect(await screen.findByText('غارات في الجنوب')).toBeInTheDocument();
    // The article list shows the translated title and summary; ids stay.
    const used = screen.getByRole('table');
    expect(within(used).getByRole('link', { name: 'غارات تضرب الجنوب' })).toHaveAttribute('href', '/articles/1');
    expect(within(used).getByText('ضربت غارتان قرى حدودية.')).toBeInTheDocument();
    expect(within(used).queryByText('Two drone strikes hit border villages.')).not.toBeInTheDocument();
    expect(api.translateNewspaper).toHaveBeenCalledWith('3', '9', 'ar', expect.anything());
  });

  it('polls a background translation until it is ready', async () => {
    await i18n.changeLanguage('ar');
    api.getNewspaper.mockResolvedValue(view({ locale: 'ar', edition: { ...EDITION, translation: { status: 'missing' } } }));
    api.translateNewspaper.mockResolvedValue({ edition_id: 9, output: null, translation: { status: 'running' } });
    const translatedSections = {
      ...EDITION.sections,
      lebanon: { ...EDITION.sections.lebanon, headline: 'غارات في الجنوب' },
    };
    api.getNewspaperTranslation
      .mockResolvedValueOnce({ edition_id: 9, output: null, translation: { status: 'running' } })
      .mockResolvedValue({ edition_id: 9, output: { sections: translatedSections }, translation: { status: 'translated' } });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderPage();
      // English stays shown, with the notice, while the job runs.
      expect(await screen.findByText('Strikes in the south')).toBeInTheDocument();
      expect(screen.getByText(/جارٍ ترجمة هذا العدد/)).toBeInTheDocument();
      await vi.advanceTimersByTimeAsync(4000);
      await vi.advanceTimersByTimeAsync(4000);
      expect(await screen.findByText('غارات في الجنوب')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
    expect(api.translateNewspaper).toHaveBeenCalledTimes(1);
    expect(api.getNewspaperTranslation).toHaveBeenCalledTimes(2);
    expect(api.getNewspaperTranslation).toHaveBeenCalledWith('3', '9', 'ar', expect.anything());
  });

  it('switches to the weekly edition and writes one for the week', async () => {
    const weeklyEdition = { ...EDITION, id: 12, period: 'week', edition_date: '2026-11-09', edition_end: '2026-11-15' };
    api.getNewspaper.mockImplementation((projectId, { period }) => Promise.resolve(period === 'week'
      ? view({ period: 'week', edition_date: '2026-11-09', edition_end: '2026-11-15', edition: weeklyEdition })
      : view()));
    api.listNewspaperEditions.mockResolvedValue({
      editions: [{ id: 12, edition_date: '2026-11-09', period: 'week' }, { id: 9, edition_date: '2026-11-16', period: 'day' }],
    });
    api.startNewspaper.mockResolvedValue({ generation: { id: 13, status: 'running', stage: 'collecting' }, deduplicated: false });
    renderPage();
    expect(await screen.findByText(/No edition for/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Weekly' }));
    expect(await screen.findByText('Weekly edition')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /Week of Nov 9/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Weekly' })).toHaveAttribute('aria-pressed', 'true');
    expect(api.getNewspaper).toHaveBeenLastCalledWith('3', { date: '', locale: 'en', period: 'week' }, expect.anything());
    expect(api.listNewspaperEditions).toHaveBeenLastCalledWith('3', 'week', expect.anything());
    // Only weekly editions are offered in the strip.
    const strip = screen.getByRole('navigation', { name: 'Earlier editions' });
    expect(within(strip).getAllByRole('button')).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: /Rewrite edition/ }));
    await waitFor(() => expect(api.startNewspaper).toHaveBeenCalledWith('3', { date: '2026-11-09', locale: 'en', period: 'week' }));
  });

  it('saves the focus nation and reloads', async () => {
    api.getNewspaper.mockResolvedValue(view());
    api.saveNewspaperSettings.mockResolvedValue({ nation: { configured: true } });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /Focus nation/ }));
    fireEvent.change(screen.getByLabelText('Name (English)'), { target: { value: 'Syria' } });
    fireEvent.change(screen.getByLabelText('Country code'), { target: { value: 'sy' } });
    fireEvent.change(screen.getByLabelText('Other names'), { target: { value: 'Damascus, دمشق' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.saveNewspaperSettings).toHaveBeenCalledWith('3', {
      name_en: 'Syria', name_ar: '', country: 'SY', aliases: ['Damascus', 'دمشق'],
    }));
    await waitFor(() => expect(api.getNewspaper).toHaveBeenCalledTimes(2));
  });

  it('hides the focus nation editor without projects.update', async () => {
    auth.canUpdate = false;
    api.getNewspaper.mockResolvedValue(view());
    renderPage();
    await screen.findByText(/No edition for/);
    expect(screen.queryByRole('button', { name: /Focus nation/ })).not.toBeInTheDocument();
  });
});
