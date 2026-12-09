# Deployment configurations

One `compose.yaml` and one optional override, `compose.offline.yaml`, give the
two supported configurations. README's "Podman Deployment" covers installing
Podman and the compose provider; this page covers choosing a configuration.

| | Document-only (default) | Online collection |
|---|---|---|
| Command | `podman compose -f compose.yaml -f compose.offline.yaml up -d` | `podman compose --profile online up -d` |
| Env file | `backend/.env.example` | `backend/.env.online.example` |
| Services | db, backend, ollama, frontend, nginx, adminer | the same + `collector` |
| Outbound network | none: db/backend/ollama/frontend sit on an `internal` network with no gateway | the collector and the online features each operator enables |
| `COLLECTION_ENABLED` | forced `false` by the override | `true` |
| Models | provisioned once beforehand (below) | downloaded on first use, or provisioned the same way |

A plain `podman compose up -d` is the document-only app without the network
lock-down - what a development checkout normally runs. Everything online is
opt-in on top of either: `COLLECTION_ENABLED` and the `online` profile for
collection, and per-feature settings for each provider (`docs/collection.md`,
`docs/competitors.md`, `docs/under-scope.md`).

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

## Document-only, network-locked

1. Provision the models once per volume. This step needs the network, so use the
   plain stack:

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
2. Start the locked configuration:

   ```bash
   podman compose -f compose.yaml -f compose.offline.yaml up -d
   ```

   The override:
   - puts db, backend, ollama and frontend on `internal`, a network with no route out;
   - joins nginx and Adminer to it as well, so their ports can be published;
   - sets `HF_HUB_OFFLINE`/`TRANSFORMERS_OFFLINE`, so a model that was not
     provisioned fails at load instead of waiting on the network;
   - forces `COLLECTION_ENABLED=false`;
   - moves `ollama-pull` to a `provision` profile.

Bring it down with the same `-f` pair.

## Online collection

```bash
cp backend/.env.online.example backend/.env   # then review it
podman compose --profile online up -d
```

The `collector` image is built with the crawler and waits for a healthy
backend, so the schema is migrated before the worker polls. It mounts only
`storage/prompts`, read-only, for the News Collector step it runs. Uploads and
the rest of `storage/` never reach it.

`.env.online.example` keeps `LLM_PROVIDER=ollama`: uploaded and collected
articles are still analyzed locally. If you want discovery on a hosted model,
set `DISCOVERY_LLM_PROVIDER` (plus that provider's key). It applies only to
the online discovery calls, which see project and business metadata only:
- project discovery
- competitor discovery
- channel finding
- the website profile

Analysis and document-side competitor work keep their own providers
(`tests/test_outbound_boundaries.py`). Every provider ships switched off, and
each one names the setting that enables it.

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
