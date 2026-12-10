import { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import ConfirmModal from './ConfirmModal';
import ErrorBanner from './project-wizard/ErrorBanner.jsx';
import UserAssignField from './project-wizard/UserAssignField.jsx';
import DiscoveryStep from './project-wizard/DiscoveryStep.jsx';
import RunAutomaticallyCard from './project-wizard/RunAutomaticallyCard.jsx';
import { scheduleFormFrom, schedulePayloadFrom, scheduleFormValid } from './project-wizard/scheduleForm.js';
import SourcesStep from './project-wizard/SourcesStep.jsx';
import { getCollectionHealth, getCollectionSchedule, saveCollectionSchedule } from '../api/collectionApi.js';
import { useAuth } from '../auth/useAuth.js';
import { translateApiError } from '../lib/apiError.js';
import { formatNumber } from '../lib/i18nFormat.js';
import { emptyDraft, sanitizeTermArray, normalizeDraftForCompare, toDateInput } from '../lib/projectHelpers.js';
import { getPageNumbers } from '../lib/articleHelpers.jsx';
import '../styles/Projects.css';
import {
  uploadDocuments as uploadProjectDocuments,
  deleteDocument as deleteProjectDocument,
  listDocumentArticles as listProjectDocumentArticles,
  setDocumentArticleStatus as setProjectDocumentArticleStatus,
  approveAllDocumentArticles as approveAllProjectDocumentArticles,
  reanalyzeDocumentArticles as reanalyzeProjectDocumentArticles,
  pollDocumentExtraction as pollProjectDocumentExtraction,
  pollArticleCandidates as pollProjectArticleCandidates,
  pollArticleAnalysis as pollProjectArticleAnalysis,
} from '../api/projectDocumentsApi.js';
import {
  CalendarDays,
  Check,
  X,
  RefreshCw,
  Upload,
  FileCheck,
  ListChecks,
  ScanText,
  AlertTriangle,
  ChevronLeft,
  ChevronRight,
} from 'lucide-react';
import { formatStoredMessage } from '../lib/storedMessage.js';

// Article candidates are already fetched in full for the project, so review-step
// pagination just slices the in-memory list - no extra API calls needed.
const CANDIDATES_PAGE_SIZE = 10;

// The project create/edit flow, extracted out of ProjectsPage.jsx: a project
// is built from uploaded documents, so there is one wizard - describe it,
// choose who can see it, upload the files, review what the model split out
// of them, finish. Mounted only on /projects/new and /projects/:id/edit, so
// (unlike when this lived inside ProjectsPage) it owns its own routing hooks
// and can assume every render is a wizard render - no isFormRoute branch.
export default function ProjectWizard({ projects = [], users = [], onCreateProject, onUpdateProject }) {
  const location = useLocation();
  const navigate = useNavigate();
  const params = useParams();
  const { t, i18n } = useTranslation(['projects', 'documents']);
  const { t: tErrors } = useTranslation('errors');
  const locale = i18n.language;
  const { hasPermission } = useAuth();
  const canLinkUsers = hasPermission('projects.link_users');
  const canEditSources = hasPermission('sources.create') && hasPermission('sources.update');
  const STEP = useMemo(() => {
    const keys = ['basics', ...(canLinkUsers ? ['users'] : []), 'discovery', 'sources', 'upload', 'review', 'finish'];
    return Object.fromEntries(keys.map((key, index) => [key, index + 1]));
  }, [canLinkUsers]);
  const isEditRoute = location.pathname.endsWith('/edit');
  const editingId = isEditRoute ? Number(params.projectId) : null;
  const currentProject = useMemo(
    () => (editingId != null ? projects.find((project) => Number(project.id) === Number(editingId)) || null : null),
    [editingId, projects]
  );

  const [draft, setDraft] = useState(emptyDraft);
  const [isSaving, setIsSaving] = useState(false);
  const [userAssignQuery, setUserAssignQuery] = useState('');
  const [initialDraft, setInitialDraft] = useState(emptyDraft);
  const [showCancelModal, setShowCancelModal] = useState(false);
  const [wizardStep, setWizardStep] = useState(1);
  // Id of the project currently loaded into the draft - lets the reset effect
  // below tell "switched to a different project" apart from "the same
  // project's array reference changed" (a projects refetch mid-wizard), which
  // would otherwise wipe in-progress edits and kick the wizard back to step 1.
  const loadedProjectIdRef = useRef(null);
  const [metadataError, setMetadataError] = useState('');

  // --- Document pipeline state ---------------------------------------------
  const [offlineProjectId, setOfflineProjectId] = useState(null);
  const [isCreatingOfflineProject, setIsCreatingOfflineProject] = useState(false);
  const [documents, setDocuments] = useState([]);
  const [pendingFiles, setPendingFiles] = useState([]);
  const [publisherUrl, setPublisherUrl] = useState('');
  const [uploadingDocs, setUploadingDocs] = useState(false);
  const [extractingDocs, setExtractingDocs] = useState(false);
  const [dropActive, setDropActive] = useState(false);
  const fileInputRef = useRef(null);
  const documentsRef = useRef(documents);
  useEffect(() => {
    documentsRef.current = documents;
  }, [documents]);
  const [articleCandidates, setArticleCandidates] = useState([]);
  const [reviewingArticles, setReviewingArticles] = useState(false);
  const [decidingCandidate, setDecidingCandidate] = useState({});
  const [approvingAll, setApprovingAll] = useState(false);
  const [reanalyzing, setReanalyzing] = useState(false);

  const resetOfflinePipelineState = () => {
    setOfflineProjectId(null);
    setIsCreatingOfflineProject(false);
    setDocuments([]);
    setPendingFiles([]);
    setPublisherUrl('');
    setUploadingDocs(false);
    setExtractingDocs(false);
    setDropActive(false);
    setArticleCandidates([]);
    setReviewingArticles(false);
    setDecidingCandidate({});
    setApprovingAll(false);
    setReanalyzing(false);
  };

  const documentById = useMemo(() => new Map(documents.map((document) => [document.id, document])), [documents]);
  const candidatesByDocument = useMemo(() => {
    const map = new Map();
    articleCandidates.forEach((candidate) => {
      if (!map.has(candidate.document_id)) map.set(candidate.document_id, []);
      map.get(candidate.document_id).push(candidate);
    });
    return Array.from(map.entries());
  }, [articleCandidates]);
  // Grouped-by-document order (not raw articleCandidates order) so a page's
  // slice never interleaves two documents' rows.
  const orderedCandidates = useMemo(
    () => candidatesByDocument.flatMap(([, candidates]) => candidates),
    [candidatesByDocument]
  );
  const [candidatesPage, setCandidatesPage] = useState(1);
  const totalCandidatePages = Math.max(1, Math.ceil(orderedCandidates.length / CANDIDATES_PAGE_SIZE));
  useEffect(() => {
    setCandidatesPage((prev) => Math.min(prev, totalCandidatePages));
  }, [totalCandidatePages]);
  const candidatePageNumbers = useMemo(
    () => getPageNumbers(candidatesPage, totalCandidatePages),
    [candidatesPage, totalCandidatePages]
  );
  const pagedCandidatesByDocument = useMemo(() => {
    const start = (candidatesPage - 1) * CANDIDATES_PAGE_SIZE;
    const pageCandidates = orderedCandidates.slice(start, start + CANDIDATES_PAGE_SIZE);
    const map = new Map();
    pageCandidates.forEach((candidate) => {
      if (!map.has(candidate.document_id)) map.set(candidate.document_id, []);
      map.get(candidate.document_id).push(candidate);
    });
    return Array.from(map.entries());
  }, [orderedCandidates, candidatesPage]);
  const pendingCandidateCount = useMemo(
    () => articleCandidates.filter((candidate) => candidate.status === 'pending').length,
    [articleCandidates]
  );
  const approvedCandidateCount = useMemo(
    () => articleCandidates.filter((candidate) => candidate.status === 'approved').length,
    [articleCandidates]
  );
  const analyzedCandidateCount = useMemo(
    () =>
      articleCandidates.filter((candidate) => candidate.status === 'approved' && candidate.article_analysis_status === 'success')
        .length,
    [articleCandidates]
  );
  const failedAnalysisCandidateCount = useMemo(
    () =>
      articleCandidates.filter((candidate) => candidate.status === 'approved' && candidate.article_analysis_status === 'failed')
        .length,
    [articleCandidates]
  );
  // Approval no longer starts an analysis run on its own - an approved
  // candidate can sit here at 'pending'/'processing'-not-yet-reached (or with
  // no article_analysis_status at all) until the user explicitly runs
  // analysis. This is what decides whether to show the "Run analysis" button
  // and the not-analyzed-yet chip, as distinct from a genuine in-progress run
  // (article_analysis_status === 'processing').
  const notYetAnalyzedCandidateCount = useMemo(
    () =>
      articleCandidates.filter(
        (candidate) => candidate.status === 'approved' && candidate.article_analysis_status !== 'success'
          && candidate.article_analysis_status !== 'failed' && candidate.article_analysis_status !== 'processing'
      ).length,
    [articleCandidates]
  );

  useEffect(() => {
    if (isEditRoute) {
      if (!currentProject) {
        if (loadedProjectIdRef.current !== editingId) {
          setDraft(emptyDraft);
          setInitialDraft(emptyDraft);
        }
        return;
      }

      if (loadedProjectIdRef.current === Number(currentProject.id)) {
        // Same project already loaded - this fired only because the projects
        // array got a new reference (e.g. a source-creation refetch), not
        // because the user switched projects. Leave the in-progress draft
        // and wizard step alone.
        return;
      }
      loadedProjectIdRef.current = Number(currentProject.id);

      const draftFromProject = {
        name: currentProject.name || '',
        status: currentProject.status || 'draft',
        description: currentProject.description || '',
        location: currentProject.location || '',
        location_type: currentProject.location_type || '',
        target_audience: currentProject.target_audience || '',
        keywords: sanitizeTermArray(currentProject.keywords),
        hashtags: sanitizeTermArray(currentProject.hashtags),
        usernames: sanitizeTermArray(currentProject.usernames),
        start_date: toDateInput(currentProject.start_date),
        end_date: toDateInput(currentProject.end_date),
        user_ids: Array.isArray(currentProject.user_ids) ? currentProject.user_ids.map(Number) : [],
      };
      setDraft(draftFromProject);
      setUserAssignQuery('');
      setInitialDraft(draftFromProject);
      resetOfflinePipelineState();
      // The project already exists, so the document steps act on it directly
      // instead of waiting for ensureProject() to create one.
      setOfflineProjectId(Number(currentProject.id));
      setWizardStep(STEP.basics);
      setMetadataError('');
      return;
    }

    loadedProjectIdRef.current = null;
    setDraft(emptyDraft);
    setUserAssignQuery('');
    setInitialDraft(emptyDraft);
    setWizardStep(1);
    setMetadataError('');
    resetOfflinePipelineState();
  }, [currentProject, isEditRoute, editingId, STEP.basics]);

  const discardChanges = () => {
    setShowCancelModal(false);
    setUserAssignQuery('');
    setDraft(emptyDraft);
    navigate('/projects');
  };

  const toggleUserLink = (userId) => {
    const id = Number(userId);
    setDraft((prev) => ({
      ...prev,
      user_ids: prev.user_ids.includes(id)
        ? prev.user_ids.filter((value) => value !== id)
        : [...prev.user_ids, id],
    }));
  };

  // --- Document pipeline handlers -------------------------------------------

  // Creates the project as soon as the user leaves the basics step - documents
  // need a real project_id to attach to before the wizard reaches its final
  // step (mirrors CompetitorOnboarding's ensureStudy()). Idempotent: once
  // offlineProjectId is set - including when editing an existing project -
  // later calls just return it.
  const ensureOfflineProject = async () => {
    if (offlineProjectId) return offlineProjectId;
    if (isCreatingOfflineProject) return null;
    if (!draft.name.trim()) return null;

    setIsCreatingOfflineProject(true);
    setMetadataError('');
    try {
      const payload = {
        name: draft.name.trim(),
        status: draft.status,
        description: draft.description.trim(),
        location: draft.location.trim(),
        location_type: draft.location_type || null,
        target_audience: draft.target_audience.trim(),
        keywords: sanitizeTermArray(draft.keywords),
        hashtags: sanitizeTermArray(draft.hashtags),
        usernames: sanitizeTermArray(draft.usernames),
        start_date: draft.start_date || null,
        end_date: draft.end_date || null,
        ...(canLinkUsers ? { user_ids: draft.user_ids } : {}),
      };
      const created = await onCreateProject?.(payload);
      const createdId = Number(created?.project?.id);
      if (!Number.isFinite(createdId)) {
        throw new Error(t('wizard.errors.createProjectFailed'));
      }
      setOfflineProjectId(createdId);
      return createdId;
    } catch (error) {
      setMetadataError(error?.code ? translateApiError(tErrors, error) : (error?.message || t('wizard.errors.createProjectFailed')));
      return null;
    } finally {
      setIsCreatingOfflineProject(false);
    }
  };

  const addPendingFiles = (fileList) => {
    const incoming = Array.from(fileList || []);
    if (incoming.length) setPendingFiles((prev) => [...prev, ...incoming]);
  };

  const removePendingFile = (index) => {
    setPendingFiles((prev) => prev.filter((_, i) => i !== index));
  };

  const removeDocument = async (documentId) => {
    try {
      await deleteProjectDocument(documentId);
      setDocuments((prev) => prev.filter((document) => document.id !== documentId));
    } catch (error) {
      setMetadataError(error?.code ? translateApiError(tErrors, error) : (error?.message || t('documents:wizard.errors.removeDocumentFailed')));
    }
  };

  const refreshArticleCandidates = async (projectId) => {
    const result = await listProjectDocumentArticles(projectId);
    setArticleCandidates(result.articles || []);
  };

  const uploadPendingDocuments = async () => {
    if (!pendingFiles.length) return;
    setMetadataError('');
    setUploadingDocs(true);
    let id;
    let uploadedIds;
    try {
      id = await ensureOfflineProject();
      if (!id) throw new Error(t('wizard.errors.createProjectFailed'));
      const result = await uploadProjectDocuments(id, pendingFiles, publisherUrl);
      uploadedIds = (result.documents || []).map((document) => document.id);
      setPendingFiles([]);
      setPublisherUrl('');
    } catch (error) {
      setMetadataError(error?.code ? translateApiError(tErrors, error) : (error?.message || t('documents:wizard.errors.uploadFailed')));
      setUploadingDocs(false);
      return;
    }
    setUploadingDocs(false);
    if (!uploadedIds.length) return;

    setExtractingDocs(true);
    try {
      await pollProjectDocumentExtraction(id, uploadedIds, setDocuments);
      await pollProjectArticleCandidates(id, uploadedIds, setDocuments);
      await refreshArticleCandidates(id);
    } catch (error) {
      setMetadataError(error?.code ? translateApiError(tErrors, error) : (error?.message || t('documents:wizard.errors.processFailed')));
    } finally {
      setExtractingDocs(false);
    }
  };

  const decideCandidate = async (candidateId, status) => {
    setDecidingCandidate((prev) => ({ ...prev, [candidateId]: true }));
    try {
      const result = await setProjectDocumentArticleStatus(candidateId, status);
      setArticleCandidates((prev) => prev.map((candidate) => (candidate.id === candidateId ? result.article : candidate)));
    } catch (error) {
      setMetadataError(error?.code ? translateApiError(tErrors, error) : (error?.message || t('documents:wizard.errors.updateArticleFailed')));
    } finally {
      setDecidingCandidate((prev) => ({ ...prev, [candidateId]: false }));
    }
  };

  const approveAllPending = async () => {
    if (!offlineProjectId) return;
    setMetadataError('');
    setApprovingAll(true);
    try {
      await approveAllProjectDocumentArticles(offlineProjectId);
      await refreshArticleCandidates(offlineProjectId);
    } catch (error) {
      setMetadataError(error?.code ? translateApiError(tErrors, error) : (error?.message || t('documents:wizard.errors.approveAllFailed')));
    } finally {
      setApprovingAll(false);
    }
  };

  // Explicitly starts (or joins) a tracked analysis run for every approved
  // candidate that hasn't succeeded yet - not-yet-analyzed and failed alike
  // (reanalyzeDocumentArticles scopes to scope="pending" server-side, which
  // covers both). Approving a candidate no longer starts this on its own, so
  // this button is the only way analysis runs from the wizard; keeps polling
  // the candidates afterwards so the per-article status on this step updates
  // as the run works through them - the run itself is watchable in full on
  // the Analysis Runs page.
  const runAnalysis = async () => {
    if (!offlineProjectId) return;
    setMetadataError('');
    setReanalyzing(true);
    try {
      await reanalyzeProjectDocumentArticles(offlineProjectId);
      await pollProjectArticleAnalysis(offlineProjectId, setArticleCandidates);
    } catch (error) {
      setMetadataError(error?.code ? translateApiError(tErrors, error) : (error?.message || t('documents:wizard.errors.reanalyzeFailed')));
    } finally {
      setReanalyzing(false);
    }
  };

  // Resumes extraction/splitting polling when the review step is (re)entered
  // (e.g. the user navigated away mid-poll) and always refreshes the
  // candidate list once. Reads documentsRef rather than documents so this
  // only depends on step/mode/project - not on every document-list update,
  // which would otherwise restart the poll loop repeatedly.
  useEffect(() => {
    if (wizardStep !== STEP.review || !offlineProjectId) return;
    let cancelled = false;
    const stillPendingIds = (documentsRef.current || [])
      .filter((document) => document.articles_status === 'pending' || document.articles_status === 'generating')
      .map((document) => document.id);

    (async () => {
      if (stillPendingIds.length) {
        setReviewingArticles(true);
        try {
          await pollProjectArticleCandidates(offlineProjectId, stillPendingIds, (docs) => {
            if (!cancelled) setDocuments(docs);
          });
        } finally {
          if (!cancelled) setReviewingArticles(false);
        }
      }
      if (!cancelled) await refreshArticleCandidates(offlineProjectId);
    })();

    return () => {
      cancelled = true;
    };
  }, [wizardStep, offlineProjectId, STEP.review]);

  // Refreshes analysis status (and resumes watching it) whenever the review
  // or finish step is entered - cheap even when nothing is active, since
  // pollProjectArticleAnalysis returns after a single list call in that case.
  useEffect(() => {
    if (!offlineProjectId) return;
    if (wizardStep !== STEP.review && wizardStep !== STEP.finish) return;
    let cancelled = false;
    pollProjectArticleAnalysis(offlineProjectId, (list) => {
      if (!cancelled) setArticleCandidates(list);
    }).catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [wizardStep, offlineProjectId, STEP.review, STEP.finish]);

  // Whether the online tier is on. Discovery, schedule and sources are the
  // scraper wizard's steps and stay in the flow either way; with collection
  // off they say so instead of failing with a 409 (nothing here ever fetches).
  const [collectionEnabled, setCollectionEnabled] = useState(false);
  useEffect(() => {
    let cancelled = false;
    getCollectionHealth()
      .then((health) => { if (!cancelled) setCollectionEnabled(Boolean(health?.collection_enabled)); })
      .catch(() => { if (!cancelled) setCollectionEnabled(false); });
    return () => { cancelled = true; };
  }, []);

  // Discovery step "Continue": save the terms the person filled or accepted.
  const [isSavingDiscovery, setIsSavingDiscovery] = useState(false);
  const saveDiscoveryAndContinue = async () => {
    if (!offlineProjectId) return;
    setIsSavingDiscovery(true);
    setMetadataError('');
    try {
      await onUpdateProject?.(offlineProjectId, {
        target_audience: draft.target_audience.trim(),
        keywords: sanitizeTermArray(draft.keywords),
        hashtags: sanitizeTermArray(draft.hashtags),
        usernames: sanitizeTermArray(draft.usernames),
      });
      setWizardStep(STEP.sources);
    } catch (error) {
      setMetadataError(error?.code ? translateApiError(tErrors, error) : (error?.message || t('wizard.errors.finishProjectFailed')));
    } finally {
      setIsSavingDiscovery(false);
    }
  };

  // Finish step "Run automatically" (strata-scraper's step 4): the project's
  // repeat collection schedule, loaded when the step opens and saved on Finish.
  const canEditSchedule = hasPermission('projects.update');
  const [scheduleForm, setScheduleForm] = useState(null);
  const [scheduleLoadedFor, setScheduleLoadedFor] = useState(null);
  const [scheduleDirty, setScheduleDirty] = useState(false);
  useEffect(() => {
    if (wizardStep !== STEP.finish || !offlineProjectId || scheduleLoadedFor === offlineProjectId) return undefined;
    let cancelled = false;
    getCollectionSchedule(offlineProjectId)
      .then((schedule) => {
        if (cancelled) return;
        setScheduleForm(scheduleFormFrom(schedule));
        setScheduleLoadedFor(offlineProjectId);
        setScheduleDirty(false);
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [wizardStep, offlineProjectId, scheduleLoadedFor, STEP.finish]);

  const finishOffline = async () => {
    if (isSaving || !offlineProjectId) return;
    if (scheduleForm && !scheduleFormValid(scheduleForm)) return;
    setIsSaving(true);
    setMetadataError('');
    try {
      if (canEditSchedule && scheduleForm && scheduleDirty) {
        await saveCollectionSchedule(offlineProjectId, schedulePayloadFrom(scheduleForm));
        setScheduleDirty(false);
      }
      const payload = {
        name: draft.name.trim(),
        status: draft.status,
        description: draft.description.trim(),
        location: draft.location.trim(),
        location_type: draft.location_type || null,
        target_audience: draft.target_audience.trim(),
        keywords: sanitizeTermArray(draft.keywords),
        hashtags: sanitizeTermArray(draft.hashtags),
        usernames: sanitizeTermArray(draft.usernames),
        start_date: draft.start_date || null,
        end_date: draft.end_date || null,
        ...(canLinkUsers ? { user_ids: draft.user_ids } : {}),
      };
      await onUpdateProject?.(offlineProjectId, payload);
      navigate(`/projects/${offlineProjectId}`);
    } catch (error) {
      setMetadataError(error?.code ? translateApiError(tErrors, error) : (error?.message || t('wizard.errors.finishProjectFailed')));
    } finally {
      setIsSaving(false);
    }
  };

  const isDirty = useMemo(() => {
    return JSON.stringify(normalizeDraftForCompare(draft)) !== JSON.stringify(normalizeDraftForCompare(initialDraft));
  }, [draft, initialDraft]);

  const handleCancel = () => {
    if (isDirty) {
      setShowCancelModal(true);
      return;
    }
    discardChanges();
  };

  const heading = isEditRoute ? t('wizard.heading.edit') : t('wizard.heading.create');
  const step1Complete = Boolean(draft.name.trim() && draft.description.trim());
  const totalSteps = Object.keys(STEP).length;
  const stepMeta = {
    basics: { label: t('wizard.stepNav.basics.label'), detail: t('wizard.stepNav.basics.detail'), complete: step1Complete },
    users: { label: t('wizard.stepNav.users.label'), detail: t('wizard.stepNav.users.detail'), complete: true },
    discovery: { label: t('wizard.stepNav.discovery.label'), detail: t('wizard.stepNav.discovery.detail'), complete: true },
    sources: { label: t('wizard.stepNav.sources.label'), detail: t('wizard.stepNav.sources.detail'), complete: true },
    upload: { label: t('documents:wizard.stepNav.upload.label'), detail: t('documents:wizard.stepNav.upload.detail'), complete: true },
    review: { label: t('documents:wizard.stepNav.review.label'), detail: t('documents:wizard.stepNav.review.detail'), complete: true },
    finish: { label: t('wizard.stepNav.finish.label'), detail: t('wizard.stepNav.finish.detail'), complete: true },
  };
  const stepOrder = Object.keys(STEP).sort((a, b) => STEP[a] - STEP[b]);

  return (
    <div className="admin-page-shell">
      <div className="admin-page-header">
        <div>
          <div className="admin-page-kicker">
            <CalendarDays size={14} /> {t('shared.opinionMonitoringKicker')}
          </div>
          <h1 className="admin-page-title">{heading}</h1>
          <p className="admin-page-subtitle">
            {isEditRoute
              ? t('wizard.subheading.edit', { steps: totalSteps })
              : t('wizard.subheading.create', { steps: totalSteps })}
          </p>
        </div>
        <div className="admin-page-toolbar">
          <div className="admin-page-toolbar-meta">
            <span>{t('wizard.toolbar.stepLabel')}</span>
            <strong>{t('wizard.toolbar.stepOfTotal', { step: wizardStep, total: totalSteps })}</strong>
          </div>
          <div className="admin-page-toolbar-meta">
            <span>{t('wizard.toolbar.documentsLabel')}</span>
            <strong>{formatNumber(documents.length, locale)}</strong>
          </div>
        </div>
      </div>

      <div className="glass-card project-wizard-shell">
        <div className="project-wizard-steps">
          {stepOrder.map((key) => {
            const item = stepMeta[key];
            const step = STEP[key];
            const active = wizardStep === step;
            const done = wizardStep > step;
            const allowed = stepOrder.filter((k) => STEP[k] < step).every((k) => stepMeta[k].complete);
            return (
              <button
                key={key}
                type="button"
                onClick={() => {
                  if (allowed) {
                    setWizardStep(step);
                  }
                }}
                className={`btn-secondary project-wizard-step-btn${active ? ' is-active' : ''}`}
                aria-current={active ? 'step' : undefined}
              >
                <span className="panel-chip project-wizard-step-num">
                  {done ? t('wizard.stepNav.done') : `0${step}`}
                </span>
                <span className="project-wizard-step-text">
                  <strong className="project-wizard-step-label">{item.label}</strong>
                  <span className="project-wizard-step-detail">{item.detail}</span>
                </span>
              </button>
            );
          })}
        </div>

        {wizardStep === STEP.basics && (
        <div className="glass-card project-wizard-panel">
          <div className="panel-header-tight" style={{ marginBottom: 12 }}>
            <strong style={{ fontSize: '1rem' }}>{t('wizard.basics.stepHeading', { step: STEP.basics })}</strong>
            <span className="panel-chip">{step1Complete ? t('wizard.basics.readyChip') : t('wizard.basics.requiredChip')}</span>
          </div>
          <div style={{ display: 'grid', gap: 10 }}>
            <label style={{ display: 'grid', gap: 6 }}>
              <span style={{ fontSize: '0.78rem', textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--text-light)' }}>{t('wizard.basics.nameLabel')}</span>
              <input
                type="text"
                className="source-input"
                placeholder={t('wizard.basics.nameLabel')}
                value={draft.name}
                onChange={(e) => setDraft((prev) => ({ ...prev, name: e.target.value }))}
                disabled={isSaving}
                dir="auto"
              />
            </label>
            <label style={{ display: 'grid', gap: 6 }}>
              <span style={{ fontSize: '0.78rem', textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--text-light)' }}>{t('wizard.basics.descriptionLabel')}</span>
              <textarea
                className="source-input"
                placeholder={t('wizard.basics.descriptionPlaceholder')}
                rows={4}
                value={draft.description}
                onChange={(e) => setDraft((prev) => ({ ...prev, description: e.target.value }))}
                style={{ resize: 'vertical', minHeight: 110 }}
                disabled={isSaving}
                dir="auto"
              />
            </label>

            <ErrorBanner message={metadataError} />

            <div className="project-wizard-nav-row">
              <span style={{ color: 'var(--text-light)', fontSize: '0.85rem', lineHeight: 1.5 }}>
                {t('wizard.basics.footnote')}
              </span>
              <div className="project-wizard-nav-actions">
                <button
                  type="button"
                  className="btn-primary wizard-btn-continue"
                  onClick={async () => {
                    if (STEP.users) {
                      setWizardStep(STEP.users);
                      return;
                    }
                    const id = await ensureOfflineProject();
                    if (id) setWizardStep(STEP.discovery);
                  }}
                  disabled={!step1Complete || isSaving || isCreatingOfflineProject}
                >
                  {isCreatingOfflineProject ? (
                    <>
                      <RefreshCw size={16} className="spin" /> {t('wizard.actions.creatingProject')}
                    </>
                  ) : (
                    t('wizard.actions.continue')
                  )}
                </button>
              </div>
            </div>
          </div>
        </div>
        )}

        {canLinkUsers && wizardStep === STEP.users && (
        <div className="glass-card project-wizard-panel">
          <div className="panel-header-tight" style={{ marginBottom: 12 }}>
            <strong style={{ fontSize: '1rem' }}>{t('wizard.users.stepHeading', { step: STEP.users })}</strong>
            <span className="panel-chip">{t('wizard.users.selectedCount', { count: draft.user_ids.length, formattedCount: formatNumber(draft.user_ids.length, locale) })}</span>
          </div>
          <div style={{ display: 'grid', gap: 14 }}>
            <UserAssignField
              users={users}
              selectedIds={draft.user_ids}
              onToggle={toggleUserLink}
              query={userAssignQuery}
              onQueryChange={setUserAssignQuery}
              disabled={isSaving}
            />

            <div className="project-wizard-nav-row">
              <button type="button" className="btn-secondary wizard-btn-back" onClick={() => setWizardStep(STEP.basics)} disabled={isSaving}>
                {t('common:actions.back')}
              </button>
              <button
                type="button"
                className="btn-primary wizard-btn-continue"
                onClick={async () => {
                  const id = await ensureOfflineProject();
                  if (id) setWizardStep(STEP.discovery);
                }}
                disabled={isSaving || isCreatingOfflineProject}
              >
                {isCreatingOfflineProject ? (
                  <>
                    <RefreshCw size={16} className="spin" /> {t('wizard.actions.creatingProject')}
                  </>
                ) : (
                  t('wizard.actions.continue')
                )}
              </button>
            </div>
          </div>
        </div>
        )}

        {wizardStep === STEP.discovery && (
          <DiscoveryStep
            stepNumber={STEP.discovery}
            draft={draft}
            setDraft={setDraft}
            projectId={offlineProjectId}
            collectionEnabled={collectionEnabled}
            disabled={isSaving}
            saving={isSavingDiscovery}
            error={metadataError}
            onError={setMetadataError}
            onBack={() => setWizardStep(STEP.users || STEP.basics)}
            onContinue={saveDiscoveryAndContinue}
          />
        )}

        {wizardStep === STEP.sources && (
          <SourcesStep
            stepNumber={STEP.sources}
            draft={draft}
            setDraft={setDraft}
            projectId={offlineProjectId}
            isEditRoute={isEditRoute}
            canEditSources={canEditSources}
            canEditNewsCollector={hasPermission('projects.update')}
            disabled={isSaving}
            onBack={() => setWizardStep(STEP.discovery)}
            onContinue={() => setWizardStep(STEP.upload)}
          />
        )}

        {wizardStep === STEP.upload && (
        <div className="glass-card project-wizard-panel">
          <div className="panel-header-tight" style={{ marginBottom: 12 }}>
            <strong style={{ fontSize: '1rem' }}>{t('documents:wizard.upload.stepHeading', { step: STEP.upload })}</strong>
            <span className="panel-chip">{t('documents:wizard.upload.uploadedCount', { count: documents.length, formattedCount: formatNumber(documents.length, locale) })}</span>
          </div>

          <ErrorBanner message={metadataError} />

          <div
            className={`proj-dropzone${dropActive ? ' proj-dropzone-active' : ''}`}
            style={{ marginTop: 12 }}
            role="button"
            tabIndex={0}
            onClick={() => fileInputRef.current?.click()}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                fileInputRef.current?.click();
              }
            }}
            onDragEnter={(e) => {
              e.preventDefault();
              setDropActive(true);
            }}
            onDragOver={(e) => {
              e.preventDefault();
              setDropActive(true);
            }}
            onDragLeave={(e) => {
              e.preventDefault();
              setDropActive(false);
            }}
            onDrop={(e) => {
              e.preventDefault();
              setDropActive(false);
              addPendingFiles(e.dataTransfer.files);
            }}
          >
            <div className="proj-dropzone-icon">
              <Upload size={20} />
            </div>
            <div className="proj-dropzone-title">{t('documents:wizard.upload.dropzone.title')}</div>
            <div className="proj-dropzone-hint">{t('documents:wizard.upload.dropzone.hint')}</div>
            <div className="proj-dropzone-types">
              {['PDF', 'DOC', 'DOCX', 'XLS', 'XLSX', 'CSV', 'PNG', 'JPG', 'JSON', 'JSONL'].map((ext) => (
                <span key={ext} className="panel-chip muted">
                  {ext}
                </span>
              ))}
            </div>
            {/* A JSON/JSONL upload is already a list of articles, so it skips
                the LLM split entirely — worth saying, since it also means
                those files keep each record's own link and date. */}
            <div className="proj-dropzone-hint" style={{ marginTop: 6 }}>
              {t('documents:wizard.upload.dropzone.recordsHint')}
            </div>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept=".pdf,.doc,.docx,.xls,.xlsx,.csv,.png,.jpg,.jpeg,.json,.jsonl,.ndjson"
              className="proj-sr-only"
              onChange={(e) => {
                addPendingFiles(e.target.files);
                e.target.value = '';
              }}
            />
          </div>

          <label style={{ display: 'grid', gap: 6, marginTop: 14 }}>
            <span style={{ fontSize: '0.78rem', textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--text-light)' }}>
              {t('documents:wizard.upload.publisherUrl.label')}
            </span>
            <input
              type="url"
              className="source-input"
              placeholder="https://publisher.example"
              value={publisherUrl}
              onChange={(event) => setPublisherUrl(event.target.value)}
              disabled={uploadingDocs || extractingDocs}
            />
            <span className="proj-row-desc">
              {t('documents:wizard.upload.publisherUrl.hint')}
            </span>
          </label>

          {pendingFiles.length > 0 && (
            <div className="proj-rows" style={{ marginTop: 14 }}>
              {pendingFiles.map((file, index) => (
                <div key={`${file.name}-${index}`} className="proj-row">
                  <div className="proj-row-main">
                    <span className="proj-row-name" dir="auto">{file.name}</span>
                    <span className="proj-row-desc">{t('documents:wizard.upload.pendingFile.sizeKb', { size: formatNumber((file.size / 1024).toFixed(0), locale) })}</span>
                  </div>
                  <div className="proj-row-side">
                    <button
                      type="button"
                      className="btn-secondary"
                      style={{ padding: '6px 10px', fontSize: '0.78rem' }}
                      onClick={() => removePendingFile(index)}
                    >
                      {t('common:actions.remove')}
                    </button>
                  </div>
                </div>
              ))}
              <button
                type="button"
                className="btn-primary"
                onClick={uploadPendingDocuments}
                disabled={uploadingDocs || !draft.name.trim()}
                style={{ alignSelf: 'flex-start' }}
              >
                {uploadingDocs ? (
                  <>
                    <RefreshCw size={16} className="spin" /> {t('documents:wizard.upload.uploadButton.uploading')}
                  </>
                ) : (
                  t('documents:wizard.upload.uploadButton.upload', { count: pendingFiles.length, formattedCount: formatNumber(pendingFiles.length, locale) })
                )}
              </button>
            </div>
          )}

          {documents.length > 0 ? (
            <div className="proj-rows" style={{ marginTop: 14 }}>
              {documents.map((document) => {
                const active = document.status === 'uploaded' || document.status === 'processing';
                return (
                  <div key={document.id} className="proj-row">
                    <div className="proj-row-main">
                      <span className="proj-row-name" dir="auto">{document.original_filename}</span>
                      {document.publisher_url && (
                        <span className="proj-row-desc" dir="auto">{t('documents:wizard.upload.document.publisher', { url: document.publisher_url })}</span>
                      )}
                      {document.extraction_error && (
                        <span className="proj-row-desc" dir="auto" style={{ color: 'var(--negative)', display: 'flex', alignItems: 'center', gap: 4 }}>
                          <AlertTriangle size={12} /> {formatStoredMessage(tErrors, document.extraction_error, { language: i18n.language })}
                        </span>
                      )}
                      {/* Only a records file sets this on a *successful* read —
                          it is how a cut-off import ("first 500 of 40,000")
                          says so, which would otherwise look complete. */}
                      {document.articles_error && (
                        <span className="proj-row-desc" dir="auto" style={{ color: 'var(--warning)', display: 'flex', alignItems: 'center', gap: 4 }}>
                          <AlertTriangle size={12} /> {formatStoredMessage(tErrors, document.articles_error, { language: i18n.language })}
                        </span>
                      )}
                    </div>
                    <div className="proj-row-side">
                      {active ? (
                        <span className="panel-chip warning" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                          <RefreshCw size={12} className="spin" />
                          {t('documents:wizard.upload.document.status.reading')}
                          {document.total_chunks ? t('documents:wizard.upload.document.status.readingProgress', { processed: formatNumber(document.processed_chunks || 0, locale), total: formatNumber(document.total_chunks, locale) }) : ''}
                          {extractingDocs ? t('documents:wizard.upload.document.status.readingContentsSuffix') : ''}
                        </span>
                      ) : document.status === 'failed' ? (
                        <span className="panel-chip">{t('documents:wizard.upload.document.status.notExtracted')}</span>
                      ) : (
                        <span className="panel-chip success">
                          {document.extraction_method === 'ocr'
                            ? t('documents:wizard.upload.document.status.extractedOcr')
                            : document.extraction_method === 'mixed'
                            ? t('documents:wizard.upload.document.status.extractedMixed')
                            : t('documents:wizard.upload.document.status.extracted')}
                        </span>
                      )}
                      <button
                        type="button"
                        className="btn-secondary"
                        style={{ padding: '6px 10px', fontSize: '0.78rem' }}
                        onClick={() => removeDocument(document.id)}
                      >
                        {t('common:actions.remove')}
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          ) : pendingFiles.length === 0 ? (
            <div className="admin-empty-state" style={{ padding: '16px 10px', marginTop: 14 }}>
              <div className="admin-empty-state-icon">
                <Upload size={18} />
              </div>
              <strong>{t('documents:wizard.upload.emptyTitle')}</strong>
              <span>{t('documents:wizard.upload.emptyBody')}</span>
            </div>
          ) : null}

          <div className="project-wizard-nav-row" style={{ marginTop: 16 }}>
            <button type="button" className="btn-secondary wizard-btn-back" onClick={() => setWizardStep(STEP.sources)} disabled={uploadingDocs}>
              {t('common:actions.back')}
            </button>
            <button
              type="button"
              className="btn-primary wizard-btn-continue"
              onClick={() => setWizardStep(STEP.review)}
              disabled={uploadingDocs}
            >
              {documents.length ? t('documents:wizard.upload.continueButton') : t('documents:wizard.upload.skipButton')}
            </button>
          </div>
        </div>
        )}

        {wizardStep === STEP.review && (
        <div className="glass-card project-wizard-panel">
          <div className="panel-header-tight" style={{ marginBottom: 12 }}>
            <strong style={{ fontSize: '1rem' }}>{t('documents:wizard.review.stepHeading', { step: STEP.review })}</strong>
            <span className="panel-chip">
              {t('documents:wizard.review.summaryChip', { approved: approvedCandidateCount, pending: pendingCandidateCount })}
            </span>
          </div>
          <p style={{ color: 'var(--text-light)', fontSize: '0.85rem', marginTop: 0, marginBottom: 14, lineHeight: 1.5 }}>
            {t('documents:wizard.review.description')}
          </p>

          <ErrorBanner message={metadataError} />

          {reviewingArticles ? (
            <div className="admin-empty-state" style={{ padding: '16px 10px' }}>
              <div className="admin-empty-state-icon">
                <RefreshCw size={18} className="spin" />
              </div>
              <strong>{t('documents:wizard.review.loadingTitle')}</strong>
            </div>
          ) : articleCandidates.length === 0 ? (
            <div className="admin-empty-state" style={{ padding: '16px 10px' }}>
              <div className="admin-empty-state-icon">
                <FileCheck size={18} />
              </div>
              <strong>{t('documents:wizard.review.emptyTitle')}</strong>
              <span>
                {documents.some((document) => document.articles_status === 'failed')
                  ? t('documents:wizard.review.emptySplittingFailed')
                  : documents.length
                  ? t('documents:wizard.review.emptyGoBack')
                  : t('documents:wizard.review.emptyNoDocuments')}
              </span>
            </div>
          ) : (
            <>
              <div className="project-wizard-nav-row" style={{ marginBottom: 12 }}>
                <span style={{ color: 'var(--text-light)', fontSize: '0.85rem' }}>
                  {t('documents:wizard.review.summaryChip', { approved: approvedCandidateCount, pending: pendingCandidateCount })}
                </span>
                <button
                  type="button"
                  className="btn-primary"
                  onClick={approveAllPending}
                  disabled={approvingAll || !pendingCandidateCount}
                >
                  {approvingAll ? (
                    <>
                      <RefreshCw size={16} className="spin" /> {t('documents:wizard.review.approving')}
                    </>
                  ) : (
                    <>
                      <ListChecks size={16} /> {t('documents:wizard.review.approveAllButton')}{pendingCandidateCount ? t('documents:wizard.review.approveAllCount', { count: pendingCandidateCount }) : ''}
                    </>
                  )}
                </button>
              </div>

              {pagedCandidatesByDocument.map(([documentId, candidates]) => (
                <div key={documentId} style={{ marginBottom: 14 }}>
                  <div
                    dir="auto"
                    style={{
                      fontSize: '0.74rem',
                      textTransform: 'uppercase',
                      letterSpacing: '0.05em',
                      color: 'var(--text-light)',
                      marginBottom: 8,
                    }}
                  >
                    {documentById.get(documentId)?.original_filename || t('documents:wizard.review.documentFallback')}
                  </div>
                  <div className="proj-rows">
                    {candidates.map((candidate) => (
                      <div key={candidate.id} className="proj-row" style={{ alignItems: 'flex-start' }}>
                        <div className="proj-row-main">
                          <span className="proj-row-name" dir="auto">{candidate.title}</span>
                          {candidate.summary && <span className="proj-row-desc" dir="auto">{candidate.summary}</span>}
                          {candidate.status === 'approved' && (
                            <span style={{ marginTop: 2 }}>
                              {candidate.article_analysis_status === 'success' ? (
                                <span className="panel-chip success">{t('documents:wizard.review.status.analyzed')}</span>
                              ) : candidate.article_analysis_status === 'failed' ? (
                                <span className="panel-chip">{t('documents:wizard.review.status.analysisFailed')}</span>
                              ) : candidate.article_analysis_status === 'processing' ? (
                                <span className="panel-chip warning" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                                  <RefreshCw size={11} className="spin" /> {t('documents:wizard.review.status.analyzing')}
                                </span>
                              ) : (
                                <span className="panel-chip">{t('documents:wizard.review.status.notAnalyzed')}</span>
                              )}
                            </span>
                          )}
                        </div>
                        <div className="proj-row-side">
                          {candidate.status === 'approved' ? (
                            <span className="panel-chip success">{t('documents:wizard.review.status.approved')}</span>
                          ) : candidate.status === 'rejected' ? (
                            <span className="panel-chip">{t('documents:wizard.review.status.rejected')}</span>
                          ) : (
                            <>
                              <button
                                type="button"
                                className="btn-secondary"
                                style={{ padding: '6px 10px', fontSize: '0.78rem' }}
                                onClick={() => decideCandidate(candidate.id, 'rejected')}
                                disabled={Boolean(decidingCandidate[candidate.id])}
                              >
                                {t('documents:wizard.review.rejectButton')}
                              </button>
                              <button
                                type="button"
                                className="btn-primary"
                                style={{ padding: '6px 10px', fontSize: '0.78rem' }}
                                onClick={() => decideCandidate(candidate.id, 'approved')}
                                disabled={Boolean(decidingCandidate[candidate.id])}
                              >
                                {decidingCandidate[candidate.id] ? <RefreshCw size={13} className="spin" /> : t('documents:wizard.review.approveButton')}
                              </button>
                            </>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ))}

              {totalCandidatePages > 1 && (
                <div className="proj-pagination" role="navigation" aria-label={t('documents:wizard.review.paginationLabel')}>
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => setCandidatesPage((prev) => Math.max(1, prev - 1))}
                    disabled={candidatesPage <= 1}
                  >
                    <ChevronLeft size={16} className="rtl-mirror" /> {t('common:actions.previous')}
                  </button>
                  {candidatePageNumbers.map((page, index) =>
                    page === '...' ? (
                      <span key={`ellipsis-${index}`} className="proj-page-ellipsis">
                        &hellip;
                      </span>
                    ) : (
                      <button
                        key={page}
                        type="button"
                        className={`proj-page-btn ${page === candidatesPage ? 'active' : ''}`}
                        onClick={() => setCandidatesPage(page)}
                        aria-current={page === candidatesPage ? 'page' : undefined}
                      >
                        {formatNumber(page, locale)}
                      </button>
                    )
                  )}
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => setCandidatesPage((prev) => Math.min(totalCandidatePages, prev + 1))}
                    disabled={candidatesPage >= totalCandidatePages}
                  >
                    {t('common:actions.next')} <ChevronRight size={16} className="rtl-mirror" />
                  </button>
                </div>
              )}
            </>
          )}

          <div className="project-wizard-nav-row" style={{ marginTop: 16 }}>
            <button
              type="button"
              className="btn-secondary wizard-btn-back"
              onClick={() => setWizardStep(STEP.upload)}
              disabled={reviewingArticles}
            >
              {t('common:actions.back')}
            </button>
            <button
              type="button"
              className="btn-primary wizard-btn-continue"
              onClick={() => setWizardStep(STEP.finish)}
              disabled={reviewingArticles}
            >
              {t('documents:wizard.review.continueButton')}
            </button>
          </div>
        </div>
        )}

        {wizardStep === STEP.finish && (
        <div className="glass-card project-wizard-panel">
          <div className="panel-header-tight project-wizard-panel-header">
            <strong style={{ fontSize: '1rem' }}>{t('wizard.finish.stepHeading', { step: STEP.finish })}</strong>
            <span className="panel-chip">{draft.name}</span>
          </div>

          <div className="fstep-stats">
            <div className="fstep-stat">
              <FileCheck size={18} aria-hidden="true" />
              <strong>{formatNumber(documents.length, locale)}</strong>
              <span>{t('wizard.finish.stats.documents')}</span>
            </div>
            <div className="fstep-stat">
              <ListChecks size={18} aria-hidden="true" />
              <strong>{formatNumber(approvedCandidateCount, locale)}</strong>
              <span>{t('wizard.finish.stats.articles')}</span>
            </div>
            <div className="fstep-stat">
              <ScanText size={18} aria-hidden="true" />
              <strong>{formatNumber(analyzedCandidateCount, locale)}</strong>
              <span>{t('wizard.finish.stats.analyzed')}</span>
            </div>
            {(failedAnalysisCandidateCount > 0 || notYetAnalyzedCandidateCount > 0) && (
              <div className="fstep-stat is-warn">
                <AlertTriangle size={18} aria-hidden="true" />
                <strong>{formatNumber(failedAnalysisCandidateCount + notYetAnalyzedCandidateCount, locale)}</strong>
                <span>{t('wizard.finish.stats.pending')}</span>
              </div>
            )}
          </div>

          <ErrorBanner message={metadataError} />

          {(failedAnalysisCandidateCount > 0 || notYetAnalyzedCandidateCount > 0) && (
            <div className="dstep-notice dstep-notice-warn" role="note" style={{ marginBottom: 14, alignItems: 'center' }}>
              <AlertTriangle size={16} aria-hidden="true" />
              <span style={{ flex: 1 }}>
                {failedAnalysisCandidateCount > 0 ? t('documents:wizard.finish.summary.failedSuffix', { count: failedAnalysisCandidateCount, formattedCount: formatNumber(failedAnalysisCandidateCount, locale) }) : ''}
                {notYetAnalyzedCandidateCount > 0 ? t('documents:wizard.finish.summary.notAnalyzedSuffix', { count: notYetAnalyzedCandidateCount, formattedCount: formatNumber(notYetAnalyzedCandidateCount, locale) }) : ''}
              </span>
              <button type="button" className="btn-secondary" onClick={runAnalysis} disabled={reanalyzing}>
                {reanalyzing ? (
                  <>
                    <RefreshCw size={16} className="spin" /> {t('documents:wizard.finish.running')}
                  </>
                ) : (
                  failedAnalysisCandidateCount > 0 && notYetAnalyzedCandidateCount === 0
                    ? t('documents:wizard.finish.rerunButton')
                    : t('documents:wizard.finish.runAnalysisButton')
                )}
              </button>
            </div>
          )}

          {!isEditRoute && (
            <section className="dstep-card" style={{ marginBottom: 14 }} aria-labelledby="project-status-choice-label">
              <div className="dstep-card-head">
                <strong id="project-status-choice-label">{t('wizard.finish.statusChoice.label')}</strong>
              </div>
              <div className="dstep-modes" role="radiogroup" aria-labelledby="project-status-choice-label" style={{ marginBottom: 0 }}>
                {['draft', 'active'].map((status) => (
                  <button
                    key={status}
                    type="button"
                    role="radio"
                    aria-checked={draft.status === status}
                    className={`dstep-mode${draft.status === status ? ' is-active' : ''}`}
                    onClick={() => setDraft((prev) => ({ ...prev, status }))}
                    disabled={isSaving}
                  >
                    <span className="dstep-mode-text">
                      <strong>{t(`wizard.finish.statusChoice.${status}Option`)}</strong>
                      <span>{t(`wizard.finish.statusChoice.${status}Help`)}</span>
                    </span>
                  </button>
                ))}
              </div>
            </section>
          )}

          {offlineProjectId && (
            <div style={{ marginBottom: 14 }}>
              {!collectionEnabled && (
                <div className="dstep-notice" role="note">
                  <AlertTriangle size={16} aria-hidden="true" />
                  <span>{t('wizard.collectionOff.scheduleNotice')}</span>
                </div>
              )}
              {scheduleForm && (
                <RunAutomaticallyCard
                  form={scheduleForm}
                  onChange={(next) => { setScheduleForm(next); setScheduleDirty(true); }}
                  disabled={isSaving || !canEditSchedule}
                />
              )}
            </div>
          )}

          <div className="project-wizard-final-actions">
            <button
              className="btn-secondary wizard-btn-fixed"
              type="button"
              onClick={() => setWizardStep(STEP.review)}
              disabled={isSaving}
            >
              {t('common:actions.back')}
            </button>
            <button
              className="btn-primary wizard-btn-grow"
              onClick={finishOffline}
              disabled={isSaving || (scheduleForm != null && !scheduleFormValid(scheduleForm))}
            >
              {isSaving ? (
                <>
                  <RefreshCw size={18} className="spin" />
                  {t('wizard.finish.saving')}
                </>
              ) : (
                <>
                  <Check size={18} />
                  {isEditRoute
                    ? t('wizard.finish.openWorkspace')
                    : draft.status === 'active'
                      ? t('wizard.finish.activateAndOpen')
                      : t('wizard.finish.saveDraftAndOpen')}
                </>
              )}
            </button>
            <button className="btn-secondary wizard-btn-fixed" type="button" onClick={handleCancel}>
              <X size={18} /> {t('common:actions.cancel')}
            </button>
          </div>
        </div>
        )}
      </div>

      <ConfirmModal
        open={showCancelModal}
        title={t('wizard.cancelModal.title')}
        message={t('wizard.cancelModal.body')}
        confirmLabel={t('wizard.cancelModal.confirmLabel')}
        cancelLabel={t('wizard.cancelModal.cancelLabel')}
        onClose={() => setShowCancelModal(false)}
        onConfirm={discardChanges}
      />
    </div>
  );
}
