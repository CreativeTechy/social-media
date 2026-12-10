import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Outlet, useLocation } from 'react-router-dom'
import App from './App'
import { useAuth } from './auth/useAuth.js'

// App.jsx statically imports every routed page. Mounting it in a test means
// every one of those imports resolves, so each is stubbed here to a trivial
// placeholder - what matters for these tests is App's own routing/guard/
// data-loading behavior, not what any individual page renders.
vi.mock('./auth/useAuth.js', () => ({ useAuth: vi.fn() }))
vi.mock('./components/AppShell', () => ({
  default: () => <div data-testid="app-shell"><Outlet /></div>,
}))
vi.mock('./components/StatsOverview', () => ({ default: () => null }))
vi.mock('./components/DashboardOverview', () => ({
  default: ({ period, selectedRunId, onPeriodChange, onRunChange }) => (
    <div data-testid="dashboard-overview" data-period={period} data-run-id={selectedRunId || ''}>
      <button type="button" onClick={() => onPeriodChange('all')}>Select all time</button>
      <button type="button" onClick={() => onRunChange('run-42')}>Select run 42</button>
    </div>
  ),
}))
vi.mock('./components/ProjectsPage', () => ({ default: () => null }))
vi.mock('./components/ProjectDetailPage', () => ({ default: () => null }))
vi.mock('./components/TopicDetailPage', () => ({ default: () => null }))
vi.mock('./components/IntelligencePage', () => ({ default: () => null }))
vi.mock('./components/CompetitorStudiesPage', () => ({ default: () => null }))
vi.mock('./components/CompetitorOnboarding', () => ({ default: () => null }))
vi.mock('./components/CompetitorWorkspace', () => ({ default: () => null }))
vi.mock('./components/CompetitorsPage', () => ({ default: () => null }))
vi.mock('./components/CompetitorEditPage', () => ({ default: () => null }))
vi.mock('./components/CompetitorDocuments', () => ({ default: () => null }))
vi.mock('./components/CompetitorReportPage', () => ({ default: () => null }))
vi.mock('./components/CompetitorPulseCard.jsx', () => ({ default: () => null }))
vi.mock('./components/CollectionRunRedirect', () => ({ default: () => null }))
vi.mock('./components/PipelineRunDetailPage', () => ({ default: () => null }))
vi.mock('./components/ArticlesPage', () => ({ default: () => null }))
vi.mock('./components/AnalysisPage', () => ({ default: () => null }))
vi.mock('./components/LoginPage', () => ({ default: () => <div data-testid="login-page" /> }))
vi.mock('./components/UsersPage', () => ({ default: () => <div data-testid="users-page" /> }))
vi.mock('./components/RolesListPage', () => ({ default: () => null }))
vi.mock('./components/RoleCreatePage', () => ({ default: () => null }))
vi.mock('./components/RoleEditPage', () => ({ default: () => null }))
vi.mock('./components/ProjectLinkageListPage', () => ({ default: () => null }))
vi.mock('./components/ProjectLinkageDetailPage', () => ({ default: () => null }))
vi.mock('./components/ProjectLinkageEditPage', () => ({ default: () => null }))

function LocationProbe() {
  const location = useLocation()
  return <output aria-label="Current location">{`${location.pathname}${location.search}`}</output>
}

function renderAppAt(path) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
      <LocationProbe />
    </MemoryRouter>
  )
}

function emptyJsonResponse(body = {}) {
  return { ok: true, json: async () => body }
}

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(emptyJsonResponse({ projects: [], users: [], runs: [] }))))
})

describe('App routing', () => {
  it('redirects to /login while unauthenticated', async () => {
    useAuth.mockReturnValue({ user: null, loading: false, hasPermission: () => false })
    renderAppAt('/dashboard')
    await waitFor(() => expect(screen.getByTestId('login-page')).toBeInTheDocument())
  })

  it('renders the authenticated shell and dashboard at /dashboard', async () => {
    useAuth.mockReturnValue({ user: { id: 1, permissions: [] }, loading: false, hasPermission: () => true })
    renderAppAt('/dashboard')
    await waitFor(() => expect(screen.getByTestId('dashboard-overview')).toBeInTheDocument())
    expect(screen.getByTestId('app-shell')).toBeInTheDocument()
  })

  it('hydrates dashboard scope from a bookmarked URL and writes selection changes back to it', async () => {
    useAuth.mockReturnValue({ user: { id: 1, permissions: [] }, loading: false, hasPermission: () => true })
    renderAppAt('/dashboard?period=7d')

    const dashboard = await screen.findByTestId('dashboard-overview')
    expect(dashboard).toHaveAttribute('data-period', '7d')
    expect(dashboard).toHaveAttribute('data-run-id', '')

    fireEvent.click(screen.getByRole('button', { name: 'Select run 42' }))
    await waitFor(() => expect(screen.getByLabelText('Current location')).toHaveTextContent('/dashboard?run_id=run-42'))
    expect(dashboard).toHaveAttribute('data-run-id', 'run-42')

    fireEvent.click(screen.getByRole('button', { name: 'Select all time' }))
    await waitFor(() => expect(screen.getByLabelText('Current location')).toHaveTextContent('/dashboard?period=all'))
    expect(dashboard).toHaveAttribute('data-period', 'all')
    expect(dashboard).toHaveAttribute('data-run-id', '')
  })

  it('clears a bookmarked run scope when auto-selecting the only available project', async () => {
    useAuth.mockReturnValue({ user: { id: 1, permissions: [] }, loading: false, hasPermission: () => true })
    fetch.mockImplementation((url) => {
      if (String(url).startsWith('/api/projects')) {
        return Promise.resolve(emptyJsonResponse({ projects: [{ id: 1, name: 'Acme Study', status: 'active' }] }))
      }
      return Promise.resolve(emptyJsonResponse({}))
    })
    // No project selected yet (fresh localStorage), but the URL carries a run
    // scope that belongs to some other, already-forgotten project - the auto-
    // pick-a-default-project path must not carry that stale run_id forward.
    renderAppAt('/dashboard?run_id=stale-run')

    await waitFor(() => expect(screen.getByTestId('dashboard-overview')).toBeInTheDocument())
    await waitFor(() => expect(screen.getByLabelText('Current location')).not.toHaveTextContent('run_id=stale-run'))
    expect(screen.getByTestId('dashboard-overview')).toHaveAttribute('data-run-id', '')
  })

  it("adopts a page's project_id as the selected project, so the next sidebar page keeps it", async () => {
    useAuth.mockReturnValue({ user: { id: 1, permissions: [] }, loading: false, hasPermission: () => true })
    window.localStorage.setItem('strata.selectedProjectId', '1')
    fetch.mockImplementation((url) => {
      if (String(url).startsWith('/api/projects')) {
        return Promise.resolve(emptyJsonResponse({ projects: [
          { id: 1, name: 'First', status: 'active' }, { id: 2, name: 'Second', status: 'active' },
        ] }))
      }
      return Promise.resolve(emptyJsonResponse({}))
    })
    renderAppAt('/articles?project_id=2')

    await waitFor(() => expect(window.localStorage.getItem('strata.selectedProjectId')).toBe('2'))
    window.localStorage.removeItem('strata.selectedProjectId')
  })

  it("adopts the Newspaper page's project_id as the selected project", async () => {
    useAuth.mockReturnValue({ user: { id: 1, permissions: [] }, loading: false, hasPermission: () => true })
    window.localStorage.setItem('strata.selectedProjectId', '1')
    fetch.mockImplementation((url) => {
      if (String(url).startsWith('/api/projects')) {
        return Promise.resolve(emptyJsonResponse({ projects: [
          { id: 1, name: 'First', status: 'active' }, { id: 2, name: 'Second', status: 'active' },
        ] }))
      }
      return Promise.resolve(emptyJsonResponse({}))
    })
    renderAppAt('/newspaper?project_id=2')

    await waitFor(() => expect(window.localStorage.getItem('strata.selectedProjectId')).toBe('2'))
    window.localStorage.removeItem('strata.selectedProjectId')
  })

  it('ignores a project_id that names no known project', async () => {
    useAuth.mockReturnValue({ user: { id: 1, permissions: [] }, loading: false, hasPermission: () => true })
    window.localStorage.setItem('strata.selectedProjectId', '1')
    fetch.mockImplementation((url) => {
      if (String(url).startsWith('/api/projects')) {
        return Promise.resolve(emptyJsonResponse({ projects: [{ id: 1, name: 'First', status: 'active' }] }))
      }
      return Promise.resolve(emptyJsonResponse({}))
    })
    renderAppAt('/articles?project_id=99')

    await waitFor(() => expect(fetch).toHaveBeenCalledWith(expect.stringMatching(/^\/api\/projects/), expect.anything()))
    expect(window.localStorage.getItem('strata.selectedProjectId')).toBe('1')
    window.localStorage.removeItem('strata.selectedProjectId')
  })

  it('clears a stale run scope when the currently selected project disappears from the list', async () => {
    useAuth.mockReturnValue({ user: { id: 1, permissions: [] }, loading: false, hasPermission: () => true })
    window.localStorage.setItem('strata.selectedProjectId', '1')
    fetch.mockImplementation((url) => {
      // Project 1 (the one selected via localStorage) is gone - e.g. deleted -
      // only project 2 remains.
      if (String(url).startsWith('/api/projects')) {
        return Promise.resolve(emptyJsonResponse({ projects: [{ id: 2, name: 'Other Study', status: 'active' }] }))
      }
      return Promise.resolve(emptyJsonResponse({}))
    })
    renderAppAt('/dashboard?run_id=run-belonging-to-project-1')

    await waitFor(() => expect(screen.getByTestId('dashboard-overview')).toBeInTheDocument())
    await waitFor(() => expect(screen.getByLabelText('Current location')).not.toHaveTextContent('run_id=run-belonging-to-project-1'))
    expect(screen.getByTestId('dashboard-overview')).toHaveAttribute('data-run-id', '')

    window.localStorage.removeItem('strata.selectedProjectId')
  })

  it('renders the reports view with a project scope selector and sync status at /reports', async () => {
    useAuth.mockReturnValue({ user: { id: 1, permissions: [] }, loading: false, hasPermission: () => true })
    fetch.mockImplementation((url) => {
      if (String(url).startsWith('/api/projects')) {
        return Promise.resolve(emptyJsonResponse({ projects: [{ id: 1, name: 'Acme Study', status: 'active' }] }))
      }
      return Promise.resolve(emptyJsonResponse({}))
    })
    renderAppAt('/reports')
    await waitFor(() => expect(screen.getByLabelText('Project scope for this report')).toBeInTheDocument())
    expect(screen.getByText('Up to date')).toBeInTheDocument()
  })

  it('shows "Access denied" instead of the page when the user lacks the required permission', async () => {
    useAuth.mockReturnValue({ user: { id: 1, permissions: [] }, loading: false, hasPermission: () => false })
    renderAppAt('/admin/users')
    await waitFor(() => expect(screen.getByText('Access denied')).toBeInTheDocument())
    expect(screen.queryByTestId('users-page')).not.toBeInTheDocument()
  })

  it('renders the gated page when the user has the required permission', async () => {
    useAuth.mockReturnValue({ user: { id: 1, permissions: ['users.view'] }, loading: false, hasPermission: () => true })
    renderAppAt('/admin/users')
    await waitFor(() => expect(screen.getByTestId('users-page')).toBeInTheDocument())
  })
})
