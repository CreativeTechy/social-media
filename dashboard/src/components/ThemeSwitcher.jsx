import { useTranslation } from 'react-i18next';
import { Monitor, Moon, Sun } from 'lucide-react';
import { THEME_PREFERENCES, useThemePreference } from '../lib/theme.js';

const ICONS = { system: Monitor, light: Sun, dark: Moon };

// System / Light / Dark. `compact` (the collapsed sidebar rail) shows one
// button that cycles through the three, labelled with the current choice.
export default function ThemeSwitcher({ compact = false }) {
  const { t } = useTranslation('nav');
  const [preference, setPreference] = useThemePreference();

  if (compact) {
    const Icon = ICONS[preference];
    const next = THEME_PREFERENCES[(THEME_PREFERENCES.indexOf(preference) + 1) % THEME_PREFERENCES.length];
    const label = t('theme.current', { theme: t(`theme.${preference}`) });
    return (
      <button
        type="button"
        className="theme-switcher-cycle"
        onClick={() => setPreference(next)}
        title={label}
        aria-label={label}
      >
        <Icon size={16} aria-hidden="true" />
      </button>
    );
  }

  return (
    <div className="theme-switcher" role="group" aria-label={t('theme.label')}>
      <span className="theme-switcher-label" aria-hidden="true">{t('theme.label')}</span>
      {THEME_PREFERENCES.map((value) => {
        const Icon = ICONS[value];
        const active = preference === value;
        return (
          <button
            key={value}
            type="button"
            className={`theme-switcher-option${active ? ' is-active' : ''}`}
            aria-pressed={active}
            title={t(`theme.${value}`)}
            aria-label={t(`theme.${value}`)}
            onClick={() => setPreference(value)}
          >
            <Icon size={14} aria-hidden="true" />
          </button>
        );
      })}
    </div>
  );
}
