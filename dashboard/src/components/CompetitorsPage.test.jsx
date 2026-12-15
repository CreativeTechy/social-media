import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

import i18n from '../i18n/index.js'
import CompetitorsPage from './CompetitorsPage.jsx'
import {
  addAccount, deleteAccount, deleteCompetitor, getStudy, listCompetitors, pollDiscoveryRun, setAccountValidation,
  startDiscovery, updateAccount, updateCompetitor,
} from '../api/competitorApi.js'

const auth = vi.hoisted(() => ({ canManage: true }))
vi.mock('../auth/useAuth.js', () => ({
  useAuth: () => ({ hasPermission: (key) => auth.canManage || key === 'competitors.view' }),
}))
vi.mock('../api/competitorApi.js', async (importOriginal) => ({
  ...(await importOriginal()),
  getStudy: vi.fn(async () => ({ study: { id: 5, name: 'Beirut coffee' } })),
  listCompetitors: vi.fn(),
  listAccounts: vi.fn(async () => ({ accounts: [] })),
  startDiscovery: vi.fn(),
  pollDiscoveryRun: vi.fn(),
  updateCompetitor: vi.fn(),
  deleteCompetitor: vi.fn(),
  updateAccount: vi.fn(),
  deleteAccount: vi.fn(),
  addAccount: vi.fn(),
  setAccountValidation: vi.fn(),
}))

const NAMES = { ar: 'كوستا كوفي', en: 'Costa Coffee' }

function renderPage(entry = '/competitors/5/manage') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="/competitors/:studyId/manage" element={<CompetitorsPage />} />
      </Routes>
    </MemoryRouter>,
  )
}

const lastCall = () => listCompetitors.mock.calls.at(-1)

describe('CompetitorsPage name language switch', () => {
  beforeEach(async () => {
    await i18n.changeLanguage('en')
    listCompetitors.mockReset()
    listCompetitors.mockImplementation(async (_id, { locale } = {}) => ({
      competitors: [{ id: 1, name: 'Costa Coffee', display_name: NAMES[locale], size_tier: 'enterprise', status: 'tracked' }],
    }))
  })

  afterEach(async () => {
    await i18n.changeLanguage('en')
  })

  it('follows the interface language until the card is switched', async () => {
    renderPage()
    expect(await screen.findByText('Costa Coffee')).toBeInTheDocument()
    expect(lastCall()).toEqual(['5', { locale: 'en', force: false, includeAccounts: true }])

    await act(() => i18n.changeLanguage('ar'))
    expect(await screen.findByText(NAMES.ar)).toBeInTheDocument()
    expect(lastCall()).toEqual(['5', { locale: 'ar', force: false, includeAccounts: true }])
  })

  it('translates only the names on a card pick, forced, and keeps that pick across interface changes', async () => {
    renderPage()
    expect(await screen.findByText('Costa Coffee')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'العربية' }))
    expect(await screen.findByText(NAMES.ar)).toBeInTheDocument()
    expect(lastCall()).toEqual(['5', { locale: 'ar', force: true, includeAccounts: true }])
    // The rest of the page stays in the interface language.
    expect(i18n.language).toBe('en')
    expect(screen.getByRole('button', { name: 'العربية' })).toHaveAttribute('aria-pressed', 'true')

    const callsBefore = listCompetitors.mock.calls.length
    await act(() => i18n.changeLanguage('ar'))
    await act(() => i18n.changeLanguage('en'))
    await waitFor(() => expect(screen.getByText(NAMES.ar)).toBeInTheDocument())
    expect(listCompetitors.mock.calls.length).toBe(callsBefore)
  })
})

describe('CompetitorsPage AI discovery', () => {
  beforeEach(async () => {
    await i18n.changeLanguage('en')
    listCompetitors.mockReset()
    listCompetitors.mockResolvedValue({ competitors: [] })
    startDiscovery.mockReset()
    pollDiscoveryRun.mockReset()
  })

  it('replaces Run analysis and is disabled while online collection is off', async () => {
    getStudy.mockResolvedValueOnce({ study: { id: 5, name: 'Beirut coffee' }, profile: { name: 'Acme' },
      online: { collection_enabled: false } })
    renderPage()
    const button = await screen.findByRole('button', { name: /Discover competitors with AI/ })
    expect(button).toBeDisabled()
    expect(screen.queryByRole('button', { name: /Run analysis/i })).not.toBeInTheDocument()
    expect(screen.getByRole('note')).toHaveTextContent('Online collection is off.')
  })

  it('runs discovery, reloads the roster and reports what it found', async () => {
    getStudy.mockResolvedValueOnce({ study: { id: 5, name: 'Beirut coffee' }, profile: { name: 'Acme' },
      online: { collection_enabled: true } })
    startDiscovery.mockResolvedValue({ run_id: 'r1' })
    pollDiscoveryRun.mockResolvedValue({ status: 'success', discovered: 3, rejected: [{ name: 'X' }] })
    renderPage()
    const button = await screen.findByRole('button', { name: /Discover competitors with AI/ })
    expect(button).toBeEnabled()
    const loadsBefore = listCompetitors.mock.calls.length
    fireEvent.click(button)
    expect(await screen.findByText(/Discovered 3 competitors\. 1 suggestion dropped/)).toBeInTheDocument()
    expect(startDiscovery).toHaveBeenCalledWith('5', { with_accounts: false })
    expect(listCompetitors.mock.calls.length).toBeGreaterThan(loadsBefore)
  })
})

const COSTA = {
  id: 1, name: 'Costa Coffee', size_tier: 'enterprise', status: 'tracked', website: 'https://costa.example',
  domain: 'costa.example', country: '', aliases: [], description: '',
  accounts: [
    { id: 9, platform: 'x', handle: 'costa', url: 'https://x.com/costa', validation_status: 'valid' },
    { id: 10, platform: 'facebook', handle: null, url: 'https://facebook.com/costa', validation_status: 'pending' },
  ],
}
const YOUNES = { id: 2, name: 'Cafe Younes', size_tier: 'small', status: 'suggested', accounts: [] }

function card(name) {
  return screen.getByRole('article', { name })
}

describe('CompetitorsPage competitors and their sources', () => {
  beforeEach(async () => {
    await i18n.changeLanguage('en')
    auth.canManage = true
    getStudy.mockResolvedValue({ study: { id: 5, name: 'Beirut coffee' }, online: { collection_enabled: false } })
    listCompetitors.mockReset()
    listCompetitors.mockResolvedValue({ competitors: [COSTA, YOUNES] })
    for (const fn of [updateCompetitor, deleteCompetitor, updateAccount, deleteAccount, addAccount, setAccountValidation]) {
      fn.mockReset()
      fn.mockResolvedValue({})
    }
  })

  it('puts Import and Find with AI at the top and every source inside its competitor', async () => {
    renderPage()
    expect(await screen.findByRole('button', { name: /Import Competitors/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Discover competitors with AI/ })).toBeInTheDocument()
    expect(screen.queryByRole('tab')).not.toBeInTheDocument()

    const costa = card('Costa Coffee')
    expect(within(costa).getByText('https://x.com/costa')).toBeInTheDocument()
    expect(within(costa).getByText('https://facebook.com/costa')).toBeInTheDocument()
    expect(within(costa).getByText('2 sources')).toBeInTheDocument()
    expect(within(card('Cafe Younes')).getByText('No sources yet.')).toBeInTheDocument()
  })

  it('edits a competitor in place, sending only what changed', async () => {
    renderPage()
    await screen.findByText('Costa Coffee')
    fireEvent.click(within(card('Costa Coffee')).getByRole('button', { name: 'Edit Costa Coffee' }))
    const form = screen.getByRole('form', { name: 'Edit competitor' })
    fireEvent.change(within(form).getByLabelText('Name'), { target: { value: 'Costa Coffee Lebanon' } })
    fireEvent.change(within(form).getByLabelText('Other names'), { target: { value: 'Costa, كوستا' } })
    const loadsBefore = listCompetitors.mock.calls.length
    fireEvent.click(within(form).getByRole('button', { name: /Save/ }))

    await waitFor(() => expect(updateCompetitor).toHaveBeenCalledWith(1, {
      name: 'Costa Coffee Lebanon', aliases: ['Costa', 'كوستا'],
    }))
    await waitFor(() => expect(screen.queryByRole('form', { name: 'Edit competitor' })).not.toBeInTheDocument())
    expect(listCompetitors.mock.calls.length).toBeGreaterThan(loadsBefore)
  })

  it('keeps the edit form open with the reason when the edit clashes', async () => {
    updateCompetitor.mockRejectedValue(Object.assign(new Error('conflict'), { status: 409, detail: 'competitor_duplicate' }))
    renderPage()
    await screen.findByText('Costa Coffee')
    fireEvent.click(within(card('Costa Coffee')).getByRole('button', { name: 'Edit Costa Coffee' }))
    const form = screen.getByRole('form', { name: 'Edit competitor' })
    fireEvent.change(within(form).getByLabelText('Website'), { target: { value: 'younes.example' } })
    fireEvent.click(within(form).getByRole('button', { name: /Save/ }))
    expect(await within(form).findByRole('alert')).toHaveTextContent('already has that name or website')
  })

  it('edits a source', async () => {
    renderPage()
    await screen.findByText('Costa Coffee')
    fireEvent.click(screen.getByRole('button', { name: 'Edit @costa' }))
    const input = screen.getByDisplayValue('@costa')
    fireEvent.change(input, { target: { value: '@costa_lb' } })
    fireEvent.click(within(card('Costa Coffee')).getByRole('button', { name: /Save/ }))
    await waitFor(() => expect(updateAccount).toHaveBeenCalledWith(9, { platform: 'x', handle: 'costa_lb' }))
  })

  it('validates a suggested source and adds one by hand', async () => {
    renderPage()
    await screen.findByText('Costa Coffee')
    fireEvent.click(screen.getByRole('button', { name: 'Validate https://facebook.com/costa' }))
    await waitFor(() => expect(setAccountValidation).toHaveBeenCalledWith(10, 'valid'))

    const costa = card('Costa Coffee')
    fireEvent.click(await within(costa).findByRole('button', { name: /Add channel/ }))
    fireEvent.change(within(costa).getByLabelText('Platform'), { target: { value: 'website' } })
    fireEvent.change(within(costa).getByLabelText('Link or handle'), { target: { value: 'costa.example/lb' } })
    fireEvent.click(within(costa).getAllByRole('button', { name: /Add channel/ }).at(-1))
    await waitFor(() => expect(addAccount).toHaveBeenCalledWith(1, {
      platform: 'website', url: 'costa.example/lb', validation_status: 'valid',
    }))
  })

  it('deletes a competitor and a source only after confirming', async () => {
    renderPage()
    await screen.findByText('Costa Coffee')
    fireEvent.click(screen.getByRole('button', { name: 'Delete Cafe Younes' }))
    expect(screen.getByText('Delete competitor "Cafe Younes"?')).toBeInTheDocument()
    expect(deleteCompetitor).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(deleteCompetitor).toHaveBeenCalledWith(2))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: 'Delete @costa' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(deleteAccount).toHaveBeenCalledWith(9))
  })

  it('shows no edit, delete or import controls without manage permission', async () => {
    auth.canManage = false
    renderPage()
    expect(await screen.findByText('https://x.com/costa')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Import Competitors/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Edit/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Delete/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Add channel/ })).not.toBeInTheDocument()
  })
})
