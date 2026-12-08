import { useId, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Upload, FolderInput, PenLine, ArrowLeft, X } from 'lucide-react';
import Dialog from '../Dialog.jsx';
import { createManualArticle } from '../../api/projectDocumentsApi.js';

const EMPTY_ARTICLE = { title: '', text: '', summary: '', publisher: '', url: '', author: '', published: '' };

// The backend's validation codes for this form (project_documents_api.py's
// _manual_article_record). Each carries the payload key in `params.field`,
// which is turned into the label the operator sees, in their language.
const MANUAL_ARTICLE_ERRORS = new Set([
  'manual_article_invalid_payload',
  'manual_article_text_required',
  'manual_article_field_not_text',
  'manual_article_field_too_long',
  'manual_article_invalid_url',
]);

// Lets the user pick between a file picker, a folder picker, and writing an
// article by hand. Every option goes through the project-documents pipeline
// (see ArticlesPage's finishDocumentImport), which is project-scoped, so
// nothing can be imported until a specific project is chosen above.
//
// The written article is saved here, not by the page, so a validation error
// from the backend shows in the form with the operator's text still in it;
// only once it is saved does the page take over (onManualArticleCreated)
// and follow it through reading, approval and the import banner.
export default function ImportOptionsModal({
  open, hasProject, projectId, disabled, onClose, onChooseFiles, onChooseFolder, onManualArticleCreated,
}) {
  const { t, i18n } = useTranslation(['articles', 'common']);
  const titleId = useId();
  const messageId = useId();
  const fieldId = useId();
  const firstOptionRef = useRef(null);
  const [mode, setMode] = useState('options');
  const [article, setArticle] = useState(EMPTY_ARTICLE);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const [wasOpen, setWasOpen] = useState(open);

  // Every open starts on the option list; a draft survives closing the
  // dialog by accident, but not a successful save. Reset while rendering
  // (React's "adjusting state when a prop changes"), not in an effect.
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setMode('options');
      setError('');
    }
  }

  if (!open) return null;

  const update = (name) => (event) => setArticle((current) => ({ ...current, [name]: event.target.value }));
  const canSave = hasProject && !disabled && !saving && article.text.trim().length > 0;

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (!canSave) return;
    setSaving(true);
    setError('');
    try {
      const { documents } = await createManualArticle(projectId, article);
      setArticle(EMPTY_ARTICLE);
      onManualArticleCreated?.(documents || []);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  const errorMessage = (err) => {
    if (err?.code && MANUAL_ARTICLE_ERRORS.has(err.code)) {
      const { field: name, limit } = err.params || {};
      return t(`manualArticle.errors.${err.code}`, {
        field: name && EMPTY_ARTICLE[name] !== undefined ? t(`manualArticle.fields.${name}`) : '',
        limit: typeof limit === 'number' ? new Intl.NumberFormat(i18n.language).format(limit) : limit,
      });
    }
    return err?.message || t('manualArticle.saveFailed');
  };

  const field = (name, { type = 'text', required = false, multiline = false, rows = 3 } = {}) => {
    const id = `${fieldId}-${name}`;
    const common = {
      id,
      value: article[name],
      onChange: update(name),
      disabled: saving,
      required,
      dir: type === 'url' || type === 'date' ? 'ltr' : 'auto',
    };
    return (
      <div className={`manual-article-field manual-article-field-${name}`}>
        <label htmlFor={id}>
          {t(`manualArticle.fields.${name}`)}
          {required ? <span aria-hidden="true"> *</span> : <span className="manual-article-optional"> {t('manualArticle.optional')}</span>}
        </label>
        {multiline ? <textarea rows={rows} {...common} /> : <input type={type} {...common} />}
      </div>
    );
  };

  return (
    <Dialog
      titleId={titleId}
      descriptionId={messageId}
      onClose={onClose}
      busy={saving}
      initialFocusRef={firstOptionRef}
      className={mode === 'manual' ? 'confirm-modal manual-article-dialog' : 'confirm-modal'}
    >
      <div className="confirm-modal-header">
        <div className="manual-article-heading">
          {mode === 'manual' ? (
            <button
              type="button"
              className="confirm-modal-close"
              onClick={() => { setMode('options'); setError(''); }}
              disabled={saving}
              aria-label={t('manualArticle.back')}
            >
              <ArrowLeft size={18} className="flip-rtl" />
            </button>
          ) : null}
          <h2 id={titleId} className="confirm-modal-title">
            {mode === 'manual' ? t('manualArticle.title') : t('importModal.title')}
          </h2>
        </div>
        <button type="button" className="confirm-modal-close" onClick={onClose} disabled={saving} aria-label={t('common:a11y.closeDialog')}>
          <X size={18} />
        </button>
      </div>

      {mode === 'options' ? (
        <>
          <p id={messageId} className="confirm-modal-message">
            {hasProject
              ? t('importModal.messageWithProject')
              : t('importModal.messageNoProject')}
          </p>

          <div className="import-options-list">
            <button ref={firstOptionRef} type="button" className="import-option-card" onClick={onChooseFiles} disabled={disabled || !hasProject}>
              <span className="import-option-icon">
                <Upload size={20} />
              </span>
              <span className="import-option-copy">
                <strong>{t('importModal.uploadFiles')}</strong>
                <span>{t('importModal.uploadFilesHint')}</span>
              </span>
            </button>
            <button type="button" className="import-option-card" onClick={onChooseFolder} disabled={disabled || !hasProject}>
              <span className="import-option-icon">
                <FolderInput size={20} />
              </span>
              <span className="import-option-copy">
                <strong>{t('importModal.uploadFolder')}</strong>
                <span>{t('importModal.uploadFolderHint')}</span>
              </span>
            </button>
            <button type="button" className="import-option-card" onClick={() => setMode('manual')} disabled={disabled || !hasProject}>
              <span className="import-option-icon">
                <PenLine size={20} />
              </span>
              <span className="import-option-copy">
                <strong>{t('importModal.writeArticle')}</strong>
                <span>{t('importModal.writeArticleHint')}</span>
              </span>
            </button>
          </div>
        </>
      ) : (
        <form className="manual-article-form" onSubmit={handleSubmit} noValidate>
          <p id={messageId} className="confirm-modal-message">{t('manualArticle.message')}</p>

          {field('title')}
          {field('text', { required: true, multiline: true, rows: 8 })}
          {field('summary', { multiline: true, rows: 2 })}
          <div className="manual-article-row">
            {field('publisher')}
            {field('author')}
          </div>
          <div className="manual-article-row">
            {field('url', { type: 'url' })}
            {field('published', { type: 'date' })}
          </div>

          {error ? <p className="remove-articles-error" role="alert">{error}</p> : null}

          <div className="confirm-modal-actions">
            <button type="button" className="btn-secondary" onClick={onClose} disabled={saving}>
              {t('common:actions.cancel')}
            </button>
            <button type="submit" className="btn-primary" disabled={!canSave}>
              {saving ? t('manualArticle.saving') : t('manualArticle.submit')}
            </button>
          </div>
        </form>
      )}
    </Dialog>
  );
}
