import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import i18n from '../../i18n/index.js'
import StartRunPanel from './StartRunPanel.jsx'
import { useAuth } from '../../auth/useAuth.js'

vi.mock('../../auth/useAuth.js', () => ({ useAuth: vi.fn() }))

const PROJECTS = [{ id: 1, name: 'Coast' }, { id: 2, name: 'Ports' }]
const json = (body, status = 200) => ({ ok: status < 400, status, json: async () => body })

function setup({ collectionEnabled }) {
  const fetchMock = vi.fn((url, init = {}) => {
    const href = String(url)
    if (href.endsWith('/api/collection/health')) return Promise.resolve(json({ collection_enabled: collectionEnabled }))
    if (href === '/api/runs' && init.method === 'POST') {
      return Promise.resolve(json({ run_id: 'r9', started: true, detail_path: '/pipeline-runs/r9' }))
    }
    return Promise.resolve(json({}))
  })
  vi.stubGlobal('fetch', fetchMock)
  render(<MemoryRouter><StartRunPanel projects={PROJECTS} /></MemoryRouter>)
  return fetchMock
}

const postedBody = (fetchMock) => {
  const call = fetchMock.mock.calls.find(([href, init]) => href === '/api/runs' && init?.method === 'POST')
  return call ? JSON.parse(call[1].body) : null
}

describe('StartRunPanel', () => {
  beforeEach(async () => {
    await i18n.changeLanguage('en')
    useAuth.mockReturnValue({ hasPermission: () => true })
  })

  it('offers only analysis while online collection is off', async () => {
    const fetchMock = setup({ collectionEnabled: false })
    await screen.findByText(/Online collection is off/)
    expect(screen.getByLabelText(/Collect, score and analyze/)).toBeDisabled()
    expect(screen.getByLabelText(/Collect only/)).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Start run' }))
    await waitFor(() => expect(postedBody(fetchMock)).toEqual({ project_id: 1, mode: 'analyze', scope: 'pending' }))
  })

  it('defaults to the full run when collection is on and can re-analyze everything', async () => {
    const fetchMock = setup({ collectionEnabled: true })
    await waitFor(() => expect(screen.getByLabelText(/Collect, score and analyze/)).toBeChecked())
    fireEvent.click(screen.getByLabelText(/Re-analyze everything/))
    fireEvent.click(screen.getByRole('button', { name: 'Start run' }))
    await waitFor(() => expect(postedBody(fetchMock)).toEqual({ project_id: 1, mode: 'full', scope: 'all' }))
  })

  it('does not send a scope that analysis will not use for collect only', async () => {
    const fetchMock = setup({ collectionEnabled: true })
    await waitFor(() => expect(screen.getByLabelText(/Collect, score and analyze/)).toBeChecked())
    fireEvent.click(screen.getByLabelText(/Re-analyze everything/))
    fireEvent.click(screen.getByLabelText(/Collect only/))
    expect(screen.getByLabelText(/Re-analyze everything/)).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Start run' }))
    await waitFor(() => expect(postedBody(fetchMock)).toEqual({ project_id: 1, mode: 'collect', scope: 'pending' }))
  })
})
