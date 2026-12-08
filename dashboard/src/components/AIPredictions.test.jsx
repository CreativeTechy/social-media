import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import AIPredictions from './AIPredictions.jsx';
import i18n from '../i18n/index.js';
import {
  getReportPredictionGeneration,
  getReportPredictions,
  startReportPredictions,
  translateReportPredictions,
} from '../api/projectsApi.js';

vi.mock('../api/projectsApi.js', () => ({
  getReportPredictions: vi.fn(),
  startReportPredictions: vi.fn(),
  getReportPredictionGeneration: vi.fn(),
  translateReportPredictions: vi.fn(),
}));
vi.mock('../lib/predictions.js', async (importOriginal) => ({
  ...(await importOriginal()),
  PREDICTION_POLL_INTERVAL_MS: 5,
}));

const PREDICTION = {
  statement: 'The transport ministry publishes a decision on the disputed port fees.',
  timeframe_start: '2026-11-01',
  timeframe_end: '2026-11-20',
  reasoning: 'The ministry said it is reviewing complaints.',
  evidence_ids: [2, 4],
  evidence_strength: 'moderate',
  strength_explanation: 'Two independent reports point to an active review.',
  assumptions: ['The review is not postponed.'],
  alternative_outcome: 'The ministry keeps the fees.',
  contradicting_evidence_ids: [3],
  supporting_signals: ['A hearing is scheduled.'],
  weakening_signals: ['Fees are collected without comment.'],
};

function version(overrides = {}) {
  return {
    id: 41,
    scope_key: 'period:30d',
    horizon_days: 30,
    outcome: 'predictions',
    generated_at: '2026-10-28T12:00:00Z',
    forecast_anchor: '2026-10-28',
    forecast_start: '2026-10-29',
    forecast_end: '2026-11-27',
    evidence_start: '2026-10-20',
    evidence_cutoff: '2026-10-23',
    is_run_snapshot: false,
    is_historical: false,
    coverage: { supplied_groups: 4, supplied_articles: 5, usable_articles: 6, duplicates_collapsed: 1, undated_supplied: 0, old_supplied: 0, selection: { strategy: 'all' } },
    evidence: [
      { id: 2, title: 'Shippers reroute vessels', published: '2026-10-21', group_size: 2 },
      { id: 3, title: 'Fees withdrawn, say shippers', published: '2026-10-22', group_size: 1 },
      { id: 4, title: 'Ministry reviews complaints', published: '2026-10-23', group_size: 1 },
    ],
    predictions: [PREDICTION],
    insufficient_reason: null,
    validation: { rejected_count: 0, adjustments: [] },
    translation: { locale: 'en', status: 'canonical' },
    ...overrides,
  };
}

function view(overrides = {}) {
  return { version: version(), freshness: { stale: false, reasons: [] }, generation: null, last_failure: null, ...overrides };
}

function deferred() {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
}

function renderPredictions(props = {}) {
  const utils = render(
    <MemoryRouter>
      <AIPredictions projectId={1} period="30d" runId={null} {...props} />
    </MemoryRouter>,
  );
  return {
    ...utils,
    rerenderWith: (next) => utils.rerender(
      <MemoryRouter>
        <AIPredictions projectId={1} period="30d" runId={null} {...props} {...next} />
      </MemoryRouter>,
    ),
  };
}

describe('AIPredictions', () => {
  beforeEach(async () => {
    vi.resetAllMocks();
    // An empty or stale view starts a generation on its own; by default that
    // start reports nothing in flight, so tests about other states stay put.
    startReportPredictions.mockResolvedValue({ generation: null, deduplicated: false });
    await i18n.changeLanguage('en');
  });
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('shows the saved version on load without generating anything', async () => {
    getReportPredictions.mockResolvedValue(view());
    renderPredictions();

    expect(await screen.findByText(PREDICTION.statement)).toBeInTheDocument();
    expect(getReportPredictions).toHaveBeenCalledWith(
      1, { period: '30d', run_id: undefined, horizon_days: 30, locale: 'en' }, expect.any(AbortSignal),
    );
    expect(startReportPredictions).not.toHaveBeenCalled();
    expect(screen.getByText('Moderate evidence')).toBeInTheDocument();
    expect(screen.getByText(/not the probability/)).toBeInTheDocument();
    expect(screen.getByText('Oct 29, 2026 - Nov 27, 2026')).toBeInTheDocument();
    expect(screen.getByText('4 evidence items from 5 of 6 usable articles')).toBeInTheDocument();
    const link = screen.getByRole('link', { name: /Shippers reroute vessels/ });
    expect(link).toHaveAttribute('href', '/articles/2');
    expect(screen.getByText(/2 similar reports/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Fees withdrawn/ })).toHaveAttribute('href', '/articles/3');
    expect(screen.getByRole('button', { name: /Regenerate/ })).toBeEnabled();
  });

  it('generates on its own when the scope has no saved version, polling until done', async () => {
    getReportPredictions.mockResolvedValueOnce(view({ version: null, freshness: null }));
    getReportPredictions.mockResolvedValue(view());
    startReportPredictions.mockResolvedValue({ generation: { id: 9, status: 'running', stage: 'queued' }, deduplicated: false });
    getReportPredictionGeneration
      .mockResolvedValueOnce({ id: 9, status: 'running', stage: 'forecasting' })
      .mockResolvedValueOnce({ id: 9, status: 'success', stage: 'done' });
    renderPredictions({ period: '7d' });

    expect(await screen.findByText(PREDICTION.statement)).toBeInTheDocument();
    expect(startReportPredictions).toHaveBeenCalledTimes(1);
    expect(startReportPredictions).toHaveBeenCalledWith(1, { period: '7d', run_id: undefined, horizon_days: 30, locale: 'en' });
    expect(getReportPredictionGeneration).toHaveBeenCalledWith(1, 9, expect.any(AbortSignal));
    expect(getReportPredictions).toHaveBeenCalledTimes(2);
  });

  it('does not regenerate off a version it just watched finish, even when that version is already stale', async () => {
    // An analysis run still landing articles: the version the generation
    // produced is stale by the time it reloads.
    getReportPredictions.mockResolvedValueOnce(view({ freshness: { stale: true, reasons: ['evidence_changed'] } }));
    getReportPredictions.mockResolvedValue(view({
      version: version({ id: 42 }), freshness: { stale: true, reasons: ['evidence_changed'] },
    }));
    startReportPredictions.mockResolvedValue({ generation: { id: 42, status: 'running', stage: 'queued' }, deduplicated: false });
    getReportPredictionGeneration.mockResolvedValue({ id: 42, status: 'success', stage: 'done' });
    renderPredictions();

    await waitFor(() => expect(getReportPredictions).toHaveBeenCalledTimes(2));
    await screen.findByText(/may be out of date/);
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    expect(startReportPredictions).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: /Regenerate/ }));
    await waitFor(() => expect(startReportPredictions).toHaveBeenCalledTimes(2));
  });

  it('regenerates a current version only on an explicit click', async () => {
    getReportPredictions.mockResolvedValue(view());
    renderPredictions();
    await screen.findByText(PREDICTION.statement);
    expect(startReportPredictions).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /Regenerate/ }));
    await waitFor(() => expect(startReportPredictions).toHaveBeenCalledTimes(1));
  });

  it('resumes polling a generation that was already running when the page opened', async () => {
    getReportPredictions.mockResolvedValueOnce(view({ generation: { id: 5, status: 'running', stage: 'forecasting' } }));
    getReportPredictionGeneration.mockResolvedValue({ id: 5, status: 'success' });
    getReportPredictions.mockResolvedValue(view({ version: version({ id: 42 }) }));
    renderPredictions();

    expect(await screen.findByText(/Asking the model for predictions/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Generating predictions/ })).toBeDisabled();
    await waitFor(() => expect(getReportPredictionGeneration).toHaveBeenCalledWith(1, 5, expect.any(AbortSignal)));
    await waitFor(() => expect(screen.queryByText(/Asking the model/)).not.toBeInTheDocument());
  });

  it('shows the planned steps and the current step\'s count while generating', async () => {
    getReportPredictions.mockResolvedValue(view({
      generation: {
        id: 5, status: 'running', stage: 'digesting', started_at: new Date().toISOString(),
        progress: { steps: ['collecting', 'digesting', 'forecasting', 'reviewing'], done: 3, total: 8, items: 120, themes: 4 },
      },
    }));
    getReportPredictionGeneration.mockReturnValue(new Promise(() => {}));
    renderPredictions();

    const steps = within(await screen.findByRole('list', { name: 'Prediction generation progress' })).getAllByRole('listitem');
    expect(steps.map((step) => step.textContent)).toEqual([
      'Collect (done)', 'Condense (in progress)', '3Forecast (not started)', '4Check (not started)',
    ]);
    expect(steps[1]).toHaveAttribute('aria-current', 'step');
    expect(screen.getByText('3 of 8 batches condensed')).toBeInTheDocument();
    expect(screen.getByText(/120 evidence items in 4 themes/)).toBeInTheDocument();
    expect(screen.getByText(/The previous saved predictions stay visible/)).toBeInTheDocument();
    // The previous version's details are folded away behind "Show details".
    expect(screen.getByText('Show details')).toBeInTheDocument();
  });

  it('never shows a late response for a previous scope', async () => {
    const first = deferred();
    getReportPredictions.mockReturnValueOnce(first.promise);
    getReportPredictions.mockResolvedValueOnce(view({ version: null, freshness: null }));
    const { rerenderWith } = renderPredictions({ period: '30d' });

    rerenderWith({ runId: 'run-2' });
    expect(await screen.findByText(/No predictions have been generated/)).toBeInTheDocument();
    await act(async () => { first.resolve(view()); });
    expect(screen.queryByText(PREDICTION.statement)).not.toBeInTheDocument();
    expect(getReportPredictions).toHaveBeenLastCalledWith(
      1, { period: undefined, run_id: 'run-2', horizon_days: 30, locale: 'en' }, expect.any(AbortSignal),
    );
  });

  it('switching horizon reloads for that horizon and drops the other one', async () => {
    getReportPredictions.mockResolvedValueOnce(view());
    const second = deferred();
    getReportPredictions.mockReturnValueOnce(second.promise);
    renderPredictions();
    await screen.findByText(PREDICTION.statement);

    fireEvent.click(screen.getByRole('button', { name: '90 days' }));
    expect(screen.queryByText(PREDICTION.statement)).not.toBeInTheDocument();
    expect(getReportPredictions).toHaveBeenLastCalledWith(
      1, { period: '30d', run_id: undefined, horizon_days: 90, locale: 'en' }, expect.any(AbortSignal),
    );
    await act(async () => { second.resolve(view({ version: null, freshness: null })); });
    expect(screen.getByText(/No predictions have been generated/)).toBeInTheDocument();
  });

  it('ignores a generation started for a scope the user has since left', async () => {
    getReportPredictions.mockResolvedValue(view({ version: null, freshness: null }));
    const started = deferred();
    startReportPredictions.mockReturnValueOnce(started.promise);
    const { rerenderWith } = renderPredictions();
    await waitFor(() => expect(startReportPredictions).toHaveBeenCalledTimes(1));

    rerenderWith({ period: '7d' });
    await act(async () => { started.resolve({ generation: { id: 9, status: 'running', stage: 'queued' } }); });
    await new Promise((r) => { setTimeout(r, 30); });
    expect(getReportPredictionGeneration).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Generate predictions' })).toBeEnabled();
  });

  it('marks a stale version and a historical run outlook', async () => {
    getReportPredictions.mockResolvedValue(view({
      version: version({ is_run_snapshot: true, is_historical: true, forecast_anchor: '2026-09-01' }),
      freshness: { stale: true, reasons: ['evidence_changed'] },
    }));
    renderPredictions({ runId: 'run-2' });

    expect(await screen.findByText(/may be out of date: the articles or their summaries/)).toBeInTheDocument();
    expect(screen.getByText(/Historical outlook based on the analysis run snapshot of Sep 1, 2026/)).toBeInTheDocument();
    expect(screen.getByText(/leakage-free backtest/)).toBeInTheDocument();
    // A stale version is refreshed on its own, once.
    await waitFor(() => expect(startReportPredictions).toHaveBeenCalledTimes(1));
    expect(startReportPredictions).toHaveBeenCalledWith(1, { period: undefined, run_id: 'run-2', horizon_days: 30, locale: 'en' });
  });

  it('shows an insufficient-evidence result', async () => {
    getReportPredictions.mockResolvedValue(view({
      version: version({ outcome: 'insufficient_evidence', predictions: [], insufficient_reason: 'Only one report covers the topic.' }),
    }));
    renderPredictions();
    expect(await screen.findByText('Not enough evidence for predictions')).toBeInTheDocument();
    expect(screen.getByText('Only one report covers the topic.')).toBeInTheDocument();
  });

  it('keeps the previous version visible when the last attempt failed', async () => {
    getReportPredictions.mockResolvedValue(view({ last_failure: { id: 50, status: 'failed', error: 'The model server is not reachable.' } }));
    renderPredictions();
    expect(await screen.findByText(PREDICTION.statement)).toBeInTheDocument();
    const alert = screen.getByText(/previous saved predictions are still shown/).closest('[role="alert"]');
    expect(within(alert).getByText(/not reachable/)).toBeInTheDocument();
    // A failure newer than the version is never retried automatically.
    expect(startReportPredictions).not.toHaveBeenCalled();
  });

  it('offers a retry when loading fails', async () => {
    getReportPredictions.mockRejectedValueOnce(new Error('network down'));
    getReportPredictions.mockResolvedValueOnce(view());
    renderPredictions();
    fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));
    expect(await screen.findByText(PREDICTION.statement)).toBeInTheDocument();
  });

  it('translates the same saved version for Arabic, keeping references and dates', async () => {
    getReportPredictions.mockResolvedValueOnce(view());
    getReportPredictions.mockResolvedValueOnce(view({ version: version({ translation: { locale: 'ar', status: 'missing' } }) }));
    translateReportPredictions.mockResolvedValue({
      version_id: 41,
      output: { status: 'predictions', insufficient_reason: null, predictions: [{ ...PREDICTION, statement: 'تنشر وزارة النقل قرارًا بشأن رسوم الميناء.' }] },
      translation: { locale: 'ar', status: 'translated' },
    });
    renderPredictions();
    await screen.findByText(PREDICTION.statement);

    fireEvent.click(screen.getByRole('button', { name: 'العربية' }));
    expect(await screen.findByText('تنشر وزارة النقل قرارًا بشأن رسوم الميناء.')).toBeInTheDocument();
    expect(translateReportPredictions).toHaveBeenCalledWith(1, 41, 'ar', expect.any(AbortSignal));
    expect(startReportPredictions).not.toHaveBeenCalled();
    expect(screen.getByRole('link', { name: /Shippers reroute vessels/ })).toHaveAttribute('href', '/articles/2');
    expect(screen.getByText('Oct 29, 2026 - Nov 27, 2026')).toBeInTheDocument();
  });

  it('renders its labels in the Arabic interface and asks for Arabic output by default', async () => {
    // The document's dir="rtl" is the app shell's job (useLocale); this
    // section's layout mirrors through CSS logical properties.
    await i18n.changeLanguage('ar');
    getReportPredictions.mockResolvedValue(view({ version: version({ translation: { locale: 'ar', status: 'translated' } }) }));
    renderPredictions();
    expect(await screen.findByText('توقعات الذكاء الاصطناعي')).toBeInTheDocument();
    expect(screen.getByText('أدلة متوسطة')).toBeInTheDocument();
    expect(screen.getByText(PREDICTION.statement).closest('h4')).toHaveAttribute('dir', 'auto');
    expect(getReportPredictions).toHaveBeenCalledWith(
      1, { period: '30d', run_id: undefined, horizon_days: 30, locale: 'ar' }, expect.any(AbortSignal),
    );
  });

  it('reports the version on screen for the export', async () => {
    const onVersionChange = vi.fn();
    getReportPredictions.mockResolvedValue(view({ freshness: { stale: true, reasons: ['anchor_moved'] } }));
    renderPredictions({ onVersionChange });
    await screen.findByText(PREDICTION.statement);
    expect(onVersionChange).toHaveBeenLastCalledWith({ scopeKey: '1|period:30d', versionId: 41, stale: true });
  });
});
