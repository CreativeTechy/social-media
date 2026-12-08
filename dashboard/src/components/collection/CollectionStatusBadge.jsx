import { useTranslation } from 'react-i18next';

/** A collection run's or source's status, worded in the interface language. */
export default function CollectionStatusBadge({ status }) {
  const { t } = useTranslation('collection');
  const key = status || 'unknown';
  return (
    <span className={`collection-status collection-status--${key}`}>
      {t(`status.${key}`, { defaultValue: key })}
    </span>
  );
}
