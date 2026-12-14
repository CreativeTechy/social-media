# Deployment configurations

One `compose.yaml` gives the two supported configurations. README's "Podman
Deployment" covers installing Podman and the compose provider; this page
covers choosing a configuration.

| | Collection and analysis (default) | Document-only |
|---|---|---|
| Command | `podman compose up -d` | `podman compose up -d --scale collector=0` |
| Env file | `backend/.env.example` | the same, with `COLLECTION_ENABLED=false` |
| Services | db, backend, ollama, frontend, nginx, adminer, `collector` | the same without `collector` |
| Outbound network | the collector and the keyless providers (Google News, GDELT, DuckDuckGo search), plus whatever else an operator enables | none beyond the configured LLM |
| `COLLECTION_ENABLED` | `true` (the default) | `false` |
| Models | downloaded on first use, or provisioned beforehand (below) | the same |

Collection is on by default, together with the keyless providers and
discovery tiers (Google News, GDELT, DuckDuckGo web search, URL resolving).
Everything that needs a credential or scrapes a social platform stays off
until an operator enables it: X, Telegram, Reddit, Apify, and Under Scope's
external providers. Per-feature settings are in `docs/collection.md`,
`docs/competitors.md` and `docs/under-scope.md`. Uploaded text, evidence,
private prompts and credentials never go to any of them.

## Per-deployment settings

`compose.yaml` reads these from the shell or a repo-root `.env` (not from
`backend/.env`, which only the containers read). Each has the old fixed value
as its default, so an existing checkout keeps working unchanged.

| Variable | Default | What |
|---|---|---|
| `STRATA_ENV_FILE` | `./backend/.env` | env file for `db`, `backend`, `collector`, `ollama-pull` |
| `STRATA_STORAGE_DIR` | `./storage` | uploads, prompts, map tiles, scheduled reports |
| `STRATA_HTTP_PORT` | `8313` | the app |
| `STRATA_ADMINER_PORT` | `8184` | Adminer, bound to `127.0.0.1` only |
| `STRATA_INSTALL_VERIFY_EXTRAS` | `true` | Under Scope's local extras + ffmpeg in the backend image |
| `STRATA_INSTALL_YTDLP` | `false` | yt-dlp for Under Scope video links |
| `STRATA_TORCH_INDEX_URL` | CPU wheels | where torch comes from; empty = PyPI's (CUDA) build |

With these, a second stack (staging, an acceptance run) runs from the same
checkout without touching the first:

```bash
podman compose -p strata-staging --env-file staging.compose.env up -d
```

where `staging.compose.env` sets its own `STRATA_ENV_FILE`,
`STRATA_STORAGE_DIR` and ports. Volumes are named after the project
(`strata-staging_unified-pgdata`), so the two never share data.

## Images

`backend/Containerfile` builds both the API and the collector:

- `INSTALL_COLLECTOR=true` (the `collector` service only) adds
  `requirements-collector.txt` (scrapy, Google News decoding). The API image
  never carries the crawler.
- `INSTALL_VERIFY_EXTRAS=true` (default) adds `requirements-verify-local.txt`
  (c2pa-python, trafilatura) and ffmpeg/ffprobe. All of them run locally.
- `INSTALL_YTDLP=true` adds yt-dlp. It is off by default because it is only
  used against the network, behind `VERIFY_EXTERNAL_PROVIDERS_ENABLED`,
  `VERIFY_YTDLP_ENABLED` and the check's own opt-in.
- `TORCH_INDEX_URL` defaults to the CPU-only torch wheels. The default PyPI
  Linux build bundles about 3 GB of CUDA libraries that `EMBEDDING_DEVICE=cpu`
  never loads.

## Health

`podman compose ps` shows a health state for every long-running service:

| Service | Check |
|---|---|
| db | `pg_isready` over TCP |
| backend | `GET /api/health` (database reachable, migrations applied); nginx and the collector wait for it |
| collector | `python -m collector.healthcheck`: a worker registered from this container beat recently in `collection_workers` (or, while crawling, its run did). Unhealthy when `COLLECTION_ENABLED` is off |
| frontend | serves `index.html` |
| nginx | `/healthz`, answered by nginx itself |
| ollama | `ollama list` |

Inside the app, the dashboard's Collection panel and `GET /api/collection/health` show
whether a worker is alive and what it last did.

## Document-only

For a deployment that fetches nothing from the network except the configured
LLM, set `COLLECTION_ENABLED=false` in the env file and start without the
worker (it refuses to run when collection is off, so leaving it up would
restart-loop):

```bash
podman compose up -d --scale collector=0
```

To also keep models from being fetched at runtime, provision them first and
set the offline variables yourself. There is no network-lock override: block
egress at the host or network level if you need it to be enforced.

1. Provision the models once per volume:

   ```bash
   podman compose up -d ollama
   podman compose run --rm ollama-pull
   podman compose run --rm backend python scripts/provision_models.py
   podman compose run --rm backend python scripts/provision_models.py --check
   ```

   `provision_models.py` fetches what the configuration loads:
   - `EMBEDDING_MODEL`
   - `LANGUAGE_DETECTION_MODEL`
   - `CLASSIFICATION_MODEL` with `CLASSIFICATION_PROVIDER=local`
   - `ENTITY_EXTRACTION_MODEL` when set
   - `RERANKER_MODEL` with `RERANKER_ENABLED`

   These go into the `unified-hf-cache` volume. `--check` downloads nothing and
   exits 1 when a model is missing.
2. Set `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` in the env file, so a
   model that was not provisioned fails at load instead of waiting on the
   network, and start without the worker as above.

## Collection

```bash
cp backend/.env.example backend/.env   # then review it
podman compose up -d
```

The `collector` image is built with the crawler and waits for a healthy
backend, so the schema is migrated before the worker polls. It mounts only
`storage/prompts`, read-only, for the News Collector step it runs. Uploads and
the rest of `storage/` never reach it.

`.env.example` keeps `LLM_PROVIDER=ollama`: uploaded and collected
articles are still analyzed locally. If you want discovery on a hosted model,
set `DISCOVERY_LLM_PROVIDER` (plus that provider's key). It applies only to
the online discovery calls, which see project and business metadata only:
- project discovery
- competitor discovery
- channel finding
- the website profile

Analysis and document-side competitor work keep their own providers
(`tests/test_outbound_boundaries.py`). The keyless providers (Google News,
GDELT) ship on; every provider needing a credential or scraping a platform
ships off, and each one names the setting that enables it.

## What never leaves the machine implicitly

Phase 06 audited every outbound path (`docs/phase-reports/phase-06.md`).
Nothing reaches a discovery job or an external provider unless an operator
enabled that feature:
- uploaded document text
- evidence
- private prompts
- credentials

Two cases needed fixes:
- Competitors named only from documents are not sent to bulk channel search
  unless picked.
- A hosted discovery provider no longer moves analysis off the local model.
