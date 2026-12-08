import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Ban, ChevronDown, MapPinOff, MousePointerClick, Search } from 'lucide-react';
import { foldSearchText } from '../../lib/newsMap.js';

// Rows shown before "Show all".
const UNPLACED_PREVIEW = 5;
// The search box only earns its space on a longer list.
const SEARCH_FROM = 7;
const OPEN_KEY = 'newsMap.unplacedOpen';

/** A geocoder method -> the reason group its tag and filter use. */
function unplacedKind(method) {
  const value = String(method || '');
  if (value.includes('ambiguous')) return 'ambiguous';
  if (value === 'no_match') return 'missing';
  return 'other';
}

function readOpen() {
  try {
    return window.localStorage.getItem(OPEN_KEY) !== '0';
  } catch {
    return true;
  }
}

function UnplacedRow({ entry, canCorrect, picking, saving, onPick, onCancelPick, onNotAPlace, t, fmt }) {
  const kind = unplacedKind(entry.method);
  return (
    <li className={`news-map-unplaced-row${picking ? ' is-picking' : ''}`}>
      <div className="news-map-unplaced-head">
        <strong dir="auto">{entry.mention}</strong>
        {entry.parent_hint ? <small dir="auto">{t('map:unplaced.inParent', { parent: entry.parent_hint })}</small> : null}
        {/* One row per country hint: a correction is keyed by it too. */}
        {entry.country_hint ? <small dir="auto">{entry.country_hint}</small> : null}
        <span className="news-map-unplaced-count" title={t('map:unplaced.articles', { count: entry.article_count, formatted: fmt(entry.article_count) })}>
          {fmt(entry.article_count)}
        </span>
      </div>
      <div className="news-map-unplaced-meta">
        <span className={`news-map-unplaced-tag is-${kind}`}>
          {t(`map:unplaced.reasons.${entry.method}`, { defaultValue: t('map:unplaced.reasons.other') })}
        </span>
        {entry.role && entry.role !== 'event_site' ? (
          <small>{t(`map:roleLabels.${entry.role}`, entry.role)}</small>
        ) : null}
      </div>
      {entry.snippet ? <q className="news-map-unplaced-snippet" dir="auto">{entry.snippet}</q> : null}
      {entry.articles?.length ? (
        <ul className="news-map-unplaced-articles" aria-label={t('map:unplaced.namedIn')}>
          {entry.articles.map((article) => (
            <li key={article.id}>
              <Link to={`/articles/${article.id}`} dir="auto">{article.title || t('map:selected.untitled')}</Link>
            </li>
          ))}
          {entry.article_count > entry.articles.length ? (
            <li className="news-map-muted">
              {t('map:unplaced.moreArticles', { count: entry.article_count - entry.articles.length, formatted: fmt(entry.article_count - entry.articles.length) })}
            </li>
          ) : null}
        </ul>
      ) : null}
      {canCorrect ? (
        <div className="news-map-unplaced-actions">
          <button
            type="button"
            className={picking ? 'active' : ''}
            aria-pressed={picking}
            onClick={() => (picking ? onCancelPick() : onPick(entry))}
          >
            <MousePointerClick size={13} /> {t(picking ? 'map:correct.picking' : 'map:correct.pick')}
          </button>
          <button type="button" onClick={() => onNotAPlace(entry)} disabled={saving}>
            <Ban size={13} /> {t('map:correct.notAPlaceButton')}
          </button>
        </div>
      ) : null}
    </li>
  );
}

/**
 * The news map's "Not on the map" card: mentions no gazetteer place was
 * settled on, busiest first, each with the sentence and articles that name
 * it so a reader can tell whether - and where - it is a place, and (with
 * `canCorrect`) the one-click fixes. Folds away; the choice is remembered.
 */
export default function UnplacedList({
  entries = [], total = 0, canCorrect = false, pickingEntry = null, saving = false,
  onPick, onCancelPick, onNotAPlace, t, fmt,
}) {
  const [open, setOpen] = useState(readOpen);
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState('');
  const [showAll, setShowAll] = useState(false);

  const toggleOpen = () => setOpen((value) => {
    try {
      window.localStorage.setItem(OPEN_KEY, value ? '0' : '1');
    } catch {
      // Remembering is only a convenience.
    }
    return !value;
  });

  const kinds = useMemo(() => {
    const counts = new Map();
    entries.forEach((entry) => {
      const key = unplacedKind(entry.method);
      counts.set(key, (counts.get(key) || 0) + 1);
    });
    return counts;
  }, [entries]);
  const activeKind = kinds.has(kind) ? kind : '';

  const matching = useMemo(() => {
    const folded = foldSearchText(query);
    return entries.filter((entry) => (
      (!activeKind || unplacedKind(entry.method) === activeKind)
      && (!folded || foldSearchText(`${entry.mention} ${entry.parent_hint || ''}`).includes(folded))
    ));
  }, [entries, query, activeKind]);

  // A row being picked stays in view even past the preview.
  const pickedIndex = pickingEntry ? matching.indexOf(pickingEntry) : -1;
  const limit = showAll ? matching.length : Math.max(UNPLACED_PREVIEW, pickedIndex + 1);
  const shown = matching.slice(0, limit);
  const hidden = matching.length - shown.length;
  const count = Math.max(total, entries.length);
  const listId = 'news-map-unplaced-list';

  return (
    <div className={`glass-card news-map-unplaced${open ? ' is-open' : ''}`}>
      <h2 className="news-map-unplaced-title">
        <button type="button" className="news-map-unplaced-toggle" aria-expanded={open} aria-controls={listId} onClick={toggleOpen}>
          <MapPinOff size={15} aria-hidden="true" />
          <span>{t('map:unplaced.title')}</span>
          <span className="news-map-unplaced-badge">{fmt(count)}</span>
          <ChevronDown size={15} className="news-map-unplaced-chevron" aria-hidden="true" />
        </button>
      </h2>

      {open ? (
        <div id={listId}>
          <p className="news-map-muted">{t(canCorrect ? 'map:unplaced.bodyCorrect' : 'map:unplaced.body')}</p>

          {entries.length >= SEARCH_FROM ? (
            <label className="news-map-unplaced-search">
              <Search size={13} aria-hidden="true" />
              <span className="sr-only">{t('map:unplaced.searchLabel')}</span>
              <input
                type="search"
                value={query}
                dir="auto"
                placeholder={t('map:unplaced.searchPlaceholder')}
                onChange={(event) => setQuery(event.target.value)}
              />
            </label>
          ) : null}

          {kinds.size > 1 ? (
            <div className="news-map-unplaced-kinds" role="group" aria-label={t('map:unplaced.reasonFilter')}>
              {['', ...['missing', 'ambiguous', 'other'].filter((key) => kinds.has(key))].map((key) => (
                <button
                  key={key || 'all'}
                  type="button"
                  className={activeKind === key ? 'active' : ''}
                  aria-pressed={activeKind === key}
                  onClick={() => setKind(key)}
                >
                  {t(`map:unplaced.kinds.${key || 'all'}`)}
                  <small>{fmt(key ? kinds.get(key) : entries.length)}</small>
                </button>
              ))}
            </div>
          ) : null}

          {shown.length ? (
            <ol className="news-map-unplaced-rows">
              {shown.map((entry) => (
                <UnplacedRow
                  key={`${entry.mention}|${entry.parent_hint || ''}|${entry.country_hint || ''}`}
                  entry={entry}
                  canCorrect={canCorrect}
                  picking={entry === pickingEntry}
                  saving={saving}
                  onPick={onPick}
                  onCancelPick={onCancelPick}
                  onNotAPlace={onNotAPlace}
                  t={t}
                  fmt={fmt}
                />
              ))}
            </ol>
          ) : (
            <p className="news-map-muted">{t('map:unplaced.noMatch')}</p>
          )}

          {hidden > 0 || (showAll && matching.length > UNPLACED_PREVIEW) ? (
            <button type="button" className="news-map-unplaced-more" onClick={() => setShowAll((value) => !value)}>
              {hidden > 0
                ? t('map:unplaced.showAll', { count: matching.length, formatted: fmt(matching.length) })
                : t('map:unplaced.showFewer')}
            </button>
          ) : null}

          {total > entries.length ? (
            <p className="news-map-muted news-map-unplaced-capped">
              {t('map:unplaced.capped', { shown: fmt(entries.length), total: fmt(total) })}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
