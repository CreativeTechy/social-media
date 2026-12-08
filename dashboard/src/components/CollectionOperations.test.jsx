import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import i18n from '../i18n/index.js'
import CollectionPage from './CollectionPage'
import CollectionRunDetailPage from './CollectionRunDetailPage'
import CollectionHealthBanner from './collection/CollectionHealthBanner.jsx'
import CollectionScheduleCard from './collection/CollectionScheduleCard.jsx'
import { useAuth } from '../auth/useAuth.js'

vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }))

function json(body, status = 200) {
  return { ok: status < 400, status, json: async () => body }
}

const SCHEDULE = {
  project_id: 1, repeat_enabled: true, repeat_interval_value: 6, repeat_interval_unit: 'hours',
  repeat_weekdays: ['monday'], first_run_at: null, next_run_at: '2026-12-09T06:00:00Z',
  last_collection_at: null, last_collection_status: null,
}

const FAILED_RUN = {
  id: 'run1', project_id: 1, status: 'partial', stage: 'done', trigger: 'schedule', retry_of: 'run0',
  started_at: '2026-12-01T10:00:00Z', created_at: '2026-12-01T10:00:00Z', articles_new: 1, articles_existing: 0,
  sources_succeeded: 1, sources_failed: 1, sources_total: 2, items_seen: 2, articles_linked: 1, observations: 1,
  articles_screened: 2, articles_excluded: 1, articles_needs_review: 0,
}

beforeEach(async () => {
  await i18n.changeLanguage('en')
  useAuth.mockReturnValue({ hasPermission: () => true })
})

describe('CollectionHealthBanner', () => {
  it.each([
    ['disabled', /turned off/],
    ['no_worker', /no collection worker is running/],
    ['degraded', /2 collection run\(s\) stopped reporting/],
  ])('explains the %s state', async (status, text) => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(json({ status, workers: [], queue: { stale: 2 } }))))
    render(<CollectionHealthBanner />)
    expect(await screen.findByRole('status')).toHaveTextContent(text)
  })

  it('names the live worker and the next scheduled run', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(json({
      status: 'ok', workers: [{ worker_id: 'w-1', alive: true }], schedule: { next_run_at: '2026-12-09T06:00:00Z' },
    }))))
    render(<CollectionHealthBanner />)
    const banner = await screen.findByRole('status')
    expect(banner).toHaveTextContent('w-1')
    expect(banner).toHaveTextContent(/Next scheduled run/)
  })
})

describe('CollectionScheduleCard', () => {
  it('loads the schedule and saves an edit with the server error code translated', async () => {
    const fetchMock = vi.fn((url, init = {}) => {
      if ((init.method || 'GET') === 'PUT') {
        return Promise.resolve(json({ error: 'repeat_interval_value_invalid' }, 400))
      }
      return Promise.resolve(json({ schedule: SCHEDULE }))
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<CollectionScheduleCard projectId={1} canEdit />)
    const every = await screen.findByLabelText('Every')
    expect(every).toHaveValue(6)
    expect(screen.getByLabelText('Mon')).toBeChecked()
    fireEvent.change(every, { target: { value: '2' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/whole number of at least 1/)
    const put = fetchMock.mock.calls.find(([, init]) => init?.method === 'PUT')
    expect(JSON.parse(put[1].body)).toMatchObject({ repeat_interval_value: 2, repeat_interval_unit: 'hours', repeat_weekdays: ['monday'] })
  })

  it('is read-only without projects.update', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(json({ schedule: SCHEDULE }))))
    render(<CollectionScheduleCard projectId={1} canEdit={false} />)
    expect(await screen.findByLabelText('Every')).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Save schedule' })).not.toBeInTheDocument()
  })
})

describe('CollectionPage run options', () => {
  it('sends the News Collector option and allows collecting with no feeds once it is ticked', async () => {
    const fetchMock = vi.fn((url, init = {}) => {
      const href = String(url)
      const method = init.method || 'GET'
      if (href.endsWith('/collection-sources')) return Promise.resolve(json({ sources: [] }))
      if (href.startsWith('/api/collection-runs?')) return Promise.resolve(json({ runs: [FAILED_RUN] }))
      if (href === '/api/collection-runs' && method === 'POST') return Promise.resolve(json({ run: { id: 'run2' }, started: true }))
      if (href.endsWith('/collection-schedule')) return Promise.resolve(json({ schedule: SCHEDULE }))
      return Promise.resolve(json({ status: 'ok', workers: [] }))
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<MemoryRouter><CollectionPage projects={[{ id: 1, name: 'Coast' }]} /></MemoryRouter>)
    expect(await screen.findByText('Scheduled · retry')).toBeInTheDocument()
    const collect = screen.getByRole('button', { name: 'Collect now' })
    expect(collect).toBeDisabled()
    fireEvent.click(screen.getByLabelText('Include the AI News Collector'))
    expect(collect).toBeEnabled()
    fireEvent.click(collect)
    await waitFor(() => {
      const post = fetchMock.mock.calls.find(([href, init]) => href === '/api/collection-runs' && init?.method === 'POST')
      expect(JSON.parse(post[1].body)).toEqual({ project_id: 1, options: { news_collector: true } })
    })
  })
})

describe('CollectionRunDetailPage retry and screening', () => {
  function setup(hasPermission = () => true) {
    useAuth.mockReturnValue({ hasPermission })
    const fetchMock = vi.fn((url, init = {}) => {
      const href = String(url)
      if (href.endsWith('/api/collection-runs/run1/retry') && init.method === 'POST') {
        return Promise.resolve(json({ run: { ...FAILED_RUN, id: 'run2', status: 'queued' }, started: true }))
      }
      if (href.endsWith('/api/collection-runs/run1')) return Promise.resolve(json({ run: FAILED_RUN, sources: [] }))
      if (href.endsWith('/api/collection-runs/run2')) return Promise.resolve(json({ run: { ...FAILED_RUN, id: 'run2', status: 'queued' }, sources: [] }))
      if (href.includes('/screenings')) {
        return Promise.resolve(json({ screenings: [
          { id: 1, article_id: 5, title: 'Kept story', url: 'https://a.example/1', decision: 'relevant', action: 'kept', explanation: 'on topic' },
          { id: 2, article_id: 6, title: 'Off topic', url: 'https://a.example/2', decision: 'not_relevant', action: 'unlinked', explanation: 'sports' },
        ] }))
      }
      if (href.includes('/articles')) return Promise.resolve(json({ articles: [] }))
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)
    render(
      <MemoryRouter initialEntries={['/collection-runs/run1']}>
        <Routes><Route path="/collection-runs/:runId" element={<CollectionRunDetailPage />} /></Routes>
      </MemoryRouter>,
    )
    return fetchMock
  }

  it('shows the screening audit, linking kept articles only', async () => {
    setup()
    expect(await screen.findByRole('heading', { name: 'Relevance screening' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Kept story' })).toHaveAttribute('href', '/articles/5')
    expect(screen.queryByRole('link', { name: 'Off topic' })).not.toBeInTheDocument()
    expect(screen.getByText('Removed from project')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Retry of an earlier run' })).toHaveAttribute('href', '/collection-runs/run0')
  })

  it('retries a partial run and opens the new run', async () => {
    const fetchMock = setup()
    fireEvent.click(await screen.findByRole('button', { name: 'Retry failed sources' }))
    await waitFor(() => expect(fetchMock.mock.calls.some(([href]) => String(href).endsWith('/api/collection-runs/run2'))).toBe(true))
  })

  it('hides retry without collection.run', async () => {
    setup((permission) => permission !== 'collection.run')
    await screen.findByRole('heading', { name: 'Relevance screening' })
    expect(screen.queryByRole('button', { name: 'Retry failed sources' })).not.toBeInTheDocument()
  })
})
