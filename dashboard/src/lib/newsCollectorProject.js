/**
 * Which project the AI News Collector pages show: `?project_id=` in the URL,
 * else the app-wide selection, else the first project. Shared by the runs,
 * day and workflow pages so the tabs between them keep the same project.
 */
export function resolveNewsCollectorProjectId(searchParams, projectId, projects) {
  const fromUrl = Number(searchParams.get('project_id'));
  if (Number.isFinite(fromUrl) && fromUrl > 0) return fromUrl;
  const fromProp = Number(projectId?.id ?? projectId);
  if (Number.isFinite(fromProp) && fromProp > 0) return fromProp;
  return projects[0]?.id ?? null;
}

/** A News Collector page path that keeps the selected project. */
export function newsCollectorPath(path, projectId) {
  return projectId ? `${path}?project_id=${encodeURIComponent(projectId)}` : path;
}
