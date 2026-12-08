import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import IncidentsPage, { INCIDENTS_PAGE_SIZE } from './IncidentsPage.jsx';
import IncidentDetailPage from './IncidentDetailPage.jsx';
import IncidentPanel from './articles/IncidentPanel.jsx';
import { figureValueText } from '../lib/incidents.js';
import '../i18n/index.js';

vi.mock('../auth/useAuth.js', () => ({ useAuth: () => ({ hasPermission: () => true }) }));
// Translations the server has "returned": value -> label in the interface language.
const translated = vi.hoisted(() => new Map());
vi.mock('../i18n/useTranslatedLabels.js', () => ({
  useTranslatedLabels: () => (value) => translated.get(value) || null,
}));

const api = vi.hoisted(() => ({
  listProjectIncidents: vi.fn(),
  getProjectIncident: vi.fn(),
  getArticleIncident: vi.fn(),
  recomputeProjectIncidents: vi.fn(),
  startIncidentsExport: vi.fn(),
  getIncidentsExport: vi.fn(),
  downloadIncidentsExport: vi.fn(),
}));
vi.mock('../api/incidentsApi.js', () => api);

const SUMMARY = {
  incident_key: 'inc-4',
  title: 'Airstrike on a market in Haddah',
  event_type: null,
  event_date_start: '2026-10-02',
  event_date_end: '2026-10-03',
  place: { place_key: 'osm:n1', label_en: 'Haddah, Sanaa', label_ar: 'حدة، صنعاء', level: 'neighborhood' },
  article_count: 5,
  independent_sources: 3,
  certainty: { level: 'disputed', reasons: ['figures_disagree'] },
  has_conflicts: true,
};
const QUIET = {
  ...SUMMARY, incident_key: 'inc-9', title: 'Port closure in Aden', has_conflicts: false, event_type: 'humanitarian_aid',
  certainty: { level: 'likely', reasons: ['corroboration_likely'] }, place: null,
};

const COUNTS = { total: 2, with_conflicts: 1, by_certainty: {} };

beforeEach(() => {
  vi.clearAllMocks();
  translated.clear();
  // Like the API: `conflictsOnly` is filtered on the server.
  api.listProjectIncidents.mockImplementation((_projectId, { conflictsOnly } = {}) => Promise.resolve({
    incidents: conflictsOnly ? [SUMMARY] : [SUMMARY, QUIET],
    total: conflictsOnly ? 1 : 2,
    counts: COUNTS,
  }));
});

describe('IncidentsPage', () => {
  it('lists incidents with certainty, conflicts and counts, linking to the detail page', async () => {
    render(<MemoryRouter><IncidentsPage projectId="3" projects={[{ id: 3, name: 'Yemen' }]} /></MemoryRouter>);
    const link = (await screen.findByText('Airstrike on a market in Haddah')).closest('a');
    expect(link.getAttribute('href')).toBe('/incidents/inc-4?project_id=3');
    expect(screen.getByText('Haddah, Sanaa')).toBeInTheDocument();
    expect(screen.getAllByText('Figures disagree')).toHaveLength(1);
    expect(screen.getAllByText('3 independent sources')).toHaveLength(2);
    expect(screen.getByText('Place unknown')).toBeInTheDocument();
    expect(screen.getByText('Humanitarian aid')).toBeInTheDocument();
    expect(api.listProjectIncidents).toHaveBeenCalledWith('3', {
      limit: INCIDENTS_PAGE_SIZE, offset: 0, conflictsOnly: false, q: '', eventTypes: [], dateFrom: '', dateTo: '',
    }, expect.anything());
    expect(screen.getByText('2 incidents')).toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: 'Incident pages' })).toBeNull();

    fireEvent.click(screen.getByLabelText('Only conflicting figures'));
    await vi.waitFor(() => expect(screen.queryByText('Port closure in Aden')).toBeNull());
    expect(screen.getByText('1 incident')).toBeInTheDocument();
    // Asked of the server, not only filtered from the busiest page.
    expect(api.listProjectIncidents).toHaveBeenLastCalledWith('3', {
      limit: INCIDENTS_PAGE_SIZE, offset: 0, conflictsOnly: true, q: '', eventTypes: [], dateFrom: '', dateTo: '',
    }, expect.anything());
  });

  it('pages through every incident on the server', async () => {
    api.listProjectIncidents.mockImplementation((_projectId, { offset = 0 } = {}) => Promise.resolve({
      incidents: [{ ...SUMMARY, incident_key: `inc-${offset}`, title: `Incident from ${offset}` }],
      total: 60,
      counts: { total: 60, with_conflicts: 1, by_certainty: {} },
    }));
    render(<MemoryRouter><IncidentsPage projectId="3" projects={[{ id: 3, name: 'Yemen' }]} /></MemoryRouter>);
    await screen.findByText('Incident from 0');
    expect(screen.getByText(/1–1 of 60 incidents/)).toBeInTheDocument();
    const pager = screen.getByRole('navigation', { name: 'Incident pages' });
    expect(pager).toHaveTextContent('123');

    fireEvent.click(screen.getByRole('button', { name: '3' }));
    expect(await screen.findByText('Incident from 50')).toBeInTheDocument();
    expect(api.listProjectIncidents).toHaveBeenLastCalledWith('3', expect.objectContaining({
      limit: INCIDENTS_PAGE_SIZE, offset: 2 * INCIDENTS_PAGE_SIZE,
    }), expect.anything());
    expect(screen.getByRole('button', { name: '3' })).toHaveAttribute('aria-current', 'page');
  });

  it('searches on the server, from the first page, with the event types whose label matches', async () => {
    render(<MemoryRouter><IncidentsPage projectId="3" projects={[{ id: 3, name: 'Yemen' }]} /></MemoryRouter>);
    await screen.findByText('Port closure in Aden');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'aid' } });
    await vi.waitFor(() => expect(api.listProjectIncidents).toHaveBeenLastCalledWith('3', expect.objectContaining({
      offset: 0, q: 'aid', eventTypes: expect.arrayContaining(['humanitarian_aid']),
    }), expect.anything()));
  });

  it('with the conflicts filter on and none conflicting, says nothing matches rather than no incidents', async () => {
    api.listProjectIncidents.mockImplementation((_projectId, { conflictsOnly } = {}) => Promise.resolve({
      incidents: conflictsOnly ? [] : [QUIET], counts: { total: 1, with_conflicts: 0, by_certainty: {} },
    }));
    render(<MemoryRouter><IncidentsPage projectId="3" projects={[{ id: 3, name: 'Yemen' }]} /></MemoryRouter>);
    await screen.findByText('Port closure in Aden');
    fireEvent.click(screen.getByLabelText('Only conflicting figures'));
    await vi.waitFor(() => expect(screen.queryByText('Port closure in Aden')).toBeNull());
    expect(screen.queryByText('No incidents yet')).toBeNull();
    expect(screen.getByText('0 incidents')).toBeInTheDocument();
  });

  it('filters by a month, steps to the previous one, and by a custom range', async () => {
    render(
      <MemoryRouter initialEntries={['/incidents?project_id=3&period=month&from=2026-10-15']}>
        <IncidentsPage projects={[{ id: 3, name: 'Yemen' }]} />
      </MemoryRouter>,
    );
    await screen.findByText('Airstrike on a market in Haddah');
    expect(screen.getByText('October 2026')).toBeInTheDocument();
    expect(api.listProjectIncidents).toHaveBeenLastCalledWith('3', expect.objectContaining({
      dateFrom: '2026-10-01', dateTo: '2026-10-31', offset: 0,
    }), expect.anything());

    fireEvent.click(screen.getByRole('button', { name: 'Previous month' }));
    await vi.waitFor(() => expect(api.listProjectIncidents).toHaveBeenLastCalledWith('3', expect.objectContaining({
      dateFrom: '2026-09-01', dateTo: '2026-09-30',
    }), expect.anything()));

    fireEvent.change(screen.getByLabelText('Time period'), { target: { value: 'custom' } });
    // A custom range starts from the month that was showing.
    await vi.waitFor(() => expect(screen.getByLabelText('To')).toHaveValue('2026-09-30'));
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-09-10' } });
    await vi.waitFor(() => expect(api.listProjectIncidents).toHaveBeenLastCalledWith('3', expect.objectContaining({
      dateFrom: '2026-09-10', dateTo: '2026-09-30',
    }), expect.anything()));

    fireEvent.change(screen.getByLabelText('Time period'), { target: { value: 'all' } });
    await vi.waitFor(() => expect(api.listProjectIncidents).toHaveBeenLastCalledWith('3', expect.objectContaining({
      dateFrom: '', dateTo: '',
    }), expect.anything()));
  });

  it('filters by the current week', async () => {
    render(<MemoryRouter><IncidentsPage projectId="3" projects={[{ id: 3, name: 'Yemen' }]} /></MemoryRouter>);
    await screen.findByText('Airstrike on a market in Haddah');
    fireEvent.change(screen.getByLabelText('Time period'), { target: { value: 'week' } });
    await vi.waitFor(() => {
      const [, options] = api.listProjectIncidents.mock.calls.at(-1);
      const from = new Date(`${options.dateFrom}T12:00:00`);
      const to = new Date(`${options.dateTo}T12:00:00`);
      expect(from.getDay()).toBe(1); // Monday
      expect(Math.round((to - from) / 86400000)).toBe(6);
    });
    expect(screen.getByRole('button', { name: 'Next week' })).toBeInTheDocument();
  });

  it('exports the filtered incidents as a PDF job, showing its progress, then downloads it', async () => {
    const blob = new Blob(['%PDF']);
    api.startIncidentsExport.mockResolvedValue({ export_id: 'job-1', status: 'running', stage: 'collecting' });
    let resolvePoll;
    api.getIncidentsExport
      .mockImplementationOnce(() => new Promise((resolve) => { resolvePoll = resolve; }))
      .mockResolvedValue({ export_id: 'job-1', status: 'done', stage: 'done', filename: 'Yemen-incidents.pdf' });
    api.downloadIncidentsExport.mockResolvedValue(blob);
    const createObjectURL = vi.fn(() => 'blob:incidents');
    const revokeObjectURL = vi.fn();
    vi.stubGlobal('URL', { ...URL, createObjectURL, revokeObjectURL });
    try {
      render(
        <MemoryRouter initialEntries={['/incidents?project_id=3&period=custom&from=2026-10-01&to=2026-10-31']}>
          <IncidentsPage projects={[{ id: 3, name: 'Yemen' }]} />
        </MemoryRouter>,
      );
      await screen.findByText('Airstrike on a market in Haddah');
      fireEvent.click(screen.getByLabelText('Only conflicting figures'));
      fireEvent.click(screen.getByRole('button', { name: /Export PDF/ }));
      expect(await screen.findByText('Collecting incidents…')).toBeInTheDocument();
      const [projectId, options] = api.startIncidentsExport.mock.calls[0];
      expect(projectId).toBe('3');
      expect(options).toMatchObject({
        conflictsOnly: true, q: '', dateFrom: '2026-10-01', dateTo: '2026-10-31', locale: 'en',
      });
      expect(options.eventTypeLabels.humanitarian_aid).toBe('Humanitarian aid');

      await vi.waitFor(() => expect(resolvePoll).toBeTypeOf('function'), { timeout: 3000 });
      resolvePoll({ export_id: 'job-1', status: 'running', stage: 'translating_incidents', done: 4, total: 40 });
      expect(await screen.findByText('Translating 4/40', {}, { timeout: 3000 })).toBeInTheDocument();

      await vi.waitFor(() => expect(createObjectURL).toHaveBeenCalledWith(blob), { timeout: 4000 });
      expect(api.downloadIncidentsExport).toHaveBeenCalledWith('3', 'job-1');
      expect(revokeObjectURL).toHaveBeenCalledWith('blob:incidents');
      await vi.waitFor(() => expect(screen.getByRole('button', { name: /Export PDF/ })).not.toBeDisabled());
    } finally {
      vi.unstubAllGlobals();
    }
  }, 15000);

  it('says when the export fails', async () => {
    api.startIncidentsExport.mockResolvedValue({ export_id: 'job-1', status: 'failed', error: 'boom' });
    render(<MemoryRouter><IncidentsPage projectId="3" projects={[{ id: 3, name: 'Yemen' }]} /></MemoryRouter>);
    await screen.findByText('Airstrike on a market in Haddah');
    fireEvent.click(screen.getByRole('button', { name: /Export PDF/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't export the incidents.");
  });

  it('shows incident titles in the interface language once translated, the original on hover', async () => {
    translated.set('Airstrike on a market in Haddah', 'غارة جوية على سوق في حدة');
    render(<MemoryRouter><IncidentsPage projectId="3" projects={[{ id: 3, name: 'Yemen' }]} /></MemoryRouter>);
    const title = await screen.findByText('غارة جوية على سوق في حدة');
    expect(title.getAttribute('title')).toBe('Airstrike on a market in Haddah');
    // Not translated (yet): shown as written.
    expect(screen.getByText('Port closure in Aden')).toBeInTheDocument();
  });

  it('regroups on demand and reloads', async () => {
    api.recomputeProjectIncidents.mockResolvedValue({ written: 2 });
    render(<MemoryRouter><IncidentsPage projectId="3" projects={[{ id: 3, name: 'Yemen' }]} /></MemoryRouter>);
    await screen.findByText('Port closure in Aden');
    fireEvent.click(screen.getByRole('button', { name: /Regroup/ }));
    await vi.waitFor(() => expect(api.listProjectIncidents).toHaveBeenCalledTimes(2));
    expect(api.recomputeProjectIncidents).toHaveBeenCalledWith('3');
  });

  it('explains what an incident needs when there are none', async () => {
    api.listProjectIncidents.mockResolvedValue({ incidents: [] });
    render(<MemoryRouter><IncidentsPage projectId="3" projects={[{ id: 3, name: 'Yemen' }]} /></MemoryRouter>);
    expect(await screen.findByText('No incidents yet')).toBeInTheDocument();
  });
});

describe('IncidentDetailPage', () => {
  const renderDetail = () => render(
    <MemoryRouter initialEntries={['/incidents/inc-4?project_id=3']}>
      <Routes><Route path="/incidents/:incidentKey" element={<IncidentDetailPage />} /></Routes>
    </MemoryRouter>,
  );

  it('shows the first report, disagreeing figures, every outlet and the timeline', async () => {
    api.getProjectIncident.mockResolvedValue({
      incident: {
        ...SUMMARY,
        first_report: { article_id: 4, title: 'Strike hits Haddah market', what: 'Airstrike on a market', published: '2026-10-02T08:00:00', source: 'sabanew.net', tier: 'unknown' },
        sites: [{ ...SUMMARY.place, articles: 5 }],
        actors: [{ actor_key: 'reg:saudi-coalition', label: 'Saudi-led coalition', name_en: 'Saudi-led coalition', name_ar: 'التحالف', articles: 4 }],
        figures: [{
          key: 'killed', kind: 'killed', label: 'killed', status: 'disagree', reports: 2,
          values: [
            { article_id: 4, source: 'sabanew.net', text: 'at least 12 killed', low: 12, high: null, approx: false, published: '2026-10-02T08:00:00' },
            { article_id: 7, source: 'reuters.com', text: '6 killed', low: 6, high: 6, approx: false, published: '2026-10-02T10:00:00' },
          ],
        }],
        outlets: [
          { label: 'sabanew.net', tier: 'unknown', first_published: '2026-10-02T08:00:00', articles: [{ id: 4, title: 'Strike hits Haddah market', hedged: false, figures: [] }] },
          { label: 'reuters.com', tier: 'trusted', first_published: '2026-10-02T10:00:00', articles: [{ id: 7, title: 'Six dead in Sanaa strike', hedged: true, figures: [] }] },
        ],
        timeline: [{ date: '2026-10-02', articles: 4, sources: 2, new_sources: 2 }, { date: '2026-10-03', articles: 1, sources: 1, new_sources: 1 }],
        undated_articles: 0,
      },
    });
    renderDetail();
    expect(await screen.findByRole('heading', { name: 'Airstrike on a market in Haddah' })).toBeInTheDocument();
    expect(screen.getAllByText('Strike hits Haddah market')[0].closest('a').getAttribute('href')).toBe('/articles/4');
    expect(screen.getByText('Disagree')).toBeInTheDocument();
    expect(screen.getByText('≥ 12')).toBeInTheDocument();
    expect(screen.getByText('Saudi-led coalition')).toBeInTheDocument();
    expect(screen.getByText('Trusted')).toBeInTheDocument();
    expect(screen.getByText('Unconfirmed wording')).toBeInTheDocument();
    expect(screen.getByText('+2')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /View all 5 articles/ }).getAttribute('href'))
      .toBe('/articles?project_id=3&incident=inc-4&incident_label=Airstrike+on+a+market+in+Haddah');
    expect(api.getProjectIncident).toHaveBeenCalledWith('3', 'inc-4', expect.anything());
  });

  it('shows titles and what happened in the interface language once translated', async () => {
    translated.set('Airstrike on a market in Haddah', 'غارة جوية على سوق في حدة');
    translated.set('Six dead in Sanaa strike', 'ستة قتلى في غارة على صنعاء');
    translated.set('Airstrike on a market', 'غارة على سوق');
    api.getProjectIncident.mockResolvedValue({
      incident: {
        ...SUMMARY,
        first_report: { article_id: 4, title: 'Strike hits Haddah market', what: 'Airstrike on a market', published: '2026-10-02T08:00:00', source: 'sabanew.net', tier: 'unknown' },
        sites: [], actors: [], figures: [], timeline: [], undated_articles: 0,
        outlets: [{ label: 'reuters.com', tier: 'trusted', articles: [{ id: 7, title: 'Six dead in Sanaa strike', hedged: false, figures: [] }] }],
      },
    });
    renderDetail();
    expect(await screen.findByRole('heading', { name: 'غارة جوية على سوق في حدة' })).toBeInTheDocument();
    expect(screen.getByText('غارة على سوق')).toBeInTheDocument();
    expect(screen.getByText('ستة قتلى في غارة على صنعاء').closest('a').getAttribute('href')).toBe('/articles/7');
    // Not translated: as written.
    expect(screen.getByText('Strike hits Haddah market')).toBeInTheDocument();
  });

  it('says when the incident no longer exists', async () => {
    api.getProjectIncident.mockRejectedValue(Object.assign(new Error('Incident not found.'), { status: 404 }));
    renderDetail();
    expect(await screen.findByText('Incident not found')).toBeInTheDocument();
  });
});

describe('IncidentPanel', () => {
  it('links an article to its incident', async () => {
    api.getArticleIncident.mockResolvedValue({ incident: SUMMARY });
    render(<MemoryRouter><IncidentPanel projectId="3" articleId="4" /></MemoryRouter>);
    expect(await screen.findByText('Airstrike on a market in Haddah')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open incident' }).getAttribute('href')).toBe('/incidents/inc-4?project_id=3');
    expect(screen.getByText('5 reports in all, from 3 independent sources')).toBeInTheDocument();
  });

  it('shows the incident title in the interface language once translated', async () => {
    translated.set('Airstrike on a market in Haddah', 'غارة جوية على سوق في حدة');
    api.getArticleIncident.mockResolvedValue({ incident: SUMMARY });
    render(<MemoryRouter><IncidentPanel projectId="3" articleId="4" /></MemoryRouter>);
    expect(await screen.findByText('غارة جوية على سوق في حدة')).toBeInTheDocument();
  });

  it('renders nothing for an article in no incident', async () => {
    api.getArticleIncident.mockResolvedValue({ incident: null });
    const { container } = render(<MemoryRouter><IncidentPanel projectId="3" articleId="4" /></MemoryRouter>);
    await vi.waitFor(() => expect(api.getArticleIncident).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});

describe('figureValueText', () => {
  const fmt = (value) => String(value);
  it('keeps open bounds and approximations visible', () => {
    expect(figureValueText({ low: 12, high: null }, fmt)).toBe('≥ 12');
    expect(figureValueText({ low: null, high: 30 }, fmt)).toBe('≤ 30');
    expect(figureValueText({ low: 12, high: 15 }, fmt)).toBe('12–15');
    expect(figureValueText({ low: 30, high: 30, approx: true }, fmt)).toBe('~30');
    expect(figureValueText({ low: null, high: null, text: 'dozens' }, fmt)).toBe('dozens');
  });
});
