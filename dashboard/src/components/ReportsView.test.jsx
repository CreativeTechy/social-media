import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import ReportsView from './ReportsView.jsx'
import i18n from '../i18n/index.js'
import { downloadReportSummaryExport, getReportSummaryExport, startReportSummaryExport } from '../api/projectsApi.js'
import { captureMapSnapshots } from '../lib/mapSnapshots.js'

// The last props StatsOverview was rendered with, so a test can play the
// part of its AI Predictions section reporting the version on screen.
const stats = vi.hoisted(() => ({ props: null }))
vi.mock('./StatsOverview', () => ({
  default: (props) => { stats.props = props; return <div data-testid="stats-overview" /> },
}))
vi.mock('./CompetitorPulseCard.jsx', () => ({ default: () => <div data-testid="competitor-pulse-card" /> }))
vi.mock('../lib/mapSnapshots.js', () => ({ captureMapSnapshots: vi.fn() }))
vi.mock('../api/projectsApi.js', () => ({
  startReportSummaryExport: vi.fn(),
  getReportSummaryExport: vi.fn(),
  downloadReportSummaryExport: vi.fn(),
}))

// An export job the backend has already finished by the first response.
const PROGRESS_NAME = 'Preparing your PDF summary'
const DONE_JOB = { export_id: 'exp-1', status: 'done', stage: 'done', done: null, total: null, filename: 'acme.pdf' }

const PROJECT = { id: 1, name: 'Acme Study', status: 'active' }

function baseProps(overrides = {}) {
  return {
    projects: [PROJECT],
    isLoadingProjects: false,
    selectedProject: PROJECT,
    selectedProjectId: 1,
    onSelectedProjectIdChange: vi.fn(),
    intelligence: { project_id: 1, total: 10, positive: 6, negative: 2, neutral: 2, mixed: 0 },
    isLoadingIntelligence: false,
    intelligenceError: null,
    lastIntelligenceSyncAt: null,
    reportPeriod: '30d',
    onReportPeriodChange: vi.fn(),
    reportRunId: null,
    onReportRunIdChange: vi.fn(),
    projectRuns: [],
    onRefresh: vi.fn(),
    ...overrides,
  }
}

describe('ReportsView', () => {
  it('shows the selected project name and article count', () => {
    render(<ReportsView {...baseProps()} />)
    expect(screen.getByRole('heading', { name: 'Acme Study' })).toBeInTheDocument()
    expect(screen.getByText('10')).toBeInTheDocument()
  })

  it('shows a sync-failed status when intelligenceError is set', () => {
    render(<ReportsView {...baseProps({ intelligenceError: 'network down' })} />)
    expect(screen.getByText('Sync failed')).toBeInTheDocument()
    expect(screen.getByText('network down')).toBeInTheDocument()
  })

  it('shows a syncing status while loading', () => {
    render(<ReportsView {...baseProps({ isLoadingIntelligence: true })} />)
    expect(screen.getByText('Syncing')).toBeInTheDocument()
  })

  it('treats intelligence for a different project as still loading', () => {
    render(<ReportsView {...baseProps({ intelligence: { project_id: 2, total: 10, positive: 10 } })} />)
    expect(screen.queryByText('10')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Export Summary/i })).toBeDisabled()
  })

  it('does not count placeholder articles when nothing has been analyzed yet', () => {
    const intelligence = {
      project_id: 1, total: 4, neutral: 4,
      coverage: { documents: 1, documents_in_progress: 0, articles: 4, analyzed: 0, pending: 4, failed: 0, active_run: null },
    }
    render(<ReportsView {...baseProps({ intelligence })} />)
    expect(screen.queryByText('4')).not.toBeInTheDocument()
    expect(screen.getByText('0')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Export Summary/i })).toBeDisabled()
  })

  it('calls onReportPeriodChange when a period tab is clicked', () => {
    const onReportPeriodChange = vi.fn()
    render(<ReportsView {...baseProps({ onReportPeriodChange })} />)
    fireEvent.click(screen.getByRole('tab', { name: 'Last 7 days' }))
    expect(onReportPeriodChange).toHaveBeenCalledWith('7d')
  })

  it('renders the competitor pulse card only for a competitor-mode project', () => {
    const { rerender } = render(<ReportsView {...baseProps()} />)
    expect(screen.queryByTestId('competitor-pulse-card')).not.toBeInTheDocument()

    rerender(<ReportsView {...baseProps({ selectedProject: { ...PROJECT, mode: 'competitor' } })} />)
    expect(screen.getByTestId('competitor-pulse-card')).toBeInTheDocument()
  })

  it('switches to the analysis-run tab strip when runs are available and selected', () => {
    const runs = [{ id: 'run-1', sequence_number: 1, finished_at: '2026-01-01T00:00:00Z' }]
    render(<ReportsView {...baseProps({ projectRuns: runs, reportRunId: 'run-1' })} />)
    expect(screen.getByRole('tab', { name: 'Analysis run' })).toBeInTheDocument()
    // Appears twice by design: the run tab strip and the prominent scope-bar range label.
    expect(screen.getAllByText(/Pipeline #1:/).length).toBeGreaterThan(0)
  })
})

// The Export Summary button now opens a confirmation dialog (project, scope,
// output language, included sections) before the actual download starts -
// these helpers drive that extra step so each test below still exercises the
// same underlying export flow.
function openExportDialog() {
  fireEvent.click(screen.getByRole('button', { name: /Export Summary/i }))
}

function confirmExport(name = /Download PDF/i) {
  fireEvent.click(screen.getByRole('button', { name }))
}

describe('ReportsView - Export Summary', () => {
  let createObjectURL
  let revokeObjectURL

  beforeEach(() => {
    startReportSummaryExport.mockReset()
    getReportSummaryExport.mockReset()
    downloadReportSummaryExport.mockReset()
    captureMapSnapshots.mockReset()
    captureMapSnapshots.mockResolvedValue({})
    downloadReportSummaryExport.mockResolvedValue(new Blob(['%PDF-1.7'], { type: 'application/pdf' }))
    createObjectURL = vi.fn(() => 'blob:mock-url')
    revokeObjectURL = vi.fn()
    vi.stubGlobal('URL', { ...URL, createObjectURL, revokeObjectURL })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('shows a preparing state and downloads the PDF on success', async () => {
    let resolveExport
    startReportSummaryExport.mockReturnValue(new Promise((resolve) => { resolveExport = resolve }))
    const fakeBlob = new Blob(['%PDF-1.7'], { type: 'application/pdf' })
    downloadReportSummaryExport.mockResolvedValue(fakeBlob)
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    render(<ReportsView {...baseProps()} />)
    openExportDialog()
    confirmExport()

    expect(await screen.findByText('Preparing...')).toBeInTheDocument()
    await waitFor(() => expect(startReportSummaryExport).toHaveBeenCalledWith(1, { period: '30d', run_id: undefined, locale: 'en', include_articles: true }, { mapImages: {} }))

    resolveExport(DONE_JOB)

    await waitFor(() => expect(screen.getByRole('button', { name: /Export Summary/i })).not.toBeDisabled())
    expect(createObjectURL).toHaveBeenCalledWith(fakeBlob)
    expect(clickSpy).toHaveBeenCalled()
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock-url')
    clickSpy.mockRestore()
  })

  it('passes the selected run id instead of the period when a run is selected', async () => {
    startReportSummaryExport.mockResolvedValue(DONE_JOB)
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    render(<ReportsView {...baseProps({ reportRunId: 'run-42' })} />)
    openExportDialog()
    confirmExport()

    await waitFor(() => expect(startReportSummaryExport).toHaveBeenCalledWith(1, { period: '30d', run_id: 'run-42', locale: 'en', include_articles: true }, { mapImages: {} }))
  })

  it('exports in the language selected in the confirmation dialog', async () => {
    startReportSummaryExport.mockResolvedValue(DONE_JOB)
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    render(<ReportsView {...baseProps()} />)
    openExportDialog()
    fireEvent.click(screen.getByRole('button', { name: 'العربية' }))
    expect(screen.getByRole('button', { name: 'العربية' })).toHaveAttribute('aria-pressed', 'true')
    confirmExport()

    await waitFor(() => expect(startReportSummaryExport).toHaveBeenCalledWith(1, {
      period: '30d', run_id: undefined, locale: 'ar', include_articles: true,
    }, { mapImages: {} }))
  })

  it('includes the article list by default and leaves it out when unchecked', async () => {
    startReportSummaryExport.mockResolvedValue(DONE_JOB)
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    render(<ReportsView {...baseProps()} />)
    openExportDialog()
    const dialog = screen.getByRole('dialog')
    const toggle = within(dialog).getByRole('checkbox', { name: /Include list of articles used/i })
    expect(toggle).toBeChecked()
    expect(within(dialog).getByText('Articles used in this report')).toBeInTheDocument()

    fireEvent.click(toggle)
    expect(within(dialog).queryByText('Articles used in this report')).not.toBeInTheDocument()
    confirmExport()

    await waitFor(() => expect(startReportSummaryExport).toHaveBeenCalledWith(1, {
      period: '30d', run_id: undefined, locale: 'en', include_articles: false,
    }, { mapImages: {} }))
  })

  it('shows an error message when the export fails, without crashing', async () => {
    startReportSummaryExport.mockRejectedValue(Object.assign(new Error('Report generation failed'), { detail: 'Report generation failed' }))

    render(<ReportsView {...baseProps()} />)
    openExportDialog()
    confirmExport()

    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't export the report summary.")
    // The server's own detail still shows next to the translated message.
    expect(screen.getByText('Report generation failed')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Export Summary/i })).not.toBeDisabled()
  })

  it('shows only the translated message when the failure carries no server detail', async () => {
    startReportSummaryExport.mockRejectedValue(new TypeError('Failed to fetch'))

    render(<ReportsView {...baseProps()} />)
    openExportDialog()
    confirmExport()

    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't export the report summary.")
    expect(screen.queryByText(/Failed to fetch/)).not.toBeInTheDocument()
  })

  it('shows which step is running, with a count while translating, then downloads', async () => {
    startReportSummaryExport.mockResolvedValue({
      export_id: 'exp-1', status: 'running', stage: 'translating_article_list', done: 8, total: 20,
    })
    getReportSummaryExport.mockResolvedValue(DONE_JOB)
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    render(<ReportsView {...baseProps()} />)
    openExportDialog()
    fireEvent.click(screen.getByRole('button', { name: 'العربية' }))
    confirmExport()

    const progress = await screen.findByRole('status', { name: PROGRESS_NAME })
    const current = await within(progress).findByText(/Translating the article list into Arabic/)
    expect(current.closest('li')).toHaveAttribute('aria-current', 'step')
    expect(within(progress).getByText('(8 of 20)')).toBeInTheDocument()
    // Earlier steps read as finished, later ones as still to come.
    expect(within(progress).getByText('Preparing the executive summary').closest('li')).toHaveClass('is-done')
    expect(within(progress).getByText('Building the PDF').closest('li')).toHaveClass('is-pending')

    await waitFor(() => expect(downloadReportSummaryExport).toHaveBeenCalledWith(1, 'exp-1'), { timeout: 3000 })
    await waitFor(() => expect(screen.queryByRole('status', { name: PROGRESS_NAME })).not.toBeInTheDocument())
    expect(getReportSummaryExport).toHaveBeenCalledWith(1, 'exp-1')
    expect(clickSpy).toHaveBeenCalled()
    clickSpy.mockRestore()
  })

  it('leaves out translation steps for an English export', async () => {
    startReportSummaryExport.mockReturnValue(new Promise(() => {}))

    render(<ReportsView {...baseProps()} />)
    openExportDialog()
    confirmExport()

    const progress = await screen.findByRole('status', { name: PROGRESS_NAME })
    expect(within(progress).getByText('Collecting the articles in scope')).toBeInTheDocument()
    expect(within(progress).queryByText(/Translating/)).not.toBeInTheDocument()
  })

  it('reports a job that fails part-way as an export error', async () => {
    startReportSummaryExport.mockResolvedValue({ export_id: 'exp-1', status: 'running', stage: 'rendering' })
    getReportSummaryExport.mockResolvedValue({ export_id: 'exp-1', status: 'failed', error: 'Failed to generate the report PDF.' })

    render(<ReportsView {...baseProps()} />)
    openExportDialog()
    confirmExport()

    expect(await screen.findByRole('alert', {}, { timeout: 3000 })).toHaveTextContent('Failed to generate the report PDF.')
    expect(downloadReportSummaryExport).not.toHaveBeenCalled()
    expect(screen.queryByRole('status', { name: PROGRESS_NAME })).not.toBeInTheDocument()
  })

  it('draws the map pictures for the same scope and language and sends them with the export', async () => {
    captureMapSnapshots.mockResolvedValue({ YE: 'iVBORw0KGgo=' })
    startReportSummaryExport.mockResolvedValue(DONE_JOB)
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    render(<ReportsView {...baseProps({ reportRunId: 'run-42' })} />)
    openExportDialog()
    fireEvent.click(screen.getByRole('button', { name: 'العربية' }))
    confirmExport()

    await waitFor(() => expect(startReportSummaryExport).toHaveBeenCalledWith(
      1, { period: '30d', run_id: 'run-42', locale: 'ar', include_articles: true }, { mapImages: { YE: 'iVBORw0KGgo=' } },
    ))
    expect(captureMapSnapshots).toHaveBeenCalledWith(1, { period: '30d', run_id: 'run-42' }, { locale: 'ar', detailed: false })
  })

  it('asks for a map per area when detailed maps are ticked', async () => {
    startReportSummaryExport.mockResolvedValue(DONE_JOB)
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    render(<ReportsView {...baseProps()} />)
    openExportDialog()
    const toggle = within(screen.getByRole('dialog')).getByRole('checkbox', { name: /Detailed maps for each area/i })
    expect(toggle).not.toBeChecked()
    fireEvent.click(toggle)
    confirmExport()

    await waitFor(() => expect(startReportSummaryExport).toHaveBeenCalledWith(1, {
      period: '30d', run_id: undefined, locale: 'en', include_articles: true, detailed_maps: true,
    }, { mapImages: {} }))
    expect(captureMapSnapshots).toHaveBeenCalledWith(1, { period: '30d', run_id: undefined }, { locale: 'en', detailed: true })
  })

  it('still exports when the map pictures cannot be drawn', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    captureMapSnapshots.mockRejectedValue(new Error('WebGL unavailable'))
    startReportSummaryExport.mockResolvedValue(DONE_JOB)
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    render(<ReportsView {...baseProps()} />)
    openExportDialog()
    confirmExport()

    await waitFor(() => expect(downloadReportSummaryExport).toHaveBeenCalledWith(1, 'exp-1'))
    expect(startReportSummaryExport.mock.calls[0][2]).toEqual({ mapImages: {} })
  })

  it('disables the export button when there are no analyzed articles in scope', () => {
    render(<ReportsView {...baseProps({ intelligence: { project_id: 1, total: 0 } })} />)
    expect(screen.getByRole('button', { name: /Export Summary/i })).toBeDisabled()
  })

  it('shows the project, scope, and included sections before exporting', () => {
    render(<ReportsView {...baseProps()} />)
    openExportDialog()

    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText('Acme Study')).toBeInTheDocument()
    expect(within(dialog).getByText('Last 30 days')).toBeInTheDocument()
    expect(within(dialog).getByText('Executive summary')).toBeInTheDocument()
    expect(within(dialog).getByText('Sentiment by demographics')).toBeInTheDocument()
  })

  it('prevents a duplicate request while one is already in flight', async () => {
    let resolveExport
    startReportSummaryExport.mockReturnValue(new Promise((resolve) => { resolveExport = resolve }))
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    render(<ReportsView {...baseProps()} />)
    const button = screen.getByRole('button', { name: /Export Summary/i })
    openExportDialog()
    confirmExport()
    // The dialog is gone and the trigger button is now mid-export - further
    // clicks on it must not start a second request.
    fireEvent.click(button)
    fireEvent.click(button)

    resolveExport(DONE_JOB)
    await waitFor(() => expect(button).not.toBeDisabled())
    expect(startReportSummaryExport).toHaveBeenCalledTimes(1)
  })
})

describe('ReportsView - Arabic', () => {
  it('renders the export button, its tooltip and the project status in Arabic', async () => {
    await i18n.changeLanguage('ar')
    render(<ReportsView {...baseProps()} />)

    const exportButton = screen.getByRole('button', { name: /تصدير الملخص/ })
    expect(exportButton).toHaveAttribute('title', 'تنزيل ملخص PDF لهذا التقرير')
    expect(screen.getByRole('option', { name: 'Acme Study (نشط)' })).toBeInTheDocument()
    expect(screen.queryByText(/Export Summary/)).not.toBeInTheDocument()
  })

  it('shows the Arabic export error', async () => {
    await i18n.changeLanguage('ar')
    startReportSummaryExport.mockRejectedValue(new Error('boom'))
    render(<ReportsView {...baseProps()} />)
    fireEvent.click(screen.getByRole('button', { name: /تصدير الملخص/ }))
    fireEvent.click(screen.getByRole('button', { name: /تنزيل PDF/ }))

    expect(await screen.findByRole('alert')).toHaveTextContent('تعذّر تصدير ملخص التقرير.')
  })
})

describe('ReportsView - AI Predictions in the export', () => {
  beforeEach(() => {
    startReportSummaryExport.mockReset()
    startReportSummaryExport.mockResolvedValue(DONE_JOB)
    downloadReportSummaryExport.mockResolvedValue(new Blob(['%PDF-1.7'], { type: 'application/pdf' }))
    captureMapSnapshots.mockResolvedValue({})
    vi.stubGlobal('URL', { ...URL, createObjectURL: vi.fn(() => 'blob:x'), revokeObjectURL: vi.fn() })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('exports exactly the prediction version shown for the current scope', async () => {
    render(<ReportsView {...baseProps()} />)
    act(() => stats.props.onPredictionVersionChange({ scopeKey: '1|period:30d', versionId: 41, stale: true }))
    openExportDialog()
    expect(screen.getByText(/the saved version shown on the page - marked as possibly out of date/)).toBeInTheDocument()
    confirmExport()

    await waitFor(() => expect(startReportSummaryExport).toHaveBeenCalledWith(1, {
      period: '30d', run_id: undefined, locale: 'en', include_articles: true, prediction_version_id: 41,
    }, { mapImages: {} }))
  })

  it('leaves out a version that belongs to a scope no longer selected', async () => {
    const { rerender } = render(<ReportsView {...baseProps()} />)
    act(() => stats.props.onPredictionVersionChange({ scopeKey: '1|period:30d', versionId: 41, stale: false }))
    rerender(<ReportsView {...baseProps({ reportPeriod: '7d' })} />)
    openExportDialog()
    expect(screen.getByText(/the latest saved version for this scope, if there is one/)).toBeInTheDocument()
    confirmExport()

    await waitFor(() => expect(startReportSummaryExport).toHaveBeenCalledWith(1, {
      period: '7d', run_id: undefined, locale: 'en', include_articles: true,
    }, { mapImages: {} }))
  })
})
