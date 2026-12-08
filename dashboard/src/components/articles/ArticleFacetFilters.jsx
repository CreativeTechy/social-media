import { useTranslation } from 'react-i18next';
import { formatLanguageName, formatNumber } from '../../lib/i18nFormat.js';
import { useDemographicLabels } from '../../lib/demographicLabels.js';
import { HAS_FLAGS, formatHas, parseHas } from '../../lib/evidenceLinks.js';
import PlaceFilterInput from './PlaceFilterInput.jsx';

const TRUST_TIERS = ['trusted', 'mixed', 'untrusted', 'unknown'];

/** The localized name of a resolved actor (services/actors/): the registry's
 *  own English/Arabic name when it has one, else the spelling as written. */
function actorDisplayName(actor, locale) {
  if (!actor) return '';
  if (String(locale || '').startsWith('ar')) return actor.name_ar || actor.label || actor.name_en || actor.value;
  return actor.name_en || actor.label || actor.name_ar || actor.value;
}

/**
 * The Articles page's project-scoped filters that resolve through the
 * backend's evidence buckets (services/intelligence/evidence_links.py):
 * language, region, source trust, outlet alignment, place, actor, theme and
 * the has/doesn't-have toggles. Their values live in the page's `evidence`
 * object, so they share its URL sync and removable chips; `onSet(patch)`
 * merges a patch into it ('' removes a key).
 *
 * Every option comes with how many of the project's articles it matches
 * (GET .../articles/facets) - the total the list shows once it is picked.
 */
export default function ArticleFacetFilters({ projectId, facets, evidence, onSet, disabled }) {
  const { t, i18n } = useTranslation(['articles', 'dashboard', 'sources']);
  const locale = i18n.language;
  const regionValues = (facets?.regions || []).map((option) => option.value);
  const regionLabel = useDemographicLabels(regionValues, { projectId });
  const counted = (label, count) => (count == null ? label : `${label} (${formatNumber(count, locale)})`);
  const disabledTitle = disabled ? t('filters.needsProject') : undefined;
  const has = parseHas(evidence.has);
  const trustCounts = Object.fromEntries((facets?.trust || []).map((option) => [option.value, option.count]));

  const languageLabel = (value) => {
    if (value === 'unknown') return t('dashboard:distributions.language.unknown');
    const name = formatLanguageName(value, locale);
    return name ? `${name} (${value.toUpperCase()})` : value.toUpperCase();
  };

  const select = (key, ariaKey, allKey, options, extra = {}) => (
    <select
      className="filter-select"
      value={evidence[key] || ''}
      onChange={(event) => {
        const value = event.target.value;
        const option = options.find((item) => item.value === value);
        onSet({ [key]: value, ...(extra.companion ? { [extra.companion]: value ? option?.label || '' : '' } : {}) });
      }}
      disabled={disabled}
      title={disabledTitle}
      aria-label={t(ariaKey)}
    >
      <option value="">{t(allKey)}</option>
      {/* A value set by a link that this project's facets don't list (yet). */}
      {evidence[key] && !options.some((option) => option.value === evidence[key]) ? (
        <option value={evidence[key]}>{evidence[extra.companion] || evidence[key]}</option>
      ) : null}
      {options.map((option) => (
        <option key={option.value} value={option.value} dir="auto">{counted(option.label, option.count)}</option>
      ))}
    </select>
  );

  return (
    <>
      {select('language', 'filters.language.ariaLabel', 'filters.language.all',
        (facets?.languages || []).map((option) => ({ ...option, label: languageLabel(option.value) })))}

      {select('region', 'filters.region.ariaLabel', 'filters.region.all',
        (facets?.regions || []).map((option) => ({ ...option, label: regionLabel(option.value) })))}

      {select('trust', 'filters.trust.ariaLabel', 'filters.trust.all',
        TRUST_TIERS.map((tier) => ({ value: tier, label: t(`sources:trustTier.${tier}`), count: trustCounts[tier] ?? 0 })))}

      {select('alignment', 'filters.alignment.ariaLabel', 'filters.alignment.all',
        (facets?.alignments || []).map((option) => ({
          ...option,
          label: option.value === 'unassigned' ? t('evidence.alignmentUnassigned') : (option.label || option.value),
        })), { companion: 'alignment_label' })}

      {select('actor', 'filters.actor.ariaLabel', 'filters.actor.all',
        (facets?.actors || []).map((option) => ({ ...option, label: actorDisplayName(option, locale) })),
        { companion: 'actor_label' })}

      {select('theme', 'filters.theme.ariaLabel', 'filters.theme.all', facets?.themes || [], { companion: 'theme_label' })}

      <PlaceFilterInput
        projectId={projectId}
        value={evidence.place}
        label={evidence.place_label}
        disabled={disabled}
        onChange={(picked) => onSet(picked
          ? { place: picked.place, place_label: picked.label, place_scope: 'within', place_roles: '' }
          : { place: '', place_label: '', place_scope: '', place_roles: '' })}
      />

      <div className="articles-has-filters" role="group" aria-label={t('filters.has.groupLabel')}>
        {HAS_FLAGS.map((flag) => (
          <label key={flag} className="articles-has-filter">
            <span>{t(`filters.has.flags.${flag}`)}</span>
            <select
              className="filter-select"
              value={typeof has[flag] === 'boolean' ? (has[flag] ? 'yes' : 'no') : ''}
              onChange={(event) => {
                const next = { ...has };
                if (event.target.value === 'yes') next[flag] = true;
                else if (event.target.value === 'no') next[flag] = false;
                else delete next[flag];
                onSet({ has: formatHas(next) });
              }}
              disabled={disabled}
              title={disabledTitle}
            >
              <option value="">{t('filters.has.any')}</option>
              <option value="yes">{counted(t('filters.has.yes'), facets?.has?.[flag])}</option>
              <option value="no">
                {counted(t('filters.has.no'), facets?.has?.[flag] != null && facets?.total != null ? facets.total - facets.has[flag] : null)}
              </option>
            </select>
          </label>
        ))}
      </div>
    </>
  );
}
