// Under Scope's start page reads ?tab=claim&claim=...&article_id=... (see
// verify/VerifyPage.jsx). The claim text is the article's summary, else its
// title - what the analyst is most likely to want checked; they can edit it
// there before anything runs, and nothing leaves the machine unless that
// check's own "use external providers" box is ticked.
const CLAIM_PREFILL_MAX = 1500;
export function underScopeClaimPath(article, projectId) {
  const claim = String(article?.summary || article?.title || '').trim().slice(0, CLAIM_PREFILL_MAX);
  const params = new URLSearchParams({ tab: 'claim', claim, article_id: String(article?.id ?? '') });
  if (projectId) params.set('project_id', String(projectId));
  return `/under-scope?${params.toString()}`;
}
