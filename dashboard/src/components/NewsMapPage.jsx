import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  AlertTriangle, ArrowLeft, Check, ChevronDown, ChevronRight, Crosshair, Info, Loader2, Map as MapIcon, MapPin, Maximize2,
  Minimize2, MousePointerClick, Search, Square, Undo2, X,
} from 'lucide-react';
import { useAuth } from '../auth/useAuth.js';
import {
  cancelLocationBackfill, getLocationBackfill, getNearbyPlaces, getProjectMap, searchPlaces as searchGazetteer,
  setPlaceOverride, startLocationBackfill, undoPlaceOverride,
} from '../api/mapApi.js';
import { placeEvidencePath } from '../lib/evidenceLinks.js';
import { eventTypeLabel, eventTypesLine, isEventTypeKey, useEventTypes } from '../lib/eventTypes.js';
import { incidentPath } from '../lib/incidents.js';
import { usePageVisibility } from '../lib/pageVisibility.js';
import CertaintyBadge from './articles/CertaintyBadge.jsx';
import { categoryLabel } from '../lib/articleHelpers.jsx';
import { formatDate, formatNumber } from '../lib/i18nFormat.js';
import {
  HEAT_RAMP, SENTIMENT_COLORS, SENTIMENT_KEYS, countryLabel, detectBasemap, groupPlaces, pointsBounds, searchPlaces,
} from '../lib/newsMap.js';
import {
  PLAYBACK_SPEEDS, PLAYBACK_STEP_MS, WINDOW_OPTIONS, addDays, clampDay, dateBucket, selectedInWindow, placeJumps, pointsInWindow, timelineDays,
  windowRange, windowTotal,
} from '../lib/mapTimeline.js';
import NewsMapCanvas from './map/NewsMapCanvas.jsx';
import EventTypeKey from './map/EventTypeKey.jsx';
import MapTimeline from './map/MapTimeline.jsx';
import UnplacedList from './map/UnplacedList.jsx';
import '../styles/IntelligenceDashboard.css';
import '../styles/Articles.css';
import '../styles/NewsMap.css';
import { formatStoredMessage } from '../lib/storedMessage.js';

const PERIODS = ['7d', '30d', 'all'];
const PERIOD_LABEL_KEYS = { '7d': 'dashboard:periods.last7d', '30d': 'dashboard:periods.last30d', all: 'dashboard:periods.allTime' };
const ROLE_OPTIONS = ['event_site', 'all'];
const MODES = ['points', 'heatmap'];
// "all" counts articles placed at a city because the neighborhood they name
// isn't in the gazetteer; "exact" leaves them out (backend map_data.py).
const PRECISIONS = ['all', 'exact'];
// Fallback names spelled out in a tooltip before "and N more".
const APPROXIMATE_NAMES_SHOWN = 3;
const BACKFILL_POLL_MS = 2000;
// The category chips: the news types (backend/analysis/labels.py), plus the
// "nothing more specific" default. A category arriving in the URL that isn't
// here still gets its own chip, so it can be seen and removed.
const CATEGORY_CHIPS = ['event_report', 'analysis', 'opinion', 'official_statement', 'interview', 'social_post', 'general_article'];
// A paused timeline asks the map for its window's own articles (the selected
// place's latest articles and incidents) - after the scrubbing settles.
const WINDOW_DETAIL_DEBOUNCE_MS = 250;
const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;
// How far zoom-to-fit may close in on a country, a city, a searched place.
const FIT_MAX_ZOOM = { country: 8, city: 13, place: 12 };

function Segmented({ label, value, options, onChange }) {
  return (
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
  );
}

function SentimentBar({ sentiment, t }) {
  const total = SENTIMENT_KEYS.reduce((sum, key) => sum + (Number(sentiment?.[key]) || 0), 0);
  if (!total) return null;
  return (
    <div className="news-map-sentiment-bar" aria-label={t('map:selected.sentiment')}>
      {SENTIMENT_KEYS.filter((key) => sentiment?.[key]).map((key) => (
        <i
          key={key}
          style={{ width: `${(sentiment[key] / total) * 100}%`, background: SENTIMENT_COLORS[key] }}
          title={`${t(`articles:sentiment.${key}`, key)}: ${sentiment[key]}`}
        />
      ))}
    </div>
  );
}

function FilterChips({ label, value, options, onChange, clearLabel }) {
  return (
    <div className="news-map-chip-group" role="group" aria-label={label}>
      <span className="news-map-chip-label">{label}</span>
      {options.map((option) => {
        const active = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            className={`news-map-chip${active ? ' active' : ''}`}
            aria-pressed={active}
            title={active ? clearLabel : undefined}
            onClick={() => onChange(active ? '' : option.value)}
          >
            {option.color ? <i style={{ background: option.color }} /> : null}
            {option.label}
            {active ? <X size={12} /> : null}
          </button>
        );
      })}
    </div>
  );
}

const GAZETTEER_SEARCH_DEBOUNCE_MS = 250;
const GAZETTEER_SEARCH_MIN_CHARS = 2;

/**
 * Where the fixed results list goes: right under the search box. Fixed (not
 * absolute) so the sideways-scrolling toolbar can't clip it, which means it
 * has to be placed by hand - left at its static position it sits on top of
 * the box. Follows the box on scroll and resize while open.
 */
function useDropdownPosition(anchorRef, open) {
  const [position, setPosition] = useState(null);
  useEffect(() => {
    if (!open || !anchorRef.current) return undefined;
    const place = () => {
      const element = anchorRef.current;
      if (!element) return;
      const rect = element.getBoundingClientRect();
      const rtl = getComputedStyle(element).direction === 'rtl';
      setPosition({
        top: rect.bottom,
        minWidth: rect.width,
        ...(rtl ? { right: window.innerWidth - rect.right } : { left: rect.left }),
      });
    };
    place();
    window.addEventListener('resize', place);
    // Capture: the toolbar and the page scroll on their own elements.
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [anchorRef, open]);
  return open ? position : null;
}

/**
 * "Hadda" -> fly there: a combobox over the places on the map. While picking
 * where an unplaced mention is (`projectId` set), it also searches the whole
 * gazetteer, since the right place usually has no articles on the map yet.
 */
function PlaceSearch({ points, onPick, t, fmt, locale, projectId = '' }) {
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const anchorRef = useRef(null);
  const mapMatches = useMemo(() => searchPlaces(points, query), [points, query]);
  const listId = 'news-map-search-results';

  const gazetteerQuery = projectId && query.trim().length >= GAZETTEER_SEARCH_MIN_CHARS
    ? JSON.stringify([projectId, query.trim()]) : '';
  const [gazetteer, setGazetteer] = useState({ key: '', places: [], error: false });
  useEffect(() => {
    if (!gazetteerQuery) return undefined;
    const [askProjectId, text] = JSON.parse(gazetteerQuery);
    const controller = new AbortController();
    const timer = setTimeout(() => {
      searchGazetteer(askProjectId, text, controller.signal)
        .then((answer) => {
          if (!controller.signal.aborted) setGazetteer({ key: gazetteerQuery, places: answer.places || [], error: false });
        })
        .catch(() => {
          if (!controller.signal.aborted) setGazetteer({ key: gazetteerQuery, places: [], error: true });
        });
    }, GAZETTEER_SEARCH_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [gazetteerQuery]);
  const gazetteerDone = Boolean(gazetteerQuery) && gazetteer.key === gazetteerQuery;
  const gazetteerLoading = Boolean(gazetteerQuery) && !gazetteerDone;
  const gazetteerMatches = useMemo(() => {
    if (!gazetteerDone) return [];
    const onMap = new Set(mapMatches.map((point) => point.place_key));
    return gazetteer.places
      .filter((place) => !onMap.has(place.place_key)
        && Number.isFinite(Number(place.lat)) && Number.isFinite(Number(place.lon)))
      .map((place) => ({ ...place, label: (locale === 'ar' && place.label_ar) || place.label, fromGazetteer: true }));
  }, [gazetteerDone, gazetteer.places, mapMatches, locale]);
  const matches = useMemo(() => [...mapMatches, ...gazetteerMatches], [mapMatches, gazetteerMatches]);

  const pick = (point) => {
    if (!point) return;
    onPick(point);
    setQuery('');
    setOpen(false);
  };
  const onKeyDown = (event) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setOpen(true);
      setActive((index) => Math.min(index + 1, Math.max(0, matches.length - 1)));
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActive((index) => Math.max(0, index - 1));
    } else if (event.key === 'Enter') {
      event.preventDefault();
      pick(matches[active] || matches[0]);
    } else if (event.key === 'Escape') {
      // Escape with something typed only clears the search: it must not
      // reach the page's own Escape, which would also cancel picking.
      if (query !== '' || open) event.stopPropagation();
      setQuery('');
      setOpen(false);
    }
  };
  const showList = open && query.trim() !== '';
  const position = useDropdownPosition(anchorRef, showList);
  const option = (point, index) => (
    <li
      key={`${point.fromGazetteer ? 'g' : 'm'}:${point.place_key}`}
      id={`${listId}-${index}`}
      role="option"
      aria-selected={index === active}
      className={index === active ? 'active' : ''}
      // mousedown, not click: it lands before the input's blur closes the list.
      onMouseDown={(event) => { event.preventDefault(); pick(point); }}
      onMouseEnter={() => setActive(index)}
    >
      <span dir="auto">{point.label}</span>
      {point.fromGazetteer
        ? (point.level ? <small>{t(`map:correct.levels.${point.level}`, { defaultValue: point.level })}</small> : null)
        : <small>{fmt(point.article_count)}</small>}
    </li>
  );
  let status = '';
  if (gazetteerLoading) status = t('map:toolbar.searchingGazetteer');
  else if (gazetteerDone && gazetteer.error) status = t('map:toolbar.searchGazetteerError');
  else if (!matches.length) status = t(projectId ? 'map:toolbar.searchNoMatchAnywhere' : 'map:toolbar.searchNoMatch');
  return (
    <div className="news-map-search" ref={anchorRef}>
      <Search size={14} aria-hidden="true" />
      <input
        type="search"
        role="combobox"
        aria-label={t('map:toolbar.searchLabel')}
        aria-expanded={showList}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={showList && matches[active] ? `${listId}-${active}` : undefined}
        placeholder={t(projectId ? 'map:toolbar.searchPlaceholderPick' : 'map:toolbar.searchPlaceholder')}
        value={query}
        dir="auto"
        onChange={(event) => { setQuery(event.target.value); setActive(0); setOpen(true); }}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onKeyDown={onKeyDown}
      />
      {showList ? (
        <ul id={listId} role="listbox" className="news-map-search-results" style={position || { visibility: 'hidden' }}>
          {mapMatches.map((point, index) => option(point, index))}
          {gazetteerMatches.length ? (
            <li className="news-map-search-group" role="presentation">{t('map:toolbar.searchGazetteer')}</li>
          ) : null}
          {gazetteerMatches.map((point, index) => option(point, mapMatches.length + index))}
          {status ? <li className="news-map-search-empty" role="presentation">{status}</li> : null}
        </ul>
      ) : null}
    </div>
  );
}

/**
 * "3 articles name Shumaila - not in the gazetteer, so placed at Sanaa": what
 * a point's approximate articles stand for. '' when it has none.
 */
function approximateText(point, t, locale) {
  const total = Number(point?.approximate_count) || 0;
  if (!total) return '';
  const fmt = (value) => formatNumber(value, locale);
  const names = point.approximate_names || [];
  const place = point.name || point.label;
  if (!names.length) return t('map:approximate.unnamed', { count: total, formatted: fmt(total), place });
  const parts = names.slice(0, APPROXIMATE_NAMES_SHOWN).map((entry) => t('map:approximate.names', {
    count: entry.article_count, formatted: fmt(entry.article_count), name: entry.name,
  }));
  const rest = names.length - APPROXIMATE_NAMES_SHOWN;
  if (rest > 0) parts.push(t('map:approximate.more', { count: rest, formatted: fmt(rest) }));
  return t('map:approximate.placedAt', { list: parts.join(locale === 'ar' ? '، ' : ', '), place });
}

function JumpBadge({ jump, fmt, t }) {
  if (!jump) return null;
  const text = jump.kind === 'new' ? t('map:jumps.badgeNew') : t('map:jumps.badgeUp', { formatted: fmt(jump.today - jump.yesterday) });
  return (
    <span className={`news-map-jump-badge is-${jump.kind}`} title={t(`map:jumps.title_${jump.kind}`, { today: fmt(jump.today), yesterday: fmt(jump.yesterday) })}>
      {text}
    </span>
  );
}

function PlaceButton({ point, label, active, hovered, onSelect, onHover, fmt, t, jumps, locale }) {
  const color = SENTIMENT_COLORS[point.dominant_sentiment] || SENTIMENT_COLORS.neutral;
  return (
    <button
      type="button"
      data-place-key={point.place_key}
      title={approximateText(point, t, locale) || undefined}
      className={`news-map-place-button${active ? ' active' : ''}${hovered ? ' is-hovered' : ''}`}
      onClick={() => onSelect(point)}
      onMouseEnter={() => onHover(point.place_key)}
      onMouseLeave={() => onHover(null)}
      onFocus={() => onHover(point.place_key)}
      onBlur={() => onHover(null)}
    >
      <i
        className={point.approximate_count > 0 ? 'has-halo' : undefined}
        style={{ background: point.approximate ? 'transparent' : color, borderColor: color, color }}
      />
      <span dir="auto">{label}</span>
      {point.approximate ? <em>{t('map:places.approximate')}</em> : null}
      <JumpBadge jump={jumps?.get(point.place_key)} fmt={fmt} t={t} />
      <strong>{fmt(point.article_count)}</strong>
    </button>
  );
}

function FitButton({ label, onClick }) {
  return (
    <button type="button" className="news-map-fit" onClick={onClick} aria-label={label} title={label}>
      <Crosshair size={14} />
    </button>
  );
}

// Phones get the stacked layout: map, then the places list, with a selected
// place as a bottom sheet. Matches the breakpoint in NewsMap.css.
const PHONE_QUERY = '(max-width: 700px)';

function useMediaQuery(query) {
  const read = () => (typeof window !== 'undefined' && window.matchMedia ? window.matchMedia(query).matches : false);
  const [matches, setMatches] = useState(read);
  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return undefined;
    const list = window.matchMedia(query);
    const onChange = () => setMatches(list.matches);
    list.addEventListener?.('change', onChange);
    return () => list.removeEventListener?.('change', onChange);
  }, [query]);
  return matches;
}

const LEGEND_OPEN_KEY = 'newsMap.legendOpen';

function readLegendOpen(fallback) {
  try {
    const stored = window.localStorage.getItem(LEGEND_OPEN_KEY);
    if (stored === '1' || stored === '0') return stored === '1';
  } catch {
    // No storage (private window, blocked site data): the default stands.
  }
  return fallback;
}

/** The legend, as a small card in the map's corner - closed until opened, so it
 * doesn't cover the points; the viewer's choice is remembered. */
function Legend({ mode, basemapNote, t, defaultOpen, showJumps, points }) {
  const [open, setOpen] = useState(() => readLegendOpen(defaultOpen));
  const toggle = () => setOpen((value) => {
    try {
      window.localStorage.setItem(LEGEND_OPEN_KEY, value ? '0' : '1');
    } catch {
      // Remembering is only a convenience.
    }
    return !value;
  });
  return (
    <div className={`news-map-legend${open ? ' is-open' : ''}`}>
      <button type="button" className="news-map-legend-toggle" aria-expanded={open} onClick={toggle}>
        {t('map:legend.title')}
        <ChevronDown size={14} />
      </button>
      {open ? (
        <div className="news-map-legend-body" aria-label={t('map:legend.title')}>
          {mode === 'heatmap' ? (
            <div className="news-map-legend-row">
              <span>{t('map:legend.density')}</span>
              <span className="news-map-heat-scale">
                <small>{t('map:legend.fewer')}</small>
                <i style={{ background: `linear-gradient(to right, ${HEAT_RAMP.slice(1).join(', ')})` }} />
                <small>{t('map:legend.more')}</small>
              </span>
            </div>
          ) : null}
          <div className="news-map-legend-row">
            <span>{t('map:legend.sentiment')}</span>
            <span className="news-map-legend-swatches">
              {SENTIMENT_KEYS.map((key) => (
                <span key={key}><i style={{ background: SENTIMENT_COLORS[key] }} />{t(`articles:sentiment.${key}`, key)}</span>
              ))}
            </span>
          </div>
          {mode === 'heatmap' ? null : <EventTypeKey points={points} t={t} />}
          <div className="news-map-legend-row news-map-legend-notes">
            <span><i className="news-map-legend-size" />{t('map:legend.size')}</span>
            <span><i className="news-map-legend-ring" />{t('map:legend.approximate')}</span>
            <span><i className="news-map-legend-cluster" />{t('map:legend.cluster')}</span>
            {showJumps ? <span><i className="news-map-legend-pulse" />{t('map:legend.jumped')}</span> : null}
          </div>
          {basemapNote ? <p className="news-map-footnote">{basemapNote}</p> : null}
        </div>
      ) : null}
    </div>
  );
}

function SelectedPlace({ selected, onClose, viewAllPath, fmt, locale, t, projectId, className = '', windowLabel = '', detailLoading = false }) {
  // Incident links go with the Incidents page when Settings hides it.
  const { pages } = usePageVisibility();
  return (
    <div className={`glass-card news-map-selected ${className}`} role="region" aria-label={selected.label}>
      <button type="button" className="news-map-back" onClick={onClose}>
        <X size={14} /> {t('map:selected.close')}
      </button>
      <h2 dir="auto">{selected.label}</h2>
      <p className="news-map-muted">
        {t('map:places.articles', { count: selected.article_count, formatted: fmt(selected.article_count) })}
        {windowLabel ? ` · ${windowLabel}` : null}
      </p>
      <SentimentBar sentiment={selected.sentiment} t={t} />
      {selected.approximate_count > 0 ? (
        <p className="news-map-muted news-map-approx-note" dir="auto">
          {approximateText(selected, t, locale)}
        </p>
      ) : null}
      <h3>
        {t('map:selected.latest')}
        {detailLoading ? <Loader2 size={12} className="spin news-map-inline-spinner" aria-label={t('map:emptyState.loading')} /> : null}
      </h3>
      {!selected.article_count ? <p className="news-map-muted">{t('map:timeline.nothingHere')}</p> : null}
      <ul className="news-map-articles">
        {(selected.top_articles || []).map((article) => (
          <li key={article.id}>
            <Link to={`/articles/${article.id}`} dir="auto">{article.title || t('map:selected.untitled')}</Link>
            {article.snippet ? <q dir="auto">{article.snippet}</q> : null}
            <small>
              {article.published ? formatDate(article.published, locale) : null}
              {article.role ? ` · ${t(`map:roleLabels.${article.role}`, article.role)}` : null}
            </small>
          </li>
        ))}
      </ul>
      {pages.incidents && selected.incidents?.length ? (
        <>
          <h3>{t('incidents:map.heading')}</h3>
          <ul className="news-map-articles news-map-incidents">
            {selected.incidents.map((incident) => (
              <li key={incident.incident_key}>
                <Link to={incidentPath(projectId, incident.incident_key)} dir="auto">
                  {incident.title || t('incidents:row.untitled')}
                </Link>
                <small>
                  <CertaintyBadge certainty={{ level: incident.certainty }} />
                  {incident.has_conflicts ? ` · ${t('incidents:row.conflicts')}` : null}
                  {' · '}
                  {t('incidents:map.articlesHere', { here: fmt(incident.articles_here), total: fmt(incident.article_count) })}
                  {incident.event_date_start ? ` · ${formatDate(incident.event_date_start, locale)}` : null}
                </small>
              </li>
            ))}
          </ul>
        </>
      ) : null}
      {selected.article_count ? (
        <Link className="btn-primary news-map-view-all" to={viewAllPath(selected)}>
          {t('map:selected.viewAll', { count: selected.article_count, formatted: fmt(selected.article_count) })}
        </Link>
      ) : null}
    </div>
  );
}

/** Over the map while picking where an unplaced mention is. */
const CUSTOM_PLACE_LEVELS = ['city', 'village', 'neighborhood', 'district', 'governorate'];

/**
 * "Place it exactly here": for a spot the gazetteer has nothing near (a
 * country never imported, a hamlet no map lists), a new place of the
 * operator's own at the clicked point - named like the mention unless
 * changed. Open by default when no gazetteer place was found.
 */
function CustomPlaceForm({ entry, click, saving, startOpen, onChoose, t }) {
  const [open, setOpen] = useState(startOpen);
  const [name, setName] = useState(entry.mention || '');
  const [level, setLevel] = useState(entry.parent_hint ? 'neighborhood' : 'city');
  if (!open) {
    return (
      <button type="button" className="news-map-pick-custom-toggle" onClick={() => setOpen(true)}>
        <MapPin size={13} aria-hidden="true" /> {t('map:correct.customOpen')}
      </button>
    );
  }
  const trimmed = name.trim();
  const submit = (event) => {
    event.preventDefault();
    if (!trimmed || saving) return;
    onChoose({ custom: true, name: trimmed, level, lat: click.lat, lon: click.lon, label: trimmed });
  };
  return (
    <form className="news-map-pick-custom" onSubmit={submit} aria-label={t('map:correct.customTitle')}>
      <strong>{t('map:correct.customTitle')}</strong>
      <span className="news-map-muted">{t('map:correct.customHint')}</span>
      <label>
        <span>{t('map:correct.customName')}</span>
        <input type="text" value={name} dir="auto" maxLength={120} onChange={(event) => setName(event.target.value)} />
      </label>
      <label>
        <span>{t('map:correct.customLevel')}</span>
        <select value={level} onChange={(event) => setLevel(event.target.value)}>
          {CUSTOM_PLACE_LEVELS.map((value) => (
            <option key={value} value={value}>{t(`map:correct.levels.${value}`)}</option>
          ))}
        </select>
      </label>
      <button type="submit" className="btn-primary" disabled={!trimmed || saving}>
        {saving ? <Loader2 size={13} className="spin" /> : <MapPin size={13} />} {t('map:correct.customSave')}
      </button>
    </form>
  );
}

function PickPanel({ picking, onCancel, onChoose, t, locale }) {
  const { entry, click, places, loading, error, saving } = picking;
  return (
    <div className="glass-card news-map-pick-panel" role="dialog" aria-label={t('map:correct.pickTitle', { name: entry.mention })}>
      <div className="news-map-pick-head">
        <MousePointerClick size={16} aria-hidden="true" />
        <strong dir="auto">
          {t('map:correct.pickTitle', { name: entry.mention })}
          {entry.parent_hint ? <small> {t('map:unplaced.inParent', { parent: entry.parent_hint })}</small> : null}
        </strong>
        <button type="button" className="news-map-icon-button" onClick={onCancel} aria-label={t('map:correct.cancel')} title={t('map:correct.cancel')}>
          <X size={14} />
        </button>
      </div>
      <p className="news-map-muted">{t(click ? 'map:correct.clickAgain' : 'map:correct.pickHint')}</p>
      {loading ? <p className="news-map-muted"><Loader2 size={12} className="spin" /> {t('map:correct.searching')}</p> : null}
      {error ? <p className="news-map-error" dir="auto">{error}</p> : null}
      {click && !loading && !error && !places.length ? <p className="news-map-muted">{t('map:correct.nothingNear')}</p> : null}
      {places.length ? (
        <ul className="news-map-pick-list">
          {places.map((place) => (
            <li key={place.place_key}>
              <button type="button" disabled={saving} onClick={() => onChoose(place)}>
                <span dir="auto">{place.label}</span>
                {place.same_name ? <em>{t('map:correct.sameName')}</em> : null}
                <small>
                  {place.level ? <>{t(`map:correct.levels.${place.level}`, { defaultValue: place.level })}{' · '}</> : null}
                  {t('map:correct.distance', { formatted: formatNumber(place.distance_km, locale, { maximumFractionDigits: place.distance_km < 10 ? 1 : 0 }) })}
                </small>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {click && !loading ? (
        <CustomPlaceForm
          // A new click starts the form over at the new spot.
          key={`${click.lat},${click.lon}`}
          entry={entry}
          click={click}
          saving={saving}
          startOpen={!places.length}
          onChoose={onChoose}
          t={t}
        />
      ) : null}
    </div>
  );
}

/**
 * The news map: where a project's articles say things happened. A global
 * page like Sources (sidebar nav), one project at a time; the period and
 * project ride in the URL so a map view can be linked.
 */
export default function NewsMapPage({ projectId = null, projects = [] }) {
  const { t, i18n } = useTranslation(['map', 'dashboard', 'articles', 'incidents', 'common']);
  const { t: tErrors } = useTranslation('errors');
  const { types: eventTypes } = useEventTypes();
  const locale = i18n.language === 'ar' ? 'ar' : 'en';
  const [searchParams, setSearchParams] = useSearchParams();
  const { hasPermission } = useAuth();
  const canLocate = hasPermission('pipeline.run');
  // Place corrections are global (every project's articles naming the place).
  const canCorrect = hasPermission('projects.update');
  const canStopLocating = hasPermission('pipeline.stop');

  const [chosenProjectId, setSelectedProjectId] = useState(() => (
    searchParams.get('project_id') || (projectId != null ? String(projectId?.id ?? projectId) : '')
  ));
  // Whoever opens this from the sidebar with nothing chosen gets the first
  // project once the list loads.
  const selectedProjectId = chosenProjectId || (projects[0] ? String(projects[0].id) : '');
  const [period, setPeriod] = useState(() => (PERIODS.includes(searchParams.get('period')) ? searchParams.get('period') : '30d'));
  const [roles, setRoles] = useState(() => (searchParams.get('roles') === 'all' ? 'all' : 'event_site'));
  const [mode, setMode] = useState(() => (searchParams.get('mode') === 'heatmap' ? 'heatmap' : 'points'));
  const [precision, setPrecision] = useState(() => (searchParams.get('precision') === 'exact' ? 'exact' : 'all'));
  // Chart buckets the map is narrowed to - set by the chips here, or carried
  // in by a dashboard link.
  const [sentimentFilter, setSentimentFilter] = useState(() => {
    const value = (searchParams.get('sentiment') || '').trim().toLowerCase();
    return SENTIMENT_KEYS.includes(value) ? value : '';
  });
  const [categoryFilter, setCategoryFilter] = useState(() => (searchParams.get('category') || '').trim().toLowerCase());
  // Also the kind of event the articles report ('' = every article, classified
  // or not) - the backend's `event_type` evidence bucket, so a point's
  // count and its "View all" list stay the same population.
  const [eventType, setEventType] = useState(() => (isEventTypeKey(searchParams.get('event_type')) ? searchParams.get('event_type') : ''));
  // The time slider: '' = all dates in the period; else the last day of a
  // trailing `windowDays` window. Both ride in the URL so a moment can be linked.
  const [timelineDay, setTimelineDay] = useState(() => (ISO_DAY.test(searchParams.get('day') || '') ? searchParams.get('day') : ''));
  const [windowDays, setWindowDays] = useState(() => {
    const value = Number(searchParams.get('window'));
    return WINDOW_OPTIONS.includes(value) ? value : 1;
  });
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [showJumps, setShowJumps] = useState(() => searchParams.get('new') !== '0');
  const [selectedKey, setSelectedKey] = useState(null);
  // The place under the pointer, on the map or in the list - the other side
  // highlights it. `fromMap` scrolls the list to it; a hover in the list
  // doesn't move the list under the pointer.
  const [hovered, setHovered] = useState({ key: null, fromMap: false });
  const hoverFromMap = useCallback((key) => setHovered({ key, fromMap: true }), []);
  const hoverFromList = useCallback((key) => setHovered({ key, fromMap: false }), []);
  // A one-shot "frame these points" for the canvas (zoom-to-fit, search).
  const [focus, setFocus] = useState(null);
  const [collapsedCities, setCollapsedCities] = useState(() => new Set());
  const listRef = useRef(null);
  const isPhone = useMediaQuery(PHONE_QUERY);
  const frameRef = useRef(null);
  const [expanded, setExpanded] = useState(false);

  // The last finished request, tagged with the scope it was for - loading is
  // "the current scope isn't the one that finished", so nothing is set
  // synchronously when the scope changes.
  const [reloadToken, setReloadToken] = useState(0);
  const requestKey = selectedProjectId
    ? JSON.stringify([selectedProjectId, period, roles, sentimentFilter, categoryFilter, eventType, precision, locale, reloadToken])
    : '';
  const [result, setResult] = useState({ key: '', data: null, error: '' });
  const mapParams = {
    period, roles, locale, sentiment: sentimentFilter, category: categoryFilter, event_type: eventType,
    precision: precision === 'exact' ? 'exact' : '',
  };
  const [basemap, setBasemap] = useState(null);

  // A backfill job belongs to the project it was started for; switching
  // project simply stops showing it.
  const [backfillState, setBackfillState] = useState({ projectId: '', job: null, error: '' });
  const backfillForProject = backfillState.projectId === selectedProjectId ? backfillState : { job: null, error: '' };
  const backfill = backfillForProject.job;
  const backfillError = backfillForProject.error;

  // Correcting an unplaced mention: `picking` while choosing a spot on the
  // map, `correction` for the notice (with undo) once one is saved. Both
  // belong to the project they were made in.
  const [picking, setPicking] = useState(null);
  const [correction, setCorrection] = useState(null);
  const pickingNow = picking?.projectId === selectedProjectId ? picking : null;
  const correctionNow = correction?.projectId === selectedProjectId ? correction : null;
  const nearbyRequest = useRef(null);

  useEffect(() => {
    const next = new URLSearchParams();
    if (selectedProjectId) next.set('project_id', selectedProjectId);
    if (period !== '30d') next.set('period', period);
    if (roles !== 'event_site') next.set('roles', roles);
    if (mode !== 'points') next.set('mode', mode);
    if (precision === 'exact') next.set('precision', 'exact');
    if (sentimentFilter) next.set('sentiment', sentimentFilter);
    if (categoryFilter) next.set('category', categoryFilter);
    if (eventType) next.set('event_type', eventType);
    // Not while playing: a URL write per frame would flood the history API.
    if (timelineDay && !playing) next.set('day', timelineDay);
    if (timelineDay && windowDays !== 1) next.set('window', String(windowDays));
    if (!showJumps) next.set('new', '0');
    setSearchParams(next, { replace: true });
  }, [selectedProjectId, period, roles, mode, precision, sentimentFilter, categoryFilter, eventType, timelineDay, windowDays, showJumps, playing, setSearchParams]);

  useEffect(() => {
    const controller = new AbortController();
    detectBasemap({ signal: controller.signal }).then((detected) => {
      if (!controller.signal.aborted) setBasemap(detected);
    });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!requestKey) return undefined;
    const controller = new AbortController();
    getProjectMap(selectedProjectId, mapParams, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        setResult({ key: requestKey, data, error: '' });
        setSelectedKey((current) => ((data.points || []).some((point) => point.place_key === current) ? current : null));
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setResult({ key: requestKey, data: null, error: err?.message || t('map:emptyState.loadErrorFallback') });
      });
    return () => controller.abort();
    // requestKey already encodes every input of the request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestKey]);

  // Polls a running backfill: each answer replaces the job, which re-runs
  // this effect for the next poll; a finished job reloads the map once.
  useEffect(() => {
    if (backfill?.status !== 'running') return undefined;
    const projectIdToPoll = selectedProjectId;
    const timer = setTimeout(async () => {
      try {
        const job = await getLocationBackfill(projectIdToPoll, backfill.job_id);
        setBackfillState({ projectId: projectIdToPoll, job, error: '' });
        if (job.status !== 'running') setReloadToken((value) => value + 1);
      } catch {
        // Stop polling; the notice keeps showing the last known progress.
      }
    }, BACKFILL_POLL_MS);
    return () => clearTimeout(timer);
  }, [backfill, selectedProjectId]);

  const startBackfill = async () => {
    const projectIdToStart = selectedProjectId;
    setBackfillState({ projectId: projectIdToStart, job: null, error: '' });
    try {
      const job = await startLocationBackfill(projectIdToStart);
      setBackfillState({ projectId: projectIdToStart, job, error: '' });
      if (job.status !== 'running') setReloadToken((value) => value + 1);
    } catch (err) {
      setBackfillState({ projectId: projectIdToStart, job: null, error: err?.message || t('map:backfill.startError') });
    }
  };

  // The stop only lands once the model calls already in flight return, so
  // show it as requested right away instead of leaving the button live.
  const stopBackfill = async () => {
    if (!backfill?.job_id || backfill.cancel_requested) return;
    const projectIdToStop = selectedProjectId;
    const jobToStop = backfill;
    setBackfillState({ projectId: projectIdToStop, job: { ...jobToStop, cancel_requested: true }, error: '' });
    try {
      await cancelLocationBackfill(projectIdToStop, jobToStop.job_id);
    } catch (err) {
      setBackfillState((prev) => (
        prev.projectId === projectIdToStop && prev.job?.job_id === jobToStop.job_id
          ? { ...prev, job: { ...prev.job, cancel_requested: false }, error: err?.message || t('map:backfill.cancelError') }
          : prev
      ));
    }
  };

  const current = result.key === requestKey ? result : null;
  const loading = Boolean(requestKey) && !current;
  // Keep the previous scope's map on screen while the next one loads, so
  // the map doesn't blank on every toggle.
  const data = current ? current.data : result.data;
  const error = current?.error || '';

  const project = useMemo(
    () => projects.find((item) => String(item.id) === String(selectedProjectId)) || null,
    [projects, selectedProjectId],
  );
  const basePoints = useMemo(() => data?.points || [], [data]);
  const fmt = (value) => formatNumber(value, locale);
  const dayLabel = (value) => formatDate(value, locale, { month: 'short', day: 'numeric', year: 'numeric' }) || value;

  // The time slider. Every calendar day of the scope's placed articles; a
  // chosen day outside them (from the URL, or another scope) is clamped in.
  const timeline = data?.timeline || null;
  const days = useMemo(() => timelineDays(timeline?.start, timeline?.end), [timeline?.start, timeline?.end]);
  const firstDay = days[0] || '';
  const lastDay = days[days.length - 1] || '';
  const activeDay = useMemo(() => clampDay(timelineDay, days), [timelineDay, days]);
  const [windowStart, windowEnd] = activeDay ? windowRange(activeDay, windowDays) : [null, null];
  const windowBucket = activeDay ? dateBucket(windowStart, windowEnd) : '';
  const windowLabel = windowStart && windowStart !== windowEnd
    ? `${dayLabel(windowStart)} – ${dayLabel(windowEnd)}`
    : (windowEnd ? dayLabel(windowEnd) : '');
  // What the map draws: the whole period, or just the window - summed from
  // each point's per-day counts, so scrubbing and playback cost no request.
  const points = useMemo(
    () => (activeDay ? pointsInWindow(basePoints, ...windowRange(activeDay, windowDays)) : basePoints),
    [basePoints, activeDay, windowDays],
  );

  // Playback: one day per step; stops on the last day.
  useEffect(() => {
    if (!playing || !days.length) return undefined;
    const at = days.indexOf(activeDay);
    const timer = setTimeout(() => {
      if (at < 0 || at >= days.length - 1) setPlaying(false);
      else setTimelineDay(days[at + 1]);
    }, PLAYBACK_STEP_MS / (PLAYBACK_SPEEDS.includes(speed) ? speed : 1));
    return () => clearTimeout(timer);
  }, [playing, activeDay, days, speed]);

  const togglePlay = () => {
    if (playing) {
      setPlaying(false);
      return;
    }
    // From the start when showing all dates or already at the end.
    if (!activeDay || activeDay === lastDay) setTimelineDay(firstDay);
    setPlaying(true);
  };
  const exitTimeline = () => {
    setPlaying(false);
    setTimelineDay('');
  };

  // "New since yesterday": places whose count jumped on the slider's day -
  // or, showing all dates, on the scope's latest day with placed articles -
  // against the day before.
  const referenceDay = activeDay || timeline?.end || '';
  const jumps = useMemo(
    () => (showJumps && referenceDay ? placeJumps(basePoints, referenceDay) : new Map()),
    [showJumps, referenceDay, basePoints],
  );
  const highlights = useMemo(() => points
    .filter((point) => jumps.has(point.place_key))
    .map((point) => {
      const jump = jumps.get(point.place_key);
      return {
        ...jump,
        place_key: point.place_key,
        label: point.label,
        lat: point.lat,
        lon: point.lon,
        count: point.article_count,
        badge: jump.kind === 'new'
          ? t('map:jumps.badgeNew')
          : t('map:jumps.badgeUp', { formatted: formatNumber(jump.today - jump.yesterday, locale) }),
      };
    }), [points, jumps, t, locale]);
  const highlightTitle = useCallback((entry) => `${entry.label}: ${t(`map:jumps.title_${entry.kind}`, {
    today: formatNumber(entry.today, locale), yesterday: formatNumber(entry.yesterday, locale),
  })}`, [t, locale]);

  // Paused on a window with a place open: ask for that window's own map, for
  // the place's latest articles and incidents there (the full-period point
  // only lists the newest three overall). Keyed by window, not by place, so
  // picking another place in the same window costs nothing.
  const detailKey = windowBucket && !playing && selectedKey ? JSON.stringify([requestKey, windowBucket]) : '';
  const [detail, setDetail] = useState({ key: '', points: null });
  useEffect(() => {
    if (!detailKey) return undefined;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      getProjectMap(selectedProjectId, { ...mapParams, date: windowBucket }, controller.signal)
        .then((answer) => {
          if (!controller.signal.aborted) setDetail({ key: detailKey, points: answer.points || [] });
        })
        .catch(() => {
          if (!controller.signal.aborted) setDetail({ key: detailKey, points: null });
        });
    }, WINDOW_DETAIL_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
    // detailKey encodes every input of the request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detailKey]);
  const detailPoints = detail.key === detailKey ? detail.points : null;
  const detailLoading = Boolean(detailKey) && detail.key !== detailKey;

  const selected = useMemo(() => selectedInWindow({
    key: selectedKey, basePoints, windowPoints: activeDay ? points : null, detailPoints,
  }), [selectedKey, basePoints, activeDay, points, detailPoints]);
  const summary = data?.summary || {};
  const notLocated = Math.max(0, (summary.articles_in_scope || 0) - (summary.articles_located || 0));
  const roleParam = roles === 'all' ? 'all' : 'event_site';

  const tooltipText = useCallback((properties) => {
    const text = t('map:tooltip', {
      label: properties.label, count: Number(properties.article_count) || 0,
      formatted: formatNumber(Number(properties.article_count) || 0, locale),
    });
    const point = points.find((item) => item.place_key === properties.place_key);
    const events = eventTypesLine(t, point?.event_types, (value) => formatNumber(value, locale));
    const approximate = approximateText(point, t, locale);
    return [text, events, approximate].filter(Boolean).join('\n');
  }, [t, locale, points]);
  const clusterTooltipText = useCallback((properties) => t('map:clusterTooltip', {
    count: Number(properties.article_count) || 0,
    formatted: formatNumber(Number(properties.article_count) || 0, locale),
  }), [t, locale]);

  const viewAllPath = (point) => placeEvidencePath({
    projectId: selectedProjectId,
    period,
    placeKey: point.place_key,
    roles: roleParam,
    label: point.label,
    filters: {
      sentiment: sentimentFilter, category: categoryFilter, event_type: eventType, date: windowBucket,
      place_precision: precision === 'exact' ? 'exact' : '',
    },
  });

  const groups = useMemo(() => groupPlaces(points), [points]);
  const frame = (framePoints, maxZoom) => {
    const bounds = pointsBounds(framePoints);
    if (bounds) setFocus((previous) => ({ id: (previous?.id || 0) + 1, bounds, maxZoom }));
  };
  const selectPoint = (point) => setSelectedKey(point.place_key);
  const pickSearchResult = (point) => {
    frame([point], FIT_MAX_ZOOM.place);
    // Picking where an unplaced mention is: the result is a candidate, offered
    // first in the chooser (as if clicked on the map there), not a selection.
    if (pickingNow) onPickLocation({ lat: Number(point.lat), lon: Number(point.lon) }, point);
    else setSelectedKey(point.place_key);
  };
  const toggleCity = (key) => setCollapsedCities((current) => {
    const next = new Set(current);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    return next;
  });

  // A point hovered on the map scrolls its row into view in the list.
  useEffect(() => {
    if (!hovered.fromMap || !hovered.key || !listRef.current) return;
    const row = [...listRef.current.querySelectorAll('[data-place-key]')]
      .find((element) => element.dataset.placeKey === hovered.key);
    row?.scrollIntoView?.({ block: 'nearest' });
  }, [hovered]);

  const sentimentChips = SENTIMENT_KEYS.map((key) => ({
    value: key, label: t(`articles:sentiment.${key}`, key), color: SENTIMENT_COLORS[key],
  }));
  const categoryChips = [...CATEGORY_CHIPS, ...(categoryFilter && !CATEGORY_CHIPS.includes(categoryFilter) ? [categoryFilter] : [])]
    .map((key) => ({ value: key, label: categoryLabel(t, key) }));
  const filtered = Boolean(sentimentFilter || categoryFilter || eventType || precision === 'exact');

  // --- corrections ---------------------------------------------------
  const startPick = (entry) => {
    nearbyRequest.current?.abort();
    setPicking({ projectId: selectedProjectId, entry, click: null, places: [], loading: false, error: '', saving: false });
    frameRef.current?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
  };
  const cancelPick = useCallback(() => {
    nearbyRequest.current?.abort();
    setPicking(null);
  }, []);
  // A map click, or a place chosen in the search box (`chosen`), which then
  // leads the list of nearby places.
  const onPickLocation = ({ lat, lon }, chosen = null) => {
    if (!pickingNow || pickingNow.saving) return;
    nearbyRequest.current?.abort();
    const controller = new AbortController();
    nearbyRequest.current = controller;
    const projectIdToAsk = selectedProjectId;
    setPicking((prev) => (prev ? { ...prev, click: { lat, lon }, places: [], loading: true, error: '' } : prev));
    getNearbyPlaces(projectIdToAsk, { lat, lon, mention: pickingNow.entry.mention, locale }, controller.signal)
      .then((answer) => {
        if (controller.signal.aborted) return;
        let places = answer.places || [];
        if (chosen) {
          const found = places.find((place) => place.place_key === chosen.place_key);
          const first = found || {
            place_key: chosen.place_key, label: chosen.label, level: chosen.level, lat, lon, distance_km: 0, same_name: false,
          };
          places = [first, ...places.filter((place) => place.place_key !== chosen.place_key)];
        }
        setPicking((prev) => (prev?.projectId === projectIdToAsk ? { ...prev, places, loading: false } : prev));
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setPicking((prev) => (prev?.projectId === projectIdToAsk
          ? { ...prev, loading: false, error: err?.message || t('map:correct.searchError') } : prev));
      });
  };
  useEffect(() => {
    if (!pickingNow) return undefined;
    const onKeyDown = (event) => {
      if (event.key === 'Escape') cancelPick();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [pickingNow, cancelPick]);

  // Saves the correction (`place` null = "not a place"), then reloads the
  // map, which re-reads every article naming it - already re-resolved.
  const applyCorrection = async (entry, place) => {
    const projectIdToFix = selectedProjectId;
    setPicking((prev) => (prev ? { ...prev, saving: true, error: '' } : prev));
    try {
      const answer = await setPlaceOverride(projectIdToFix, {
        mention: entry.mention, parent_hint: entry.parent_hint, country_hint: entry.country_hint,
        place_key: place && !place.custom ? place.place_key : null,
        // A place of the operator's own, exactly where they clicked.
        ...(place?.custom ? { custom_place: { name: place.name, level: place.level, lat: place.lat, lon: place.lon } } : {}),
      });
      const placeLabel = answer.place ? (locale === 'ar' ? answer.place.label_ar : answer.place.label) || place?.label : '';
      const articles = Number(answer.articles) || 0;
      setCorrection({
        projectId: projectIdToFix,
        name: entry.mention,
        text: place
          ? t('map:correct.placed', { name: entry.mention, place: placeLabel, count: articles, formatted: formatNumber(articles, locale) })
          : t('map:correct.notAPlace', { name: entry.mention }),
        undoId: answer.created ? answer.override_id : null,
        undoVersion: answer.created ? answer.version : null,
        error: '',
      });
      setPicking(null);
      if (place) {
        setSelectedKey(answer.place?.place_key || place.place_key);
        frame([place], FIT_MAX_ZOOM.place);
      }
      setReloadToken((value) => value + 1);
    } catch (err) {
      const message = err?.message || t('map:correct.saveError');
      if (place) setPicking((prev) => (prev ? { ...prev, saving: false, error: message } : prev));
      else setCorrection({ projectId: projectIdToFix, name: entry.mention, text: '', undoId: null, error: message });
    }
  };
  const undoCorrection = async () => {
    if (!correctionNow?.undoId) return;
    const { projectId: projectIdToFix, undoId, undoVersion, name } = correctionNow;
    setCorrection((prev) => (prev ? { ...prev, undoId: null } : prev));
    try {
      await undoPlaceOverride(projectIdToFix, undoId, undoVersion);
      setCorrection({ projectId: projectIdToFix, name, text: t('map:correct.undone', { name }), undoId: null, error: '' });
      setReloadToken((value) => value + 1);
    } catch (err) {
      // 409: someone replaced the correction since - theirs now, so no
      // second try is offered.
      const retry = err?.status === 409 ? null : undoId;
      setCorrection((prev) => (prev ? { ...prev, undoId: retry, error: err?.message || t('map:correct.undoError') } : prev));
    }
  };

  const backfillRunning = backfill?.status === 'running';
  const backfillStopping = backfillRunning && Boolean(backfill.cancel_requested);

  // Fullscreen is the frame filling the window (CSS), plus the browser's own
  // fullscreen where it allows it - iPhone Safari only does that for video.
  // Leaving browser fullscreen (Esc) collapses the frame too.
  const toggleExpanded = () => {
    const next = !expanded;
    setExpanded(next);
    if (next && frameRef.current?.requestFullscreen && document.fullscreenEnabled) {
      frameRef.current.requestFullscreen().catch(() => {});
    } else if (!next && document.fullscreenElement) {
      document.exitFullscreen?.().catch(() => {});
    }
  };
  useEffect(() => {
    if (!expanded) return undefined;
    const onFullscreenChange = () => {
      if (!document.fullscreenElement) setExpanded(false);
    };
    const onKeyDown = (event) => {
      if (event.key === 'Escape' && !document.fullscreenElement) setExpanded(false);
    };
    document.addEventListener('fullscreenchange', onFullscreenChange);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('fullscreenchange', onFullscreenChange);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [expanded]);

  // On a phone, and in fullscreen where the side column is out of view, the
  // selected place opens over the map instead of in the side column.
  const selectedOverMap = isPhone || expanded;

  const showMap = Boolean(selectedProjectId) && !error;
  // The side column only holds the selected place; the places list and
  // the unplaced mentions sit under the map.
  const sidePanel = showMap && Boolean(selected) && !selectedOverMap;

  return (
    <div className="admin-page-shell articles-page-shell news-map-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker"><MapIcon size={14} /> {t('map:page.kicker')}</div>
          <h1 className="admin-page-title">{t('map:page.title')}</h1>
          <p className="admin-page-subtitle">
            {project ? <span dir="auto">{project.display_name || project.name}</span> : null}
            {project ? ' — ' : ''}
            {t('map:page.subtitle')}
          </p>
        </div>
        <div className="admin-page-toolbar">
          <Link to="/dashboard" className="btn-secondary" style={{ textDecoration: 'none' }}>
            <ArrowLeft size={16} className="rtl-mirror" /> {t('map:page.backToDashboard')}
          </Link>
        </div>
      </div>

      <div className={`news-map-layout${sidePanel ? '' : ' no-side'}`}>
        <div ref={frameRef} className={`glass-card news-map-frame${expanded ? ' is-expanded' : ''}`}>
          <div className="news-map-bar">
            <label htmlFor="news-map-project-select" className="sr-only">{t('map:toolbar.projectLabel')}</label>
            <select
              id="news-map-project-select"
              value={selectedProjectId}
              onChange={(event) => { setSelectedProjectId(event.target.value); setSelectedKey(null); }}
              className="filter-select"
            >
              {projects.length === 0 && <option value="">{t('map:toolbar.noProjectsYet')}</option>}
              {projects.map((item) => <option key={item.id} value={item.id} dir="auto">{item.display_name || item.name}</option>)}
            </select>
            <PlaceSearch
              points={points}
              onPick={pickSearchResult}
              t={t}
              fmt={fmt}
              locale={locale}
              projectId={pickingNow ? selectedProjectId : ''}
            />
            <Segmented
              label={t('map:toolbar.periodLabel')}
              value={period}
              onChange={setPeriod}
              options={PERIODS.map((value) => ({ value, label: t(PERIOD_LABEL_KEYS[value]) }))}
            />
            <Segmented
              label={t('map:toolbar.rolesLabel')}
              value={roles}
              onChange={setRoles}
              options={ROLE_OPTIONS.map((value) => ({ value, label: t(`map:roles.${value}`) }))}
            />
            <label htmlFor="news-map-event-type-select" className="sr-only">{t('map:toolbar.eventTypeLabel')}</label>
            <select
              id="news-map-event-type-select"
              value={eventType}
              onChange={(event) => { setEventType(event.target.value); setSelectedKey(null); }}
              className="filter-select"
              title={t('map:toolbar.eventTypeLabel')}
            >
              <option value="">{t('map:toolbar.eventTypeAll')}</option>
              {(eventTypes.includes(eventType) || !eventType ? eventTypes : [...eventTypes, eventType]).map((value) => <option key={value} value={value}>{eventTypeLabel(t, value)}</option>)}
            </select>
            <Segmented
              label={t('map:toolbar.modeLabel')}
              value={mode}
              onChange={setMode}
              options={MODES.map((value) => ({ value, label: t(`map:modes.${value}`) }))}
            />
            <button
              type="button"
              className="news-map-icon-button"
              onClick={toggleExpanded}
              aria-pressed={expanded}
              aria-label={expanded ? t('map:toolbar.exitFullscreen') : t('map:toolbar.fullscreen')}
              title={expanded ? t('map:toolbar.exitFullscreen') : t('map:toolbar.fullscreen')}
            >
              {expanded ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
            </button>
          </div>

          <div className="news-map-filters" role="group" aria-label={t('map:filters.ariaLabel')}>
            <FilterChips
              label={t('map:filters.sentiment')}
              value={sentimentFilter}
              onChange={setSentimentFilter}
              options={sentimentChips}
              clearLabel={t('map:filters.remove')}
            />
            <FilterChips
              label={t('map:filters.category')}
              value={categoryFilter}
              onChange={setCategoryFilter}
              options={categoryChips}
              clearLabel={t('map:filters.remove')}
            />
            <div className="news-map-chip-group" role="group" aria-label={t('map:filters.precision')}>
              <span className="news-map-chip-label">{t('map:filters.precision')}</span>
              <Segmented
                label={t('map:filters.precision')}
                value={precision}
                onChange={(value) => { setPrecision(value); setSelectedKey(null); }}
                options={PRECISIONS.map((value) => ({ value, label: t(`map:precision.${value}`) }))}
              />
            </div>
            {filtered ? (
              <button type="button" className="news-map-filters-clear" onClick={() => { setSentimentFilter(''); setCategoryFilter(''); setEventType(''); setPrecision('all'); }}>
                {t('map:filters.clear')}
              </button>
            ) : null}
          </div>

          <div className="news-map-stage">
            {!selectedProjectId ? (
              <div className="admin-empty-state news-map-stage-message">
                <div className="admin-empty-state-icon"><MapIcon size={18} /></div>
                <strong>{t('map:emptyState.pickProjectTitle')}</strong>
                <span>{t('map:emptyState.pickProjectBody')}</span>
              </div>
            ) : error ? (
              <div className="admin-empty-state news-map-stage-message">
                <div className="admin-empty-state-icon"><AlertTriangle size={18} /></div>
                <strong>{t('map:emptyState.loadErrorTitle')}</strong>
                <span dir="auto">{error}</span>
              </div>
            ) : (
              <>
                {basemap ? (
                  <NewsMapCanvas
                    key={`${basemap.kind}-${locale}`}
                    basemap={basemap}
                    points={points}
                    mode={mode}
                    selectedKey={selectedKey}
                    onSelect={setSelectedKey}
                    hoveredKey={hovered.key}
                    onHover={hoverFromMap}
                    focus={focus}
                    fitKey={`${selectedProjectId}|${period}|${roles}|${eventType}`}
                    locale={locale}
                    ariaLabel={t('map:page.mapLabel')}
                    tooltipText={tooltipText}
                    clusterTooltipText={clusterTooltipText}
                    highlights={highlights}
                    highlightTitle={highlightTitle}
                    pickActive={Boolean(pickingNow)}
                    onPick={onPickLocation}
                    pickMarker={pickingNow?.click || null}
                  />
                ) : null}

                {pickingNow ? (
                  <PickPanel
                    picking={pickingNow}
                    onCancel={cancelPick}
                    onChoose={(place) => applyCorrection(pickingNow.entry, place)}
                    t={t}
                    locale={locale}
                  />
                ) : null}

                <div className="news-map-banners">
                  {correctionNow ? (
                    <div className="news-map-banner" role="status">
                      {correctionNow.error ? <AlertTriangle size={16} /> : <Check size={16} />}
                      <div>
                        {correctionNow.text ? <span dir="auto">{correctionNow.text}</span> : null}
                        {correctionNow.error ? <span dir="auto" className="news-map-error">{correctionNow.error}</span> : null}
                      </div>
                      {correctionNow.undoId ? (
                        <button type="button" className="btn-secondary" onClick={undoCorrection}>
                          <Undo2 size={14} /> {t('map:correct.undo')}
                        </button>
                      ) : null}
                      <button type="button" className="news-map-icon-button" onClick={() => setCorrection(null)} aria-label={t('map:correct.dismiss')} title={t('map:correct.dismiss')}>
                        <X size={14} />
                      </button>
                    </div>
                  ) : null}

                  {loading || !basemap ? (
                    <div className="news-map-loading"><Loader2 size={14} className="spin" /> {t('map:emptyState.loading')}</div>
                  ) : null}

                  {data && data.gazetteer_ready === false ? (
                    <div className="news-map-banner" role="status">
                      <Info size={16} />
                      <div>
                        <strong>{t('map:gazetteer.notReadyTitle')}</strong>
                        <span className="news-map-banner-detail">{t('map:gazetteer.notReadyBody')}</span>
                      </div>
                    </div>
                  ) : null}

                  {data?.gazetteer_ready && (notLocated > 0 || backfill) ? (
                    <div className="news-map-banner" role="status">
                      <MapPin size={16} />
                      <div>
                        {notLocated > 0 ? (
                          <>
                            <strong>{t('map:backfill.notLocatedTitle', { count: notLocated, formatted: fmt(notLocated) })}</strong>
                          </>
                        ) : null}
                        {backfillRunning ? (
                          <span className="news-map-backfill-progress">
                            <Loader2 size={14} className="spin" />
                            {backfillStopping
                              ? t('map:backfill.stopping', { done: fmt(backfill.done), total: fmt(backfill.total) })
                              : t('map:backfill.running', { done: fmt(backfill.done), total: fmt(backfill.total) })}
                          </span>
                        ) : null}
                        {backfill?.status === 'done' ? (
                          <span>{t('map:backfill.done', { located: fmt(backfill.located), failed: fmt(backfill.failed) })}</span>
                        ) : null}
                        {backfill?.status === 'failed' ? <span dir="auto">{t('map:backfill.failed', { error: formatStoredMessage(tErrors, backfill.error, { language: i18n.language }) })}</span> : null}
                        {backfill?.status === 'cancelled' ? <span>{t('map:backfill.cancelled')}</span> : null}
                        {backfillError ? <span dir="auto" className="news-map-error">{backfillError}</span> : null}
                      </div>
                      {canStopLocating && backfillRunning ? (
                        <button type="button" className="btn-secondary" onClick={stopBackfill} disabled={backfillStopping}>
                          <Square size={14} /> {t('map:backfill.cancel')}
                        </button>
                      ) : null}
                      {canLocate && !backfillRunning && notLocated > 0 ? (
                        <button type="button" className="btn-primary" onClick={startBackfill}>
                          <MapPin size={14} /> {t('map:backfill.start')}
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                </div>

                <Legend
                  key={isPhone ? 'phone' : 'wide'}
                  mode={mode}
                  t={t}
                  defaultOpen={false}
                  showJumps={showJumps && jumps.size > 0}
                  points={points}
                  basemapNote={basemap?.kind === 'outline' ? t('map:basemap.outlineNote') : ''}
                />

                {selected && selectedOverMap ? (
                  <SelectedPlace
                    selected={selected}
                    onClose={() => setSelectedKey(null)}
                    viewAllPath={viewAllPath}
                    projectId={selectedProjectId}
                    fmt={fmt}
                    locale={locale}
                    t={t}
                    windowLabel={windowLabel}
                    detailLoading={detailLoading}
                    className="news-map-sheet"
                  />
                ) : null}
              </>
            )}
          </div>

          {days.length ? (
            <MapTimeline
              days={days}
              counts={timeline?.days}
              day={activeDay}
              active={Boolean(activeDay)}
              windowStart={windowStart}
              windowDays={windowDays}
              playing={playing}
              speed={speed}
              windowCount={activeDay ? windowTotal(timeline?.days, windowStart, windowEnd) : 0}
              undated={timeline?.undated || 0}
              showJumps={showJumps}
              jumpsSummary={t('map:jumps.summary', {
                count: jumps.size, formatted: fmt(jumps.size),
                day: dayLabel(referenceDay), previous: dayLabel(addDays(referenceDay, -1)),
              })}
              onToggleJumps={() => setShowJumps((value) => !value)}
              onDayChange={setTimelineDay}
              onPlayToggle={togglePlay}
              onWindowChange={setWindowDays}
              onSpeedChange={setSpeed}
              onExit={exitTimeline}
              locale={locale}
              t={t}
              fmt={fmt}
            />
          ) : null}
        </div>

        {sidePanel ? (
          <aside className="news-map-side">
            <SelectedPlace
              selected={selected}
              onClose={() => setSelectedKey(null)}
              viewAllPath={viewAllPath}
              projectId={selectedProjectId}
              fmt={fmt}
              locale={locale}
              t={t}
              windowLabel={windowLabel}
              detailLoading={detailLoading}
            />
          </aside>
        ) : null}
      </div>

      {showMap ? (
        <div className={`news-map-below${data?.unplaced?.length ? '' : ' is-single'}`}>
          <div className="glass-card news-map-places">
            <h2>{t('map:places.title')}</h2>
            {data ? (
              <p className="news-map-muted">
                {t('map:summary.placed', { withPoints: fmt(summary.articles_with_points || 0), inScope: fmt(summary.articles_in_scope || 0) })}
              </p>
            ) : null}
            {points.length === 0 && !loading ? (
              <p className="news-map-muted">{t(filtered ? 'map:places.emptyFiltered' : 'map:places.empty')}</p>
            ) : null}
            <div className="news-map-places-tree" ref={listRef}>
              {groups.map((group) => {
                const countryName = group.code ? countryLabel(group.code, locale) : t('map:places.noCountry');
                return (
                  <section key={group.code || '-'} className="news-map-country" aria-label={countryName}>
                    <div className="news-map-group-head">
                      <h3 dir="auto">{countryName}</h3>
                      <small>{t('map:places.placeCount', { count: group.points.length, formatted: fmt(group.points.length) })}</small>
                      <FitButton label={t('map:places.fit', { name: countryName })} onClick={() => frame(group.points, FIT_MAX_ZOOM.country)} />
                    </div>
                    <ol>
                      {group.entries.map((entry) => {
                        const rowProps = { fmt, t, onSelect: selectPoint, onHover: hoverFromList, jumps, locale };
                        if (entry.type === 'place') {
                          return (
                            <li key={entry.key}>
                              <PlaceButton
                                {...rowProps}
                                point={entry.point}
                                label={entry.point.label}
                                active={entry.key === selectedKey}
                                hovered={entry.key === hovered.key}
                              />
                            </li>
                          );
                        }
                        const open = !collapsedCities.has(entry.key);
                        const hiddenHover = !open && entry.children.some((child) => child.place_key === hovered.key);
                        return (
                          <li key={entry.key} className="news-map-city">
                            <div className={`news-map-city-head${hiddenHover ? ' is-hovered' : ''}`}>
                              <button
                                type="button"
                                className="news-map-toggle"
                                aria-expanded={open}
                                aria-label={t(open ? 'map:places.collapse' : 'map:places.expand', { name: entry.label })}
                                onClick={() => toggleCity(entry.key)}
                              >
                                <ChevronRight size={14} className="rtl-mirror" />
                              </button>
                              {entry.point ? (
                                <PlaceButton
                                  {...rowProps}
                                  point={entry.point}
                                  label={entry.label}
                                  active={entry.point.place_key === selectedKey}
                                  hovered={entry.point.place_key === hovered.key}
                                />
                              ) : (
                                <button type="button" className="news-map-city-name" onClick={() => toggleCity(entry.key)}>
                                  <span dir="auto">{entry.label}</span>
                                  <small>{t('map:places.placeCount', { count: entry.children.length, formatted: fmt(entry.children.length) })}</small>
                                </button>
                              )}
                              <FitButton label={t('map:places.fit', { name: entry.label })} onClick={() => frame(entry.points, FIT_MAX_ZOOM.city)} />
                            </div>
                            {open ? (
                              <ol className="news-map-children">
                                {entry.children.map((child) => (
                                  <li key={child.place_key}>
                                    <PlaceButton
                                      {...rowProps}
                                      point={child}
                                      label={child.name || child.label}
                                      active={child.place_key === selectedKey}
                                      hovered={child.place_key === hovered.key}
                                    />
                                  </li>
                                ))}
                              </ol>
                            ) : null}
                          </li>
                        );
                      })}
                    </ol>
                  </section>
                );
              })}
            </div>
          </div>

          {data?.unplaced?.length ? (
            <UnplacedList
              entries={data.unplaced}
              total={summary.unplaced_total || data.unplaced.length}
              canCorrect={canCorrect && Boolean(data.gazetteer_ready)}
              pickingEntry={pickingNow?.entry || null}
              saving={Boolean(pickingNow?.saving)}
              onPick={startPick}
              onCancelPick={cancelPick}
              onNotAPlace={(entry) => applyCorrection(entry, null)}
              t={t}
              fmt={fmt}
            />
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
