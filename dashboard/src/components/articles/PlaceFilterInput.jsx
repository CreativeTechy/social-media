import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { MapPin, X } from 'lucide-react';
import { searchPlaces } from '../../api/mapApi.js';

/**
 * The Articles page's place filter: type a place name, pick one of the
 * gazetteer's matches, and the list narrows to articles whose event sites
 * are that place or anywhere under it. `value` is the picked place_key, `label` its name.
 */
export default function PlaceFilterInput({ projectId, value, label, onChange, disabled }) {
  const { t, i18n } = useTranslation('articles');
  const [query, setQuery] = useState('');
  // Keyed by the query they answer, so a stale answer never lists for a newer one.
  const [found, setFound] = useState({ query: '', places: [] });
  const [open, setOpen] = useState(false);
  const wrapRef = useRef(null);
  const text = query.trim();
  const searching = text.length >= 2 && found.query !== text;
  const results = found.query === text ? found.places : [];

  useEffect(() => {
    if (!projectId || text.length < 2) return undefined;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      searchPlaces(projectId, text, controller.signal)
        .then((data) => {
          if (controller.signal.aborted) return;
          setFound({ query: text, places: Array.isArray(data?.places) ? data.places : [] });
          setOpen(true);
        })
        .catch(() => { if (!controller.signal.aborted) setFound({ query: text, places: [] }); });
    }, 250);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [projectId, text]);

  useEffect(() => {
    if (!open) return undefined;
    const close = (event) => {
      if (!wrapRef.current?.contains(event.target)) setOpen(false);
    };
    document.addEventListener('mousedown', close);
    return () => document.removeEventListener('mousedown', close);
  }, [open]);

  const placeLabel = (place) => (i18n.language?.startsWith('ar') ? place.label_ar || place.label : place.label);

  if (value) {
    return (
      <span className="articles-place-picked" dir="auto">
        <MapPin size={14} aria-hidden="true" />
        <span>{label || value}</span>
        <button type="button" onClick={() => onChange(null)} aria-label={t('filters.place.clear')} title={t('filters.place.clear')}>
          <X size={12} />
        </button>
      </span>
    );
  }

  return (
    <div className="articles-place-filter" ref={wrapRef}>
      <MapPin size={14} aria-hidden="true" />
      <input
        type="text"
        className="filter-select"
        value={query}
        disabled={disabled}
        onChange={(event) => setQuery(event.target.value)}
        onFocus={() => { if (results.length) setOpen(true); }}
        onKeyDown={(event) => { if (event.key === 'Escape') setOpen(false); }}
        placeholder={t('filters.place.placeholder')}
        aria-label={t('filters.place.ariaLabel')}
        title={disabled ? t('filters.needsProject') : undefined}
        dir="auto"
      />
      {open && query.trim().length >= 2 ? (
        <ul className="articles-place-results" role="listbox" aria-label={t('filters.place.ariaLabel')}>
          {searching && !results.length ? <li className="articles-place-empty">{t('filters.place.searching')}</li> : null}
          {!searching && !results.length ? <li className="articles-place-empty">{t('filters.place.noMatches')}</li> : null}
          {results.map((place) => (
            <li key={place.place_key} role="option" aria-selected="false">
              <button
                type="button"
                dir="auto"
                onClick={() => {
                  onChange({ place: place.place_key, label: placeLabel(place) });
                  setQuery('');
                  setOpen(false);
                }}
              >
                {placeLabel(place)}
                {place.level ? <small>{t(`filters.place.levels.${place.level}`, place.level)}</small> : null}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
