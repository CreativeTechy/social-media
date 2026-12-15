import { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  ArrowDown, Bot, Check, Code2, Copy, Cpu, FileText, Gauge, Globe, Languages, ListOrdered, ScanSearch, Tags, Workflow,
} from 'lucide-react';
import { getNewsCollectorWorkflow } from '../api/newsCollectorApi.js';
import i18n from '../i18n/index.js';
import { formatLanguageName, formatNumber } from '../lib/i18nFormat.js';
import { resolveNewsCollectorProjectId } from '../lib/newsCollectorProject.js';
import NewsCollectorHeader, { NewsCollectorNoProjects } from './NewsCollectorHeader.jsx';
import '../styles/NewsCollector.css';

// What each stage runs on. Stored codes from services/news_collector/workflow.py;
// only the labels are translated.
const RUNS_ON_ICONS = { code: Code2, embedding: Cpu, llm: Bot };
const BACKEND_LABELS = { google_news: 'Google News', gdelt: 'GDELT', deepseek_search: 'DeepSeek' };
// NEWS_COLLECTOR_DISCOVERY_PROVIDER codes -> product names (not translated).
const DISCOVERY_LABELS = { deepseek: 'DeepSeek', openai: 'OpenAI', ollama: 'Ollama' };
const discoveryLabel = (provider) => DISCOVERY_LABELS[provider] || provider;

// Topic descriptions and indicator names/units come from the template files
// in storage/prompts/, in English. workflow.template.* holds their
// translations, and the English locale holds the template's exact wording, so
// the stored text is replaced only while it still is that wording: a
// description edited in a project's topics, or a template changed on the
// server, shows as written rather than as a translation of older text.
// (src/i18n/__tests__/newsCollectorTemplate.test.js keeps the copy in step.)
const englishT = i18n.getFixedT('en', 'newsCollector');
function templateText(t, key, stored) {
  if (!stored || englishT(key, { defaultValue: '' }) !== stored) return stored;
  return t(key);
}

function StageParams({ stage }) {
  const { t, i18n: { language: locale } } = useTranslation('newsCollector');
  const chips = Object.entries(stage.params || {}).map(([key, value]) => {
    let shown = value;
    if (key === 'backends') shown = (value || []).map((name) => BACKEND_LABELS[name] || name).join(' · ') || t('workflow.params.none');
    else if (key === 'discovery_provider') shown = value ? discoveryLabel(value) : t('workflow.params.off');
    else if (key === 'mode') shown = t(`workflow.screeningModes.${value}`, { defaultValue: value });
    else if (typeof value === 'boolean') shown = value ? t('workflow.params.on') : t('workflow.params.off');
    else if (typeof value === 'number') shown = formatNumber(value, locale);
    return (
      <span className="news-collector-flow-param" key={key}>
        {t(`workflow.params.${key}`, { value: shown, defaultValue: `${key}: ${shown}` })}
      </span>
    );
  });
  return chips.length ? <div className="news-collector-flow-params">{chips}</div> : null;
}

function StageCard({ stage, index, promptName }) {
  const { t, i18n: { language: locale } } = useTranslation('newsCollector');
  const RunsOnIcon = RUNS_ON_ICONS[stage.runs_on] || Code2;
  const discovery = stage.key === 'retrieve' && stage.params?.discovery_provider;
  return (
    <li className={`news-collector-flow-stage runs-on-${stage.runs_on}${stage.enabled ? '' : ' is-off'}`}>
      <div className="news-collector-flow-marker" aria-hidden="true">{formatNumber(index + 1, locale)}</div>
      <div className="news-collector-flow-card">
        <div className="news-collector-flow-card-top">
          <h4 className="news-collector-flow-title">{t(`workflow.stages.${stage.key}.title`, { defaultValue: stage.key })}</h4>
          <span className={`news-collector-flow-badge runs-on-${stage.runs_on}`}>
            <RunsOnIcon size={13} aria-hidden="true" /> {t(`workflow.runsOn.${stage.runs_on}`)}
          </span>
          {discovery ? (
            <span className="news-collector-flow-badge runs-on-llm">
              <Globe size={13} aria-hidden="true" /> {t('workflow.runsOn.web', { provider: discoveryLabel(stage.params.discovery_provider) })}
            </span>
          ) : null}
          {!stage.enabled ? <span className="panel-chip muted">{t('workflow.stageOff')}</span> : null}
        </div>
        <p className="news-collector-flow-text">{t(`workflow.stages.${stage.key}.description`, { defaultValue: '' })}</p>
        <p className="news-collector-flow-guard">
          <Check size={13} aria-hidden="true" />
          <span>{t(`workflow.stages.${stage.key}.guard`, { defaultValue: '' })}</span>
        </p>
        <StageParams stage={stage} />
        {stage.prompts?.length ? (
          <div className="news-collector-flow-prompts">
            {stage.prompts.map((key) => (
              <a key={key} className="news-collector-flow-prompt-link" href={`#prompt-${key}`}>
                <FileText size={13} aria-hidden="true" /> {promptName(key)}
              </a>
            ))}
          </div>
        ) : null}
      </div>
    </li>
  );
}

function PromptCard({ prompt, promptName, stageTitle }) {
  const { t, i18n: { language: locale } } = useTranslation('newsCollector');
  const [copied, setCopied] = useState(false);
  const placeholders = Object.entries(prompt.placeholders || {});

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(prompt.text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };

  return (
    <details className="news-collector-prompt" id={`prompt-${prompt.key}`}>
      <summary className="news-collector-prompt-summary">
        <FileText size={15} aria-hidden="true" />
        <span className="news-collector-prompt-name">{promptName(prompt.key)}</span>
        <span className="panel-chip muted">{stageTitle(prompt.stage)}</span>
        <span className="news-collector-prompt-file ltr-isolate">{prompt.file}</span>
      </summary>
      <div className="news-collector-prompt-body">
        <p className="news-collector-prompt-input">
          <strong>{t('workflow.promptInput')}</strong>{' '}
          {t(`workflow.prompts.${prompt.key}.input`, { defaultValue: '' })}
        </p>
        {placeholders.length ? (
          <div className="news-collector-prompt-placeholders">
            <span>{t('workflow.placeholders')}</span>
            {placeholders.map(([key, value]) => (
              <code key={key} dir="ltr">
                {`{${key}}`} → {typeof value === 'number' ? formatNumber(value, locale) : value}
              </code>
            ))}
          </div>
        ) : null}
        <div className="news-collector-prompt-text-wrap">
          <button type="button" className="btn-secondary news-collector-prompt-copy" onClick={copy}>
            {copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
            {copied ? t('workflow.copied') : t('workflow.copyPrompt')}
          </button>
          <pre className="news-collector-prompt-text" dir="ltr">{prompt.text || t('workflow.promptMissing')}</pre>
        </div>
      </div>
    </details>
  );
}

function TopicList({ topics }) {
  const { t, i18n: { language: locale } } = useTranslation('newsCollector');
  return (
    <div className="news-collector-topic-grid">
      {topics.map((topic) => (
        <div className="news-collector-topic-card" key={topic.key}>
          <div className="news-collector-topic-top">
            <strong dir="auto">{t(`topics.${topic.key}`, { defaultValue: topic.label || topic.key })}</strong>
            <span className="panel-chip muted">
              {t(`workflow.topicKinds.${topic.kind === 'indicators' ? 'indicators' : 'news'}`)}
            </span>
          </div>
          <p className="news-collector-topic-description" dir="auto">
            {templateText(t, `workflow.template.topicDescriptions.${topic.key}`, topic.description)}
          </p>
          {topic.kind !== 'indicators' ? (
            <span className="news-collector-topic-share">
              {t('workflow.maxShare', { value: formatNumber(Math.round((topic.max_share || 0) * 100), locale) })}
            </span>
          ) : null}
          {Object.entries(topic.queries || {}).map(([lang, terms]) => (
            <div className="news-collector-topic-search" key={lang}>
              <span className="news-collector-topic-search-lang">{formatLanguageName(lang, locale) || lang}</span>
              <div className="news-collector-topic-query-chips">
                {terms.map((term) => (
                  <span className="news-collector-topic-query" key={term} dir="auto" lang={lang}>{term}</span>
                ))}
              </div>
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

function Section({ icon: Icon, title, caption, children }) {
  return (
    <div className="glass-card report-section">
      <div className="report-section-header">
        <div className="report-section-heading">
          <span className="report-section-icon"><Icon size={16} aria-hidden="true" /></span>
          <h3 className="report-section-title">{title}</h3>
        </div>
        {caption ? <p className="report-section-caption">{caption}</p> : null}
      </div>
      {children}
    </div>
  );
}

function Skeleton({ rows }) {
  return (
    <div className="news-collector-skeleton" aria-hidden="true">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton-line skeleton-shimmer" style={{ width: `${90 - i * 8}%`, height: 16 }} />
      ))}
    </div>
  );
}

/**
 * Workflow & prompts: every stage of a News Collector briefing in order -
 * what it runs on (app code, local embeddings, the AI model), what it checks,
 * and this server's settings for it - plus the exact system prompts read live
 * from storage/prompts, the project's topics and the indicator targets.
 * Backed by GET /api/news-collector/workflow (model names only, never keys or
 * endpoints).
 */
export default function NewsCollectorWorkflowPage({ projectId = null, projects = [] }) {
  const { t, i18n: { language: locale } } = useTranslation('newsCollector');
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedId = resolveNewsCollectorProjectId(searchParams, projectId, projects);
  const [result, setResult] = useState({ key: null, data: null, error: '' });
  const [reloadToken, setReloadToken] = useState(0);

  const requestKey = `${selectedId ?? 'none'}|${reloadToken}`;
  const loading = result.key !== requestKey;
  const data = result.key === requestKey ? result.data : null;
  const error = result.key === requestKey ? result.error : '';

  useEffect(() => {
    let cancelled = false;
    getNewsCollectorWorkflow(selectedId)
      .then((body) => { if (!cancelled) setResult({ key: requestKey, data: body, error: '' }); })
      .catch((err) => {
        if (!cancelled) setResult({ key: requestKey, data: null, error: err?.message || t('errors.workflow') });
      });
    return () => { cancelled = true; };
  }, [requestKey, selectedId, t]);

  const promptName = useCallback((key) => t(`workflow.prompts.${key}.name`, { defaultValue: key }), [t]);
  const stageTitle = useCallback((key) => t(`workflow.stages.${key}.title`, { defaultValue: key }), [t]);

  const worker = data?.worker;
  const stats = data ? [
    {
      key: 'model', icon: Bot, value: worker?.model || '—', ltr: true,
      hint: worker ? t(`workflow.workerSource.${worker.source}`, { defaultValue: worker.source }) : '',
    },
    {
      key: 'budget', icon: Gauge, value: formatNumber(data.llm_budget, locale),
      hint: t('workflow.stats.budgetHint', { count: data.llm_concurrency, formatted: formatNumber(data.llm_concurrency, locale) }),
    },
    {
      key: 'language', icon: Languages,
      value: formatLanguageName(data.language, locale) || t(`languages.${data.language}`, { defaultValue: data.language }),
      hint: data.timezone,
    },
    { key: 'count', icon: ListOrdered, value: formatNumber(data.count, locale), hint: t('workflow.stats.countHint') },
  ] : [];

  return (
    <div className="content-shell news-collector-page">
      <NewsCollectorHeader
        projects={projects}
        selectedId={selectedId}
        onProjectChange={(id) => setSearchParams({ project_id: String(id) })}
      />

      {!projects.length ? (
        <NewsCollectorNoProjects />
      ) : error ? (
        <div className="glass-card news-collector-banner is-error" role="alert">
          <span>{error}</span>
          <button type="button" className="btn-secondary" onClick={() => setReloadToken((v) => v + 1)}>{t('workflow.retry')}</button>
        </div>
      ) : (
        <div className="report-body" aria-busy={loading}>
          {data?.collection_enabled === false ? (
            <div className="glass-card news-collector-banner" role="status">{t('collectionOff')}</div>
          ) : data?.project_enabled === false ? (
            <div className="glass-card news-collector-banner" role="status">{t('workflow.projectOff')}</div>
          ) : null}

          <div className="admin-stats-grid">
            {loading ? [0, 1, 2, 3].map((i) => (
              <div className="admin-stat-card" key={i} aria-hidden="true">
                <div className="skeleton-line skeleton-shimmer" style={{ width: '70%', height: 32 }} />
              </div>
            )) : stats.map(({ key, icon: Icon, value, hint, ltr }) => (
              <div className="admin-stat-card" key={key}>
                <div className="admin-stat-icon"><Icon size={18} aria-hidden="true" /></div>
                <div className="news-collector-flow-stat">
                  <span>{t(`workflow.stats.${key}`)}</span>
                  <strong className={ltr ? 'ltr-isolate' : undefined}>{value}</strong>
                  {hint ? <small>{hint}</small> : null}
                </div>
              </div>
            ))}
          </div>

          <Section icon={Workflow} title={t('workflow.flowTitle')} caption={t('workflow.flowCaption')}>
            <div className="news-collector-flow-legend">
              {['code', 'embedding', 'llm'].map((key) => {
                const Icon = RUNS_ON_ICONS[key];
                return (
                  <span className={`news-collector-flow-badge runs-on-${key}`} key={key}>
                    <Icon size={13} aria-hidden="true" /> {t(`workflow.runsOn.${key}`)}
                  </span>
                );
              })}
              <span className="news-collector-flow-legend-note">{t('workflow.legendNote')}</span>
            </div>
            {loading ? <Skeleton rows={5} /> : (
              <>
                <ol className="news-collector-flow">
                  {(data.stages || []).map((stage, index) => (
                    <StageCard key={stage.key} stage={stage} index={index} promptName={promptName} />
                  ))}
                </ol>
                <p className="news-collector-flow-footnote">
                  <ArrowDown size={13} aria-hidden="true" /> {t('workflow.flowFootnote')}
                </p>
              </>
            )}
          </Section>

          <Section icon={FileText} title={t('workflow.promptsTitle')} caption={t('workflow.promptsCaption')}>
            {loading ? <Skeleton rows={3} /> : (
              <div className="news-collector-prompt-list">
                {(data.prompts || []).map((prompt) => (
                  <PromptCard key={prompt.key} prompt={prompt} promptName={promptName} stageTitle={stageTitle} />
                ))}
              </div>
            )}
          </Section>

          <Section
            icon={Tags}
            title={t('workflow.topicsTitle')}
            caption={data?.topics_source === 'project' ? t('workflow.topicsCaptionProject') : t('workflow.topicsCaptionTemplate')}
          >
            {loading ? <Skeleton rows={3} /> : <TopicList topics={data.topics || []} />}
          </Section>

          {data?.indicators?.length ? (
            <Section icon={ScanSearch} title={t('workflow.indicatorsTitle')} caption={t('workflow.indicatorsCaption')}>
              <ul className="news-collector-indicator-list">
                {data.indicators.map((item) => (
                  <li key={item.key} className={item.enabled === false ? 'is-off' : undefined}>
                    <span dir="auto">{templateText(t, `workflow.template.indicatorNames.${item.key}`, item.name)}</span>
                    <span className="panel-chip muted">
                      {t(`workflow.indicatorKinds.${item.kind}`, { defaultValue: item.kind })}
                    </span>
                    {item.enabled === false ? (
                      <span className="panel-chip muted">{t('workflow.indicatorOff')}</span>
                    ) : null}
                    {item.unit ? (
                      <small dir="auto">{templateText(t, `workflow.template.indicatorUnits.${item.key}`, item.unit)}</small>
                    ) : null}
                  </li>
                ))}
              </ul>
            </Section>
          ) : null}
        </div>
      )}
    </div>
  );
}
