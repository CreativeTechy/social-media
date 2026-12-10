"""scripts/provision_models.py fetches exactly the local models the current
configuration loads - no more (an off reranker, a hosted classifier), no less."""

import importlib.util
from pathlib import Path

import config

_SPEC = importlib.util.spec_from_file_location(
    "provision_models", Path(__file__).resolve().parents[1] / "scripts" / "provision_models.py"
)
provision_models = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(provision_models)


def test_required_models_follow_the_configuration(monkeypatch):
    monkeypatch.setattr(config, "EMBEDDING_MODEL", "emb/model")
    monkeypatch.setattr(config, "LANGUAGE_DETECTION_MODEL", "lang/model")
    monkeypatch.setattr(config, "CLASSIFICATION_PROVIDER", "local")
    monkeypatch.setattr(config, "CLASSIFICATION_MODEL", "cls/model")
    monkeypatch.setattr(config, "ENTITY_EXTRACTION_MODEL", "")
    monkeypatch.setattr(config, "RERANKER_ENABLED", False)
    monkeypatch.setattr(config, "RERANKER_MODEL", "rr/model")
    assert [m for _, m in provision_models.required_models()] == ["emb/model", "lang/model", "cls/model"]

    monkeypatch.setattr(config, "CLASSIFICATION_PROVIDER", "hf_api")
    monkeypatch.setattr(config, "RERANKER_ENABLED", True)
    monkeypatch.setattr(config, "ENTITY_EXTRACTION_MODEL", "emb/model")  # duplicates fetch once
    assert [m for _, m in provision_models.required_models()] == ["emb/model", "lang/model", "rr/model"]


def test_check_mode_downloads_nothing(monkeypatch, capsys):
    monkeypatch.setattr(provision_models, "required_models", lambda: [("embeddings", "nobody/absent-model")])
    monkeypatch.setattr(provision_models, "_cached", lambda repo: False)
    import huggingface_hub

    def _no_download(*a, **k):
        raise AssertionError("--check must not download")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", _no_download)
    assert provision_models.main(["--check"]) == 1
    assert "MISSING" in capsys.readouterr().out
