import { AlertOctagon, AlertTriangle, CheckCircle2, HelpCircle } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { formatNumber } from '../../lib/i18nFormat.js';
import { verdictTone } from './verifyFormat.js';

const ICONS = { danger: AlertOctagon, warn: AlertTriangle, ok: CheckCircle2, neutral: HelpCircle };

export function VerdictBadge({ verdict, size = 'sm' }) {
  const { t } = useTranslation('verify');
  if (!verdict) return null;
  const tone = verdictTone(verdict);
  const Icon = ICONS[tone];
  return (
    <span className={`verify-badge verify-tone-${tone} verify-badge-${size}`}>
      <Icon size={size === 'lg' ? 18 : 13} aria-hidden="true" />
      {t(`verdicts.${verdict}`, { defaultValue: verdict })}
    </span>
  );
}

export function ConfidenceMeter({ value, level }) {
  const { t, i18n } = useTranslation('verify');
  if (value == null) {
    return <span className="verify-muted">{t('confidence.label')}: {t('confidence.none')}</span>;
  }
  const pct = Math.round(value * 100);
  return (
    <div className="verify-confidence" title={`${pct}%`}>
      <span className="verify-confidence-label">
        {t('confidence.label')}: <strong>{t(`confidence.${level || 'low'}`)}</strong> <span className="ltr-isolate">({formatNumber(pct, i18n.language)}%)</span>
      </span>
      <span className="verify-confidence-track" aria-hidden="true">
        <span className="verify-confidence-fill" style={{ inlineSize: `${pct}%` }} />
      </span>
    </div>
  );
}
