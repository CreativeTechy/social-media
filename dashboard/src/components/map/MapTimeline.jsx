import { useMemo } from 'react';
import { Pause, Play, SkipBack, SkipForward, Sparkles } from 'lucide-react';
import { formatDate } from '../../lib/i18nFormat.js';
import { PLAYBACK_SPEEDS, WINDOW_OPTIONS } from '../../lib/mapTimeline.js';

const DAY_FORMAT = { month: 'short', day: 'numeric', year: 'numeric' };

function Segmented({ label, value, options, onChange }) {
  return (
    <div className="news-map-timeline-option">
      <span>{label}</span>
      <div className="news-map-segmented" role="group" aria-label={label}>
        {options.map((option) => (
          <button
            key={option.value}
            type="button"
            className={option.value === value ? 'active' : ''}
            aria-pressed={option.value === value}
            onClick={() => onChange(option.value)}
          >
            {option.label}
          </button>
        ))}
      </div>
    </div>
  );
}

/**
 * The news map's time slider, as a footer under the map: placed articles
 * per day as a small bar strip (the current window in the accent color)
 * over a range input to scrub day by day, play/pause, a trailing window, a
 * playback speed and the "new since the day before" highlight. "All dates"
 * (`active` false) shows the whole period; touching the slider or Play
 * switches to one window at a time.
 */
export default function MapTimeline({
  days, counts, day, active, windowStart, windowDays, playing, speed, windowCount, undated,
  showJumps, jumpsSummary, onToggleJumps,
  onDayChange, onPlayToggle, onWindowChange, onSpeedChange, onExit, locale, t, fmt,
}) {
  const max = useMemo(() => Math.max(1, ...days.map((value) => Number(counts?.[value]) || 0)), [days, counts]);
  if (!days.length) return null;
  const index = active ? Math.max(0, days.indexOf(day)) : days.length - 1;
  const step = (delta) => onDayChange(days[Math.min(days.length - 1, Math.max(0, index + delta))]);
  const dayLabel = (value) => formatDate(value, locale, DAY_FORMAT) || value;
  const rangeLabel = active
    ? (windowStart && windowStart !== day ? `${dayLabel(windowStart)} – ${dayLabel(day)}` : dayLabel(day))
    : t('map:timeline.allDates');
  // How far along the track the chosen day is, for the filled part of it.
  const progress = days.length > 1 ? (index / (days.length - 1)) * 100 : 100;

  return (
    <div className={`news-map-timeline${active ? ' is-active' : ''}`} role="group" aria-label={t('map:timeline.label')}>
      <div className="news-map-timeline-head">
        <div className="news-map-timeline-transport">
          {/* Left to right like the track itself, which never mirrors: "previous"
              points at the earlier days in Arabic too. */}
          <div className="news-map-timeline-buttons" dir="ltr">
            <button
              type="button"
              className="news-map-play"
              onClick={onPlayToggle}
              aria-pressed={playing}
              aria-label={playing ? t('map:timeline.pause') : t('map:timeline.play')}
              title={playing ? t('map:timeline.pause') : t('map:timeline.play')}
            >
              {playing ? <Pause size={16} /> : <Play size={16} />}
            </button>
            <button
              type="button"
              className="news-map-step"
              onClick={() => step(-1)}
              disabled={active && index === 0}
              aria-label={t('map:timeline.previousDay')}
              title={t('map:timeline.previousDay')}
            >
              <SkipBack size={14} />
            </button>
            <button
              type="button"
              className="news-map-step"
              onClick={() => step(1)}
              disabled={active && index === days.length - 1}
              aria-label={t('map:timeline.nextDay')}
              title={t('map:timeline.nextDay')}
            >
              <SkipForward size={14} />
            </button>
          </div>
          <div className="news-map-timeline-date" aria-live={playing ? 'off' : 'polite'}>
            <strong>{rangeLabel}</strong>
            <small>
              {active
                ? t('map:timeline.windowArticles', { count: windowCount, formatted: fmt(windowCount) })
                : t('map:timeline.hint')}
              {undated > 0 ? (
                <span title={t('map:timeline.undated', { count: undated, formatted: fmt(undated) })}>
                  {' · '}{t('map:timeline.undatedShort', { count: undated, formatted: fmt(undated) })}
                </span>
              ) : null}
            </small>
          </div>
        </div>

        <div className="news-map-timeline-options">
          {active ? (
            <button type="button" className="news-map-timeline-exit" onClick={onExit}>
              {t('map:timeline.showAll')}
            </button>
          ) : null}
          <Segmented
            label={t('map:timeline.window')}
            value={windowDays}
            onChange={onWindowChange}
            options={WINDOW_OPTIONS.map((value) => ({ value, label: t('map:timeline.windowDays', { count: value, formatted: fmt(value) }) }))}
          />
          <Segmented
            label={t('map:timeline.speed')}
            value={speed}
            onChange={onSpeedChange}
            options={PLAYBACK_SPEEDS.map((value) => ({ value, label: `${fmt(value)}×` }))}
          />
        </div>
      </div>

      <div className="news-map-timeline-track" style={{ '--progress': `${progress}%` }}>
        <div className="news-map-timeline-bars" dir="ltr">
          {days.map((value) => {
            const count = Number(counts?.[value]) || 0;
            const inWindow = active && windowStart && value >= windowStart && value <= day;
            return (
              <span
                key={value}
                aria-hidden="true"
                className={inWindow ? 'in-window' : ''}
                title={`${dayLabel(value)}: ${t('map:timeline.dayArticles', { count, formatted: fmt(count) })}`}
                onClick={() => onDayChange(value)}
              >
                {count ? <i style={{ height: `${Math.max(10, (count / max) * 100)}%` }} /> : null}
              </span>
            );
          })}
        </div>
        <input
          type="range"
          dir="ltr"
          min={0}
          max={days.length - 1}
          step={1}
          value={index}
          onChange={(event) => onDayChange(days[Number(event.target.value)])}
          aria-label={t('map:timeline.slider')}
          aria-valuetext={rangeLabel}
        />
        <div className="news-map-timeline-ends" dir="ltr">
          <small>{dayLabel(days[0])}</small>
          <button
            type="button"
            dir="auto"
            className={`news-map-chip news-map-jumps-toggle${showJumps ? ' active' : ''}`}
            aria-pressed={showJumps}
            onClick={onToggleJumps}
            title={t('map:jumps.toggleHint')}
          >
            <Sparkles size={12} />
            <span>{showJumps ? jumpsSummary : t('map:jumps.toggle')}</span>
          </button>
          <small>{dayLabel(days[days.length - 1])}</small>
        </div>
      </div>
    </div>
  );
}
