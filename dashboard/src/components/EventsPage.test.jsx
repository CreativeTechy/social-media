import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Link, MemoryRouter, useLocation } from 'react-router-dom';
import i18n from '../i18n/index.js';
import EventsPage from './EventsPage.jsx';
import { ANY_EVENT_TYPE, articleEventType, eventDateBucket } from '../lib/events.js';

// No WebGL in jsdom: a stand-in canvas that lets a test "click" a point.
vi.mock('./map/NewsMapCanvas.jsx', () => ({
  default: (props) => (
    <div data-testid="map-canvas" data-selected={props.selectedKey || ''}>
      {props.points.map((point) => (
        <button key={point.place_key} type="button" onClick={() => props.onSelect(point.place_key)}>
          pin:{point.place_key}
        </button>
      ))}
    </div>
  ),
}));
vi.mock('../lib/newsMap.js', async (importOriginal) => ({
  ...(await importOriginal()),
  detectBasemap: vi.fn(async () => ({ kind: 'outline' })),
}));

const api = vi.hoisted(() => ({ getProjectMap: vi.fn(), listArticles: vi.fn() }));
vi.mock('../api/mapApi.js', () => ({ getProjectMap: api.getProjectMap }));
vi.mock('../api/articlesApi.js', () => ({ listArticles: api.listArticles }));
const exportApi = vi.hoisted(() => ({
  startEventsExport: vi.fn(), getEventsExport: vi.fn(), downloadEventsExport: vi.fn(), getProjectEventTypes: vi.fn(),
}));
vi.mock('../api/eventsApi.js', () => exportApi);
const snapshots = vi.hoisted(() => ({ captureMapSnapshots: vi.fn() }));
vi.mock('../lib/mapSnapshots.js', () => snapshots);
// Translations the server has "returned": value -> label in the interface language.
const translated = vi.hoisted(() => new Map());
vi.mock('../i18n/useTranslatedLabels.js', () => ({
  useTranslatedLabels: () => (value) => translated.get(value) || null,
}));

const PROJECTS = [{ id: 3, name: 'Yemen monitor' }];
const MAP = {
  gazetteer_ready: true,
  points: [{
    place_key: 'osm:n200', label: 'Haddah, Sanaa', name: 'Haddah', country_code: 'YE', lat: 15.3, lon: 44.2,
    article_count: 2, approximate: false, dominant_sentiment: 'negative', sentiment: { negative: 2 },
  }],
  summary: { articles_in_scope: 3, articles_with_points: 2 },
};
const ARTICLES = [
  { id: 41, title: 'Airstrike hits Haddah', published: '2026-11-03', insight_json: { event: { type: 'airstrike_shelling' } } },
  { id: 40, title: 'March in Taiz', published: '2026-11-01', insight_json: '{"event": {"type": "protest", "event_date": "2026-10-28"}}' },
];

function renderPage(path = '/events') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <EventsPage projectId={null} projects={PROJECTS} />
    </MemoryRouter>,
  );
}

beforeEach(async () => {
  vi.clearAllMocks();
  translated.clear();
  if (i18n.language !== 'en') await i18n.changeLanguage('en');
  snapshots.captureMapSnapshots.mockResolvedValue({ YE: 'iVBORw0KGgo=' });
  exportApi.getProjectEventTypes.mockResolvedValue({
    types: [{ type: 'airstrike_shelling', total: 7 }, { type: 'protest', total: 2 }],
  });
  api.getProjectMap.mockResolvedValue(MAP);
  api.listArticles.mockResolvedValue({ articles: ARTICLES, total: 2 });
});

describe('eventDateBucket', () => {
  it('turns the time filter into the inclusive `date` bucket', () => {
    expect(eventDateBucket({ period: 'all', from: '', to: '' })).toBe('');
    expect(eventDateBucket({ period: 'week', from: '2026-11-09', to: '2026-11-15' })).toBe('2026-11-09..2026-11-15');
    expect(eventDateBucket({ period: 'custom', from: '2026-11-01', to: '' })).toBe('2026-11-01..9999-12-31');
    expect(eventDateBucket({ period: 'custom', from: '', to: '2026-11-01' })).toBe('0001-01-01..2026-11-01');
    expect(eventDateBucket({ period: 'custom', from: '', to: '' })).toBe('');
  });

  it('reads the event type off a row whether insight_json is parsed or not', () => {
    expect(articleEventType(ARTICLES[0])).toBe('airstrike_shelling');
    expect(articleEventType(ARTICLES[1])).toBe('protest');
    expect(articleEventType({ insight_json: 'not json' })).toBe('');
  });
});

describe('EventsPage', () => {
  it('maps every event type by default and lists the articles with id, title and date', async () => {
    renderPage();
    expect(await screen.findByText('Airstrike hits Haddah')).toHaveAttribute('href', '/articles/41');
    expect(screen.getByText('#41')).toBeInTheDocument();
    expect(screen.getByText('#40')).toBeInTheDocument();
    expect(screen.getByText('Nov 3, 2026')).toBeInTheDocument();
    // Dated by the day the event happened, not the day it was published.
    expect(screen.getByText('Oct 28, 2026')).toBeInTheDocument();
    expect(screen.queryByText('Nov 1, 2026')).not.toBeInTheDocument();
    expect(screen.getByText('pin:osm:n200')).toBeInTheDocument();
    expect(api.getProjectMap).toHaveBeenCalledWith('3', expect.objectContaining({
      event_type: ANY_EVENT_TYPE, event_date: '', roles: 'event_site',
    }), expect.anything());
    expect(api.listArticles).toHaveBeenCalledWith(expect.objectContaining({
      project_id: '3', event_type: ANY_EVENT_TYPE, event_date: '', place: '', search: '', sort: 'event_date.desc',
    }), expect.anything());
  });

  it('dates a row by the event day the list was sorted on', async () => {
    api.listArticles.mockResolvedValue({
      articles: [{ ...ARTICLES[0], event_day: '2026-10-30' }], total: 1,
    });
    renderPage();
    expect(await screen.findByText('Oct 30, 2026')).toBeInTheDocument();
    expect(screen.queryByText('Nov 3, 2026')).not.toBeInTheDocument();
  });

  it('searches the list (not the map) once typing settles, from the first page, and exports with it', async () => {
    renderPage();
    await screen.findByText('Airstrike hits Haddah');
    const mapCalls = api.getProjectMap.mock.calls.length;
    fireEvent.change(screen.getByLabelText('Search events, places, actors…'), { target: { value: '  Taiz ' } });
    await waitFor(() => expect(api.listArticles).toHaveBeenLastCalledWith(
      expect.objectContaining({
        search: 'Taiz', offset: 0, sort: 'event_date.desc', locale: 'en', search_event_types: '',
      }), expect.anything(),
    ));
    expect(api.getProjectMap.mock.calls.length).toBe(mapCalls);

    api.listArticles.mockResolvedValue({ articles: [], total: 0 });
    fireEvent.change(screen.getByLabelText('Search events, places, actors…'), { target: { value: 'nothing here' } });
    expect(await screen.findByText('No event articles match “nothing here”.')).toBeInTheDocument();
  });

  it('sends the event types whose label matches the search', async () => {
    renderPage('/events?q=protest');
    await screen.findByText('Airstrike hits Haddah');
    expect(api.listArticles.mock.lastCall[0].search_event_types).toBe('protest');
  });

  it('reads the search from the URL', async () => {
    exportApi.startEventsExport.mockResolvedValue({ export_id: 'job-2', status: 'failed', error: 'stop' });
    renderPage('/events?q=Haddah');
    await screen.findByText('Airstrike hits Haddah');
    expect(screen.getByLabelText('Search events, places, actors…')).toHaveValue('Haddah');
    expect(api.listArticles.mock.lastCall[0].search).toBe('Haddah');
    fireEvent.click(screen.getByRole('button', { name: /Export PDF/ }));
    await waitFor(() => expect(exportApi.startEventsExport).toHaveBeenCalled());
    expect(exportApi.startEventsExport.mock.calls[0][1]).toMatchObject({ search: 'Haddah' });
  });

  it('follows the URL when the search is changed from outside the box', async () => {
    function Probe() {
      const location = useLocation();
      return (
        <>
          <Link to="/events">Events</Link>
          <Link to="/events?q=Taiz">Taiz link</Link>
          <span data-testid="url">{location.search}</span>
        </>
      );
    }
    render(
      <MemoryRouter initialEntries={['/events?q=Haddah']}>
        <Probe />
        <EventsPage projectId={null} projects={PROJECTS} />
      </MemoryRouter>,
    );
    await screen.findByText('Airstrike hits Haddah');
    const box = screen.getByLabelText('Search events, places, actors…');
    expect(box).toHaveValue('Haddah');

    fireEvent.click(screen.getByRole('link', { name: 'Events' }));
    expect(box).toHaveValue('');
    // Past the debounce: the old search is not written back.
    await new Promise((resolve) => { setTimeout(resolve, 400); });
    expect(screen.getByTestId('url')).toHaveTextContent(/^$/);
    expect(api.listArticles.mock.lastCall[0].search).toBe('');

    fireEvent.click(screen.getByRole('link', { name: 'Taiz link' }));
    expect(box).toHaveValue('Taiz');
    await new Promise((resolve) => { setTimeout(resolve, 400); });
    expect(screen.getByTestId('url')).toHaveTextContent('?q=Taiz');
    expect(api.listArticles.mock.lastCall[0].search).toBe('Taiz');
  });

  it('narrows the map and list by event type and by month', async () => {
    renderPage();
    await screen.findByText('Airstrike hits Haddah');
    fireEvent.change(screen.getByLabelText('Event type'), { target: { value: 'protest' } });
    await waitFor(() => expect(api.listArticles).toHaveBeenLastCalledWith(
      expect.objectContaining({ event_type: 'protest' }), expect.anything(),
    ));
    expect(api.getProjectMap).toHaveBeenLastCalledWith('3', expect.objectContaining({ event_type: 'protest' }), expect.anything());

    fireEvent.change(screen.getByLabelText('Time period'), { target: { value: 'month' } });
    await waitFor(() => expect(api.listArticles.mock.lastCall[0].event_date).toMatch(/^\d{4}-\d{2}-01\.\.\d{4}-\d{2}-\d{2}$/));
    expect(api.getProjectMap.mock.lastCall[1].event_date).toBe(api.listArticles.mock.lastCall[0].event_date);
  });

  it('reads a custom range from the URL', async () => {
    renderPage('/events?period=custom&from=2026-11-01&to=2026-11-05');
    await screen.findByText('Airstrike hits Haddah');
    expect(api.getProjectMap.mock.lastCall[1].event_date).toBe('2026-11-01..2026-11-05');
  });

  it('narrows the list to a place picked on the map, and clears it', async () => {
    renderPage();
    fireEvent.click(await screen.findByText('pin:osm:n200'));
    await waitFor(() => expect(api.listArticles).toHaveBeenLastCalledWith(
      expect.objectContaining({ place: 'osm:n200', place_roles: 'event_site' }), expect.anything(),
    ));
    expect(screen.getByTestId('map-canvas')).toHaveAttribute('data-selected', 'osm:n200');
    fireEvent.click(screen.getByTitle('Show every place'));
    await waitFor(() => expect(api.listArticles.mock.lastCall[0].place).toBe(''));
  });

  it('exports what the page shows as a PDF job, with the map pictures and its progress, then downloads it', async () => {
    const blob = new Blob(['%PDF']);
    exportApi.startEventsExport.mockResolvedValue({ export_id: 'job-1', status: 'running', stage: 'collecting' });
    let resolvePoll;
    exportApi.getEventsExport
      .mockImplementationOnce(() => new Promise((resolve) => { resolvePoll = resolve; }))
      .mockResolvedValue({ export_id: 'job-1', status: 'done', stage: 'done', filename: 'Yemen-events.pdf' });
    exportApi.downloadEventsExport.mockResolvedValue(blob);
    const createObjectURL = vi.fn(() => 'blob:events');
    const revokeObjectURL = vi.fn();
    vi.stubGlobal('URL', { ...URL, createObjectURL, revokeObjectURL });
    try {
      renderPage('/events?event_type=protest&period=custom&from=2026-11-01&to=2026-11-05&place=osm:n200');
      await screen.findByText('Airstrike hits Haddah');
      fireEvent.click(screen.getByRole('button', { name: /Export PDF/ }));
      await waitFor(() => expect(exportApi.startEventsExport).toHaveBeenCalled());
      expect(snapshots.captureMapSnapshots).toHaveBeenCalledWith('3', {
        roles: 'event_site', event_type: 'protest', event_date: '2026-11-01..2026-11-05',
      }, { locale: 'en' });
      const [projectId, options] = exportApi.startEventsExport.mock.calls[0];
      expect(projectId).toBe('3');
      expect(options).toMatchObject({
        eventType: 'protest', date: '2026-11-01..2026-11-05', place: 'osm:n200', locale: 'en',
        mapImages: { YE: 'iVBORw0KGgo=' },
      });
      expect(options.eventTypeLabels.protest).toBe('Protest');

      await waitFor(() => expect(resolvePoll).toBeTypeOf('function'), { timeout: 3000 });
      resolvePoll({ export_id: 'job-1', status: 'running', stage: 'translating_events', done: 4, total: 40 });
      expect(await screen.findByText('Translating 4/40', {}, { timeout: 3000 })).toBeInTheDocument();

      await waitFor(() => expect(createObjectURL).toHaveBeenCalledWith(blob), { timeout: 4000 });
      expect(exportApi.downloadEventsExport).toHaveBeenCalledWith('3', 'job-1');
      expect(revokeObjectURL).toHaveBeenCalledWith('blob:events');
    } finally {
      vi.unstubAllGlobals();
    }
  }, 15000);

  it('exports in Arabic with Arabic event type names when the interface is Arabic', async () => {
    await i18n.changeLanguage('ar');
    exportApi.startEventsExport.mockResolvedValue({ export_id: 'job-1', status: 'failed', error: 'boom' });
    renderPage();
    await screen.findByText('#41');
    fireEvent.click(screen.getByRole('button', { name: /تصدير PDF/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent('تعذّر تصدير الأحداث.');
    const [, options] = exportApi.startEventsExport.mock.calls[0];
    expect(options.locale).toBe('ar');
    expect(options.eventTypeLabels.protest).toMatch(/[؀-ۿ]/);
    expect(snapshots.captureMapSnapshots.mock.calls[0][2]).toEqual({ locale: 'ar' });
  });

  it('still exports when the map pictures cannot be drawn', async () => {
    snapshots.captureMapSnapshots.mockRejectedValue(new Error('no WebGL'));
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    exportApi.startEventsExport.mockResolvedValue({ export_id: 'job-1', status: 'failed', error: 'boom' });
    renderPage();
    await screen.findByText('#41');
    fireEvent.click(screen.getByRole('button', { name: /Export PDF/ }));
    await waitFor(() => expect(exportApi.startEventsExport).toHaveBeenCalled());
    expect(exportApi.startEventsExport.mock.calls[0][1].mapImages).toEqual({});
  });

  it('shows article titles in the interface language once translated, the original on hover', async () => {
    translated.set('Airstrike hits Haddah', 'غارة جوية على حدة');
    renderPage();
    const title = await screen.findByText('غارة جوية على حدة');
    expect(title).toHaveAttribute('href', '/articles/41');
    expect(title).toHaveAttribute('title', 'Airstrike hits Haddah');
    expect(screen.getByText('March in Taiz')).toBeInTheDocument();
  });

  it('offers only the event types the articles report, with their counts, for the chosen period', async () => {
    renderPage('/events?event_type=crime');
    await screen.findByText('Airstrike hits Haddah');
    const select = screen.getByLabelText('Event type');
    await waitFor(() => expect(within(select).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'All event types', 'Airstrike / shelling (7)', 'Protest (2)',
      // Picked in the URL but reported by no article here: still shown, uncounted.
      'Crime',
    ]));
    expect(exportApi.getProjectEventTypes).toHaveBeenLastCalledWith('3', { date: '' }, expect.anything());

    fireEvent.change(screen.getByLabelText('Time period'), { target: { value: 'month' } });
    await waitFor(() => expect(exportApi.getProjectEventTypes.mock.lastCall[1].date).toMatch(/^\d{4}-\d{2}-01\.\./));
  });
});
