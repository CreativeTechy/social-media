import { useTranslation } from 'react-i18next';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { formatNumber } from '../lib/i18nFormat.js';
import { pageNumbers } from '../lib/eventTypeEditing.js';

/**
 * "Showing 1–8 of 18" plus previous / page numbers / next, for the Event
 * types admin page's lists. Paging is client-side: both lists are short and
 * already fully loaded.
 */
export default function EventTypesPager({ page, pageSize, total, onChange, label }) {
  const { t, i18n } = useTranslation(['admin', 'common']);
  const lang = i18n.language;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  if (total <= pageSize) return null;
  const from = (page - 1) * pageSize + 1;
  const to = Math.min(total, page * pageSize);

  return (
    <nav className="etp" aria-label={label}>
      <span className="etp-range">
        {t('eventTypes.pagination.range', {
          from: formatNumber(from, lang), to: formatNumber(to, lang), total: formatNumber(total, lang),
        })}
      </span>
      <div className="etp-buttons">
        <button
          type="button" className="etp-btn" onClick={() => onChange(page - 1)} disabled={page === 1}
          aria-label={t('common:actions.previous')}
        >
          <ChevronLeft size={16} className="rtl-mirror" aria-hidden="true" />
        </button>
        {pageNumbers(page, totalPages).map((number, index) => (number === '...' ? (
          <span key={`gap-${index}`} className="etp-gap" aria-hidden="true">&hellip;</span>
        ) : (
          <button
            key={number} type="button"
            className={`etp-btn${number === page ? ' is-active' : ''}`}
            onClick={() => onChange(number)}
            aria-current={number === page ? 'page' : undefined}
            aria-label={t('eventTypes.pagination.page', { page: formatNumber(number, lang) })}
          >
            {formatNumber(number, lang)}
          </button>
        )))}
        <button
          type="button" className="etp-btn" onClick={() => onChange(page + 1)} disabled={page === totalPages}
          aria-label={t('common:actions.next')}
        >
          <ChevronRight size={16} className="rtl-mirror" aria-hidden="true" />
        </button>
      </div>
    </nav>
  );
}
