from __future__ import annotations

import pytest

import jarvis_one.memory.embedding_compat as compat


def test_pytest_does_not_import_transformers_for_missing_model_path(monkeypatch, tmp_path):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_missing_model")
    monkeypatch.setenv("JARVIS_EMBEDDER_MODE", "local")
    missing = tmp_path / "does-not-exist"

    with pytest.raises(FileNotFoundError, match="embedding model directory does not exist"):
        compat.load_sentence_transformer(missing)
