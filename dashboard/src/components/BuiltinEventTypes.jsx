import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Lock, Search, X } from 'lucide-react';
import { BUILTIN_EVENT_TYPES, eventTypeColor, eventTypeLabel } from '../lib/eventTypes.js';
import { formatNumber } from '../lib/i18nFormat.js';
import { clampPage } from '../lib/eventTypeEditing.js';
import EventTypesPager from './EventTypesPager.jsx';

const PAGE_SIZE = 9;

// Display grouping only - analysis knows nothing of it. Mirrors the color
// families in lib/eventTypes.js.
const BUILTIN_GROUPS = {
  violence: ['airstrike_shelling', 'armed_clash', 'explosion_ied', 'arrest_detention', 'displacement'],
  peace: ['ceasefire_negotiation', 'humanitarian_aid', 'diplomacy'],
  governance: ['political_decision', 'economic_measure', 'election', 'legal_court'],
  society: ['protest', 'crime', 'health', 'natural_disaster', 'infrastructure_accident', 'other'],
};

function groupOf(key) {
  return Object.keys(BUILTIN_GROUPS).find((group) => BUILTIN_GROUPS[group].includes(key)) || 'society';
}

function fold(text) {
  return String(text || '').toLocaleLowerCase().normalize('NFKD').replace(/[ً-ٰٟ]/g, '');
}

/**
 * The read-only built-in taxonomy on Admin > Event types: one card per type
 * (name, what it covers, key, articles labelled with it), searchable,
 * filterable by family and paged.
 */
export default function BuiltinEventTypes({ usage }) {
  const { t, i18n } = useTranslation(['admin', 'common']);
  const lang = i18n.language;
  const [query, setQuery] = useState('');
  const [group, setGroup] = useState('all');
  const [page, setPage] = useState(1);

  const describe = (key) => t(`eventTypes.builtinInfo.${key}`, { defaultValue: '' });
  const needle = fold(query.trim());
  const matches = BUILTIN_EVENT_TYPES.filter((key) => {
    if (group !== 'all' && groupOf(key) !== group) return false;
    if (!needle) return true;
    return [key, eventTypeLabel(t, key), describe(key)].some((text) => fold(text).includes(needle));
  });
  const current = clampPage(page, matches.length, PAGE_SIZE);
  const shown = matches.slice((current - 1) * PAGE_SIZE, current * PAGE_SIZE);

  const groupCount = (name) => (name === 'all' ? BUILTIN_EVENT_TYPES.length : BUILTIN_GROUPS[name].length);
  const pickGroup = (name) => { setGroup(name); setPage(1); };

  return (
    <section className="event-types-section etb" aria-labelledby="etb-title">
      <div className="etb-head">
        <div>
          <h2 id="etb-title" className="settings-section-title">
            <Lock size={14} aria-hidden="true" /> {t('eventTypes.builtinTitle', { count: BUILTIN_EVENT_TYPES.length })}
          </h2>
          <p className="subtitle">{t('eventTypes.hints.builtin')}</p>
        </div>
        <label className="etb-search">
          <Search size={15} aria-hidden="true" />
          <input
            type="search" value={query} autoComplete="off"
            onChange={(e) => { setQuery(e.target.value); setPage(1); }}
            placeholder={t('eventTypes.builtinSearch')}
            aria-label={t('eventTypes.builtinSearch')}
          />
        </label>
      </div>

      <div className="etb-groups" role="group" aria-label={t('eventTypes.groups.label')}>
        {['all', ...Object.keys(BUILTIN_GROUPS)].map((name) => (
          <button
            key={name} type="button"
            className={`etb-group-chip etb-group-${name}${group === name ? ' is-active' : ''}`}
            aria-pressed={group === name}
            onClick={() => pickGroup(name)}
          >
            {t(`eventTypes.groups.${name}`)}
            <span className="etb-group-count">{formatNumber(groupCount(name), lang)}</span>
          </button>
        ))}
      </div>

      {shown.length === 0 ? (
        <div className="glass-card etb-empty">
          <p>{t('eventTypes.builtinNoMatch', { query: query.trim() })}</p>
          <button type="button" className="btn-secondary" onClick={() => { setQuery(''); pickGroup('all'); }}>
            <X size={14} /> {t('eventTypes.actions.clearFilters')}
          </button>
        </div>
      ) : (
        <ul className="etb-grid">
          {shown.map((key) => {
            const count = usage?.[key];
            const groupName = groupOf(key);
            return (
              <li key={key} className="glass-card etb-card" style={{ '--swatch': eventTypeColor(key) }}>
                <div className="etb-card-head">
                  <span className="etb-card-dot" aria-hidden="true" />
                  <strong className="etb-card-name">{eventTypeLabel(t, key)}</strong>
                  {count != null && (
                    <span className={`etb-card-count${count ? '' : ' is-zero'}`}>
                      {t('eventTypes.articleCount', { count, formatted: formatNumber(count, lang) })}
                    </span>
                  )}
                </div>
                <p className="etb-card-desc">{describe(key)}</p>
                <div className="etb-card-foot">
                  <code dir="ltr">{key}</code>
                  <span className={`etb-card-group etb-group-${groupName}`}>{t(`eventTypes.groups.${groupName}`)}</span>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <EventTypesPager
        page={current} pageSize={PAGE_SIZE} total={matches.length}
        onChange={setPage} label={t('eventTypes.pagination.builtinLabel')}
      />
    </section>
  );
}
