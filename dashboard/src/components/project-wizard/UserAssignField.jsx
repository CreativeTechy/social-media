import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { Search, Users } from 'lucide-react';
import { formatNumber } from '../../lib/i18nFormat.js';

export default function UserAssignField({ users, selectedIds, onToggle, query, onQueryChange, disabled }) {
  const { t, i18n } = useTranslation('projects');
  const visibleUsers = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return users;
    return users.filter((user) =>
      [user.username, user.email, user.role].filter(Boolean).some((value) => String(value).toLowerCase().includes(needle))
    );
  }, [users, query]);

  return (
    <div className="assign-sources-panel">
      <div className="assign-sources-header">
        <div>
          <div className="assign-sources-kicker">
            <Users size={12} style={{ verticalAlign: -1, marginRight: 4 }} /> {t('userAssign.kicker')}
          </div>
          <strong className="assign-sources-title">{t('userAssign.title')}</strong>
        </div>
        <div className="assign-sources-summary">
          <span className="panel-chip">{t('userAssign.selectedCount', { count: selectedIds.length, formattedCount: formatNumber(selectedIds.length, i18n.language) })}</span>
        </div>
      </div>

      <div className="assign-sources-toolbar">
        <label className="assign-sources-search">
          <Search size={14} />
          <input
            type="text"
            value={query}
            onChange={(e) => onQueryChange(e.target.value)}
            placeholder={t('userAssign.searchPlaceholder')}
            disabled={disabled}
          />
        </label>
      </div>

      <div className="assign-sources-list">
        {users.length === 0 ? (
          <div style={{ color: 'var(--text-light)', fontSize: '0.85rem' }}>
            {t('userAssign.noUsers')}
          </div>
        ) : visibleUsers.length === 0 ? (
          <div className="admin-empty-state" style={{ padding: '16px 10px' }}>
            <div className="admin-empty-state-icon" style={{ width: 36, height: 36 }}>
              <Search size={16} />
            </div>
            <strong>{t('userAssign.noMatchesTitle')}</strong>
            <span>{t('userAssign.noMatchesBody')}</span>
          </div>
        ) : (
          visibleUsers.map((user) => {
            const userId = Number(user.id);
            const isSelected = selectedIds.includes(userId);
            return (
              <label key={user.id} className={`assign-source-item ${isSelected ? 'selected' : ''}`}>
                <input
                  type="checkbox"
                  checked={isSelected}
                  onChange={() => onToggle(userId)}
                  disabled={disabled}
                />
                <div className="assign-source-copy">
                  <div className="assign-source-topline">
                    <strong className="assign-source-name project-term-name" dir="auto">{user.username}</strong>
                    <span className={`panel-chip role-${user.role}`}>{user.role}</span>
                  </div>
                  <div className="assign-source-url">{user.email || t('userAssign.noEmail')}</div>
                </div>
              </label>
            );
          })
        )}
      </div>
    </div>
  );
}
