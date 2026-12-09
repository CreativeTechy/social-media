# Competitor studies

A competitor study is an opinion project with `mode = 'competitor'`. Its
evidence is the study's articles; `services/competitors/` names the companies
they are about, tracks them, and writes one finding per tracked competitor.
Study identity, business profiles, name translations, competitor rows,
finding history and the document review flow are the data-analysis ones,
unchanged.

## Evidence: documents, and collected articles on request

A run (`POST /api/competitor/studies/{id}/analyze`) always reads the approved
articles of the study's documents (`scope` = `pending` / `all` / `selected`,
as before). With `include_collected: true` (only a literal `true` counts) it
also reads the project's **collected** articles: `services/competitors/evidence_scope.py`.

A collected article is eligible when all of these hold:

- it first reached the product through online collection
  (`article_origins.first_seen_kind = 'collection'`),
- it is still linked to the project (`article_projects`); collection relevance
  screening and a removal both unlink,
- no analyst excluded it (`manual_relevance_override <> 'exclude'`),
- it is not a document's own `document://` article, and
- if a document mirror of it exists in the study, that mirror is not
  rejected. A rejected mirror stays rejected through
  `sync_project_documents_into_competitor_evidence()` (`set_status` is the
  only thing that changes it), so a re-sync never brings it back as
  collected evidence.

Article ids are reused: a collected article is cited by its own `articles.id`,
the same id the Articles page and `/articles/{id}` open. Nothing is copied.
`GET .../analysis-scope` adds `collected_articles` (the eligible count), and
the run dialog shows "Include N collected articles" only when it is above
zero, unticked by default. A run may be collected-only (no documents
selected), in which case idea extraction is skipped. The run row stores
`include_collected` (`migrations/0080`).

Nothing online happens here: collected articles are already in the database,
put there by a collection run an operator enabled (`docs/collection.md`).
A competitor run never fetches anything.

## Citations carry origin, scope and review

Each evidence item on a finding records, at the time it was written:

| Field | Meaning |
|---|---|
| `origin` | `{kind: document \| collection, first_seen_at, collection_run_id, source_url}` |
| `scope` | `{kinds, documents: [{document_id, candidate_id, filename, status, mirrored}], collection_run_ids}` - every way the article is in the study |
| `review` | linked to the project, document review status, analyst relevance override (reviewer, time), collection screening decision |
| `origin_key` | the independent-origin group (below) |

`competitor_findings.independent_origins` counts the distinct origins among
the cited articles, using `services/articles/certainty.origin_components()`:
two articles share an origin when they share a publisher/host, a story, or an
identical body. Two articles from one outlet, or a syndicated copy, count
once; an uploaded document and a separate outlet count twice.

`GET /api/competitor/findings/{id}/citations` (`competitors.view`, project
visibility enforced) returns each citation as recorded (`cited`) next to its
current state (`current`, `still_eligible`, `exists`) and the link that opens
it (`/articles/{id}`). A collected article excluded after the finding was
written keeps its citation in history, marked `still_eligible: false`. The
report page shows each citation's origin and review badges and the
finding's independent-origin count.

## Tests

`tests/integration/test_competitor_collected_evidence.py`: a finding from an
approved document and two collected sources (three citations, both kinds
open, independent origins counted), the default run without collected
articles, an exclusion, a rejected mirror through re-sync, and the outsider
404. `tests/test_competitor_analyze_routes.py` covers the route flag.
