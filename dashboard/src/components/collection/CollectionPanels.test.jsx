// ProjectDiscoveryPanel and DefaultSourcesAction, moved out of
// CollectionSourcesPage.test.jsx when that page became the Source Manager.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import i18n from '../../i18n/index.js'
import ProjectDiscoveryPanel from './ProjectDiscoveryPanel.jsx'
import DefaultSourcesAction from './DefaultSourcesAction.jsx'
import { useAuth } from '../../auth/useAuth.js'

vi.mock('../../auth/useAuth.js', () => ({ useAuth: vi.fn() }))

function json(body, status = 200) {
  return { ok: status < 400, status, json: async () => body }
}

function allow(...keys) {
  useAuth.mockReturnValue({ hasPermission: (p) => keys.length === 0 || keys.includes(p) })
}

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
