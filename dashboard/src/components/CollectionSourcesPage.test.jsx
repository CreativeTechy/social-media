import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import i18n from '../i18n/index.js'
import CollectionSourcesPage from './CollectionSourcesPage'
import ProjectDiscoveryPanel from './collection/ProjectDiscoveryPanel.jsx'
import DefaultSourcesAction from './collection/DefaultSourcesAction.jsx'
import { useAuth } from '../auth/useAuth.js'

vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }))

const PROJECTS = [{ id: 1, name: 'Coast' }, { id: 2, name: 'Harbor' }]
const FEED = { id: 7, url: 'https://news.example/feed.xml', name: 'Example News', source_type: 'rss', enabled: true, settings: {}, project_ids: [1] }
const SUB = { id: 8, url: 'https://www.reddit.com/r/lebanon', name: 'r/lebanon', source_type: 'reddit', enabled: false, settings: { reddit_kind: 'subreddit' }, project_ids: [] }
const OUTCOME = { run_id: 'run1', source_id: 7, status: 'failed', finished_at: '2026-12-01T10:00:00Z' }

function json(body, status = 200) {
  return { ok: status < 400, status, json: async () => body }
}

function allow(...keys) {
  useAuth.mockReturnValue({ hasPermission: (p) => keys.length === 0 || keys.includes(p) })
}

function renderPage() {
  return render(<MemoryRouter><CollectionSourcesPage projects={PROJECTS} /></MemoryRouter>)
}

describe('CollectionSourcesPage', () => {
  let fetchMock
  let routes

  beforeEach(async () => {
    await i18n.changeLanguage('en')
    allow()
    routes = {
      'GET /api/sources': () => json({ sources: [FEED, SUB] }),
      'GET /api/sources/last-outcomes': () => json({ outcomes: { 7: OUTCOME } }),
    }
    fetchMock = vi.fn((url, init = {}) => {
      const key = `${init.method || 'GET'} ${String(url).split('?')[0]}`
      const handler = routes[key]
      return Promise.resolve(handler ? handler(init) : json({}))
    })
    vi.stubGlobal('fetch', fetchMock)
  })

  it('lists every source with its type, state, projects and last outcome', async () => {
    renderPage()
    const row = (await screen.findByText('Example News')).closest('tr')
    expect(within(row).getByText('RSS / Atom feed')).toBeInTheDocument()
    expect(within(row).getByText('Enabled')).toBeInTheDocument()
    expect(within(row).getByText('Coast')).toBeInTheDocument()
    expect(within(row).getByText('Failed')).toBeInTheDocument()
    const sub = screen.getByText('r/lebanon').closest('tr')
    expect(within(sub).getByText('Disabled')).toBeInTheDocument()
    expect(within(sub).getByText('Not linked')).toBeInTheDocument()
    expect(within(sub).getByText('Not collected yet')).toBeInTheDocument()
  })

  it('keeps the list when only the last outcomes fail to load', async () => {
    routes['GET /api/sources/last-outcomes'] = () => json({ error: 'boom' }, 500)
    renderPage()
    expect(await screen.findByText('Example News')).toBeInTheDocument()
    expect(screen.getByText(/Last outcomes couldn't be loaded/)).toBeInTheDocument()
  })

  it('shows a retryable error when the sources fail to load', async () => {
    routes['GET /api/sources'] = () => json({ error: 'Database down' }, 500)
    renderPage()
    expect(await screen.findByRole('alert')).toHaveTextContent('Database down')
    routes['GET /api/sources'] = () => json({ sources: [] })
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('No collection sources yet.')).toBeInTheDocument()
  })

  it('creates a source with a provider-specific setting and links it to projects', async () => {
    routes['POST /api/sources'] = () => json({ source: { ...SUB, id: 9 } })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'New source' }))
    const form = screen.getByRole('form', { name: 'New source' })
    fireEvent.change(within(form).getByLabelText('Type'), { target: { value: 'reddit' } })
    fireEvent.change(within(form).getByLabelText('URL'), { target: { value: 'https://www.reddit.com/r/beirut' } })
    fireEvent.change(within(form).getByLabelText(/What the URL points at/), { target: { value: 'subreddit_search' } })
    fireEvent.click(within(form).getByLabelText('Harbor'))
    fireEvent.click(within(form).getByRole('button', { name: 'Create source' }))

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/projects/2/collection-sources/9', expect.objectContaining({ method: 'POST' })))
    const create = fetchMock.mock.calls.find(([url, init]) => url === '/api/sources' && init?.method === 'POST')
    expect(JSON.parse(create[1].body)).toEqual({
      url: 'https://www.reddit.com/r/beirut', name: null, source_type: 'reddit', enabled: true, limited: false,
      settings: { reddit_kind: 'subreddit_search' },
    })
  })

  it('says so when a source URL already exists', async () => {
    routes['POST /api/sources'] = () => json({ error: 'A source with this URL already exists.' }, 409)
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'New source' }))
    const form = screen.getByRole('form', { name: 'New source' })
    fireEvent.change(within(form).getByLabelText('URL'), { target: { value: FEED.url } })
    fireEvent.click(within(form).getByRole('button', { name: 'Create source' }))
    expect(await screen.findByText('A source with this URL already exists.')).toBeInTheDocument()
  })

  it('deletes only after confirmation, and toggles enabled', async () => {
    routes['DELETE /api/sources/7'] = () => json({ ok: true })
    routes['PUT /api/sources/8'] = () => json({ source: { ...SUB, enabled: true } })
    renderPage()
    const row = (await screen.findByText('Example News')).closest('tr')
    fireEvent.click(within(row).getByRole('button', { name: 'Delete' }))
    expect(fetchMock).not.toHaveBeenCalledWith('/api/sources/7', expect.objectContaining({ method: 'DELETE' }))
    const dialog = within(row).getByRole('alertdialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/sources/7', expect.objectContaining({ method: 'DELETE' })))

    const sub = screen.getByText('r/lebanon').closest('tr')
    fireEvent.click(within(sub).getByRole('button', { name: 'Enable' }))
    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([url, init]) => url === '/api/sources/8' && init?.method === 'PUT')
      expect(JSON.parse(call[1].body)).toEqual({ enabled: true })
    })
  })

  it('links and unlinks projects', async () => {
    renderPage()
    const row = (await screen.findByText('Example News')).closest('tr')
    fireEvent.change(within(row).getByLabelText('Link to project...'), { target: { value: '2' } })
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/projects/2/collection-sources/7', expect.objectContaining({ method: 'POST' })))
    fireEvent.click(within(row).getByRole('button', { name: 'Unlink from Coast' }))
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/projects/1/collection-sources/7', expect.objectContaining({ method: 'DELETE' })))
  })

  it('opens the diagnostics section', async () => {
    routes['GET /api/sources/7/diagnostics'] = () => json({
      source: FEED,
      diagnostics: [{ run_id: 'run1', source_key: 'source:7', status: 'failed', http_status: 503, fetch_note: 'Service unavailable', network_blocked: false, items_seen: 0, articles_new: 0, project_name: 'Coast', finished_at: '2026-12-01T10:00:00Z' }],
      summary: { runs: 1, failed: 1, network_blocked: 0, articles_new: 0, consecutive_failures: 1 },
    })
    renderPage()
    const row = (await screen.findByText('Example News')).closest('tr')
    fireEvent.click(within(row).getByRole('button', { name: 'Diagnostics' }))
    expect(await screen.findByText('503')).toBeInTheDocument()
    expect(screen.getByText(/Service unavailable/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /2026/ })).toHaveAttribute('href', '/collection-runs/run1')
  })

  it('hides every change without source permissions', async () => {
    allow('sources.view')
    renderPage()
    const row = (await screen.findByText('Example News')).closest('tr')
    expect(screen.queryByRole('button', { name: 'New source' })).not.toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()
    expect(within(row).queryByLabelText('Link to project...')).not.toBeInTheDocument()
    expect(within(row).getByRole('button', { name: 'Diagnostics' })).toBeInTheDocument()
  })

  it('renders in Arabic', async () => {
    await i18n.changeLanguage('ar')
    renderPage()
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('مصادر الجمع')
    await i18n.changeLanguage('en')
  })
})

describe('ProjectDiscoveryPanel', () => {
  let fetchMock
  let routes

  beforeEach(async () => {
    await i18n.changeLanguage('en')
    allow()
    routes = {}
    fetchMock = vi.fn((url, init = {}) => {
      const handler = routes[`${init.method || 'GET'} ${String(url)}`]
      return Promise.resolve(handler ? handler(init) : json({}))
    })
    vi.stubGlobal('fetch', fetchMock)
  })

  it('is hidden without projects.update', () => {
    allow('sources.view')
    const { container } = render(<ProjectDiscoveryPanel projectId={1} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('says discovery is off when collection is disabled', async () => {
    routes['POST /api/projects/1/discovery/metadata'] = () => json({ error: 'collection_disabled' }, 409)
    render(<ProjectDiscoveryPanel projectId={1} />)
    fireEvent.click(screen.getByRole('button', { name: 'Suggest terms' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/online collection is turned off/)
  })

  it('adds only the ticked terms and sources', async () => {
    routes['POST /api/projects/1/discovery/metadata'] = () => json({ suggestions: {
      target_audience: 'Port watchers', keywords: ['port tender', 'cranes'], hashtags: ['#BeirutPort'],
      usernames: [], pending_usernames: [{ username: '@PortOfBeirut', reason: 'unchecked' }], grounded: false,
      source: 'llm', warnings: [],
    } })
    routes['POST /api/projects/1/discovery/sources'] = () => json({ discovery: {
      suggestions: [
        { url: 'https://feeds.example/port.xml', name: 'Port feed', source_type: 'rss', origin: 'model', reason: 'Port news.', verified: false, linked: false, existing_source_id: null },
        { url: 'https://news.example/feed.xml', name: 'Example News', source_type: 'rss', origin: 'model', reason: '', verified: true, linked: true, existing_source_id: 7 },
      ],
      grounded: false, tiers: {}, warnings: ['llm_unavailable'],
    } })
    routes['POST /api/projects/1/discovery/accept'] = () => json({
      added: { keywords: ['port tender'], hashtags: [], usernames: ['@PortOfBeirut'] },
      sources: { created: [9], existing: [], linked: [9], already_linked: [], skipped: [] },
      project_sources: [{ id: 9 }],
    })
    const onSourcesChanged = vi.fn()
    render(<ProjectDiscoveryPanel projectId={1} onSourcesChanged={onSourcesChanged} />)

    fireEvent.click(screen.getByRole('button', { name: 'Suggest terms' }))
    await screen.findByText('port tender')
    fireEvent.click(screen.getByLabelText('cranes'))
    fireEvent.click(screen.getByLabelText('#BeirutPort'))
    fireEvent.click(screen.getByLabelText(/@PortOfBeirut/))

    fireEvent.click(screen.getByRole('button', { name: 'Find sources' }))
    await screen.findByText('Port feed')
    expect(screen.getByText(/model couldn't be reached/)).toBeInTheDocument()
    expect(screen.getByText('already linked')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox', { name: /Port feed/ }))

    fireEvent.click(screen.getByRole('button', { name: 'Add selected' }))
    expect(await screen.findByRole('status')).toHaveTextContent('Added 2 terms; 1 sources created, 1 linked, 0 skipped.')
    const call = fetchMock.mock.calls.find(([url]) => url === '/api/projects/1/discovery/accept')
    expect(JSON.parse(call[1].body)).toEqual({
      keywords: ['port tender'], hashtags: [], usernames: ['@PortOfBeirut'],
      sources: [{ url: 'https://feeds.example/port.xml', name: 'Port feed', source_type: 'rss' }],
    })
    expect(onSourcesChanged).toHaveBeenCalledWith([{ id: 9 }])
  })

  it('lets a user without source permissions review sources but not add them', async () => {
    allow('projects.update')
    routes['POST /api/projects/1/discovery/sources'] = () => json({ discovery: {
      suggestions: [{ url: 'https://feeds.example/port.xml', name: 'Port feed', source_type: 'rss', origin: 'model', reason: '', verified: false, linked: false }],
      grounded: false, warnings: [],
    } })
    render(<ProjectDiscoveryPanel projectId={1} />)
    fireEvent.click(screen.getByRole('button', { name: 'Find sources' }))
    await screen.findByText('Port feed')
    expect(screen.getByText(/adding them needs permission/)).toBeInTheDocument()
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  })
})

describe('DefaultSourcesAction', () => {
  it('applies the pack and reports what changed', async () => {
    await i18n.changeLanguage('en')
    const fetchMock = vi.fn((url, init = {}) => {
      if (init.method === 'POST') {
        return Promise.resolve(json({ created: 3, newly_linked: 3, already_linked: 0, skipped: [], uses_default_sources: true, total: 3, linked: 3, sources: [{ id: 1 }] }))
      }
      return Promise.resolve(json({ uses_default_sources: null, total: 3, linked: 0 }))
    })
    vi.stubGlobal('fetch', fetchMock)
    const onApplied = vi.fn()
    render(<DefaultSourcesAction projectId={4} onApplied={onApplied} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Use default sources' }))
    expect(await screen.findByRole('status')).toHaveTextContent('3 created, 3 newly linked, 0 already linked')
    expect(onApplied).toHaveBeenCalledWith([{ id: 1 }])
    expect(screen.getByRole('button', { name: 'Re-apply default sources' })).toBeInTheDocument()
  })
})
