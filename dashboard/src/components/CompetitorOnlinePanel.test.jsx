import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

import i18n from '../i18n/index.js'
import CompetitorOnlinePanel from './CompetitorOnlinePanel.jsx'

const permissions = { current: new Set(['competitors.view', 'competitors.manage', 'competitors.analyze']) }
vi.mock('../auth/useAuth.js', () => ({ useAuth: () => ({ hasPermission: (p) => permissions.current.has(p) }) }))

const json = (body, status = 200) => Promise.resolve(new Response(JSON.stringify(body), {
  status, headers: { 'Content-Type': 'application/json' },
}))

let routes
let calls

function installFetch() {
  calls = []
  globalThis.fetch = vi.fn((url, init = {}) => {
    const method = init.method || 'GET'
    const path = String(url).split('?')[0]
    calls.push({ method, path, body: init.body ? JSON.parse(init.body) : undefined })
    const handler = routes[`${method} ${path}`]
    return handler ? handler(init) : json({ error: 'not found' }, 404)
  })
}

const COMPETITORS = [{ id: 7, name: 'Cedar Beans', status: 'tracked' }]
const ACCOUNTS = [
  { id: 1, platform: 'x', handle: 'cedarbeans', url: 'https://x.com/cedarbeans', validation_status: 'pending' },
]

function renderPanel(props = {}) {
  return render(
    <CompetitorOnlinePanel studyId="5" online={{ collection_enabled: true }} profile={{ name: 'Acme' }}
      culturalAnalysis={null} competitors={COMPETITORS} onCompetitorsChanged={vi.fn()} {...props} />,
  )
}

describe('CompetitorOnlinePanel', () => {
  beforeEach(async () => {
    await i18n.changeLanguage('en')
    permissions.current = new Set(['competitors.view', 'competitors.manage', 'competitors.analyze'])
    routes = {
      'GET /api/competitor/studies/5/discover': () => json({ run: null, online: { collection_enabled: true } }),
      'GET /api/competitor/competitors/7/accounts': () => json({ accounts: ACCOUNTS }),
    }
    installFetch()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('shows the off state and hides the online controls when collection is off', async () => {
    renderPanel({ online: { collection_enabled: false } })
    expect(screen.getByText(/Online features are off/)).toHaveAttribute('role', 'note')
    expect(screen.getByText(/Finding channels with AI needs online collection/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Find competitors/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Find channels/ })).not.toBeInTheDocument()
    // Offline parts still work: the channel list loads and can be added to.
    expect(await screen.findByText('@cedarbeans')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Add channel/ })).toBeInTheDocument()
  })

  it('validates a pending channel and reloads the list', async () => {
    routes['POST /api/competitor/accounts/1/validate'] = () => json({ account: { ...ACCOUNTS[0], validation_status: 'valid' } })
    renderPanel()
    fireEvent.click(await screen.findByRole('button', { name: 'Validate cedarbeans' }))
    await waitFor(() => expect(calls.some((c) => c.path === '/api/competitor/accounts/1/validate')).toBe(true))
    expect(calls.find((c) => c.path === '/api/competitor/accounts/1/validate').body).toEqual({ status: 'valid', reason: '' })
    await waitFor(() => expect(calls.filter((c) => c.path === '/api/competitor/competitors/7/accounts')).toHaveLength(2))
  })

  it('says why a request was refused', async () => {
    routes['POST /api/competitor/studies/5/discover'] = () => json({ error: 'collection_disabled' }, 409)
    renderPanel()
    fireEvent.click(await screen.findByRole('button', { name: /Find competitors/ }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Online collection is off.')
  })

  it('runs discovery and polls until it finishes', async () => {
    const onDone = vi.fn()
    routes['POST /api/competitor/studies/5/discover'] = () => json({ run: { id: 'r1', status: 'queued' }, run_id: 'r1' })
    routes['GET /api/competitor/studies/5/discover/r1'] = () => json({
      run: { id: 'r1', status: 'success', discovered: 2, rejected: [{ name: 'Acme Coffee', reason_code: 'ownBusiness' }] },
    })
    renderPanel({ onCompetitorsChanged: onDone })
    fireEvent.click(await screen.findByRole('button', { name: /Find competitors/ }))
    expect(await screen.findByText(/2 competitors found/)).toBeInTheDocument()
    expect(screen.getByText(/1 suggestion left out/)).toBeInTheDocument()
    expect(onDone).toHaveBeenCalled()
    expect(calls.find((c) => c.method === 'POST').body).toEqual({ with_accounts: true })
  })

  it('hides manage controls from a viewer', async () => {
    permissions.current = new Set(['competitors.view'])
    renderPanel()
    expect(await screen.findByText('@cedarbeans')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Validate/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Add channel/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Generate/ })).not.toBeInTheDocument()
  })

  it('generates the cultural analysis', async () => {
    routes['POST /api/competitor/studies/5/cultural-analysis'] = () => json({
      cultural_analysis: { summary: 'Fits the cafe culture.', challenges: ['Currency volatility'] },
    })
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Generate/ }))
    expect(await screen.findByText('Fits the cafe culture.')).toBeInTheDocument()
    expect(screen.getByText('Currency volatility')).toBeInTheDocument()
  })
})
