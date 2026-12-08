import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import i18n from '../i18n/index.js';
import SundayReportPage from './SundayReportPage.jsx';

const api = vi.hoisted(() => ({
  getSundayReport: vi.fn(),
  startSundayReport: vi.fn(),
  getSundayReportGeneration: vi.fn(),
  listSundayReports: vi.fn(),
  translateSundayReport: vi.fn(),
  getSundayReportTranslation: vi.fn(),
  startSundayReportExport: vi.fn(),
  getSundayReportExport: vi.fn(),
  downloadSundayReportExport: vi.fn(),
}));
vi.mock('../api/sundayReportApi.js', () => api);

const PROJECTS = [{ id: 3, name: 'Region watch' }];
const DAYS = ['2026-11-09', '2026-11-10', '2026-11-11', '2026-11-12', '2026-11-13', '2026-11-14', '2026-11-15']
  .map((date, index) => ({ date, status: index === 0 ? 'missing' : 'present', edition_id: index || null }));

const REPORT = {
  id: 4,
  week_start: '2026-11-09',
  week_end: '2026-11-15',
  generated_at: '2026-11-16T16:00:00Z',
  days: DAYS,
  missing_days: ['2026-11-09'],
  articles_in_week: 12,
  translation: { status: 'canonical' },
  summary: { status: 'written', headline: 'A week of strikes', summary: 'Strikes continued.',
    points: [{ aspect: 'security', text: 'Strikes hit the south.', evidence_ids: [1] }] },
  changes: { status: 'written', items: [{ title: 'Strikes intensified', what_changed: 'More strikes.',
    why_it_matters: 'Displacement.', significance: 'high', evidence_ids: [1], incident_keys: ['inc-1'] }] },
  indicators: {
    market: [
      { key: 'usd_lbp', group: 'lebanon', unit: 'per_usd', status: 'reported', value: 89500, currency: 'LBP',
        low: 89500, high: 92000, agree: false, as_of: '2026-11-13', mentions: 2, article_id: 1, change_pct: 0.6 },
      { key: 'gold', group: 'global', unit: 'per_ounce', status: 'not_reported', mentions: 0 },
    ],
    conflict: [{ key: 'lebanon', country: 'LB', articles: 8, strike_reports: 3, violent_reports: 4, incidents: 2,
      killed: 7, injured: 12, highest_killed: { value: 4000, article_id: 2 } }],
    incidents_available: true,
  },
  scenario_review: { status: 'written', items: [{ edition_id: 5, edition_date: '2026-11-10', window_start: '2026-11-11',
    window_end: '2026-11-17', status: 'judged', scenarios: [
      { kind: 'baseline', title: 'Strikes continue', likelihood: 'strong', verdict: 'happened', explanation: 'They did.', evidence_ids: [1] },
      { kind: 'escalation', title: 'Wider war', likelihood: 'moderate', verdict: 'did_not_happen', explanation: 'No.', evidence_ids: [] },
    ] }] },
  misses: { status: 'written', items: [{ item: 0, scenario: 1, reason: 'did_not_happen' }],
    scorecard: { by_kind: { baseline: { happened: 1 }, escalation: { did_not_happen: 1 } }, score: 0.5 } },
  calendar: { status: 'written', events: [
    { date: '2026-11-20', title: 'Parliament session', kind: 'session', status: 'scheduled', outlets: 3,
      actor: 'Hezbollah', actor_written: 'Hizbullah', evidence_ids: [2] },
    { date: null, date_text: 'within 48 hours', title: 'Strike on the port', kind: 'other', status: 'threatened',
      condition: 'if the talks fail', carried: true, outlets: 1, evidence_ids: [1] },
  ], check_back: { status: 'written', tally: { happened: 1 }, items: [
    { date: '2026-11-12', title: 'Envoy visit to Beirut', kind: 'visit', status: 'scheduled', verdict: 'happened',
      explanation: 'The envoy met the president.', evidence_ids: [1], announced_ids: [2] },
  ] } },
  articles: { 1: { id: 1, title: 'Strikes hit the south', published: '2026-11-11', certainty: 'confirmed' }, 2: { id: 2, title: 'Toll rises' } },
};

function view(overrides = {}) {
  return {
    week_start: '2026-11-09', week_end: '2026-11-15', default_week: '2026-11-09', today: '2026-11-16', locale: 'en',
    days: DAYS, report: null, freshness: null, generation: null, last_failure: null, ...overrides,
  };
}

function renderPage(path = '/sunday-report') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <SundayReportPage projectId={null} projects={PROJECTS} />
    </MemoryRouter>,
  );
}

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage('en');
  api.listSundayReports.mockResolvedValue({ reports: [] });
});

describe('SundayReportPage', () => {
  it('shows the week, its missing editions and starts a report that writes them first', async () => {
    api.getSundayReport.mockResolvedValue(view());
    api.startSundayReport.mockResolvedValue({ generation: { id: 8, status: 'running', stage: 'writing_editions' } });
    api.getSundayReportGeneration.mockResolvedValue({ id: 8, status: 'running', stage: 'writing_editions' });
    renderPage();
    expect(await screen.findByText(/No Sunday Report for/)).toBeInTheDocument();
    expect(screen.getByText('6 of 7 daily editions ready')).toBeInTheDocument();
    expect(screen.getByText(/1 ended day has no daily edition/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Write report/ }));
    await waitFor(() => expect(api.startSundayReport).toHaveBeenCalledWith('3', expect.objectContaining({
      week: '2026-11-09', fillMissing: true,
    })));
  });

  it('renders every section of a saved report', async () => {
    api.getSundayReport.mockResolvedValue(view({ report: REPORT, freshness: { stale: false, reasons: [] } }));
    renderPage('/sunday-report?week=2026-11-12');
    expect(await screen.findByText('A week of strikes')).toBeInTheDocument();
    expect(api.getSundayReport).toHaveBeenCalledWith('3', { week: '2026-11-12', locale: 'en' }, expect.anything());
    expect(screen.getByText('Strikes intensified')).toBeInTheDocument();
    expect(screen.getByText('High significance')).toBeInTheDocument();
    expect(screen.getByText('89,500')).toBeInTheDocument();
    expect(screen.getByText(/Sources ranged 89,500 – 92,000/)).toBeInTheDocument();
    expect(screen.getByText('Not reported this week: Gold')).toBeInTheDocument();
    expect(screen.getByText('Global')).toBeInTheDocument();
    expect(screen.getByText('Parliament session')).toBeInTheDocument();
    // The calendar: status, outlets, the written spelling on hover, carried events, the check back.
    expect(screen.getAllByText('Scheduled')).toHaveLength(2);
    expect(screen.getByText('Reported by 3 outlets')).toBeInTheDocument();
    expect(screen.getByText('Hezbollah')).toHaveAttribute('title', 'Hizbullah');
    expect(screen.getByText('If: if the talks fail')).toBeInTheDocument();
    expect(screen.getByText('Announced earlier')).toBeInTheDocument();
    expect(screen.getByText("Last week's calendar: did it happen?")).toBeInTheDocument();
    expect(screen.getByText('Happened: 1')).toBeInTheDocument();
    expect(screen.getByText('The envoy met the president.')).toBeInTheDocument();
    expect(screen.getAllByText('Wider war').length).toBe(2);
    expect(screen.getByText(/Score over judged scenarios: 50%/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Incident inc-1/ })).toHaveAttribute('href', '/incidents/inc-1?project_id=3');
    // Like the newspaper: the point, the change and the article row each show certainty.
    expect(screen.getAllByText('Confirmed')).toHaveLength(3);
  });

  it('keeps each article certainty when the report is shown translated', async () => {
    await i18n.changeLanguage('ar');
    api.getSundayReport.mockResolvedValue(view({ locale: 'ar', report: { ...REPORT, translation: { status: 'missing' } } }));
    api.translateSundayReport.mockResolvedValue({
      report_id: 4, translation: { status: 'translated' },
      output: { summary: REPORT.summary, articles: { 1: { id: 1, title: 'غارات على الجنوب' } } },
    });
    renderPage();
    expect(await screen.findByText('غارات على الجنوب')).toBeInTheDocument();
    expect(document.querySelectorAll('.certainty-badge.confirmed').length).toBe(3);
  });

  it('exports the shown report', async () => {
    api.getSundayReport.mockResolvedValue(view({ report: REPORT }));
    api.startSundayReportExport.mockResolvedValue({ export_id: 'x', status: 'done', filename: 'r.pdf' });
    api.downloadSundayReportExport.mockResolvedValue(new Blob(['%PDF']));
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:x');
    globalThis.URL.revokeObjectURL = vi.fn();
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /Export PDF/ }));
    await waitFor(() => expect(api.downloadSundayReportExport).toHaveBeenCalledWith('3', 'x'));
    expect(api.startSundayReportExport).toHaveBeenCalledWith('3', 4, 'en');
  });
});
