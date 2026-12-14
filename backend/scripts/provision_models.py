"""Download the local models this configuration will load, so analysis can
then run with no network at all.

Operator-run, like setup_geo_data.py and import_iffy_dataset.py: one of the
deliberate exceptions to "nothing fetches from the network except the
configured LLM". Run it once on a machine (or container) that can reach
huggingface.co, against the same HF cache the backend reads:

    podman compose run --rm backend python scripts/provision_models.py
    podman compose run --rm backend python scripts/provision_models.py --check

then start the document-only stack (COLLECTION_ENABLED=false, `--scale
collector=0`) with HF_HUB_OFFLINE/TRANSFORMERS_OFFLINE set in its env file, so
a missing model fails loudly instead of being fetched. --check never downloads: it reports, per model, whether the
cache already holds it, and exits 1 when something is missing.

What it fetches follows the configuration, not a fixed list:
  - EMBEDDING_MODEL (sentence-transformers; search, similarity, clustering)
  - LANGUAGE_DETECTION_MODEL
  - CLASSIFICATION_MODEL, only with CLASSIFICATION_PROVIDER=local
  - ENTITY_EXTRACTION_MODEL, only when set
  - RERANKER_MODEL, only with RERANKER_ENABLED=true

The chat model is Ollama's, not Hugging Face's: pull it with the compose
`ollama-pull` service (see docs/deployment.md).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402

# Weights in formats the local loaders never read (TF, Flax, ONNX, ...):
# bge-m3 alone ships an ONNX copy as large as its PyTorch weights.
IGNORE_PATTERNS = [
    "*.onnx", "onnx/*", "*.msgpack", "*.h5", "*.ot", "tf_model*", "flax_model*",
    "rust_model*", "openvino/*", "coreml/*", "*.tflite",
]


def required_models() -> list[tuple[str, str]]:
    """(purpose, repo id) for every local model the current config loads."""
    models: list[tuple[str, str]] = []

    def add(purpose: str, name: str | None) -> None:
        name = (name or "").strip()
        if name and all(name != existing for _, existing in models):
            models.append((purpose, name))

    add("embeddings", config.EMBEDDING_MODEL)
    add("language detection", config.LANGUAGE_DETECTION_MODEL)
    if config.CLASSIFICATION_PROVIDER == "local":
        add("classification", config.CLASSIFICATION_MODEL)
    add("entity extraction", config.ENTITY_EXTRACTION_MODEL)
    if config.RERANKER_ENABLED:
        add("reranker", config.RERANKER_MODEL)
    return models


def _cached(repo_id: str) -> bool:
    from huggingface_hub import snapshot_download

    try:
        snapshot_download(repo_id, local_files_only=True, ignore_patterns=IGNORE_PATTERNS)
        return True
    except Exception:
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only report what is cached; download nothing")
    args = parser.parse_args(argv)
    try:
        from huggingface_hub import snapshot_download
    except ImportError:
        print("huggingface_hub is not installed (it comes with transformers).", file=sys.stderr)
        return 2

    missing = 0
    for purpose, repo_id in required_models():
        if _cached(repo_id):
            print(f"ok       {purpose:<18} {repo_id}")
            continue
        if args.check:
            print(f"MISSING  {purpose:<18} {repo_id}")
            missing += 1
            continue
        print(f"fetching {purpose:<18} {repo_id} ...", flush=True)
        try:
            snapshot_download(repo_id, ignore_patterns=IGNORE_PATTERNS)
            print(f"ok       {purpose:<18} {repo_id}")
        except Exception as exc:
            print(f"FAILED   {purpose:<18} {repo_id}: {exc.__class__.__name__}: {exc}", file=sys.stderr)
            missing += 1
    print(f"chat model: {config.LLM_PROVIDER} / {config.LLM_CHAT_MODEL} (Ollama models are pulled by the "
          "compose `ollama-pull` service, not by this script)")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
