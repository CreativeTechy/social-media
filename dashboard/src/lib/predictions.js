// Shared by the Reports page's AI Predictions section (components/AIPredictions.jsx)
// and the Export Summary (components/ReportsView.jsx), which must agree on
// which saved prediction version belongs to the scope on screen.

export const PREDICTION_HORIZONS = [7, 30, 90];
export const DEFAULT_PREDICTION_HORIZON = 30;
// How often a running generation is asked whether it has finished.
export const PREDICTION_POLL_INTERVAL_MS = 2000;

/** The report scope a prediction version belongs to - the project plus
 *  either the analysis run or the period, like the backend's scope_key. */
export function predictionScopeKey(projectId, period, runId) {
  return `${projectId ?? ''}|${runId ? `run:${runId}` : `period:${period}`}`;
}
