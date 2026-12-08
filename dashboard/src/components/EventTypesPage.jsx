import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Tags, Pencil, Archive, RotateCcw } from 'lucide-react';
import { useAuth } from '../auth/useAuth.js';
import {
  archiveEventType, createEventType, listEventTypesForAdmin, restoreEventType, updateEventType,
} from '../api/eventTypesApi.js';
import { eventTypeColor, setCustomEventTypes, useEventTypes } from '../lib/eventTypes.js';
import { formatNumber } from '../lib/i18nFormat.js';
import { EMPTY_DRAFT, clampPage, draftFrom } from '../lib/eventTypeEditing.js';
import EventTypeForm from './EventTypeForm.jsx';
import BuiltinEventTypes from './BuiltinEventTypes.jsx';
import EventTypesPager from './EventTypesPager.jsx';

const CUSTOM_PAGE_SIZE = 8;
import '../styles/AdminUsers.css';
import '../styles/Settings.css';
import '../styles/EventTypes.css';

function payloadFrom(draft) {
  return {
    label_en: draft.label_en.trim(),
    label_ar: draft.label_ar.trim(),
    description: draft.description.trim(),
    aliases: draft.aliases,
    ...(draft.color ? { color: draft.color } : {}),
  };
}

/**
 * Admin > Event types: the built-in taxonomy (read-only) and the custom
 * types an operator adds on top of it (backend services/events/
 * event_types.py). Global - one list for every project. A custom type is
 * archived rather than deleted, because articles already labelled with it
 * keep it.
 */
export default function EventTypesPage() {
  const { t, i18n } = useTranslation(['admin', 'common']);
  const { hasPermission } = useAuth();
  const canUpdate = hasPermission('settings.update');
  useEventTypes();

  const [custom, setCustom] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [draft, setDraft] = useState(EMPTY_DRAFT);
  const [editingKey, setEditingKey] = useState(null);
  const [busy, setBusy] = useState(false);
  const [builtinUsage, setBuiltinUsage] = useState(null);
  const [activePage, setActivePage] = useState(1);
  const [archivedPage, setArchivedPage] = useState(1);
  const formRef = useRef(null);

  const apply = (data) => {
    const list = data?.custom || [];
    setCustom(list);
    if (data?.builtin_usage) setBuiltinUsage(data.builtin_usage);
    setCustomEventTypes(list);
  };

  useEffect(() => {
    let cancelled = false;
    listEventTypesForAdmin()
      .then((data) => { if (!cancelled) apply(data); })
      .catch((err) => { if (!cancelled) setError(err.message); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, []);

  const run = async (action, message) => {
    setError('');
    setNotice('');
    setBusy(true);
    try {
      await action();
      apply(await listEventTypesForAdmin());
      if (message) setNotice(message);
      return true;
    } catch (err) {
      setError(err.message);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const submit = async (submitted) => {
    const payload = payloadFrom(submitted);
    const ok = editingKey
      ? await run(() => updateEventType(editingKey, payload), t('eventTypes.saved'))
      : await run(() => createEventType(payload), t('eventTypes.created'));
    if (ok) {
      // Custom types list oldest first, so a new one is on the last page.
      if (!editingKey) setActivePage(Number.MAX_SAFE_INTEGER);
      setDraft(EMPTY_DRAFT);
      setEditingKey(null);
    }
  };

  const startEdit = (item) => {
    setEditingKey(item.key);
    setDraft(draftFrom(item));
    setError('');
    setNotice('');
    formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  const cancelEdit = () => {
    setEditingKey(null);
    setDraft(EMPTY_DRAFT);
  };

  const archive = (item) => {
    const confirmText = item.article_count
      ? t('eventTypes.confirmArchiveUsed', { label: item.label_en, count: item.article_count })
      : t('eventTypes.confirmArchive', { label: item.label_en });
    if (!window.confirm(confirmText)) return;
    if (editingKey === item.key) cancelEdit();
    run(() => archiveEventType(item.key), t('eventTypes.archived'));
  };

  const active = custom.filter((item) => !item.archived);
  const archived = custom.filter((item) => item.archived);
  const activeCurrent = clampPage(activePage, active.length, CUSTOM_PAGE_SIZE);
  const archivedCurrent = clampPage(archivedPage, archived.length, CUSTOM_PAGE_SIZE);
  const activeShown = active.slice((activeCurrent - 1) * CUSTOM_PAGE_SIZE, activeCurrent * CUSTOM_PAGE_SIZE);
  const archivedShown = archived.slice((archivedCurrent - 1) * CUSTOM_PAGE_SIZE, archivedCurrent * CUSTOM_PAGE_SIZE);

  const renderRow = (item) => (
    <tr
      key={item.key}
      className={item.archived ? 'event-types-row-archived' : (item.key === editingKey ? 'event-types-row-editing' : undefined)}
    >
      <td>
        <span className="event-type-name">
          <i className="event-type-swatch" style={{ background: item.color || eventTypeColor(item.key) }} aria-hidden="true" />
          <span>
            <strong dir="auto">{item.label_en}</strong>
            {item.label_ar ? <span className="event-type-label-ar" dir="rtl" lang="ar">{item.label_ar}</span> : null}
          </span>
        </span>
      </td>
      <td><code dir="ltr">{item.key}</code></td>
      <td className="admin-table-col-optional event-type-description" dir="auto">
        {item.description || <span className="subtitle">{t('eventTypes.noDescription')}</span>}
        {item.aliases?.length ? (
          <div className="event-type-aliases">
            {item.aliases.map((alias) => <span key={alias} className="panel-chip muted" dir="ltr">{alias}</span>)}
          </div>
        ) : null}
      </td>
      <td>{formatNumber(item.article_count || 0, i18n.language)}</td>
      <td>
        {canUpdate ? (
          <div className="admin-row-actions">
            {item.archived ? (
              <button type="button" className="btn-secondary" disabled={busy} onClick={() => run(() => restoreEventType(item.key), t('eventTypes.restored'))}>
                <RotateCcw size={14} /> {t('eventTypes.actions.restore')}
              </button>
            ) : (
              <>
                <button type="button" className="btn-secondary" disabled={busy} onClick={() => startEdit(item)}>
                  <Pencil size={14} /> {t('eventTypes.actions.edit')}
                </button>
                <button type="button" className="btn-secondary" disabled={busy} onClick={() => archive(item)}>
                  <Archive size={14} /> {t('eventTypes.actions.archive')}
                </button>
              </>
            )}
          </div>
        ) : (
          <span className="subtitle">{t('roles.table.viewOnly')}</span>
        )}
      </td>
    </tr>
  );

  const renderTable = (rows) => (
    <div className="glass-card table-scroll">
      <table className="event-types-table">
        <thead>
          <tr>
            <th>{t('eventTypes.columns.name')}</th>
            <th>{t('eventTypes.columns.key')}</th>
            <th className="admin-table-col-optional">{t('eventTypes.columns.description')}</th>
            <th>{t('eventTypes.columns.articles')}</th>
            <th>{t('eventTypes.columns.actions')}</th>
          </tr>
        </thead>
        <tbody>{rows.map(renderRow)}</tbody>
      </table>
    </div>
  );

  return (
    <div className="admin-page-shell">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker">
            <Tags size={14} /> {t('kickers.settings')}
          </div>
          <h1 className="admin-page-title">{t('eventTypes.title')}</h1>
          <p className="admin-page-subtitle">{t('eventTypes.subtitle')}</p>
        </div>
      </div>

      {error && (
        <div className="panel-chip" style={{ background: 'var(--negative-tint)', color: 'var(--negative)', marginBottom: 16 }} dir="auto">{error}</div>
      )}
      {notice && <div className="panel-chip success event-types-notice" role="status">{notice}</div>}

      {canUpdate && (
        <EventTypeForm
          ref={formRef}
          draft={draft}
          setDraft={setDraft}
          editingKey={editingKey}
          busy={busy}
          onSubmit={submit}
          onCancel={cancelEdit}
        />
      )}

      <BuiltinEventTypes usage={builtinUsage} />

      <section className="event-types-section" aria-labelledby="etc-title">
        <h2 id="etc-title" className="settings-section-title">
          <Tags size={14} aria-hidden="true" /> {t('eventTypes.customTitle', { count: active.length })}
        </h2>
        <p className="subtitle">{t('eventTypes.hints.custom')}</p>
        {loading ? (
          <div className="event-types-loading"><div className="loading-spinner" /> {t('eventTypes.loading')}</div>
        ) : active.length === 0 ? (
          <div className="glass-card admin-empty-state">
            <Tags size={22} className="admin-empty-state-icon" />
            <p>{t('eventTypes.empty')}</p>
          </div>
        ) : (
          <>
            {renderTable(activeShown)}
            <EventTypesPager
              page={activeCurrent} pageSize={CUSTOM_PAGE_SIZE} total={active.length}
              onChange={setActivePage} label={t('eventTypes.pagination.customLabel')}
            />
          </>
        )}
      </section>

      {archived.length > 0 && (
        <section className="event-types-section" aria-labelledby="eta-title">
          <h2 id="eta-title" className="settings-section-title">
            <Archive size={14} aria-hidden="true" /> {t('eventTypes.archivedTitle', { count: archived.length })}
          </h2>
          <p className="subtitle">{t('eventTypes.hints.archived')}</p>
          {renderTable(archivedShown)}
          <EventTypesPager
            page={archivedCurrent} pageSize={CUSTOM_PAGE_SIZE} total={archived.length}
            onChange={setArchivedPage} label={t('eventTypes.pagination.archivedLabel')}
          />
        </section>
      )}
    </div>
  );
}
