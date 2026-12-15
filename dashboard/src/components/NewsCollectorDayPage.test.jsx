import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import i18n from '../i18n/index.js'
import NewsCollectorDayPage from './NewsCollectorDayPage'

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
  run: { id: 7, status: 'success', items_saved: 2, started_at: '2026-12-01T05:00:00Z' },
  items: ITEMS,
  days: [
    { date: '2026-11-30', language: 'en', items_saved: 2 },
    { date: '2026-11-29', language: 'ar', items_saved: 5 },
  ],
}
const COMPACT = ITEMS.map(({ title, text, published_date, source_url, topic, topic_label }) => ({
  title, text, published_date, source_url, topic, topic_label,
}))

function json(body, status = 200) {
  return { ok: status < 400, status, json: async () => body }
}

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location">{location.pathname}{location.search}</output>
}

function renderPage(path = '/news-collector/day?project_id=1') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="*" element={<><NewsCollectorDayPage projects={PROJECTS} /><LocationProbe /></>} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('NewsCollectorDayPage', () => {
  let fetchMock

  beforeEach(async () => {
    await i18n.changeLanguage('en')
    fetchMock = vi.fn((url) => {
      const href = String(url)
      if (href.includes('format=compact')) return Promise.resolve(json(COMPACT))
      if (href.includes('date=2026-11-28')) {
        return Promise.resolve(json({ ...DAY, date: '2026-11-28', run: null, items: [] }))
      }
      if (href.startsWith('/api/projects/1/news-collector')) return Promise.resolve(json(DAY))
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)
  })

  it('shows the day the server picked, with each item and its source', async () => {
    renderPage()
    expect(await screen.findByRole('link', { name: 'Port workers strike' })).toHaveAttribute('href', '/articles/42')
    expect(fetchMock.mock.calls[0][0]).toBe('/api/projects/1/news-collector')
    expect(screen.getByLabelText('Day')).toHaveValue('2026-11-30')
    expect(screen.getByRole('button', { name: 'English' })).toHaveAttribute('aria-pressed', 'true')
    // A template topic gets its translated label; a project's own falls back to the server's.
    expect(screen.getByText('Lebanon - Israel')).toBeInTheDocument()
    expect(screen.getByText('My own topic')).toBeInTheDocument()
    expect(screen.getByText('AI discovery')).toBeInTheDocument()
    expect(screen.getByText('wire.example')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open the briefing' })).toHaveAttribute(
      'href', '/news-collector?project_id=1&briefing=7')
  })

  it('moves between days and languages through the URL', async () => {
    renderPage()
    await screen.findByText('Port workers strike')
    fireEvent.click(screen.getByRole('button', { name: 'Previous day' }))
    expect(screen.getByTestId('location')).toHaveTextContent('date=2026-11-29')
    fireEvent.click(screen.getByRole('button', { name: 'Arabic' }))
    expect(screen.getByTestId('location')).toHaveTextContent('language=ar')
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      '/api/projects/1/news-collector?date=2026-11-29&language=ar', expect.anything()))
  })

  it('says when a day has nothing saved and offers no export', async () => {
    renderPage('/news-collector/day?project_id=1&date=2026-11-28&language=en')
    expect(await screen.findByText('No briefing saved articles for this day and language.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Copy JSON/ })).toBeNull()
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
