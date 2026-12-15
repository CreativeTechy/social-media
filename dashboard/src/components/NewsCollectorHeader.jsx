import { NavLink } from 'react-router-dom';
import { ListChecks, Newspaper, Workflow } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { newsCollectorPath } from '../lib/newsCollectorProject.js';

const TABS = [
  { to: '/news-collector', key: 'runs', icon: ListChecks, end: true },
  { to: '/news-collector/day', key: 'day', icon: Newspaper },
  { to: '/news-collector/workflow', key: 'workflow', icon: Workflow },
];

/**
 * The AI News Collector's page header, shared by its three pages: title, the
 * project picker, and the tabs between briefings & settings (/news-collector),
 * the day view (/news-collector/day) and workflow & prompts
 * (/news-collector/workflow). The tabs carry the selected project along.
 */
export default function NewsCollectorHeader({ projects = [], selectedId = null, onProjectChange = () => {} }) {
  const { t } = useTranslation('newsCollector');
  return (
    <>
      <header className="collection-header">
        <div>
          <h1 id="news-collector-title">{t('title')}</h1>
          <p className="collection-subtitle">{t('subtitle')}</p>
        </div>
        {projects.length > 0 && (
          <label className="collection-project">
            <span>{t('project')}</span>
            <select
              value={selectedId ?? ''}
              onChange={(e) => onProjectChange(Number(e.target.value))}
              aria-label={t('project')}
            >
              {projects.map((project) => (
                <option key={project.id} value={project.id}>{project.name}</option>
              ))}
            </select>
          </label>
        )}
      </header>
      <nav className="source-type-tabs news-collector-tabs" aria-label={t('tabs.label')}>
        {TABS.map(({ to, key, icon: Icon, end }) => (
          <NavLink key={key} to={newsCollectorPath(to, selectedId)} end={end} className="source-type-tab">
            <Icon size={14} aria-hidden="true" /> {t(`tabs.${key}`)}
          </NavLink>
        ))}
      </nav>
    </>
  );
}
