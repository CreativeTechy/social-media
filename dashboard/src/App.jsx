import { Suspense, lazy, useEffect, useMemo, useRef, useState } from 'react';
import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useDocumentLocaleSync } from './i18n/useLocale.js';
import AppShell from './components/AppShell';
import DashboardOverview from './components/DashboardOverview';
import ReportsView from './components/ReportsView';
import ProjectsPage from './components/ProjectsPage';
import ProjectDetailPage from './components/ProjectDetailPage';
import EvidenceWorkspacePage from './components/EvidenceWorkspacePage';
import TopicDetailPage from './components/TopicDetailPage';
import CollectionSourcesPage from './components/CollectionSourcesPage';
import NewsCollectorPage from './components/NewsCollectorPage';
import NewsCollectorWorkflowPage from './components/NewsCollectorWorkflowPage';
import ActorsPage from './components/ActorsPage';
import IncidentsPage from './components/IncidentsPage';
import IncidentDetailPage from './components/IncidentDetailPage';
// Loaded on first visit: MapLibre is most of a megabyte that no other page needs.
const NewsMapPage = lazy(() => import('./components/NewsMapPage'));
const EventsPage = lazy(() => import('./components/EventsPage'));
const NewspaperPage = lazy(() => import('./components/NewspaperPage'));
const SundayReportPage = lazy(() => import('./components/SundayReportPage'));
const VerifyPage = lazy(() => import('./components/verify/VerifyPage'));
const VerifyResultPage = lazy(() => import('./components/verify/VerifyResultPage'));
import IntelligencePage from './components/IntelligencePage';
import CompetitorStudiesPage from './components/CompetitorStudiesPage';
import CompetitorOnboarding from './components/CompetitorOnboarding';
import CompetitorWorkspace from './components/CompetitorWorkspace';
import CompetitorsPage from './components/CompetitorsPage';
import CompetitorEditPage from './components/CompetitorEditPage';
import CompetitorDocumentsPage from './components/CompetitorDocuments';
import CompetitorReportPage from './components/CompetitorReportPage';
import CompetitorReportsPage from './components/CompetitorReportsPage';
import CollectionRunRedirect from './components/CollectionRunRedirect';
import PipelineRunDetailPage from './components/PipelineRunDetailPage';
import RunsPage from './components/RunsPage';
import RunLookupPage from './components/RunLookupPage';
import ArticlesPage from './components/ArticlesPage';
import ArticleDetailPage from './components/ArticleDetailPage';
import IdeaComparisonDetailPage from './components/IdeaComparisonDetailPage';
import AnalysisPage from './components/AnalysisPage';
import LoginPage from './components/LoginPage';
import UsersPage from './components/UsersPage';
import RolesListPage from './components/RolesListPage';
import RoleCreatePage from './components/RoleCreatePage';
import RoleEditPage from './components/RoleEditPage';
import ProjectLinkageListPage from './components/ProjectLinkageListPage';
import ProjectLinkageDetailPage from './components/ProjectLinkageDetailPage';
import ProjectLinkageEditPage from './components/ProjectLinkageEditPage';
import SettingsPage from './components/SettingsPage';
import EventTypesPage from './components/EventTypesPage';
import ScheduledReportsPage from './components/ScheduledReportsPage';
import { useAuth } from './auth/useAuth.js';
import { HomeRedirect, RequireAuth, RequirePermission } from './routes/RouteGuards.jsx';
import { listPipelineRuns } from './api/pipelineRunsApi.js';
import { listLinkableUsers } from './api/adminApi.js';
import {
  listProjects, createProject as apiCreateProject, updateProject as apiUpdateProject,
  deleteProject as apiDeleteProject, setProjectUsers as apiSetProjectUsers, getProjectIntelligence,
} from './api/projectsApi.js';
import { LabelProjectProvider } from './i18n/LabelProjectContext.jsx';
import { clearIntelligenceScope, readIntelligenceScope, writeIntelligenceScope } from './lib/intelligenceScope.js';

// Pages whose own project dropdown writes `?project_id=` (see the effect that
// syncs it into the app-wide selection).
const PROJECT_SCOPED_PATH = /^\/(articles|sources|actors|incidents|map|events|newspaper|sunday-report|runs)(\/|$)/;

export default function App() {
  useDocumentLocaleSync();
  const { i18n } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();
  const pathname = location.pathname;
  const { user, loading: authLoading } = useAuth();
  // App mounts once at the router root and never unmounts across login/logout,
  // so data-loading effects must key off this (not `[]`) or they run before the
  // session cookie is confirmed and never refetch once auth resolves.
  const isAuthenticated = !authLoading && !!user;

  const [projects, setProjects] = useState([]);
  const [pipelineRuns, setPipelineRuns] = useState([]);
  const [isLoadingProjects, setIsLoadingProjects] = useState(false);
  // False until the first projects fetch settles, so the Dashboard/Reports
  // don't flash a "no projects yet" state in the frame before it starts.
  const [hasLoadedProjects, setHasLoadedProjects] = useState(false);
  const [users, setUsers] = useState([]);
  const [isLoadingUsers, setIsLoadingUsers] = useState(false);
  const [lastIntelligenceSyncAt, setLastIntelligenceSyncAt] = useState(null);
  const [projectRuns, setProjectRuns] = useState([]);
  const [intelligence, setIntelligence] = useState(null);
  const [isLoadingIntelligence, setIsLoadingIntelligence] = useState(false);
  const [intelligenceError, setIntelligenceError] = useState(null);
  const [selectedProjectId, setSelectedProjectId] = useState(() => {
    const stored = typeof window !== 'undefined' ? window.localStorage.getItem('strata.selectedProjectId') : null;
    return stored ? Number(stored) : null;
  });
  const pipelineRunsPollRef = useRef(null);
  // Latest loadIntelligence() call - an older response (a previous project or
  // period) landing after a newer one is dropped instead of overwriting it.
  const intelligenceRequestRef = useRef(0);
  // {projectId, runId} of the selected project's in-flight analysis run, as
  // last seen by the pipeline-runs poll - see the effect that reads it below.
  const activeAnalysisRunRef = useRef({ projectId: null, runId: null });
  // Which projects have already had their pipeline-run default applied. A URL
  // scope is explicit and never gets replaced by this default.
  const runDefaultedRef = useRef(new Set());

  const defaultPeriod = pathname === '/reports' ? 'all' : '30d';
  const intelligenceScope = readIntelligenceScope(location.search, defaultPeriod);
  const scopePeriod = intelligenceScope.period;
  const scopeRunId = intelligenceScope.runId;

  const updateIntelligenceScope = ({ period = scopePeriod, runId = null }) => {
    navigate({
      pathname,
      search: writeIntelligenceScope(location.search, { period, runId }),
    }, { replace: true });
  };

  const selectedProject = useMemo(
    () => projects.find((project) => Number(project.id) === Number(selectedProjectId)) || null,
    [projects, selectedProjectId]
  );

  // Competitor studies live in the same `projects` table (mode='competitor') but
  // have their own workspace under /competitors, so the Opinion Monitor page only
  // shows sentiment-mode projects.
  const opinionMonitorProjects = useMemo(
    () => projects.filter((project) => (project.mode || 'sentiment') !== 'competitor'),
    [projects]
  );


  const selectedPipelineHealth = useMemo(() => {
    // With a specific analysis run selected on the Dashboard, the health
    // card should reflect that run rather than whatever ran most recently
    // for the project - otherwise picking an older run leaves the card
    // silently describing a different run than the rest of the page.
    if (scopeRunId) {
      const selectedRun = projectRuns.find((run) => String(run.id) === String(scopeRunId)) || null;
      return {
        lastRun: selectedRun,
        lastFinished: selectedRun?.finished_at ? selectedRun : null,
      };
    }
    const scoped = pipelineRuns
      .filter((run) => Number(run?.project_id) === Number(selectedProjectId))
      .sort((a, b) => new Date(b?.created_at || 0).getTime() - new Date(a?.created_at || 0).getTime());
    return {
      lastRun: scoped[0] || null,
      lastFinished: scoped.find((run) => run?.finished_at) || null,
    };
  }, [pipelineRuns, projectRuns, selectedProjectId, scopeRunId]);


  const coerceProjectId = (value) => {
    if (value == null) return null;
    if (Array.isArray(value)) return coerceProjectId(value[0]);
    if (typeof value === 'object') {
      if ('id' in value) return coerceProjectId(value.id);
      return null;
    }
    const normalized = Number(value);
    return Number.isFinite(normalized) ? normalized : null;
  };

  const stopPipelineRunsPolling = () => {
    if (pipelineRunsPollRef.current) {
      clearInterval(pipelineRunsPollRef.current);
      pipelineRunsPollRef.current = null;
    }
  };

  const loadPipelineRuns = async () => {
    try {
      const data = await listPipelineRuns({ limit: 25 });
      setPipelineRuns(Array.isArray(data?.runs) ? data.runs : []);
    } catch {
      setPipelineRuns([]);
    }
  };

  const loadProjectRuns = async (projectId) => {
    const scopedProjectId = coerceProjectId(projectId);
    if (scopedProjectId == null) {
      setProjectRuns([]);
      return;
    }
    try {
      const data = await listPipelineRuns({ projectId: scopedProjectId, limit: 500 });
      const runs = Array.isArray(data?.runs) ? data.runs : [];
      const completed = runs
        .filter((run) => run?.finished_at && run?.pipeline === 'analysis' && run?.analytics_eligible)
        .sort((a, b) => new Date(b.finished_at).getTime() - new Date(a.finished_at).getTime());
      setProjectRuns(completed);

      // A bookmarked scope wins over defaults. Invalid bookmarked runs fall
      // back to the latest eligible run (or all time when no run exists).
      if (scopeRunId && !completed.some((run) => String(run.id) === String(scopeRunId))) {
        updateIntelligenceScope({ period: 'all', runId: completed[0]?.id || null });
      } else if (!intelligenceScope.explicit && !runDefaultedRef.current.has(scopedProjectId)) {
        runDefaultedRef.current.add(scopedProjectId);
        updateIntelligenceScope({ period: 'all', runId: completed[0]?.id || null });
      }
    } catch {
      setProjectRuns([]);
    }
  };

  const refreshProjects = async () => {
    setIsLoadingProjects(true);
    try {
      const data = await listProjects({ locale: i18n.language });
      setProjects(Array.isArray(data?.projects) ? data.projects : []);
    } catch {
      setProjects([]);
    } finally {
      setIsLoadingProjects(false);
      setHasLoadedProjects(true);
    }
  };

  const refreshUsers = async () => {
    setIsLoadingUsers(true);
    try {
      const data = await listLinkableUsers();
      setUsers(Array.isArray(data?.users) ? data.users : []);
    } catch {
      setUsers([]);
    } finally {
      setIsLoadingUsers(false);
    }
  };

  // `silent` refreshes in place (no skeleton) - used when a run finishes
  // while the page is already showing this scope.
  const loadIntelligence = async (projectId = selectedProjectId, period = scopePeriod, runId = null, { silent = false } = {}) => {
    const scopedProjectId = coerceProjectId(projectId);
    const requestId = intelligenceRequestRef.current + 1;
    intelligenceRequestRef.current = requestId;
    if (scopedProjectId == null) {
      setIntelligence(null);
      setIsLoadingIntelligence(false);
      return;
    }
    if (!silent) {
      setIsLoadingIntelligence(true);
      setIntelligenceError(null);
    }
    try {
      const data = await getProjectIntelligence(scopedProjectId, { period, run_id: runId, locale: i18n.language });
      if (requestId !== intelligenceRequestRef.current) return;
      setIntelligence(data);
      setIntelligenceError(null);
      setLastIntelligenceSyncAt(new Date().toISOString());
    } catch (error) {
      if (requestId !== intelligenceRequestRef.current) return;
      console.error('Failed to load project intelligence', error);
      if (!silent) setIntelligenceError(error?.message || 'Failed to load project intelligence');
    } finally {
      if (requestId === intelligenceRequestRef.current) setIsLoadingIntelligence(false);
    }
  };

  useEffect(() => {
    if (!isAuthenticated) return undefined;
    refreshProjects();
    refreshUsers();
    return undefined;
    // Projects also refetch on a language switch for their translated display_name.
  }, [isAuthenticated, i18n.language]);

  useEffect(() => {
    if (!isAuthenticated) return undefined;
    loadPipelineRuns();
    pipelineRunsPollRef.current = setInterval(loadPipelineRuns, 5000);
    return () => stopPipelineRunsPolling();
  }, [isAuthenticated]);

  useEffect(() => {
    // The list is empty until its first fetch lands; only a loaded empty list
    // means "no projects" - otherwise every page load would drop the
    // remembered project before the list arrives.
    if (!hasLoadedProjects) return;
    if (projects.length === 0) {
      if (selectedProjectId != null) {
        selectProject(null);
      }
      return;
    }

    const currentExists = projects.some((project) => Number(project.id) === Number(selectedProjectId));
    if (selectedProjectId != null && !currentExists) {
      selectProject(null);
    }
  }, [projects, selectedProjectId, hasLoadedProjects]);

  useEffect(() => {
    if (typeof window !== 'undefined') {
      if (selectedProjectId == null) {
        window.localStorage.removeItem('strata.selectedProjectId');
      } else {
        window.localStorage.setItem('strata.selectedProjectId', String(selectedProjectId));
      }
    }
  }, [selectedProjectId]);

  // The section pages (Articles, Sources, Actors, Incidents, News map, Events,
  // Newspaper, Sunday Report)
  // keep the project picked in their own dropdown in the URL's `project_id`.
  // Carry that pick back into the app-wide selection, so the next section the
  // sidebar opens (whose link has no `project_id`) shows the same project
  // instead of whatever was selected before. Links that carry a project
  // (evidence links, an incident's page) select it the same way.
  const urlProjectId = PROJECT_SCOPED_PATH.test(pathname)
    ? new URLSearchParams(location.search).get('project_id')
    : null;
  useEffect(() => {
    const picked = coerceProjectId(urlProjectId);
    if (picked == null || Number(picked) === Number(selectedProjectId)) return;
    if (!projects.some((project) => Number(project.id) === Number(picked))) return;
    // Same as selectProject(): the Dashboard re-applies this project's
    // latest-run default next time it opens. No navigate here - the page's
    // own URL is already the one that picked the project.
    runDefaultedRef.current.delete(picked);
    setSelectedProjectId(picked); // eslint-disable-line react-hooks/set-state-in-effect
  }, [urlProjectId, projects]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!isAuthenticated || !['/dashboard', '/reports'].includes(pathname)) return;

    // Reports is project-scoped only (no "all projects" aggregate), so pick a
    // default project as soon as one is available instead of showing an empty state.
    if (selectedProjectId == null && projects.length > 0) {
      selectProject(Number(projects[0].id));
      return;
    }
    if (selectedProjectId == null) return;

    // On a first (non-bookmarked) visit, loadProjectRuns below is about to
    // resolve a default run and correct the URL - skip this fetch until that
    // lands instead of fetching once against the fallback scope and again
    // moments later against the corrected one.
    if (!intelligenceScope.explicit && !runDefaultedRef.current.has(selectedProjectId)) return;

    loadIntelligence(selectedProjectId, scopePeriod, scopeRunId);
  }, [isAuthenticated, pathname, selectedProjectId, projects, scopePeriod, scopeRunId, i18n.language]);

  useEffect(() => {
    if (!isAuthenticated || !['/dashboard', '/reports'].includes(pathname) || selectedProjectId == null) return;
    // Deliberately keyed only on project/page, not on period or run
    // selection - otherwise picking a period tab (which clears the run
    // selection) would immediately re-trigger the "default to latest run"
    // logic inside loadProjectRuns and undo the user's choice.
    loadProjectRuns(selectedProjectId);
  }, [isAuthenticated, pathname, selectedProjectId]);

  // The pipeline-runs poll above already sees every run's status, so when the
  // selected project's in-flight analysis run finishes, the Dashboard/Reports
  // refresh on their own - otherwise an "Analysis in progress" empty state
  // (or a "still waiting for analysis" notice) would sit there until a
  // manual reload even though the results are ready.
  useEffect(() => {
    const active = pipelineRuns.find((run) => (
      Number(run?.project_id) === Number(selectedProjectId) && ['queued', 'running'].includes(run?.status)
    ));
    const previous = activeAnalysisRunRef.current;
    const next = { projectId: selectedProjectId, runId: active?.id ?? null };
    activeAnalysisRunRef.current = next;
    if (previous.projectId !== next.projectId || !previous.runId || previous.runId === next.runId) return;
    if (!['/dashboard', '/reports'].includes(pathname)) return;
    loadIntelligence(selectedProjectId, scopePeriod, scopeRunId, { silent: true });
    loadProjectRuns(selectedProjectId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pipelineRuns]);

  // Every path that changes the selected project - the dropdown, auto-picking
  // a default project, and a project disappearing (deleted, or filtered out of
  // `projects`) - must go through this so the URL's run scope never survives
  // into a different project. A run belongs to exactly one project, so
  // carrying it over would silently pair it with a project it can't match.
  const selectProject = (projectId) => {
    const scopedProjectId = coerceProjectId(projectId);
    if (Number(scopedProjectId) === Number(selectedProjectId)) return;
    if (scopedProjectId != null) runDefaultedRef.current.delete(scopedProjectId);
    setSelectedProjectId(scopedProjectId);
    // Analysis runs belong to one project. Clear the old project's run from
    // the URL so the newly selected project can apply its own latest-run
    // default instead of briefly requesting an impossible project/run pair.
    navigate({ pathname, search: clearIntelligenceScope(location.search) }, { replace: true });
  };

  // The backend echoes back the fully-normalized project (including resolved
  // user_ids), so we can patch it into local state directly instead of waiting
  // on a full projects refetch.
  const createProject = async (payload) => {
    try {
      const data = await apiCreateProject(payload);
      const created = data?.project ?? null;
      if (created) {
        setProjects((prev) => [...prev, created]);
      } else {
        refreshProjects();
      }
      return data ?? null;
    } catch (error) {
      console.error('Failed to add project:', error);
      throw error;
    }
  };

  const updateProject = async (projectId, payload) => {
    try {
      const data = await apiUpdateProject(projectId, payload);
      const updated = data?.project ?? null;
      if (updated) {
        setProjects((prev) => prev.map((project) => (Number(project.id) === Number(projectId) ? updated : project)));
      } else {
        refreshProjects();
      }
      return data ?? null;
    } catch (error) {
      console.error('Failed to update project:', error);
      throw error;
    }
  };

  const setProjectUsers = async (projectId, userIds) => {
    try {
      const data = await apiSetProjectUsers(projectId, userIds);
      await refreshProjects();
      return data;
    } catch (error) {
      console.error('Failed to update linked users:', error);
      throw error;
    }
  };

  const deleteProject = async (projectId) => {
    try {
      await apiDeleteProject(projectId);
      await refreshProjects();
      if (Number(selectedProjectId) === Number(projectId)) {
        selectProject(null);
      }
      return true;
    } catch (error) {
      console.error('Failed to remove project:', error);
      throw error;
    }
  };

  const renderDashboardView = () => (
    <DashboardOverview
      projects={projects}
      selectedProjectId={selectedProjectId}
      onProjectChange={selectProject}
      period={scopePeriod}
      onPeriodChange={(key) => updateIntelligenceScope({ period: key, runId: null })}
      runs={projectRuns}
      selectedRunId={scopeRunId}
      onRunChange={(runId) => updateIntelligenceScope({ period: scopePeriod, runId })}
      intelligence={intelligence}
      loading={isLoadingIntelligence}
      error={intelligenceError}
      pipelineHealth={selectedPipelineHealth}
      isLoadingProjects={isLoadingProjects || !hasLoadedProjects}
      onRefresh={() => loadIntelligence(selectedProjectId, scopePeriod, scopeRunId)}
    />
  );

  const renderReportsView = () => (
    <ReportsView
      projects={projects}
      isLoadingProjects={isLoadingProjects || !hasLoadedProjects}
      selectedProject={selectedProject}
      selectedProjectId={selectedProjectId}
      onSelectedProjectIdChange={selectProject}
      intelligence={intelligence}
      isLoadingIntelligence={isLoadingIntelligence}
      intelligenceError={intelligenceError}
      lastIntelligenceSyncAt={lastIntelligenceSyncAt}
      reportPeriod={scopePeriod}
      onReportPeriodChange={(period) => updateIntelligenceScope({ period, runId: null })}
      reportRunId={scopeRunId}
      onReportRunIdChange={(runId) => updateIntelligenceScope({ period: scopePeriod, runId })}
      projectRuns={projectRuns}
      onRefresh={() => loadIntelligence(selectedProjectId, scopePeriod, scopeRunId)}
    />
  );

  return (
    <LabelProjectProvider value={selectedProjectId}>
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route element={<RequireAuth />}>
        <Route element={<AppShell />}>
          <Route path="/" element={<HomeRedirect />} />
          <Route path="/dashboard" element={<RequirePermission permissions={['articles.view']}>{renderDashboardView()}</RequirePermission>} />
          <Route path="/reports" element={<RequirePermission permissions={['articles.view']}>{renderReportsView()}</RequirePermission>} />
          <Route path="/newspaper" element={<RequirePermission permissions={['articles.view']}><Suspense fallback={null}><NewspaperPage projectId={selectedProjectId} projects={opinionMonitorProjects} /></Suspense></RequirePermission>} />
          <Route path="/sunday-report" element={<RequirePermission permissions={['articles.view']}><Suspense fallback={null}><SundayReportPage projectId={selectedProjectId} projects={opinionMonitorProjects} /></Suspense></RequirePermission>} />
          <Route path="/articles" element={<RequirePermission permissions={['articles.view']}><ArticlesPage project={selectedProject} projectId={selectedProjectId} projects={projects} /></RequirePermission>} />
          <Route path="/articles/:articleId" element={<RequirePermission permissions={['articles.view']}><ArticleDetailPage /></RequirePermission>} />
          <Route path="/projects/:projectId/idea-comparisons/:clusterId" element={<RequirePermission permissions={['articles.view']}><IdeaComparisonDetailPage /></RequirePermission>} />
          <Route path="/sources" element={<RequirePermission permissions={['sources.view']}><CollectionSourcesPage projects={projects} projectId={selectedProjectId} onProjectChange={selectProject} /></RequirePermission>} />
          <Route path="/sources/new" element={<RequirePermission permissions={['sources.create']}><CollectionSourcesPage projects={projects} projectId={selectedProjectId} onProjectChange={selectProject} /></RequirePermission>} />
          <Route path="/sources/:sourceId/edit" element={<RequirePermission permissions={['sources.update']}><CollectionSourcesPage projects={projects} projectId={selectedProjectId} onProjectChange={selectProject} /></RequirePermission>} />
          <Route path="/collection/sources/*" element={<Navigate to={{ pathname: location.pathname.replace(/^\/collection/, ''), search: location.search }} replace />} />
          <Route path="/news-collector" element={<RequirePermission permissions={['collection.view']}><NewsCollectorPage projectId={selectedProjectId} projects={projects} /></RequirePermission>} />
          {/* The day view became the collected news itself and the briefings tab is gone; keep their links working. */}
          <Route path="/news-collector/day" element={<Navigate to={{ pathname: '/news-collector', search: location.search }} replace />} />
          <Route path="/news-collector/briefings" element={<Navigate to={{ pathname: '/news-collector', search: location.search }} replace />} />
          <Route path="/news-collector/workflow" element={<RequirePermission permissions={['collection.view']}><NewsCollectorWorkflowPage projectId={selectedProjectId} projects={projects} /></RequirePermission>} />
          <Route path="/actors" element={<RequirePermission permissions={['articles.view']}><ActorsPage projectId={selectedProjectId} projects={opinionMonitorProjects} /></RequirePermission>} />
          <Route path="/incidents" element={<RequirePermission permissions={['articles.view']}><IncidentsPage projectId={selectedProjectId} projects={opinionMonitorProjects} /></RequirePermission>} />
          <Route path="/incidents/:incidentKey" element={<RequirePermission permissions={['articles.view']}><IncidentDetailPage projectId={selectedProjectId} /></RequirePermission>} />
          <Route path="/map" element={<RequirePermission permissions={['articles.view']}><Suspense fallback={null}><NewsMapPage projectId={selectedProjectId} projects={opinionMonitorProjects} /></Suspense></RequirePermission>} />
          <Route path="/events" element={<RequirePermission permissions={['articles.view']}><Suspense fallback={null}><EventsPage projectId={selectedProjectId} projects={opinionMonitorProjects} /></Suspense></RequirePermission>} />
          <Route
            path="/under-scope"
            element={(
              <RequirePermission permissions={['verify.view']}>
                <Suspense fallback={null}><VerifyPage projectId={selectedProjectId} projects={projects} /></Suspense>
              </RequirePermission>
            )}
          />
          <Route
            path="/under-scope/:verificationId"
            element={(
              <RequirePermission permissions={['verify.view']}>
                <Suspense fallback={null}><VerifyResultPage /></Suspense>
              </RequirePermission>
            )}
          />
          <Route path="/pipeline-runs" element={<Navigate to={{ pathname: '/runs', search: location.search }} replace />} />
          <Route path="/collection-runs/:runId" element={<RequirePermission anyOf={['pipeline.view', 'collection.view']}><CollectionRunRedirect /></RequirePermission>} />
          <Route path="/pipeline-runs/:runId" element={<RequirePermission permissions={['pipeline.view']}><PipelineRunDetailPage projects={projects} /></RequirePermission>} />
          <Route path="/runs" element={<RequirePermission anyOf={['pipeline.view', 'collection.view']}><RunsPage projects={projects} /></RequirePermission>} />
          <Route path="/runs/:runId" element={<RequirePermission anyOf={['pipeline.view', 'collection.view']}><RunLookupPage /></RequirePermission>} />
          <Route path="/analysis" element={<RequirePermission permissions={['pipeline.view']}><AnalysisPage projects={projects} /></RequirePermission>} />
          <Route
            path="/projects"
            element={(
              <RequirePermission permissions={['projects.view']}>
                <ProjectsPage
                  projects={opinionMonitorProjects}
                  users={users}
                  onCreateProject={createProject}
                  onUpdateProject={updateProject}
                  isLoadingProjects={isLoadingProjects}
                />
              </RequirePermission>
            )}
          />
          <Route
            path="/projects/new"
            element={(
              <RequirePermission permissions={['projects.create']}>
                <ProjectsPage
                  projects={opinionMonitorProjects}
                  users={users}
                  onCreateProject={createProject}
                  onUpdateProject={updateProject}
                  isLoadingProjects={isLoadingProjects}
                />
              </RequirePermission>
            )}
          />
          <Route
            path="/projects/:projectId/edit"
            element={(
              <RequirePermission permissions={['projects.update']}>
                <ProjectsPage
                  projects={opinionMonitorProjects}
                  users={users}
                  onCreateProject={createProject}
                  onUpdateProject={updateProject}
                  isLoadingProjects={isLoadingProjects}
                />
              </RequirePermission>
            )}
          />
          <Route
            path="/projects/:projectId"
            element={(
              <RequirePermission permissions={['projects.view']}>
                <ProjectDetailPage
                  projects={opinionMonitorProjects}
                  users={users}
                  onDeleteProject={deleteProject}
                />
              </RequirePermission>
            )}
          />
          <Route path="/projects/:projectId/topics" element={<RequirePermission permissions={['projects.view']}><TopicDetailPage /></RequirePermission>} />
          <Route path="/projects/:projectId/evidence" element={<RequirePermission permissions={['projects.view']}><EvidenceWorkspacePage projects={opinionMonitorProjects} /></RequirePermission>} />
          <Route
            path="/intelligence"
            element={(
              <RequirePermission permissions={['articles.view']}>
                <IntelligencePage
                  key={selectedProjectId ?? 'all'}
                  project={selectedProject}
                  projectId={selectedProjectId}
                  projects={projects}
                />
              </RequirePermission>
            )}
          />
          {/* Competitor study — a separate experience from the sentiment/opinion
              screens above, so it keeps its own routes and its own project scope
              (a study *is* a project, in competitor mode). */}
          <Route
            path="/competitors"
            element={(
              <RequirePermission permissions={['competitors.view']}>
                <CompetitorStudiesPage />
              </RequirePermission>
            )}
          />
          <Route
            path="/competitors/new"
            element={(
              <RequirePermission permissions={['competitors.manage']}>
                <CompetitorOnboarding onStudyCreated={refreshProjects} />
              </RequirePermission>
            )}
          />
          <Route
            path="/competitors/:studyId"
            element={(
              <RequirePermission permissions={['competitors.view']}>
                <CompetitorWorkspace />
              </RequirePermission>
            )}
          />
          <Route
            path="/competitors/:studyId/manage"
            element={(
              <RequirePermission permissions={['competitors.view']}>
                <CompetitorsPage />
              </RequirePermission>
            )}
          />
          <Route
            path="/competitors/:studyId/documents"
            element={(
              <RequirePermission permissions={['competitors.manage']}>
                <CompetitorDocumentsPage />
              </RequirePermission>
            )}
          />
          <Route
            path="/competitors/:studyId/edit"
            element={(
              <RequirePermission permissions={['competitors.manage']}>
                <CompetitorEditPage />
              </RequirePermission>
            )}
          />
          <Route
            path="/competitors/:studyId/reports"
            element={(
              <RequirePermission permissions={['competitors.view']}>
                <CompetitorReportsPage />
              </RequirePermission>
            )}
          />
          <Route
            path="/competitors/:studyId/reports/:findingId"
            element={(
              <RequirePermission permissions={['competitors.view']}>
                <CompetitorReportPage />
              </RequirePermission>
            )}
          />
          <Route
            path="/admin/users"
            element={(
              <RequirePermission permissions={['users.view']}>
                <UsersPage />
              </RequirePermission>
            )}
          />
          <Route
            path="/admin/roles"
            element={(
              <RequirePermission permissions={['roles.view']}>
                <RolesListPage />
              </RequirePermission>
            )}
          />
          <Route
            path="/admin/roles/new"
            element={(
              <RequirePermission permissions={['roles.create']}>
                <RoleCreatePage />
              </RequirePermission>
            )}
          />
          <Route
            path="/admin/roles/:roleId/edit"
            element={(
              <RequirePermission permissions={['roles.update']}>
                <RoleEditPage />
              </RequirePermission>
            )}
          />
          <Route
            path="/admin/settings"
            element={(
              <RequirePermission permissions={['settings.view']}>
                <SettingsPage projects={projects} />
              </RequirePermission>
            )}
          />
          <Route
            path="/admin/event-types"
            element={(
              <RequirePermission permissions={['settings.view']}>
                <EventTypesPage />
              </RequirePermission>
            )}
          />
          <Route
            path="/admin/scheduled-reports"
            element={(
              <RequirePermission permissions={['settings.view']}>
                <ScheduledReportsPage />
              </RequirePermission>
            )}
          />
          <Route
            path="/admin/project-linkage"
            element={(
              <RequirePermission permissions={['projects.link_users']}>
                <ProjectLinkageListPage
                  projects={projects}
                  users={users}
                  isLoadingProjects={isLoadingProjects}
                  isLoadingUsers={isLoadingUsers}
                />
              </RequirePermission>
            )}
          />
          <Route
            path="/admin/project-linkage/:projectId"
            element={(
              <RequirePermission permissions={['projects.link_users']}>
                <ProjectLinkageDetailPage projects={projects} users={users} />
              </RequirePermission>
            )}
          />
          <Route
            path="/admin/project-linkage/:projectId/edit"
            element={(
              <RequirePermission permissions={['projects.link_users']}>
                <ProjectLinkageEditPage projects={projects} users={users} onSetProjectUsers={setProjectUsers} />
              </RequirePermission>
            )}
          />
          <Route path="*" element={<HomeRedirect />} />
        </Route>
      </Route>
    </Routes>
    </LabelProjectProvider>
  );
}
