# Strata Unified

One product for document analysis and online collection, built from two
legacy apps: **data-analysis** (offline document analysis - the baseline this
repository was created from) and **strata-scraper** (online collection). See
`docs/integration-map.md` for where every feature of both apps lands, and in
which phase.

**Default configuration is collection and analysis.** The app collects articles
from configured sources (RSS, Google News, GDELT) and takes uploaded files; a
local LLM reads them all, and the dashboard reports what people are saying,
which topics repeat, and what competitors are up to. Uploaded text, evidence,
prompts and credentials never leave the machine except to the configured LLM.
For a document-only deployment that fetches nothing, set
`COLLECTION_ENABLED=false` (`docs/deployment.md`).

Development happens on feature branches with a pull request per change (see
`AGENTS.md`). The repository has no remote configured; publishing it is a
separate, explicitly authorized step.

## Pipeline

- `backend/services/documents/` - extracts text from an uploaded file (text
  layer where the file has one, OCR where it doesn't)
- `backend/services/projects/project_document_articles.py` - splits a
  document's text into reviewable article candidates
- `backend/analysis/` - the AI stage pipeline (language, sentiment,
  classification, structured extraction, entities)
- `backend/services/pipeline/pipeline.py` - runs that analysis over a project's
  articles as a tracked *analysis run*
- `backend/services/articles/store.py` - Postgres upsert layer
- `backend/main.py` - FastAPI API for auth, projects, articles, analysis runs, chat
- `dashboard/` - React + Vite dashboard

## How content gets in

1. **Upload** - a project (Opinion Monitor) or a study (Competitor Analysis)
   takes files: pdf, doc/docx, xls/xlsx, csv, png/jpg. Each is saved and
   extracted in the background; a scanned PDF falls through to OCR.
2. **Split** - the LLM splits each document's text into discrete article
   candidates. A survey export holds many respondents; a report covers several
   distinct mentions. Each becomes its own reviewable item.
3. **Review** - candidates from each processed document are automatically
   included and materialized as saved articles. Delete unwanted saved articles
   from the Articles page before analysis. Candidates still pending after an
   approval failure can be approved or rejected in the review step. Processing
   another document leaves existing review decisions untouched.
4. **Analyze** - choose **Run analysis** explicitly to start sentiment, tone,
   topics, demographics, entities, and structured feedback. Approval and saving
   an article do not start analysis.

A JSONL import (`Articles → Import`) is the other way in, for moving data
between deployments or bringing in an export from elsewhere.

## Evidence workspace and offline collection

Each opinion-monitor project has an **Evidence** workspace. An analysis run
freezes the full project evidence available when it starts, extracts claims
from the locally analyzed records, validates exact cited passages, collapses
declared shared origins, and shows supported, contradicted, mixed, insufficient,
or not-yet-verifiable assessments. Analyst decisions and origin checks are
stored as separate audit events. Run comparison distinguishes changes in the
captured evidence from rule-only reprocessing.

Every claim is screened against the project scope before duplicate assertions
are consolidated. The default view includes only current, directly relevant or
contextual claims; uncertain and historical results remain available through
the filters. Similar wording alone never merges different assertions.
Literal supporting passages and explicit negations are checked against the
claim; ambiguous paraphrases require review. Shared publishers, uploaded
documents, story groups, and identical bodies count as one origin.

After applying migrations, rebuild historical results from `backend/` with
`python revalidate_evidence.py --apply`. Without `--apply`, this command lists
the affected runs only. It uses the configured model, preserves prior
generations, and leaves analyst decisions attached to the reviewed generation.

Web collection stays outside Strata. Export the collector's results as JSON or
JSONL, upload the file as a project document, review its records, and approve
them for local analysis. One JSONL record can use this contract:

```json
{"original_record_id":"reuters-2026-08-17-oil-1","title":"Oil output update","text":"The full original report text.","url":"https://example.org/report","publisher":"Example News","author":"A. Reporter","published_at":"2026-08-17T09:00:00Z","collected_at":"2026-08-17T09:15:00Z","source_type":"news_report","original_attribution":"Energy minister","relationship_to_subject":"third_party_reporting","shared_origin_id":"ministry-announcement-2026-08-17"}
```

Missing fields remain visibly unknown. Import never marks an origin verified.
`shared_origin_id` is optional, but supplying it prevents several copies of the
same announcement from being counted as separate corroboration.

## Analysis runs

An analysis run is this product's unit of work, replacing the crawler's scrape
run. It re-executes the AI stage pipeline over a project's articles and records
progress as it goes, so **Analysis Runs** in the dashboard shows live counts,
per-document results, and a stop button.

Start one from the **Analysis Runs** page (pick a project and a scope) or from a
project's detail page. Scope is either:

- **Not yet analyzed** - only articles whose analysis has not succeeded, so a
  re-run after a model outage costs exactly what the outage cost.
- **Everything** - re-analyze the whole project, which is what you want after
  switching to a different local model.

Runs stamp the articles they analyze (`articles.pipeline_run_id`), which is what
lets Dashboard, Reports and Competitor Analysis scope to one specific run
instead of a date window.

There is no scheduler: runs are started deliberately.

## LLM provider

Set `LLM_PROVIDER` in `backend/.env`:

- `ollama` (default) - a model on your own hardware, no API key or internet
  access needed. Point `OLLAMA_CHAT_BASE_URL` at wherever it runs;
  `OLLAMA_CHAT_MODEL` picks the model (default `llama3.1`).
- `openai` - OpenAI's Responses API. Requires `OPENAI_API_KEY`.
- `deepseek` - DeepSeek's OpenAI-compatible chat-completions API. Requires
  `DEEPSEEK_API_KEY`.

All provider selection and request formatting lives in `backend/llm_client.py`;
feature modules just call `chat_completion(...)` and never know which provider
is active. Switching to a hosted provider means the uploaded documents are sent
to that provider - a deliberate choice, not a default.

`COMPETITOR_ANALYSIS_LLM_PROVIDER` scopes a different provider to just
`backend/services/competitors/` (document splitting, competitor naming, finding
generation) - e.g. a larger local model for the long reasoning that finding
generation does, while everything else uses a faster one.

Sentiment is decided by the LLM only: a short dedicated call per article
(`SENTIMENT_LLM_ENABLED`, on by default) that gives a one-sentence reason, the
label and whether the article is a market/price report, else the
structured-extraction call's own sentiment field. An article neither gave a
label for is left "not assessed" rather than guessed; there is no sentiment
classifier model. Market/price reports keep their label; by default they are left
out of the sentiment figures, and the Settings page's "Market reports in
sentiment" (`SENTIMENT_MARKET_REPORTS=include`) counts them in instead.

Classification (tones, and the article category when the LLM gave none) has its
own Hugging Face model. It runs in-process by default
(`CLASSIFICATION_PROVIDER=local`); setting it to `hf_api` sends that text to
Hugging Face's hosted inference instead.

### Local models: CPU and RAM cost

These load inside the backend process, on the same machine (and by default the
same CPU) as Ollama. Each loads on first use and stays loaded; torch itself adds
about 0.4 GB once, shared by all of them.

| Model | Setting | Download | RAM once loaded | CPU time |
|---|---|---|---|---|
| `BAAI/bge-m3` (embeddings) | `EMBEDDING_MODEL` | ~2.3 GB | ~2.5 GB (published size, not measured here) | the heavier of the two; `EMBEDDING_MAX_SEQ_LENGTH` bounds it |
| `MoritzLaurer/mDeBERTa-v3-base-mnli-xnli` (tones, category fallback) | `CLASSIFICATION_MODEL` | ~0.6 GB | ~1 GB (published size, not measured here) | one pass per candidate label |
| Ollama chat model | `OLLAMA_CHAT_MODEL` | see below | see below | see below |

A host short on RAM can set `EMBEDDING_MODEL=intfloat/multilingual-e5-small`,
which saves far more than anything else here.

### Ollama: model resource requirements

Commonly published sizes for each model's default (Q4_K_M-quantized) Ollama tag
- not measured on this repo's own hardware. "Min RAM" is CPU-only inference;
GPU VRAM is only needed for GPU acceleration (recommended - see below).

| Model (`OLLAMA_CHAT_MODEL`) | Params | Download size | Min RAM (CPU) | Recommended VRAM (GPU) |
|---|---|---|---|---|
| `llama3.2:1b` | 1B | ~1.3 GB | ~2 GB | ~2 GB |
| `llama3.2:3b` | 3B | ~2 GB | ~4 GB | ~4 GB |
| `llama3.1:8b` (default) | 8B | ~4.7 GB | ~8 GB | ~6-8 GB |
| `mistral:7b` | 7B | ~4.1 GB | ~8 GB | ~6 GB |
| `qwen2.5:14b` | 14B | ~9 GB | ~16 GB | ~10-12 GB |
| `gemma2:27b` | 27B | ~16 GB | ~32 GB | ~20 GB |
| `mixtral:8x7b` | 47B (13B active) | ~26 GB | ~32 GB+ | ~24 GB |
| `llama3.1:70b` | 70B | ~40 GB | ~64 GB+ | ~48 GB (or multi-GPU) |

Rule of thumb: budget roughly the download size in RAM/VRAM just to load the
model, plus headroom for context - `ollama` has no graceful "not enough memory"
path beyond an OOM kill.

### What local inference costs in wall-clock time

The heaviest calls - splitting a document into candidates, naming competitors
from evidence, writing an analysis card - request up to 1,600-3,000 output
tokens each and are given 90-120s timeouts (`chat_completion(..., timeout=...)`).

| Setup | Typical throughput | Time for a ~2,000-token reply |
|---|---|---|
| Ollama, consumer GPU (8-24 GB VRAM), 7-8B model | ~40-100+ tok/s | ~20-50s |
| Ollama, CPU-only, 7-8B model | ~5-20 tok/s | ~2-7 minutes |
| Ollama, CPU-only, 13B+ model | ~1-8 tok/s | ~4-30+ minutes |
| Hosted (OpenAI/DeepSeek) | tens-to-100+ tok/s | ~3-10s incl. network |

These are widely-cited hardware expectations, not a benchmark of this repo. The
practical reading: a GPU makes local inference comparable to a hosted API, and
CPU-only inference on an 8B model is usable but slow enough that
`LLM_REQUEST_TIMEOUT_SECONDS` may need raising. `ANALYSIS_CONCURRENCY` (default
2) is deliberately low for the same reason - every worker competes for the same
GPU as the local embedding model.

## Clone And Run

### 1. Prepare the backend environment

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS/Linux
pip install -r requirements.txt
cp .env.example .env
```

Fill in the `POSTGRES_*` database settings - `POSTGRES_HOST=db` is right for
the Podman stack, `localhost` for a Postgres you run yourself - or set `DATABASE_URL`
directly to point at an existing database. With the default
`LLM_PROVIDER=ollama` no API key is
needed - just make sure `ollama serve` is running and the model in
`OLLAMA_CHAT_MODEL` has been pulled (`ollama pull llama3.1`).

OCR needs the `tesseract` binary on PATH (the backend container image installs it).

### 2. Run the backend

```bash
uvicorn main:app --port 8000
```

Migrations run on startup (`MIGRATE_ON_STARTUP=false` to manage them out of
band), and the bootstrap admin is created if the `users` table is empty.

### 3. Run the dashboard

```bash
cd dashboard
npm install
npm run dev       # expects the backend at http://localhost:8000
npm run build
npm run lint
```

Override the backend URL with `VITE_API_TARGET` if it isn't on port 8000.

### 4. Tests

```bash
cd backend
python -m pytest tests -q
```

## Podman Deployment

The full stack runs under [Podman](https://podman.io) with `podman compose`
and `compose.yaml` at the repo root. It works on Windows 11 (Podman Desktop,
WSL2 machine) and on a Linux server with rootless Podman.

### Install

- **Windows 11:** install [Podman Desktop](https://podman-desktop.io), then
  create and start the Linux VM the containers run in:

  ```bash
  podman machine init
  podman machine start
  ```

- **Linux:** install `podman` from your distribution, plus a compose provider
  (below).

`podman compose` is a thin wrapper: it runs an external compose provider,
either Docker Compose v2 (`docker-compose`, found first if it is on PATH,
e.g. from Docker Desktop) or [podman-compose](https://github.com/containers/podman-compose).
Check which one you have with `podman compose version`.

**The provider must honor `depends_on: condition: service_healthy`.** The
backend runs `migrate.py` on startup and fails if it reaches Postgres before
the first-run init has applied `schema.sql`, so it waits for `db`'s
healthcheck. Docker Compose v2 honors this. podman-compose honors it from
**1.3.0** onward. Versions 1.1 and 1.2 accept the key but start the backend
right away anyway. If you use podman-compose:

```bash
pip install --user "podman-compose>=1.3"
```

Both providers read the repo-root `.env` (if present) for `${...}`
interpolation in `compose.yaml` (`VITE_API_TARGET`). The services themselves
read `backend/.env` via `env_file`.

### Configurations

There are two supported setups, both from `compose.yaml`. **Collection and
analysis** is the default: `podman compose up -d` starts the `collector`
worker with the rest of the stack. **Document-only** sets
`COLLECTION_ENABLED=false` and starts with `--scale collector=0`.
`docs/deployment.md` covers each one, plus the `STRATA_*`
variables that run a second stack from the same checkout on its own ports,
env file and storage, the image build switches and every service's
healthcheck.

### First run

```bash
cp backend/.env.example backend/.env   # then fill it in
podman compose up --build -d
```

- `db` runs PostgreSQL 18, created from the `POSTGRES_*` credentials in
  `backend/.env` (the same file the backend reads them from). Its data lives
  in the `unified-pgdata` volume, and a new volume is initialized from
  `backend/schema.sql`. The compose project is named `strata-unified`, so its
  containers, network and volumes never collide with a data-analysis or
  strata-scraper stack on the same host. Legacy data is brought across by the
  migration tooling (phase 07), never by mounting a legacy volume.
- `backend` runs the FastAPI API and starts once `db` reports healthy
- `frontend` builds the React dashboard
- `nginx` exposes the public app on port 8313 (`STRATA_HTTP_PORT`) once the
  backend's healthcheck passes
- `adminer` provides a database UI on `127.0.0.1:8184` (`STRATA_ADMINER_PORT`)
- `ollama` runs the local LLM, with a one-shot `ollama-pull` job that fetches
  `OLLAMA_CHAT_MODEL` once the server is healthy (several GB on the first
  run). To skip it, for example when `OLLAMA_CHAT_BASE_URL` points at a remote
  endpoint, name the services you want:
  `podman compose up --build -d db adminer backend frontend nginx`

Set `OLLAMA_CHAT_BASE_URL=http://ollama:11434/v1/chat/completions` in
`backend/.env` so the backend reaches the `ollama` container rather than
itself. After changing the model:

```bash
podman compose up ollama-pull
```

To reach a service running on the host itself (rather than in the stack)
from a container, use `host.containers.internal`. Podman provides it without
any `extra_hosts` entry.

### What runs where

- Public app: `http://localhost:8313/`
- Adminer: `http://localhost:8184/` (System `PostgreSQL`, Server `db`, then the
  `POSTGRES_USER`/`POSTGRES_PASSWORD`/`POSTGRES_DB` from `backend/.env` - all
  `strata_unified` by default)
- Backend API: proxied through nginx at `/api`
- Database: `db:5432` inside the compose network (not published to the host)

### Logs, stop, reset

```bash
podman compose ps                 # state + health of each service
podman compose logs -f backend    # follow one service
podman compose down               # stop and remove containers, keep data
podman compose down -v            # also drop the volumes (database, caches)
```

`podman compose down -v` followed by `podman compose up --build -d` is the
full reset: a fresh database initialized from `schema.sql`.

### Bind mounts and SELinux

`./storage` (uploads, prompts, map tiles) and `./backend/schema.sql` are bind
mounted with SELinux relabel options (`:z` shared for `storage/`, which both
`backend` and `nginx` read, and `:Z` private for `schema.sql`). They are
no-ops where SELinux is off (Windows, Debian/Ubuntu). Under rootless Podman
the containers' root user maps to your own user, so files the backend writes
into `./storage` are owned by you on the host and no `userns_mode` is needed.
`storage/map-tiles/` must exist even when empty, because Podman refuses a
missing bind source. The repo keeps it with a `.gitkeep`.

### Starting on boot

`restart: unless-stopped` restarts a container that crashes, but a rootless
Podman has no always-on daemon to bring the stack back after the host
reboots. Set that up once:

- **Windows:** the containers live in the Podman machine, so it has to start
  first. In Podman Desktop, enable *Settings > Preferences > Login: Start on
  login* and the machine's auto-start, or run `podman machine start` from a
  Task Scheduler task at logon. Then the containers' restart policy applies.
- **Linux (rootless):** let your user's systemd instance run without a login
  session, and enable Podman's restart unit for it:

  ```bash
  loginctl enable-linger "$USER"
  systemctl --user enable podman-restart.service
  ```

  `podman-restart.service` restarts containers whose policy is `always`, and
  on current Podman also `unless-stopped` containers that were not stopped by
  hand before the reboot. If `man podman-run` on your server describes only
  `always` under `--restart`, change the policies in `compose.yaml` to
  `always`.

## Schema migrations

Applied by `backend/migrate.py`, automatically on API startup.

```bash
# from backend/
python migrate.py            # apply anything pending
python migrate.py --status   # show applied vs pending, change nothing
python migrate.py --verify   # exit non-zero if pending or drifted (for CI)
```

- `schema.sql` is version `0001_baseline`. It is idempotent, so re-running it is
  how an existing database converges with a fresh one. It is also mounted into
  `docker-entrypoint-initdb.d`, so a brand-new volume starts from it directly.
- `backend/migrations/NNNN_name.sql` are the forward migrations, applied in
  numeric order, each in its own transaction. See
  `backend/migrations/README.md`.
- Applied versions and their checksums are recorded in `schema_migrations`.
  Editing a migration after it has been applied is a hard error - the runner
  refuses rather than letting environments diverge silently. Add a new
  migration instead.

`schema.sql` is organized in numbered sections (helpers, access control,
projects, analysis runs, articles, per-article output, idea clusters, documents,
competitor study, seed data) with the conventions it follows stated at the top -
identity keys, cascade-vs-set-null, `created_at`/`updated_at` handling, and the
rule that every foreign key has an index that can serve it.

One thing the baseline cannot do on its own: because it is built from
`create table if not exists`, re-applying it to a database that already has a
table leaves that table's existing shape alone. It adds what is missing (new
tables, new indexes) but will not retighten a column or drop a policy. A
database created before the squash therefore keeps its nullable `created_at`
columns and its dormant RLS policies. To land the schema exactly as written,
start from an empty volume:

```bash
podman compose down -v && podman compose up --build -d
```

Anything that has to reach an existing database belongs in a migration, not in
an edit to the baseline.

## The signal layer

Two derived columns are populated as articles are stored, with no model calls:

- **dates** - parses the free-text `articles.published` into `published_at` plus
  a `published_precision` of `exact`, `day`, or `unknown`. Rows whose date
  cannot be recovered keep a null `published_at` and are excluded from time
  series rather than falling back to `created_at`, which would report when the
  document was uploaded rather than when the thing happened.
- **stories** - groups near-identical bodies into `story_groups` so prevalence
  is counted per independent story instead of per row. That matters most for
  imported data, where one wire story republished by thirty outlets should count
  once.

## Authentication & Roles

The dashboard and API require a logged-in session (cookie-based, not tokens in
localStorage). The first admin is created on backend startup from
`ADMIN_BOOTSTRAP_USERNAME` / `ADMIN_BOOTSTRAP_EMAIL` /
`ADMIN_BOOTSTRAP_PASSWORD` in `backend/.env`, but only if the `users` table is
still empty - it will not touch an existing account. Log in with either the
username or the email.

Every authenticated user can view the dashboard, articles, projects, analysis
runs, and the Intelligence Copilot chat. Roles add write/action permissions on
top of that shared read access (`admin` automatically satisfies every check
below; `viewer`/`editor`/`operator` are independent, not a ladder):

- **viewer** - read-only.
- **editor** - create, update, and delete projects and their documents; use the
  AI metadata suggestions.
- **operator** - start and stop analysis runs, import articles, and delete all
  stored articles.
- **admin** - everything above, plus user management (`/admin/users`) and role
  management (`/admin/roles`).

Role administration is gated by granular permissions rather than one combined
"manage roles" permission: `roles.view`, `roles.create`, `roles.update`,
`roles.delete` (blocked for the system `admin` role and for any role still
assigned to a user). User administration likewise has `users.view`,
`users.create`, `users.update`, `users.delete`. Deleting a user removes their
account and any active sessions; a user can never delete their own account.

Project visibility is per-user: **Admin → Project Access** links dashboard users
to the projects they can see. Admins see every project.

## Deployment Notes

- PostgreSQL must be reachable by the backend container.
- `backend/.env` needs the `POSTGRES_*` database credentials (or an explicit
  `DATABASE_URL`), and - only if you moved off the local default - the active
  LLM provider's credentials. The `db` service reads that same file, so the
  credentials are not duplicated in `compose.yaml`.
- If the backend is deployed separately from the dashboard, keep the API base
  URL consistent with the frontend's `VITE_API_TARGET`.
- Uploaded documents live under `storage/` (bind-mounted into the backend
  container), so that path needs to persist alongside the database.
