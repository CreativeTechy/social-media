import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

vi.mock('../api/competitorApi.js', async (importOriginal) => ({
  ...(await importOriginal()),
  createStudy: vi.fn(async () => ({ study: { id: 7 } })),
  getStudy: vi.fn(),
  buildProfile: vi.fn(),
  scrapeProfile: vi.fn(),
  listCompetitors: vi.fn(async () => ({ competitors: [] })),
  listStudies: vi.fn(async () => ({ studies: [] })),
}))
vi.mock('./CompetitorDocuments.jsx', () => ({ DocumentsPanel: () => null }))

import * as api from '../api/competitorApi.js'
import CompetitorOnboarding from './CompetitorOnboarding.jsx'

const profile = { name: 'Acme', industry: 'Retail', offerings: [], audience: [], differentiators: [] }

function start() {
  render(<MemoryRouter><CompetitorOnboarding /></MemoryRouter>)
  fireEvent.change(screen.getByPlaceholderText('Northwind Analytics'), { target: { value: 'Acme' } })
}

beforeEach(() => vi.clearAllMocks())

describe('CompetitorOnboarding', () => {
  it('lists the scraper app\'s six steps, then the documents step', () => {
    render(<MemoryRouter><CompetitorOnboarding /></MemoryRouter>)
    expect(screen.getAllByRole('listitem')).toHaveLength(7)
  })

  it('reads the website through the scrape route when collection is on', async () => {
    api.getStudy.mockResolvedValue({ online: { collection_enabled: true } })
    api.scrapeProfile.mockResolvedValue({
      profile, ai_derived: true, scrape: { status: 'success', pages: [{ url: 'https://acme.com' }], chars: 900 },
    })
    start()
    fireEvent.change(screen.getByPlaceholderText('northwind.com'), { target: { value: 'acme.com' } })
    fireEvent.click(screen.getByRole('button', { name: /Read my site with AI/i }))
    await waitFor(() => expect(api.scrapeProfile).toHaveBeenCalled())
    expect(api.buildProfile).not.toHaveBeenCalled()
  })

  it('never fetches the website with collection off - it derives from what was typed', async () => {
    api.getStudy.mockResolvedValue({ online: { collection_enabled: false } })
    api.buildProfile.mockResolvedValue({ profile, ai_derived: true })
    start()
    fireEvent.change(screen.getByPlaceholderText('northwind.com'), { target: { value: 'acme.com' } })
    fireEvent.click(screen.getByRole('button', { name: /Read my site with AI/i }))
    await waitFor(() => expect(api.buildProfile).toHaveBeenCalled())
    expect(api.scrapeProfile).not.toHaveBeenCalled()
    expect(await screen.findByText(/Online collection is off/i)).toBeInTheDocument()
  })
})
