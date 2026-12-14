import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Outlet, useLocation } from 'react-router-dom';
import { Menu } from 'lucide-react';
import Sidebar from './Sidebar';

const COLLAPSE_STORAGE_KEY = 'strata.sidebarCollapsed';
// Must match the `max-width: 960px` drawer breakpoint in styles/index.css.
const MOBILE_QUERY = '(max-width: 960px)';

function useIsMobile(onLeaveMobile) {
  const [matches, setMatches] = useState(() => (
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia(MOBILE_QUERY).matches
      : false
  ));
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const query = window.matchMedia(MOBILE_QUERY);
    const update = () => {
      setMatches(query.matches);
      if (!query.matches) onLeaveMobile?.();
    };
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, [onLeaveMobile]);
  return matches;
}

export default function AppShell() {
  const { t } = useTranslation('common');
  const location = useLocation();
  const [collapsed, setCollapsed] = useState(() => {
    if (typeof window === 'undefined') return false;
    return window.localStorage.getItem(COLLAPSE_STORAGE_KEY) === '1';
  });
  const [mobileOpen, setMobileOpen] = useState(false);
  // A drawer left open while resizing to desktop is closed.
  const closeDrawer = useCallback(() => setMobileOpen(false), []);
  const isMobile = useIsMobile(closeDrawer);
  const menuButtonRef = useRef(null);
  const closeButtonRef = useRef(null);
  const wasOpenRef = useRef(false);

  useEffect(() => {
    if (typeof window !== 'undefined') {
      window.localStorage.setItem(COLLAPSE_STORAGE_KEY, collapsed ? '1' : '0');
    }
  }, [collapsed]);

  useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname]);

  // Opening moves focus into the drawer; dismissing (close button, backdrop,
  // Escape or a link) returns it to the menu button.
  useEffect(() => {
    if (mobileOpen) {
      closeButtonRef.current?.focus();
    } else if (wasOpenRef.current) {
      menuButtonRef.current?.focus();
    }
    wasOpenRef.current = mobileOpen;
  }, [mobileOpen]);

  useEffect(() => {
    if (!mobileOpen) return undefined;
    const onKeyDown = (event) => {
      if (event.key === 'Escape') setMobileOpen(false);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [mobileOpen]);

  const drawerOpen = isMobile && mobileOpen;

  return (
    <div className={`app-shell${collapsed ? ' app-shell-collapsed' : ''}`}>
      <div className="bg-pattern"></div>

      {/* Mobile only (CSS): a slim bar so the menu button sits above the
          page instead of floating over its heading. */}
      <header className="mobile-topbar" inert={drawerOpen}>
        {!mobileOpen && (
          <button
            type="button"
            ref={menuButtonRef}
            className="mobile-nav-toggle"
            aria-expanded={false}
            aria-controls="app-sidebar"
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
        closeButtonRef={closeButtonRef}
        // A closed drawer is only translated off-screen; inert keeps its
        // links and buttons out of the Tab order and the accessibility tree.
        inert={isMobile && !mobileOpen}
      />

      <main className="main-content" inert={drawerOpen}>
        <Outlet />
      </main>
    </div>
  );
}
