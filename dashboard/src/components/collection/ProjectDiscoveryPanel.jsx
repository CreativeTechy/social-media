import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../../auth/useAuth.js';
import { acceptSuggestions, discoverSources, suggestMetadata } from '../../api/collectionSourcesApi.js';
import '../../styles/CollectionSources.css';

function errorMessage(t, err, fallbackKey) {
  if (err?.detail === 'collection_disabled') return t('discovery.errors.disabled');
  if (err?.detail === 'project_name_required') return t('discovery.errors.noName');
  return err?.message || t(fallbackKey);
}

function initialTermSelection(suggestions) {
  return {
    target_audience: false,
    keywords: new Set(suggestions.keywords || []),
    hashtags: new Set(suggestions.hashtags || []),
    // confirmed accounts start ticked; unconfirmed ones need a person.
    usernames: new Set(suggestions.usernames || []),
  };
}

/**
 * Discovery for one project: suggest terms (target audience, keywords,
 * hashtags, accounts) and collection sources from the project's own
 * metadata, then add only what the person ticks. Discovery requests never
 * change anything; "Add selected" does, through /discovery/accept, which is
 * idempotent. Hidden without projects.update; source checkboxes need
 * sources.create + sources.update.
 */
export default function ProjectDiscoveryPanel({ projectId, onSourcesChanged }) {
  const { t, i18n } = useTranslation('collectionSources');
  const locale = i18n.language;
  const { hasPermission } = useAuth();
  const canDiscover = hasPermission('projects.update');
  const canAddSources = hasPermission('sources.create') && hasPermission('sources.update');

  const [working, setWorking] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [terms, setTerms] = useState(null);
  const [termSelection, setTermSelection] = useState(null);
  const [sources, setSources] = useState(null);
  const [sourceSelection, setSourceSelection] = useState(new Set());
  const [forProject, setForProject] = useState(projectId);

  if (forProject !== projectId) {
    // A different project: drop the previous one's suggestions.
    setForProject(projectId);
    setTerms(null);
    setTermSelection(null);
    setSources(null);
    setSourceSelection(new Set());
    setError('');
    setMessage('');
  }

  if (!canDiscover || !projectId) return null;

  const askTerms = async () => {
    setWorking('terms');
    setError('');
    setMessage('');
    try {
      const result = await suggestMetadata(projectId, { locale });
      setTerms(result);
      setTermSelection(initialTermSelection(result));
    } catch (err) {
      setError(errorMessage(t, err, 'discovery.errors.failed'));
    } finally {
      setWorking('');
    }
  };

  const askSources = async () => {
    setWorking('sources');
    setError('');
    setMessage('');
    try {
      const result = await discoverSources(projectId, { locale });
      setSources(result);
      setSourceSelection(new Set());
    } catch (err) {
      setError(errorMessage(t, err, 'discovery.errors.failed'));
    } finally {
      setWorking('');
    }
  };

  const toggleTerm = (field, value) => setTermSelection((prev) => {
    const next = new Set(prev[field]);
    if (next.has(value)) next.delete(value);
    else next.add(value);
    return { ...prev, [field]: next };
  });

  const toggleSource = (url) => setSourceSelection((prev) => {
    const next = new Set(prev);
    if (next.has(url)) next.delete(url);
    else next.add(url);
    return next;
  });

  const accepted = () => {
    const body = { keywords: [], hashtags: [], usernames: [], sources: [] };
    if (termSelection) {
      body.keywords = [...termSelection.keywords];
      body.hashtags = [...termSelection.hashtags];
      body.usernames = [...termSelection.usernames];
      if (termSelection.target_audience && terms?.target_audience) body.target_audience = terms.target_audience;
    }
    if (sources && canAddSources) {
      body.sources = (sources.suggestions || [])
        .filter((s) => sourceSelection.has(s.url))
        .map(({ url, name, source_type: sourceType }) => ({ url, name, source_type: sourceType }));
    }
    return body;
  };

  const body = accepted();
  const nothingSelected = !body.keywords.length && !body.hashtags.length && !body.usernames.length
    && !body.target_audience && !body.sources.length;

  const add = async () => {
    if (nothingSelected) {
      setError(t('discovery.nothingSelected'));
      return;
    }
    setWorking('accept');
    setError('');
    try {
      const result = await acceptSuggestions(projectId, body);
      const added = result.added || {};
      const termCount = (added.keywords?.length || 0) + (added.hashtags?.length || 0) + (added.usernames?.length || 0);
      setMessage(t('discovery.added', {
        terms: termCount,
        created: result.sources?.created?.length || 0,
        linked: result.sources?.linked?.length || 0,
        skipped: result.sources?.skipped?.length || 0,
      }));
      if (body.sources.length && onSourcesChanged) onSourcesChanged(result.project_sources || []);
      const linkedUrls = new Set(body.sources.map((s) => s.url));
      if (sources) {
        setSources({
          ...sources,
          suggestions: sources.suggestions.map((s) => (linkedUrls.has(s.url) ? { ...s, linked: true } : s)),
        });
      }
      setSourceSelection(new Set());
      if (terms) setTermSelection({ target_audience: false, keywords: new Set(), hashtags: new Set(), usernames: new Set() });
    } catch (err) {
      setError(errorMessage(t, err, 'discovery.errors.accept'));
    } finally {
      setWorking('');
    }
  };

  const warnings = [...new Set([...(terms?.warnings || []), ...(sources?.warnings || [])])];
  const termGroup = (field, labelKey, values, extra = null) => (
    <div className="discovery-group">
      <h3>{t(labelKey)}</h3>
      {values.length === 0 && !extra && <p className="collection-empty">{t('discovery.noTerms')}</p>}
      <ul className="discovery-options">
        {values.map((value) => (
          <li key={value}>
            <label>
              <input type="checkbox" checked={termSelection[field].has(value)} onChange={() => toggleTerm(field, value)} />
              <span dir="auto">{value}</span>
            </label>
          </li>
        ))}
        {extra}
      </ul>
    </div>
  );

  return (
    <section className="collection-card discovery-panel" aria-labelledby="discovery-title">
      <h2 id="discovery-title">{t('discovery.title')}</h2>
      <p className="collection-muted">{t('discovery.intro')}</p>
      <div className="discovery-actions">
        <button type="button" onClick={askTerms} disabled={Boolean(working)}>
          {working === 'terms' ? t('discovery.working') : t('discovery.suggestTerms')}
        </button>
        <button type="button" onClick={askSources} disabled={Boolean(working)}>
          {working === 'sources' ? t('discovery.working') : t('discovery.findSources')}
        </button>
      </div>

      {error && <p className="collection-error" role="alert">{error}</p>}
      {warnings.map((w) => (
        <p key={w} className="discovery-notice">{t(`discovery.warnings.${w}`, { defaultValue: w })}</p>
      ))}

      {terms && termSelection && (
        <>
          <p className="collection-muted">{terms.grounded ? t('discovery.grounded') : t('discovery.ungrounded')}</p>
          {terms.target_audience && (
            <div className="discovery-group">
              <h3>{t('discovery.targetAudience')}</h3>
              <label>
                <input
                  type="checkbox"
                  checked={termSelection.target_audience}
                  onChange={() => setTermSelection((prev) => ({ ...prev, target_audience: !prev.target_audience }))}
                />
                <span dir="auto">{terms.target_audience}</span>
              </label>
            </div>
          )}
          {termGroup('keywords', 'discovery.keywords', terms.keywords || [])}
          {termGroup('hashtags', 'discovery.hashtags', terms.hashtags || [])}
          {termGroup('usernames', 'discovery.accounts', terms.usernames || [],
            (terms.pending_usernames || []).map((p) => (
              <li key={p.username}>
                <label title={t('discovery.pendingHelp')}>
                  <input type="checkbox" checked={termSelection.usernames.has(p.username)}
                    onChange={() => toggleTerm('usernames', p.username)} />
                  <span dir="ltr">{p.username}</span>
                  <span className="discovery-tag">{t('discovery.pending')}</span>
                </label>
              </li>
            )))}
          {(terms.pending_usernames || []).length > 0 && <p className="sources-help">{t('discovery.pendingHelp')}</p>}
        </>
      )}

      {sources && (
        <div className="discovery-group">
          <h3>{t('discovery.sources')}</h3>
          <p className="collection-muted">{sources.grounded ? t('discovery.grounded') : t('discovery.ungrounded')}</p>
          {!canAddSources && <p className="discovery-notice">{t('discovery.noSourcePermission')}</p>}
          {(sources.suggestions || []).length === 0 && <p className="collection-empty">{t('discovery.noSources')}</p>}
          <ul className="discovery-options discovery-options--rows">
            {(sources.suggestions || []).map((s) => (
              <li key={s.url}>
                <label>
                  {canAddSources && (
                    <input type="checkbox" disabled={s.linked} checked={s.linked || sourceSelection.has(s.url)}
                      onChange={() => toggleSource(s.url)} />
                  )}
                  <span className="discovery-source">
                    <strong dir="auto">{s.name}</strong>
                    <span className="collection-muted" dir="ltr">{s.url}</span>
                    <span className="collection-muted" dir="auto">{s.reason}</span>
                    <span>
                      <span className="discovery-tag">{t(`types.${s.source_type}`, { defaultValue: s.source_type })}</span>{' '}
                      <span className="discovery-tag">{t(`discovery.origins.${s.origin}`, { defaultValue: s.origin })}</span>{' '}
                      {s.verified
                        ? <span className="discovery-tag" title={t('discovery.verifiedTip')}>✓</span>
                        : <span className="discovery-tag">{t('discovery.unverified')}</span>}{' '}
                      {s.linked && <span className="discovery-tag">{t('discovery.linked')}</span>}
                      {!s.linked && s.existing_source_id && <span className="discovery-tag">{t('discovery.existing')}</span>}
                    </span>
                  </span>
                </label>
              </li>
            ))}
          </ul>
        </div>
      )}

      {(terms || sources) && (
        <div className="discovery-actions">
          <button type="button" onClick={add} disabled={Boolean(working) || nothingSelected}>
            {working === 'accept' ? t('discovery.adding') : t('discovery.add')}
          </button>
        </div>
      )}
      {message && <p className="discovery-success" role="status">{message}</p>}
    </section>
  );
}
