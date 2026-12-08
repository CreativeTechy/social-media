import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { ShieldPlus } from 'lucide-react';
import RoleForm from './RoleForm';
import { listPermissions, createRole } from '../api/adminApi.js';
import { translateApiError } from '../lib/apiError.js';

const emptyValue = { name: '', description: '', permissions: [] };

// Create-only: builds a brand new role and its permission set, then hands
// back to the roles list. Editing an existing role lives in RoleEditPage.
export default function RoleCreatePage() {
  const { t } = useTranslation('admin');
  const { t: tErrors } = useTranslation('errors');
  const navigate = useNavigate();
  const [permissions, setPermissions] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [value, setValue] = useState(emptyValue);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    (async () => {
      setLoading(true);
      setLoadError(null);
      try {
        const data = await listPermissions();
        setPermissions(Array.isArray(data?.permissions) ? data.permissions : []);
      } catch (err) {
        setLoadError(err);
      } finally {
        setLoading(false);
      }
    })();
  }, []);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    setSubmitting(true);
    try {
      await createRole(value);
      navigate('/admin/roles');
    } catch (err) {
      setError(translateApiError(tErrors, err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="admin-page-shell">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker">
            <ShieldPlus size={14} /> {t('kickers.accessControl')}
          </div>
          <h1 className="admin-page-title">{t('roles.create.title')}</h1>
          <p className="admin-page-subtitle">{t('roles.create.subtitle')}</p>
        </div>
      </div>

      {loadError && (
        <div className="panel-chip" style={{ background: 'var(--negative-tint)', color: 'var(--negative)', marginBottom: 16 }} dir="auto">
          {translateApiError(tErrors, loadError)}
        </div>
      )}

      {loading && (
        <div className="glass-card" style={{ display: 'flex', alignItems: 'center', gap: 10, color: 'var(--text-light)' }}>
          <div className="loading-spinner" /> {t('roles.create.loading')}
        </div>
      )}

      {!loading && (
        <RoleForm
          value={value}
          onChange={setValue}
          permissions={permissions}
          submitLabel={t('roles.create.submitLabel')}
          submitting={submitting}
          error={error}
          onSubmit={handleSubmit}
          onCancel={() => navigate('/admin/roles')}
        />
      )}
    </div>
  );
}
