import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { getCollectionHealth } from '../../api/collectionApi.js';
import { formatDateTime } from '../../lib/i18nFormat.js';

const POLL_MS = 15000;

/**
 * Whether online collection can actually run right now: turned off on the
 * server, on but no worker alive, a stale run, or healthy. Shown above the
 * Collection page so "Collect now" never looks like it silently did nothing.
 */
export default function CollectionHealthBanner({ onStatus }) {
  const { t, i18n } = useTranslation('collection');
  const [health, setHealth] = useState(null);

  useEffect(() => {
    let cancelled = false;
    const load = () => getCollectionHealth()
      .then((body) => {
        if (cancelled) return;
        setHealth(body);
        onStatus?.(body.status);
      })
      .catch(() => { if (!cancelled) setHealth(null); });
    load();
    const timer = window.setInterval(load, POLL_MS);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [onStatus]);

  if (!health?.status) return null;
  if (health.status === 'ok') {
    const worker = (health.workers || []).find((w) => w.alive);
    return (
      <p className="collection-health collection-health--ok" role="status">
        {t('health.ok', { worker: worker?.worker_id ?? '' })}
        {health.schedule?.next_run_at
          ? ` ${t('health.nextScheduled', { when: formatDateTime(health.schedule.next_run_at, i18n.language) })}`
          : ''}
      </p>
    );
  }
  return (
    <p className={`collection-health collection-health--${health.status}`} role="status">
      {t(`health.${health.status}`, { count: health.queue?.stale ?? 0 })}
    </p>
  );
}
