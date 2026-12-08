import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Outlet, useLocation } from 'react-router-dom';
import { Menu } from 'lucide-react';
import Sidebar from './Sidebar';

const COLLAPSE_STORAGE_KEY = 'strata.sidebarCollapsed';

export default function AppShell() {
  const { t } = useTranslation('common');
  const location = useLocation();
  const [collapsed, setCollapsed] = useState(() => {
    if (typeof window === 'undefined') return false;
    return window.localStorage.getItem(COLLAPSE_STORAGE_KEY) === '1';
  });
  const [mobileOpen, setMobileOpen] = useState(false);

  useEffect(() => {
    if (typeof window !== 'undefined') {
      window.localStorage.setItem(COLLAPSE_STORAGE_KEY, collapsed ? '1' : '0');
    }
  }, [collapsed]);

  useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname]);

  return (
    <div className={`app-shell${collapsed ? ' app-shell-collapsed' : ''}`}>
      <div className="bg-pattern"></div>

      {/* Mobile only (CSS): a slim bar so the menu button sits above the
          page instead of floating over its heading. */}
      <header className="mobile-topbar">
        {!mobileOpen && (
          <button
            type="button"
            className="mobile-nav-toggle"
            onClick={() => setMobileOpen(true)}
            aria-label={t('actions.openNavigation')}
          >
            <Menu size={20} aria-hidden="true" />
          </button>
        )}
        <span className="mobile-topbar-brand">
          <img className="sidebar-brand-logo" src="/favicon.png" alt="" />
          {t('app.name')}
        </span>
      </header>

      {mobileOpen && <div className="sidebar-backdrop" onClick={() => setMobileOpen(false)} />}

      <Sidebar
        collapsed={collapsed}
        onToggleCollapse={() => setCollapsed((value) => !value)}
        mobileOpen={mobileOpen}
        onCloseMobile={() => setMobileOpen(false)}
      />

      <main className="main-content">
        <Outlet />
      </main>
    </div>
  );
}
