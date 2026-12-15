import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import i18n from '../i18n/index.js'
import NewsCollectorPage from './NewsCollectorPage'
import { useAuth } from '../auth/useAuth.js'

vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }))

const PROJECTS = [{ id: 1, name: 'Coast' }]
const ITEMS = [
  {
    rank: 1, kind: 'news', origin: 'google_news', topic: 'lebanon_israel', topic_label: 'Lebanon - Israel',
    title: 'Port workers strike', text: 'Workers at the port stopped work on Monday.', article_id: 42,
    source_url: 'https://www.wire.example/a', published_date: '2026-11-30T11:30:00', outcome: 'new',
  },
  {
    rank: 2, kind: 'indicator', origin: 'discovery:openai', topic: 'custom_topic', topic_label: 'My own topic',
    title: 'Gold closes higher', text: 'Gold closed at 2,400 dollars.', article_id: 43,
    source_url: 'https://markets.example/gold', published_date: '2026-11-30', outcome: 'existing',
  },
]
const DAY = {
  date: '2026-11-30',
  language: 'en',
  run: {
    id: 7, status: 'success', items_saved: 2, candidates_found: 14, llm_calls: 6,
    started_at: '2026-12-01T05:00:00Z', finished_at: '2026-12-01T05:04:00Z',
  },
  items: ITEMS,
  days: [{ date: '2026-11-30', language: 'en', items_saved: 2 }],
}
const COMPACT = ITEMS.map(({ title, text, published_date, source_url, topic, topic_label }) => ({
  title, text, published_date, source_url, topic, topic_label,
}))

function settingsPayload(overrides = {}, defaults = {}) {
  return {
    settings: {
      news_collector_enabled: true, news_collector_language: 'en', news_collector_count: 12,
      news_collector_date: '2026-11-30', news_collector_timezone: 'Asia/Beirut', news_collector_topics: null,
      ...overrides,
    },
    defaults: { collection_enabled: true, language: 'ar', count: 30, max_count: 100, max_days_back: 30, timezone: 'Asia/Beirut', ...defaults },
  }
}

function json(body, status = 200) {
  return { ok: status < 400, status, json: async () => body }
}

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location">{location.pathname}{location.search}</output>
}

function renderPage(path = '/news-collector?project_id=1') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="*" element={<><NewsCollectorPage projects={PROJECTS} /><LocationProbe /></>} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('NewsCollectorPage', () => {
  let fetchMock
  let settings
  let collectionRunStatus

  beforeEach(async () => {
    await i18n.changeLanguage('en')
    useAuth.mockReturnValue({ hasPermission: () => true })
    settings = settingsPayload()
    collectionRunStatus = 'success'
    fetchMock = vi.fn((url, init = {}) => {
      const href = String(url)
      const method = init.method || 'GET'
      if (href === '/api/projects/1/news-collector/settings') return Promise.resolve(json(settings))
      if (href.startsWith('/api/projects/1/news-collector/runs')) {
        return Promise.resolve(json({ runs: [{ id: 8, collection_run_id: 'cr9', status: 'success', items_saved: 3 }], total: 1 }))
      }
      if (href.startsWith('/api/collection-runs?')) return Promise.resolve(json({ runs: [] }))
      if (href === '/api/collection-runs' && method === 'POST') {
        return Promise.resolve(json({ run: { id: 'cr9', status: 'queued', options: { news_collector: true } }, started: true }))
      }
      if (href === '/api/collection-runs/cr9') return Promise.resolve(json({ run: { id: 'cr9', status: collectionRunStatus } }))
      if (href.includes('format=compact')) return Promise.resolve(json(COMPACT))
      if (href.includes('date=2026-11-28')) {
        return Promise.resolve(json({ ...DAY, date: '2026-11-28', run: null, items: [] }))
      }
      if (href.startsWith('/api/projects/1/news-collector?')) return Promise.resolve(json(DAY))
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it("opens on the project's settings and shows each item with its source", async () => {
    renderPage()
    expect(await screen.findByRole('link', { name: 'Port workers strike' })).toHaveAttribute('href', '/articles/42')
    expect(fetchMock).toHaveBeenCalledWith('/api/projects/1/news-collector?date=2026-11-30&language=en', expect.anything())
    expect(screen.getByLabelText(/^Date/)).toHaveValue('2026-11-30')
    expect(screen.getByLabelText(/^Articles/)).toHaveValue(12)
    expect(screen.getByRole('button', { name: 'English' })).toHaveAttribute('aria-pressed', 'true')
    // A template topic gets its translated label; a project's own falls back to the server's.
    expect(screen.getByText('Lebanon - Israel')).toBeInTheDocument()
    expect(screen.getByText('My own topic')).toBeInTheDocument()
    expect(screen.getByText('AI discovery')).toBeInTheDocument()
    expect(screen.getByText('wire.example')).toBeInTheDocument()
    expect(screen.getByText('2 items')).toBeInTheDocument()
    expect(screen.getByText('14 candidates found')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /Briefings/ })).toBeNull()
    expect(screen.getByRole('link', { name: /Collected news/ })).toHaveAttribute('href', '/news-collector?project_id=1')
  })

  it('reloads for another language and a quick date', async () => {
    renderPage()
    await screen.findByText('Port workers strike')
    fireEvent.click(screen.getByRole('button', { name: 'العربية' }))
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      '/api/projects/1/news-collector?date=2026-11-30&language=ar', expect.anything()))
    fireEvent.click(screen.getByRole('button', { name: 'Yesterday' }))
    expect(screen.getByRole('button', { name: 'Yesterday' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('opens the day and language given in the URL', async () => {
    renderPage('/news-collector?project_id=1&date=2026-11-28&language=en')
    expect(await screen.findByText(/Nothing collected for/)).toBeInTheDocument()
    expect(screen.getByText(/Use "Collect with AI" to run it/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Copy JSON/ })).toBeNull()
  })

  it('collects with AI for the chosen day, language and count, then reloads', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    renderPage()
    await screen.findByText('Port workers strike')
    fireEvent.click(screen.getByRole('button', { name: 'More articles' }))
    fireEvent.click(screen.getByRole('button', { name: /Collect with AI/ }))
    await screen.findByText('Collecting news with AI...')
    const post = fetchMock.mock.calls.find(([url, init]) => url === '/api/collection-runs' && init?.method === 'POST')
    expect(JSON.parse(post[1].body)).toEqual({
      project_id: 1,
      source_ids: [],
      options: { news_collector: true, target_date: '2026-11-30', language: 'en', count: 13, force: true },
    })
    expect(screen.getByRole('link', { name: 'View run' })).toHaveAttribute('href', '/collection-runs/cr9')
    const dayLoads = () => fetchMock.mock.calls.filter(([url]) => String(url).startsWith('/api/projects/1/news-collector?date=')).length
    const before = dayLoads()
    await act(async () => { await vi.advanceTimersByTimeAsync(4100) })
    expect(await screen.findByText('Collection finished: 3 items saved.')).toBeInTheDocument()
    await waitFor(() => expect(dayLoads()).toBeGreaterThan(before))
  })

  it("won't run for a project with the collector turned off and links to its settings", async () => {
    settings = settingsPayload({ news_collector_enabled: false })
    renderPage()
    expect(await screen.findByText(/turned off for this project/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: "Turn it on in the project's settings." })).toHaveAttribute(
      'href', '/projects/1/edit')
    expect(screen.getByRole('button', { name: /Collect with AI/ })).toBeDisabled()
  })

  it('says when collection is off on the server', async () => {
    settings = settingsPayload({}, { collection_enabled: false })
    renderPage()
    expect(await screen.findByText(/Online collection is turned off on this server/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Collect with AI/ })).toBeDisabled()
  })

  it('hides the run button without collection.run', async () => {
    useAuth.mockReturnValue({ hasPermission: (p) => p === 'collection.view' })
    renderPage()
    await screen.findByText('Port workers strike')
    expect(screen.queryByRole('button', { name: /Collect with AI/ })).toBeNull()
  })

  it('copies the server export as JSON', async () => {
    const writeText = vi.fn(() => Promise.resolve())
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    renderPage()
    await screen.findByText('Port workers strike')
    fireEvent.click(screen.getByRole('button', { name: /Copy JSON/ }))
    await waitFor(() => expect(writeText).toHaveBeenCalled())
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/projects/1/news-collector?date=2026-11-30&language=en&format=compact', expect.anything())
    expect(JSON.parse(writeText.mock.calls[0][0])).toEqual(COMPACT)
    expect(await screen.findByText('Copied 2 items as JSON.')).toBeInTheDocument()
  })
})
