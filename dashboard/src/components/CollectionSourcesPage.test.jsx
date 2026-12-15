import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import i18n from '../i18n/index.js'
import CollectionSourcesPage from './CollectionSourcesPage'
import { useAuth } from '../auth/useAuth.js'

vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }))

const PROJECTS = [{ id: 1, name: 'Coast', status: 'active' }, { id: 2, name: 'Harbor', status: 'draft' }]
const FEED = { id: 7, url: 'https://news.example/feed.xml', name: 'Example News', source_type: 'rss', enabled: true, limited: false, settings: {}, project_ids: [1] }
const SUB = { id: 8, url: 'https://www.reddit.com/user/someone', name: 'someone', source_type: 'reddit', enabled: false, limited: true, settings: { kind: 'user' }, project_ids: [] }
const TAG = { id: 9, url: 'https://x.com/hashtag/Beirut', name: 'Beirut', source_type: 'hashtag', enabled: true, limited: false, settings: {}, project_ids: [2] }

function json(body, status = 200) {
  return { ok: status < 400, status, json: async () => body }
}

function allow(...keys) {
  useAuth.mockReturnValue({ hasPermission: (p) => keys.length === 0 || keys.includes(p) })
}

function renderAt(path) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/sources" element={<CollectionSourcesPage projects={PROJECTS} />} />
        <Route path="/sources/new" element={<CollectionSourcesPage projects={PROJECTS} />} />
        <Route path="/sources/:sourceId/edit" element={<CollectionSourcesPage projects={PROJECTS} />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('CollectionSourcesPage (Source Manager)', () => {
  let fetchMock
  let routes

  beforeEach(async () => {
    await i18n.changeLanguage('en')
    allow()
    routes = {
      'GET /api/sources': () => json({ sources: [FEED, SUB, TAG] }),
    }
    fetchMock = vi.fn((url, init = {}) => {
      const key = `${init.method || 'GET'} ${String(url).split('?')[0]}`
      const handler = routes[key]
      return Promise.resolve(handler ? handler(init) : json({}))
    })
    vi.stubGlobal('fetch', fetchMock)
  })

  const bodyOf = (method, path) => {
    const call = fetchMock.mock.calls.find(([url, init = {}]) => (init.method || 'GET') === method && String(url) === path)
    return call ? JSON.parse(call[1].body) : undefined
  }

  it('lists sources as cards with stats, status, reach and projects', async () => {
    renderAt('/sources')
    const card = (await screen.findByText('Example News')).closest('.admin-item-card')
    expect(within(card).getByText('Enabled')).toBeInTheDocument()
    expect(within(card).getByText('Coast')).toBeInTheDocument()
    expect(within(card).getByText('1 project')).toBeInTheDocument()
    const sub = screen.getByText('someone').closest('.admin-item-card')
    expect(within(sub).getByText('Disabled')).toBeInTheDocument()
    expect(within(sub).getByText('Limited')).toBeInTheDocument()
    expect(within(sub).getByText('Unassigned')).toBeInTheDocument()
    const stats = document.querySelector('.admin-stats-grid')
    expect(within(stats).getByText('Total sources').nextElementSibling).toHaveTextContent('3')
    expect(within(stats).getByText('Assigned').nextElementSibling).toHaveTextContent('2')
  })

  it('filters by type tab, status and search, with tab counts', async () => {
    renderAt('/sources')
    await screen.findByText('Example News')
    const tabs = screen.getByRole('tablist', { name: 'Filter sources by type' })
    expect(within(tabs).getByRole('tab', { name: /All/ })).toHaveTextContent('3')
    fireEvent.click(within(tabs).getByRole('tab', { name: /Reddit/ }))
    expect(screen.queryByText('Example News')).not.toBeInTheDocument()
    expect(screen.getByText('someone')).toBeInTheDocument()

    fireEvent.click(within(tabs).getByRole('tab', { name: /All/ }))
    fireEvent.change(screen.getByDisplayValue('All sources'), { target: { value: 'unassigned' } })
    expect(screen.queryByText('Example News')).not.toBeInTheDocument()
    expect(screen.getByText('someone')).toBeInTheDocument()

    fireEvent.change(screen.getByDisplayValue('Unassigned'), { target: { value: 'all' } })
    fireEvent.change(screen.getByPlaceholderText('Search sources, URLs, or project names'), { target: { value: 'harbor' } })
    await waitFor(() => expect(screen.queryByText('Example News')).not.toBeInTheDocument())
    expect(screen.getByText('Beirut')).toBeInTheDocument()
  })

  it('shows a retryable error when the sources fail to load', async () => {
    routes['GET /api/sources'] = () => json({ error: 'Database down' }, 500)
    renderAt('/sources')
    expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t load sources')
    routes['GET /api/sources'] = () => json({ sources: [FEED] })
    fireEvent.click(screen.getByRole('button', { name: /Retry/ }))
    expect(await screen.findByText('Example News')).toBeInTheDocument()
  })

  it('creates a term source and links it to the ticked projects', async () => {
    routes['POST /api/sources'] = () => json({ source: { ...TAG, id: 20 } })
    renderAt('/sources/new')
    fireEvent.click(await screen.findByRole('tab', { name: 'Twitter/X' }))
    expect(screen.queryByLabelText(/Source URL/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Create Source/ }))
    expect(await screen.findByText('Enter the hashtag to track.')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/Display name/), { target: { value: 'EVSummit' } })
    fireEvent.click(screen.getByRole('checkbox', { name: /Harbor/ }))
    fireEvent.click(screen.getByRole('button', { name: /Create Source/ }))
    await waitFor(() => expect(fetchMock.mock.calls.some(([url, init]) => url === '/api/projects/2/collection-sources/20' && init.method === 'POST')).toBe(true))
    expect(bodyOf('POST', '/api/sources')).toEqual({
      url: '', name: 'EVSummit', source_type: 'hashtag', enabled: true, limited: true,
    })
  })

  it('edits a source: keeps its stored kind and syncs project links', async () => {
    routes['PUT /api/sources/8'] = () => json({ source: SUB })
    renderAt('/sources/8/edit')
    expect(await screen.findByDisplayValue('User / profile')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox', { name: /Coast/ }))
    fireEvent.click(screen.getByRole('button', { name: /Save Source/ }))
    await waitFor(() => expect(fetchMock.mock.calls.some(([url, init]) => url === '/api/projects/1/collection-sources/8' && init.method === 'POST')).toBe(true))
    expect(bodyOf('PUT', '/api/sources/8')).toMatchObject({ source_type: 'reddit', reddit_kind: 'user', limited: true, enabled: false })
  })

  it('puts a backend rejection on the field it is about', async () => {
    routes['POST /api/sources'] = () => json({ detail: 'source_telegram_invalid' }, 400)
    renderAt('/sources/new')
    fireEvent.click(await screen.findByRole('tab', { name: 'Telegram' }))
    fireEvent.change(screen.getByLabelText(/Source URL/), { target: { value: '!!' } })
    fireEvent.click(screen.getByRole('button', { name: /Create Source/ }))
    expect(await screen.findByText('Correct the highlighted field and try again.')).toBeInTheDocument()
    expect(screen.getByLabelText(/Source URL/)).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getAllByText('This isn’t a valid Telegram source.').length).toBeGreaterThan(0)
  })

  it('deletes only after confirmation', async () => {
    routes['DELETE /api/sources/7'] = () => json({ ok: true })
    renderAt('/sources')
    const card = (await screen.findByText('Example News')).closest('.admin-item-card')
    fireEvent.click(within(card).getByRole('button', { name: /Delete/ }))
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Delete source' }))
    await waitFor(() => expect(fetchMock.mock.calls.some(([url, init]) => url === '/api/sources/7' && init.method === 'DELETE')).toBe(true))
  })

  it('hides every change without source permissions', async () => {
    allow('sources.view')
    renderAt('/sources')
    await screen.findByText('Example News')
    expect(screen.queryByRole('link', { name: /Add Source/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /Edit/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Delete/ })).not.toBeInTheDocument()
  })

  it('renders in Arabic', async () => {
    await i18n.changeLanguage('ar')
    renderAt('/sources')
    expect(await screen.findByRole('heading', { name: 'إدارة المصادر' })).toBeInTheDocument()
    expect(screen.getByText('إجمالي المصادر')).toBeInTheDocument()
  })
})
