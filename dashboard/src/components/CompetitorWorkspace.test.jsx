import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

import i18n from '../i18n/index.js'
import CompetitorWorkspace from './CompetitorWorkspace.jsx'
import CompetitorReportsPage from './CompetitorReportsPage.jsx'

const auth = vi.hoisted(() => ({ permissions: new Set(['competitors.view', 'competitors.manage', 'competitors.analyze']) }))

vi.mock('../auth/useAuth.js', () => ({ useAuth: () => ({ hasPermission: (key) => auth.permissions.has(key) }) }))
vi.mock('../useRunAnalysis.js', () => ({ useRunAnalysis: () => ({ analysisRuns: [] }) }))
vi.mock('./CompetitorRunAnalysis.jsx', () => ({
  RunAnalysisButton: () => null,
  RunAnalysisChoiceModal: () => null,
  RunAnalysisLog: () => null,
}))
vi.mock('../api/competitorApi.js', async (importOriginal) => ({
  ...(await importOriginal()),
  getStudy: vi.fn(async () => ({
    study: { id: 5, name: 'Beirut coffee', last_run_at: null },
    profile: { name: 'Acme', target_countries: ['LB'] },
    cultural_analysis: null,
  })),
  listCompetitors: vi.fn(async () => ({
    competitors: [
      {
        id: 1, name: 'Costa Coffee', status: 'tracked', pending_account_count: 0, finding_count: 2,
        accounts: [
          { id: 9, platform: 'x', handle: 'costa', url: 'https://x.com/costa', validation_status: 'valid' },
          { id: 10, platform: 'website', url: 'https://costa.example', validation_status: 'valid' },
        ],
      },
      {
        id: 2, name: 'Cafe Younes', status: 'suggested', pending_account_count: 1, finding_count: 1,
        accounts: [{ id: 11, platform: 'x', handle: 'younes', url: 'https://x.com/younes', validation_status: 'pending' }],
      },
    ],
  })),
  listFindings: vi.fn(async () => ({
    findings: [{
      id: 3, competitor_name: 'Costa Coffee', impact_level: 'high', headline: 'Costa opens ten stores',
      whats_up: 'Expanding.', impact: 'Pressure on prices.', story_count: 2,
    }],
  })),
}))

function renderPage(entry = '/competitors/5') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="/competitors/:studyId" element={<CompetitorWorkspace />} />
        <Route path="/competitors/:studyId/reports" element={<CompetitorReportsPage />} />
      </Routes>
    </MemoryRouter>,
  )
}

function tile(label) {
  return screen.getByText(label, { selector: 'div' }).parentElement
}

describe('CompetitorWorkspace', () => {
  beforeEach(async () => {
    await i18n.changeLanguage('en')
    auth.permissions = new Set(['competitors.view', 'competitors.manage', 'competitors.analyze'])
  })

  it('links to the study pages above the KPIs', async () => {
    renderPage()
    const nav = await screen.findByRole('navigation', { name: 'Study pages' })
    const links = within(nav).getAllByRole('link')
    expect(links.map((link) => [link.textContent.trim(), link.getAttribute('href')])).toEqual([
      ['Reports', '/competitors/5/reports'],
      ['Competitors', '/competitors/5/manage'],
      ['Documents', '/competitors/5/documents'],
      ['Edit', '/competitors/5/edit'],
    ])
    // The nav comes before the KPI tiles.
    const kpi = screen.getByText('Tracked', { selector: 'div' })
    expect(nav.compareDocumentPosition(kpi) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('hides Documents and Edit from someone who cannot manage the study', async () => {
    auth.permissions = new Set(['competitors.view'])
    renderPage()
    const nav = await screen.findByRole('navigation', { name: 'Study pages' })
    expect(within(nav).getAllByRole('link').map((link) => link.textContent.trim())).toEqual(['Reports', 'Competitors'])
  })

  it('shows tracked, sources, reports and last run, then cultural fit, then the distribution', async () => {
    renderPage()
    await screen.findByRole('navigation', { name: 'Study pages' })
    expect(tile('Tracked')).toHaveTextContent('1')
    expect(tile('Sources')).toHaveTextContent('3')
    expect(tile('Reports')).toHaveTextContent('3')
    expect(tile('Last run')).toHaveTextContent('Never')

    const cultural = screen.getByRole('heading', { name: /Cultural fit/i })
    const distribution = screen.getByRole('heading', { name: /distribution/i })
    expect(cultural.compareDocumentPosition(distribution) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // No report cards and no per-source list on the main page.
    expect(screen.queryByText('Costa opens ten stores')).not.toBeInTheDocument()
    expect(screen.queryByText('https://x.com/costa')).not.toBeInTheDocument()
  })

  it('sends an old ?tab=reports link to the reports page', async () => {
    renderPage('/competitors/5?tab=reports')
    expect(await screen.findByText('Costa opens ten stores')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Back to study/ })).toHaveAttribute('href', '/competitors/5')
  })
})

describe('CompetitorReportsPage', () => {
  beforeEach(async () => {
    await i18n.changeLanguage('en')
  })

  it('lists the reports', async () => {
    renderPage('/competitors/5/reports')
    expect(await screen.findByText('Costa opens ten stores')).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Beirut coffee — Reports')
  })
})
