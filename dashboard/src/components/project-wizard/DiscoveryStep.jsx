import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, Hash, KeyRound, PenLine, RefreshCw, Sparkles, UserRound, Users } from 'lucide-react';
import TermChipsField from './TermChipsField.jsx';
import ErrorBanner from './ErrorBanner.jsx';
import { suggestMetadata } from '../../api/collectionSourcesApi.js';
import { sanitizeTermArray } from '../../lib/projectHelpers.js';

/**
 * Wizard step "Discovery details" (strata-scraper's step 3): choose manual or
 * AI fill, then edit the project's target audience, X accounts, hashtags and
 * keywords. AI fill calls the project's own discovery endpoint
 * (`/discovery/metadata`, which needs COLLECTION_ENABLED) and only *fills the
 * form*: nothing is saved until Continue, and an unconfirmed X account is
 * offered, never added outright.
 */
export default function DiscoveryStep({
  stepNumber, draft, setDraft, projectId, collectionEnabled, disabled, saving, error, onError, onBack, onContinue,
}) {
  const { t, i18n } = useTranslation('projects');
  const [fillMode, setFillMode] = useState('manual');
  const [generating, setGenerating] = useState(false);
  const [pendingUsernames, setPendingUsernames] = useState([]);

  const fillByAi = async () => {
    if (!projectId || generating) return;
    setFillMode('ai');
    setGenerating(true);
    onError('');
    try {
      const s = await suggestMetadata(projectId, { locale: i18n.language });
      setPendingUsernames(Array.isArray(s?.pending_usernames) ? s.pending_usernames : []);
      setDraft((prev) => ({
        ...prev,
        target_audience: s?.target_audience || prev.target_audience,
        usernames: sanitizeTermArray([...(prev.usernames || []), ...(s?.usernames || [])]),
        hashtags: sanitizeTermArray([...(prev.hashtags || []), ...(s?.hashtags || [])]),
        keywords: sanitizeTermArray([...(prev.keywords || []), ...(s?.keywords || [])]),
      }));
    } catch (err) {
      onError(err?.detail === 'collection_disabled' ? t('wizard.collectionOff.aiDisabled') : (err?.message || t('wizard.discovery.aiFailed')));
    } finally {
      setGenerating(false);
    }
  };

  const confirmPending = (username) => {
    setDraft((prev) => ({ ...prev, usernames: sanitizeTermArray([...(prev.usernames || []), username]) }));
    setPendingUsernames((prev) => prev.filter((item) => item.username !== username));
  };

  const set = (field) => (values) => setDraft((prev) => ({ ...prev, [field]: values }));
  const busy = disabled || generating;

  const termCard = (field, Icon, label, placeholder, hint) => (
    <div className="dstep-card">
      <div className="dstep-card-head">
        <span className="dstep-icon" aria-hidden="true"><Icon size={16} /></span>
        <strong>{label}</strong>
        <span className="panel-chip dstep-count">{(draft[field] || []).length}</span>
      </div>
      <TermChipsField label="" placeholder={placeholder} values={draft[field] || []} onChange={set(field)} disabled={busy} hint={hint} />
    </div>
  );

  return (
    <div className="glass-card project-wizard-panel">
      <div className="panel-header-tight project-wizard-panel-header">
        <strong style={{ fontSize: '1rem' }}>{t('wizard.discovery.stepHeading', { step: stepNumber })}</strong>
        <span className="panel-chip">
          {fillMode === 'ai' ? t('wizard.discovery.fillAi') : t('wizard.discovery.fillManual')}
        </span>
      </div>

      {!collectionEnabled && (
        <div className="dstep-notice" role="note">
          <AlertTriangle size={16} aria-hidden="true" />
          <span>{t('wizard.collectionOff.notice')}</span>
        </div>
      )}

      <div className="dstep-modes" role="radiogroup" aria-label={t('wizard.discovery.stepHeading', { step: stepNumber })}>
        <button type="button" role="radio" aria-checked={fillMode === 'manual'}
          className={`dstep-mode${fillMode === 'manual' ? ' is-active' : ''}`}
          onClick={() => setFillMode('manual')} disabled={busy}>
          <span className="dstep-icon" aria-hidden="true"><PenLine size={18} /></span>
          <span className="dstep-mode-text">
            <strong>{t('wizard.discovery.fillManual')}</strong>
            <span>{t('wizard.discovery.manualHint')}</span>
          </span>
        </button>
        <button type="button" role="radio" aria-checked={fillMode === 'ai'}
          className={`dstep-mode${fillMode === 'ai' ? ' is-active' : ''}`}
          onClick={fillByAi} disabled={busy || !collectionEnabled || !projectId}>
          <span className="dstep-icon" aria-hidden="true">
            {generating ? <RefreshCw size={18} className="spin" /> : <Sparkles size={18} />}
          </span>
          <span className="dstep-mode-text">
            <strong>{generating ? t('wizard.discovery.generating') : t('wizard.discovery.fillAi')}</strong>
            <span>{t('wizard.discovery.aiHint')}</span>
          </span>
        </button>
      </div>

      <div className="project-wizard-form">
        <div className="dstep-card">
          <div className="dstep-card-head">
            <span className="dstep-icon" aria-hidden="true"><Users size={16} /></span>
            <strong>{t('wizard.discovery.targetAudienceLabel')}</strong>
          </div>
          <textarea
            className="source-input"
            rows={3}
            value={draft.target_audience}
            placeholder={t('wizard.discovery.targetAudiencePlaceholder')}
            onChange={(e) => setDraft((prev) => ({ ...prev, target_audience: e.target.value }))}
            disabled={busy}
            dir="auto"
            style={{ resize: 'vertical' }}
          />
        </div>

        {pendingUsernames.length > 0 && (
          <div className="dstep-notice dstep-notice-warn" role="note">
            <AlertTriangle size={16} aria-hidden="true" />
            <div style={{ display: 'grid', gap: 8 }}>
              <span>{t('wizard.discovery.pendingUsernamesHint')}</span>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {pendingUsernames.map((item) => (
                  <button key={item.username} type="button" className="btn-secondary" onClick={() => confirmPending(item.username)}
                    title={t(`wizard.discovery.pendingUsernameReason.${item.reason}`, { defaultValue: t('wizard.discovery.pendingUsernameReason.unchecked') })}>
                    <bdi>{item.username}</bdi> +
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}

        <div className="dstep-grid">
          {termCard('usernames', UserRound, t('wizard.discovery.xAccountsLabel'), t('wizard.discovery.xAccountsPlaceholder'))}
          {termCard('hashtags', Hash, t('wizard.discovery.hashtagsLabel'), t('wizard.discovery.hashtagsPlaceholder'))}
          {termCard('keywords', KeyRound, t('wizard.discovery.keywordsLabel'), t('wizard.discovery.keywordsPlaceholder'), t('wizard.discovery.keywordHint'))}
        </div>

        <ErrorBanner message={error} />

        <div className="project-wizard-nav-row">
          <button type="button" className="btn-secondary wizard-btn-back" onClick={onBack} disabled={busy || saving}>
            {t('common:actions.back')}
          </button>
          <button type="button" className="btn-primary wizard-btn-continue" onClick={onContinue} disabled={busy || saving}>
            {saving ? (<><RefreshCw size={16} className="spin" /> {t('wizard.discovery.saving')}</>) : t('wizard.actions.continue')}
          </button>
        </div>
      </div>
    </div>
  );
}
