import { Link, NavLink } from 'react-router-dom';
import { FolderKanban, Newspaper, SatelliteDish, Workflow } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { newsCollectorPath } from '../lib/newsCollectorProject.js';

const TABS = [
  { to: '/news-collector', key: 'news', icon: Newspaper, end: true },
  { to: '/news-collector/workflow', key: 'workflow', icon: Workflow },
];

/**
 * The AI News Collector's page header, laid out like strata-scraper's: kicker,
 * title and subtitle, the project picker, and the tabs between the collected
 * news (/news-collector) and workflow & prompts (/news-collector/workflow).
 * The tabs carry the selected project along.
 */
export default function NewsCollectorHeader({ projects = [], selectedId = null, onProjectChange = () => {} }) {
  const { t } = useTranslation('newsCollector');
  return (
    <div className="report-header">
      <div className="report-header-top">
        <div className="report-heading">
          <span className="report-kicker">
            <SatelliteDish size={13} aria-hidden="true" /> {t('header.kicker')}
          </span>
          <h2 className="report-title" id="news-collector-title">{t('title')}</h2>
          <p className="subtitle">{t('header.subtitle')}</p>
        </div>
        <div className="report-header-actions">
          <div className="report-project-control">
            <label className="report-project-control-label" htmlFor="news-collector-project-select">
              <FolderKanban size={13} aria-hidden="true" /> {t('project')}
            </label>
            <div className="report-project-select-wrap">
              <FolderKanban size={16} aria-hidden="true" />
              <select
                id="news-collector-project-select"
                className="filter-select report-project-select"
                value={selectedId ?? ''}
                onChange={(e) => e.target.value && onProjectChange(Number(e.target.value))}
                disabled={!projects.length}
              >
                {!projects.length ? <option value="">{t('empty.noProjects')}</option> : null}
                {projects.map((project) => (
                  <option key={project.id} value={project.id}>{project.display_name || project.name}</option>
                ))}
              </select>
            </div>
          </div>
        </div>
      </div>
      <nav className="source-type-tabs news-collector-tabs" aria-label={t('tabs.label')}>
        {TABS.map(({ to, key, icon: Icon, end }) => (
          <NavLink key={key} to={newsCollectorPath(to, selectedId)} end={end} className="source-type-tab">
            <Icon size={14} aria-hidden="true" /> {t(`tabs.${key}`)}
          </NavLink>
        ))}
      </nav>
    </div>
  );
}

/** The empty state every News Collector page shows before any project exists. */
export function NewsCollectorNoProjects() {
  const { t } = useTranslation('newsCollector');
  return (
    <div className="glass-card admin-empty-state">
      <div className="admin-empty-state-icon"><FolderKanban size={20} aria-hidden="true" /></div>
      <strong>{t('empty.noProjects')}</strong>
      <Link to="/projects" className="btn-secondary">{t('empty.createProject')}</Link>
    </div>
  );
}
