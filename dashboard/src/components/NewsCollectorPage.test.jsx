import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import i18n from '../i18n/index.js'
import NewsCollectorPage from './NewsCollectorPage'
import { useAuth } from '../auth/useAuth.js'

vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }))

const PROJECTS = [{ id: 1, name: 'Coast' }]
const RUN = {
  id: 5, collection_run_id: 'cr1', project_id: 1, target_date: '2026-12-01', language: 'en',
  status: 'success', reason: 'fewer_than_requested', requested_count: 3, items_saved: 2,
  articles_new: 1, articles_existing: 1, candidates_found: 6, candidates_screened: 6,
  candidates_dropped: 1, llm_calls: 4, search_calls: 2, started_at: '2026-12-02T05:00:00Z',
}
const DETAIL = {
  run: RUN,
  collection_run: { id: 'cr1', status: 'success' },
  steps: [
    { step: 'plan', position: 1, status: 'success' },
    { step: 'fetch', position: 6, status: 'failed', error: 'timeout' },
  ],
  candidates: [
    { candidate_id: 1, topic: 'security', url: 'https://news.example/a', title: 'Candidate A', screening_decision: 'relevant', selected: true },
  ],
  screenings: [
    { id: 9, title: 'Candidate B', decision: 'not_relevant', similarity_score: 0.12, action: 'dropped' },
  ],
  items: [
    { rank: 1, kind: 'news', topic: 'security', outcome: 'new', article_id: 42, title: 'Saved story', url: 'https://news.example/a#strata-briefing' },
  ],
}
const SETTINGS = {
  settings: {
    news_collector_enabled: false, news_collector_language: 'ar', news_collector_count: 30,
    news_collector_date: null, news_collector_timezone: 'Asia/Beirut', news_collector_topics: null,
  },
  defaults: { collection_enabled: true, language: 'ar', count: 30, max_count: 100, timezone: 'Asia/Beirut', topics: [], indicators: [] },
}

function json(body, status = 200) {
  return { ok: status < 400, status, json: async () => body }
}

function renderPage(path = '/news-collector?project_id=1') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <NewsCollectorPage projects={PROJECTS} />
    </MemoryRouter>,
  )
}

describe('NewsCollectorPage', () => {
  let fetchMock
  let runs

  beforeEach(async () => {
    await i18n.changeLanguage('en')
    useAuth.mockReturnValue({ hasPermission: () => true })
    runs = [RUN]
    fetchMock = vi.fn((url, init = {}) => {
      const href = String(url)
      const method = init.method || 'GET'
      if (href.startsWith('/api/projects/1/news-collector/runs')) return Promise.resolve(json({ runs, total: runs.length }))
      if (href === '/api/news-collector/runs/5') return Promise.resolve(json(DETAIL))
      if (href === '/api/news-collector/runs/404') return Promise.resolve(json({ error: 'not found' }, 404))
      if (href === '/api/projects/1/news-collector/settings' && method === 'GET') return Promise.resolve(json(SETTINGS))
      if (href === '/api/projects/1/news-collector/settings' && method === 'PUT') {
        const body = JSON.parse(init.body)
        if (body.news_collector_count > 100) return Promise.resolve(json({ error: 'invalid_count' }, 400))
        return Promise.resolve(json({ ...SETTINGS, settings: { ...SETTINGS.settings, ...body } }))
      }
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)
  })

  it('lists the project briefings with their status and reason', async () => {
    renderPage()
    expect(await screen.findByText('Succeeded')).toBeInTheDocument()
    expect(screen.getByText('Fewer articles than requested')).toBeInTheDocument()
    expect(screen.getByText('The News Collector is off for this project. Turn it on in the settings below.', { exact: false })).toBeInTheDocument()
  })

  it('shows the empty history state', async () => {
    runs = []
    renderPage()
    expect(await screen.findByText(/No briefings yet/)).toBeInTheDocument()
  })

  it('opens a briefing with steps, saved articles linking to the article page, candidates and screening', async () => {
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: /2026/ }))
    const link = await screen.findByRole('link', { name: 'Saved story' })
    expect(link).toHaveAttribute('href', '/articles/42')
    expect(screen.getByText('Plan searches')).toBeInTheDocument()
    expect(screen.getByText(/timeout/)).toBeInTheDocument()
    expect(screen.getByText('Candidate A')).toBeInTheDocument()
    expect(screen.getByText('Not relevant')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'cr1' })).toHaveAttribute('href', '/collection-runs/cr1')
  })

  it('says a briefing that is not visible does not exist', async () => {
    renderPage('/news-collector?project_id=1&briefing=404')
    expect(await screen.findByRole('alert')).toHaveTextContent(/doesn't exist/)
  })

  it('saves settings and words a validation error', async () => {
    renderPage()
    const count = await screen.findByLabelText('Articles per briefing')
    fireEvent.change(count, { target: { value: '500' } })
    // Submit the form directly: the input's own max would stop a click in jsdom,
    // and this checks the server's code is worded.
    fireEvent.submit(count.closest('form'))
    expect(await screen.findByRole('alert')).toHaveTextContent('The article count is out of range.')

    fireEvent.change(count, { target: { value: '10' } })
    fireEvent.click(screen.getByLabelText('Write a briefing during collection runs'))
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }))
    expect(await screen.findByText('Settings saved.')).toBeInTheDocument()
    const put = fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT').at(-1)
    expect(JSON.parse(put[1].body)).toMatchObject({ news_collector_count: 10, news_collector_enabled: true })
  })

  it('keeps settings read-only without projects.update', async () => {
    useAuth.mockReturnValue({ hasPermission: (p) => p === 'collection.view' })
    renderPage()
    expect(await screen.findByText('You can view these settings but not change them.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save settings' })).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByLabelText('Articles per briefing')).toBeDisabled())
  })
})
