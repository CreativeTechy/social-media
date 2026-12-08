import { useTranslation } from 'react-i18next';
import { CheckCircle2, Loader2, XCircle } from 'lucide-react';

const ICONS = { done: CheckCircle2, failed: XCircle, running: Loader2 };

/** A run's status as an icon + word (or only the icon, `compact`). */
export default function RunStatus({ status, compact = false }) {
  const { t } = useTranslation('admin');
  const Icon = ICONS[status] || Loader2;
  const label = t(`scheduledReports.status.${status}`);
  return (
    <span className={`sr-run-status sr-run-status-${status}${compact ? ' sr-run-status-compact' : ''}`}
          title={compact ? label : undefined}>
      <Icon size={compact ? 18 : 14} aria-hidden="true" className={status === 'running' ? 'sr-spin' : undefined} />
      {compact ? <span className="sr-visually-hidden">{label}</span> : label}
    </span>
  );
}
