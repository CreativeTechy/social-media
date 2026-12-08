import { useTranslation } from 'react-i18next';
import { ShieldAlert, ShieldCheck, ShieldQuestion, ShieldHalf, MessageSquare } from 'lucide-react';
import { CERTAINTY_LEVELS } from '../../lib/certainty.js';

const ICONS = {
  confirmed: ShieldCheck,
  likely: ShieldHalf,
  unverified: ShieldQuestion,
  disputed: ShieldAlert,
  not_checkable: MessageSquare,
};

// An article's certainty label (null until the project's first recompute,
// and for articles listed outside a project, which have no label).
export default function CertaintyBadge({ certainty, size }) {
  const { t } = useTranslation('articles');
  const level = certainty?.level;
  if (!CERTAINTY_LEVELS.includes(level)) return null;
  const Icon = ICONS[level];
  return (
    <span
      className={`badge certainty-badge ${level}${size === 'large' ? ' large' : ''}`}
      title={t('certainty.badgeTitle', { hint: t(`certainty.levelHints.${level}`) })}
    >
      <Icon size={size === 'large' ? 15 : 12} aria-hidden="true" /> {t(`certainty.levels.${level}`)}
    </span>
  );
}
