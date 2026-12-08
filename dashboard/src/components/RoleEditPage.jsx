import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate, useParams, Link } from 'react-router-dom';
import { Pencil, ShieldAlert, ArrowLeft } from 'lucide-react';
import RoleForm from './RoleForm';
import { listRoles, listPermissions, updateRole } from '../api/adminApi.js';
import { translateApiError } from '../lib/apiError.js';

// Edit-only: loads one existing role and its permission set and saves changes
// back to it. Creating a new role lives in RoleCreatePage.
export default function RoleEditPage() {
  const { t } = useTranslation('admin');
  const { t: tErrors } = useTranslation('errors');
  const navigate = useNavigate();
  const { roleId } = useParams();
  const [permissions, setPermissions] = useState([]);
  const [role, setRole] = useState(null);
  const [value, setValue] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    (async () => {
      setLoading(true);
      setLoadError(null);
      try {
        const [rolesData, permsData] = await Promise.all([listRoles(), listPermissions()]);
        const roleList = Array.isArray(rolesData?.roles) ? rolesData.roles : [];
        const found = roleList.find((item) => String(item.id) === String(roleId)) || null;

        setPermissions(Array.isArray(permsData?.permissions) ? permsData.permissions : []);
        setRole(found);
        setValue(
          found
            ? { name: found.name, description: found.description || '', permissions: [...(found.permissions || [])] }
            : null
        );
      } catch (err) {
        setLoadError(err);
      } finally {
        setLoading(false);
      }
    })();
  }, [roleId]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!role) return;
    setError('');
    setSubmitting(true);
    try {
      await updateRole(role.id, value);
      navigate('/admin/roles');
    } catch (err) {
      setError(translateApiError(tErrors, err));
    } finally {
      setSubmitting(false);
    }
  };

  if (!loading && !role) {
    return (
      <div className="admin-page-shell">
        <div className="glass-card" style={{ maxWidth: 960, margin: '0 auto' }}>
          <div className="admin-empty-state" style={{ padding: '34px 20px' }}>
            <div className="admin-empty-state-icon">
              <ShieldAlert size={18} />
            </div>
            <strong>{t('notFound.roleTitle')}</strong>
            <span dir="auto">{loadError ? translateApiError(tErrors, loadError) : t('notFound.hint')}</span>
            <Link to="/admin/roles" className="btn-primary" style={{ marginTop: 8, textDecoration: 'none' }}>
              <ArrowLeft size={16} className="rtl-mirror" /> {t('notFound.backToRoles')}
            </Link>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="admin-page-shell">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker">
            <Pencil size={14} /> {t('kickers.accessControl')}
          </div>
          <h1 className="admin-page-title">
            {t('roles.edit.title')}
            {role && <>: <span dir="auto">{role.name}</span></>}
          </h1>
          <p className="admin-page-subtitle">{t('roles.edit.subtitle')}</p>
        </div>
      </div>

      {loadError && (
        <div className="panel-chip" style={{ background: 'var(--negative-tint)', color: 'var(--negative)', marginBottom: 16 }} dir="auto">
          {translateApiError(tErrors, loadError)}
        </div>
      )}

      {loading && (
        <div className="glass-card" style={{ display: 'flex', alignItems: 'center', gap: 10, color: 'var(--text-light)' }}>
          <div className="loading-spinner" /> {t('roles.edit.loading')}
        </div>
      )}

      {!loading && value && (
        <RoleForm
          value={value}
          onChange={setValue}
          permissions={permissions}
          fullAccess={Boolean(role?.full_access)}
          submitLabel={t('roles.edit.submitLabel')}
          submitting={submitting}
          error={error}
          onSubmit={handleSubmit}
          onCancel={() => navigate('/admin/roles')}
        />
      )}
    </div>
  );
}
