/** Previous / "page X of Y" / next, with a summary on the side - the
 *  competitor pages' pager (the study page's source distribution). `t` is the
 *  caller's, so it reads `common:` keys from any namespace. */

import { formatNumber } from '../lib/i18nFormat.js';

export function Pager({ t, locale, info, page, totalPages, onPageChange, style }) {
  return (
    <div className="cs-pagination" style={style}>
      <div className="cs-pagination-info">{info}</div>
      <div className="cs-pagination-controls">
        <button type="button" className="cs-btn cs-btn-sm"
          onClick={() => onPageChange(Math.max(1, page - 1))} disabled={page <= 1}>
          {t('common:actions.previous')}
        </button>
        <span className="cs-pill cs-pill-signal">
          {t('common:pagination.pageOfTotal', {
            page: formatNumber(page, locale), totalPages: formatNumber(totalPages, locale),
          })}
        </span>
        <button type="button" className="cs-btn cs-btn-sm"
          onClick={() => onPageChange(Math.min(totalPages, page + 1))} disabled={page >= totalPages}>
          {t('common:actions.next')}
        </button>
      </div>
    </div>
  );
}

export default Pager;
