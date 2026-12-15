import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  LayoutDashboard,
  BarChart3,
  MessageSquare,
  Newspaper,
  Map as MapIcon,
  ScanSearch,
  ScanEye,
  CalendarDays,
  Radar,
  Users,
  UsersRound,
  Siren,
  Swords,
  ShieldCheck,
  Link2,
  Settings,
  LogOut,
  ChevronsLeft,
  ChevronsRight,
  ChevronDown,
  Tags,
  CalendarClock,
  ScrollText,
  ClipboardList,
  ListChecks,
  SatelliteDish,
  Rss,
  X,
} from 'lucide-react';
import { NavLink, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '../auth/useAuth.js';
import { transferableIntelligenceScope } from '../lib/intelligenceScope.js';
import { isPageShown, usePageVisibility } from '../lib/pageVisibility.js';
import ThemeSwitcher from './ThemeSwitcher.jsx';
import LanguageSwitcher from './LanguageSwitcher';

// Grouped by the question each page answers, so no section grows into one
// long flat list: "Overview" is the headline read (dashboard, reports, ask);
// "Coverage" is who wrote what (articles, outlets, the actors named);
// "Events & places" is what happened where (incidents, events, map);
// "Monitoring" is the ongoing watch programs (opinion monitor, competitor
// analysis). An item with a `page` is optional and shown only when the
// Settings page turns it on (lib/pageVisibility.js). Section/item ids are stable (never
// translated) - only labels are resolved through `t()` at render time, in
// buildNavSections() below, so localStorage's collapsed-section state and
// sectionDomId() stay keyed on an id that doesn't change with locale.
function buildNavSections(t) {
  return [
    {
      id: 'overview',
      label: t('sections.overview'),
      items: [
        { to: '/dashboard', label: t('items.dashboard'), icon: LayoutDashboard, permission: 'articles.view' },
        { to: '/reports', label: t('items.reports'), icon: BarChart3, permission: 'articles.view' },
        { to: '/newspaper', label: t('items.newspaper'), icon: ScrollText, permission: 'articles.view', page: 'newspaper' },
        { to: '/sunday-report', label: t('items.sundayReport'), icon: ClipboardList, permission: 'articles.view', page: 'sunday_report' },
        { to: '/intelligence', label: t('items.copilot'), icon: MessageSquare, permission: 'articles.view' },
      ],
    },
    {
      id: 'coverage',
      label: t('sections.coverage'),
      items: [
        { to: '/articles', label: t('items.articles'), icon: Newspaper, permission: 'articles.view' },
        // Crawl targets (strata-scraper's Source Manager).
        { to: '/sources', label: t('items.sources'), icon: Rss, permission: 'sources.view' },
        { to: '/news-collector', label: t('items.newsCollector'), icon: SatelliteDish, permission: 'collection.view' },
        { to: '/actors', label: t('items.actors'), icon: UsersRound, permission: 'articles.view' },
      ],
    },
    {
      id: 'events',
      label: t('sections.events'),
      items: [
        { to: '/incidents', label: t('items.incidents'), icon: Siren, permission: 'articles.view', page: 'incidents' },
        { to: '/events', label: t('items.events'), icon: Swords, permission: 'articles.view', page: 'events' },
        { to: '/map', label: t('items.map'), icon: MapIcon, permission: 'articles.view' },
      ],
    },
    {
      id: 'monitoring',
      label: t('sections.monitoring'),
      items: [
        { to: '/projects', label: t('items.opinionMonitor'), icon: CalendarDays, permission: 'projects.view' },
        { to: '/competitors', label: t('items.competitorAnalysis'), icon: Radar, permission: 'competitors.view' },
      ],
    },
    {
      id: 'analysis',
      label: t('sections.analysis'),
      items: [
        { to: '/under-scope', label: t('items.underScope'), icon: ScanEye, permission: 'verify.view' },
        // The one place to start a run and see every run's history.
        { to: '/runs', label: t('items.runs'), icon: ListChecks, anyPermission: ['pipeline.view', 'collection.view'] },
        { to: '/analysis', label: t('items.performanceLogs'), icon: ScanSearch, permission: 'pipeline.view' },
      ],
    },
    {
      id: 'admin',
      label: t('sections.admin'),
      items: [
        { to: '/admin/users', label: t('items.users'), icon: Users, permission: 'users.view' },
        { to: '/admin/roles', label: t('items.roles'), icon: ShieldCheck, permission: 'roles.view' },
        { to: '/admin/project-linkage', label: t('items.projectAccess'), icon: Link2, permission: 'projects.link_users' },
        { to: '/admin/event-types', label: t('items.eventTypes'), icon: Tags, permission: 'settings.view', page: 'event_types' },
        { to: '/admin/scheduled-reports', label: t('items.scheduledReports'), icon: CalendarClock, permission: 'settings.view', page: 'scheduled_reports' },
        { to: '/admin/settings', label: t('items.settings'), icon: Settings, permission: 'settings.view' },
      ],
    },
  ];
}

const SECTION_STATE_KEY = 'strata.sidebarSections';

function loadSectionState() {
  if (typeof window === 'undefined') return {};
  try {
    return JSON.parse(window.localStorage.getItem(SECTION_STATE_KEY)) || {};
  } catch {
    return {};
  }
}

function sectionDomId(id) {
  return `sidebar-section-${id}`;
}

export default function Sidebar({
  collapsed = false,
  onToggleCollapse = () => {},
  mobileOpen = false,
  onCloseMobile = () => {},
  closeButtonRef = null,
  inert = false,
}) {
  const { t } = useTranslation(['nav', 'common']);
  const { user, hasPermission, logout } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [openSections, setOpenSections] = useState(loadSectionState);
  const { pages } = usePageVisibility();
  const navSections = buildNavSections(t);
  const isScopePage = ['/dashboard', '/reports'].includes(location.pathname);

  // On mobile the drawer always renders fully expanded; only the desktop rail collapses.
  const showCollapsed = collapsed && !mobileOpen;

  // Sections default to open unless the user has explicitly collapsed them before.
  const isSectionOpen = (id) => openSections[id] !== false;

  const toggleSection = (id) => {
    setOpenSections((prev) => {
      const next = { ...prev, [id]: !(prev[id] !== false) };
      if (typeof window !== 'undefined') {
        window.localStorage.setItem(SECTION_STATE_KEY, JSON.stringify(next));
      }
      return next;
    });
  };

  const handleLogout = async () => {
    await logout();
    navigate('/login', { replace: true });
  };

  const initials = user?.username
    ? user.username.trim().slice(0, 2).toUpperCase()
    : '?';

  return (
    <div
      id="app-sidebar"
      inert={inert}
      className={`sidebar${showCollapsed ? ' sidebar-collapsed' : ''}${mobileOpen ? ' sidebar-mobile-open' : ''}`}
    >
      <div className="sidebar-header">
        <div className="sidebar-brand">
          <img className="sidebar-brand-logo" src="/favicon.png" alt={showCollapsed ? t('common:app.name') : ''} />
          {!showCollapsed && (
            <div className="sidebar-brand-text">
              <h1 className="title">{t('common:app.name')}</h1>
              <p className="subtitle">{t('brand.subtitle')}</p>
            </div>
          )}
        </div>
        <button
          type="button"
          ref={closeButtonRef}
          className="sidebar-toggle-btn"
          onClick={mobileOpen ? onCloseMobile : onToggleCollapse}
          title={mobileOpen ? t('toggle.closeNavigation') : (collapsed ? t('toggle.expandNavigation') : t('toggle.collapseNavigation'))}
          aria-label={mobileOpen ? t('toggle.closeNavigation') : (collapsed ? t('toggle.expandNavigation') : t('toggle.collapseNavigation'))}
        >
          {mobileOpen ? <X size={18} /> : (
            collapsed
              ? <ChevronsRight size={18} className="rtl-mirror" />
              : <ChevronsLeft size={18} className="rtl-mirror" />
          )}
        </button>
      </div>

      <nav className="sidebar-nav">
        {navSections.map((section) => {
          // A section with nothing the user may see should not leave a stray heading.
          const visible = section.items.filter((item) => (
            isPageShown(pages, item.page)
            && (!item.permission || hasPermission(item.permission))
            && (!item.anyPermission || item.anyPermission.some((key) => hasPermission(key)))
          ));
          if (!visible.length) return null;

          const links = visible.map(({ to, label, icon: Icon, end }) => {
            const carriesScope = ['/dashboard', '/reports'].includes(to);
            const destination = isScopePage && carriesScope
              ? { pathname: to, search: transferableIntelligenceScope(location.search) }
              : to;
            return (
            <NavLink
              key={to}
              to={destination}
              end={Boolean(end)}
              className={({ isActive }) => `sidebar-nav-link${isActive ? ' sidebar-nav-link-active' : ''}`}
              title={showCollapsed ? label : undefined}
              aria-label={showCollapsed ? label : undefined}
              onClick={onCloseMobile}
            >
              <Icon size={17} strokeWidth={1.75} aria-hidden="true" /> {!showCollapsed && <span>{label}</span>}
            </NavLink>
            );
          });

          // Collapsed desktop rail stays a flat icon list; no headers to toggle.
          if (showCollapsed) {
            return <React.Fragment key={section.id}>{links}</React.Fragment>;
          }

          const open = isSectionOpen(section.id);
          const domId = sectionDomId(section.id);
          return (
            <div className="sidebar-nav-group" key={section.id}>
              <button
                type="button"
                className="sidebar-nav-section"
                onClick={() => toggleSection(section.id)}
                aria-expanded={open}
                aria-controls={domId}
              >
                <span>{section.label}</span>
                <ChevronDown size={14} className={`sidebar-nav-chevron${open ? '' : ' sidebar-nav-chevron-closed'}`} />
              </button>
              {open && (
                <div className="sidebar-nav-items" id={domId}>
                  {links}
                </div>
              )}
            </div>
          );
        })}
      </nav>

      {user && (
        <div className="sidebar-profile">
          <div
            className="sidebar-profile-row"
            title={showCollapsed ? `${user.username} (${user.role})` : undefined}
          >
            <div className="sidebar-avatar">{initials}</div>
            {!showCollapsed && (
              <div className="sidebar-profile-meta">
                <span className="sidebar-profile-name" dir="auto">{user.username}</span>
                <span className={`panel-chip role-${user.role}`} dir="auto">{user.role}</span>
              </div>
            )}
          </div>
          <ThemeSwitcher compact={showCollapsed} />
          <LanguageSwitcher compact={showCollapsed} className="sidebar-language-switcher" />
          <button
            type="button"
            className="btn-secondary btn-ghost sidebar-logout"
            onClick={handleLogout}
            title={showCollapsed ? t('profile.logout') : undefined}
            aria-label={showCollapsed ? t('profile.logout') : undefined}
          >
            <LogOut size={16} aria-hidden="true" /> {!showCollapsed && t('profile.logout')}
          </button>
        </div>
      )}
    </div>
  );
}
