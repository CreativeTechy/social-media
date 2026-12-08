import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import i18n from '../i18n/index.js'
import CollectionPage from './CollectionPage'
import CollectionRunDetailPage from './CollectionRunDetailPage'
import CollectionProvenancePanel from './collection/CollectionProvenancePanel.jsx'
import { useAuth } from '../auth/useAuth.js'

vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }))

const PROJECTS = [{ id: 1, name: 'Coast' }]
const FEED = { id: 7, url: 'https://news.example/feed.xml', name: 'Example News', source_type: 'rss' }
const RUN = {
  id: 'abc123', project_id: 1, project_name: 'Coast', status: 'success', started_at: '2026-12-01T10:00:00Z',
  created_at: '2026-12-01T10:00:00Z', articles_new: 1, articles_existing: 0, sources_succeeded: 1,
  sources_failed: 0, sources_total: 1, items_seen: 1, articles_linked: 1, observations: 1, message: null,
}

function json(body, status = 200) {
  return { ok: status < 400, status, json: async () => body }
}

describe('CollectionPage', () => {
  let fetchMock

  beforeEach(async () => {
    await i18n.changeLanguage('en')
    useAuth.mockReturnValue({ hasPermission: () => true })
    fetchMock = vi.fn((url, init = {}) => {
      const href = String(url)
      const method = init.method || 'GET'
      if (href.endsWith('/api/projects/1/collection-sources') && method === 'GET') return Promise.resolve(json({ sources: [FEED] }))
      if (href.startsWith('/api/collection-runs?')) return Promise.resolve(json({ runs: [RUN] }))
      if (href === '/api/collection-runs' && method === 'POST') return Promise.resolve(json({ error: 'collection_disabled' }, 409))
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)
  })

  it('lists the project feeds and its runs, linking each run', async () => {
    render(<MemoryRouter><CollectionPage projects={PROJECTS} /></MemoryRouter>)
    expect(await screen.findByText('Example News')).toBeInTheDocument()
    const runLink = await screen.findByRole('link', { name: /2026/ })
    expect(runLink).toHaveAttribute('href', '/collection-runs/abc123')
    expect(screen.getByText('Succeeded')).toBeInTheDocument()
  })

  it('says collection is turned off when the server refuses to start a run', async () => {
    render(<MemoryRouter><CollectionPage projects={PROJECTS} /></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: 'Collect now' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/turned off/)
  })

  it('hides feed editing and collecting without permission', async () => {
    useAuth.mockReturnValue({ hasPermission: (p) => p === 'collection.view' })
    render(<MemoryRouter><CollectionPage projects={PROJECTS} /></MemoryRouter>)
    await screen.findByText('Example News')
    expect(screen.queryByRole('button', { name: 'Collect now' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Add feed' })).not.toBeInTheDocument()
  })

  it('renders in Arabic', async () => {
    await i18n.changeLanguage('ar')
    render(<MemoryRouter><CollectionPage projects={PROJECTS} /></MemoryRouter>)
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('الجمع')
    await i18n.changeLanguage('en')
  })
})

describe('CollectionRunDetailPage', () => {
  beforeEach(async () => {
    await i18n.changeLanguage('en')
    useAuth.mockReturnValue({ hasPermission: () => true })
    vi.stubGlobal('fetch', vi.fn((url) => {
      const href = String(url)
      if (href.endsWith('/api/collection-runs/abc123')) {
        return Promise.resolve(json({
          run: RUN,
          sources: [{ source_key: 'source:7', source_name: 'Example News', source_url: FEED.url, status: 'success', articles_new: 1, articles_existing: 0 }],
        }))
      }
      if (href.includes('/api/collection-runs/abc123/articles')) {
        return Promise.resolve(json({ articles: [{ id: 42, title: 'Port reopens', analysis_status: 'pending' }] }))
      }
      if (href.endsWith('/api/collection-runs/missing')) return Promise.resolve(json({ error: 'Collection run not found.' }, 404))
      return Promise.resolve(json({}))
    }))
  })

  function renderAt(path) {
    return render(
      <MemoryRouter initialEntries={[path]}>
        <Routes><Route path="/collection-runs/:runId" element={<CollectionRunDetailPage />} /></Routes>
      </MemoryRouter>
    )
  }

  it('shows per-source outcomes and links collected articles', async () => {
    renderAt('/collection-runs/abc123')
    expect(await screen.findByRole('link', { name: 'Port reopens' })).toHaveAttribute('href', '/articles/42')
    expect(screen.getByText('Example News')).toBeInTheDocument()
    expect(screen.getByText('Not analyzed yet')).toBeInTheDocument()
  })

  it('says a run is not found rather than leaking it', async () => {
    renderAt('/collection-runs/missing')
    expect(await screen.findByText(/doesn't exist or isn't visible/)).toBeInTheDocument()
  })
})

describe('CollectionProvenancePanel', () => {
  beforeEach(async () => {
    await i18n.changeLanguage('en')
  })

  it('links the first collection run and every observation', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(json({
      origin: { first_seen_kind: 'collection', first_seen_at: '2026-12-01T10:00:00Z', first_seen_collection_run_id: 'abc123' },
      observations: [{ id: 1, observed_at: '2026-12-01T10:00:00Z', source_url: FEED.url, collection_run_id: 'abc123' }],
    }))))
    render(<MemoryRouter><CollectionProvenancePanel articleId={42} /></MemoryRouter>)
    expect(await screen.findByText(/First collected online/)).toBeInTheDocument()
    const links = screen.getAllByRole('link', { name: 'Open collection run' })
    expect(links).toHaveLength(2)
    links.forEach((link) => expect(link).toHaveAttribute('href', '/collection-runs/abc123'))
  })

  it('renders nothing when the article has no provenance', async () => {
    const fetchMock = vi.fn(() => Promise.resolve(json({ error: 'Article not found.' }, 404)))
    vi.stubGlobal('fetch', fetchMock)
    const { container } = render(<MemoryRouter><CollectionProvenancePanel articleId={9} /></MemoryRouter>)
    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })
})
