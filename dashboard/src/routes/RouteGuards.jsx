// Route-level guards used by App.jsx's <Routes> tree: RequireAuth gates
// everything behind a session, RequirePermission additionally gates one
// route behind a specific permission key once a session exists.

import { Navigate, Outlet, useLocation } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../auth/useAuth.js';

export function RequireAuth() {
  const { user, loading } = useAuth();
  const location = useLocation();
  if (loading) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', minHeight: '100vh' }}>
        Loading...
      </div>
    );
  }
  if (!user) {
    return <Navigate to="/login" replace state={{ from: location }} />;
  }
  return <Outlet />;
}

/** `permissions`: every one is needed; `anyOf`: at least one is. The page
 *  is never rendered without them - the API refuses the same calls anyway,
 *  this keeps a deep link from opening a page of errors. */
export function RequirePermission({ permissions = [], anyOf = null, children }) {
  const { hasPermission } = useAuth();
  const { t } = useTranslation('common');
  const allowed = hasPermission(...permissions)
    && (!anyOf || anyOf.some((key) => hasPermission(key)));
  if (!allowed) {
    return (
      <div style={{ padding: 60, textAlign: 'center' }} role="alert">
        <h2>{t('accessDenied.title')}</h2>
        <p className="subtitle">{t('accessDenied.body')}</p>
      </div>
    );
  }
  return children;
}

// Where `/` (and an unknown path) lands: the dashboard for anyone who can read
// articles, else the first module this user's role opens, so a role limited
// to, say, Under Scope never starts on an "Access denied" page.
const HOME_CANDIDATES = [
  ['/dashboard', 'articles.view'],
  ['/projects', 'projects.view'],
  ['/competitors', 'competitors.view'],
  ['/collection', 'collection.view'],
  ['/under-scope', 'verify.view'],
  ['/runs', 'pipeline.view'],
  ['/admin/settings', 'settings.view'],
  ['/admin/users', 'users.view'],
];

export function HomeRedirect() {
  const { hasPermission } = useAuth();
  const target = HOME_CANDIDATES.find(([, key]) => hasPermission(key))?.[0] || '/dashboard';
  return <Navigate to={target} replace />;
}
