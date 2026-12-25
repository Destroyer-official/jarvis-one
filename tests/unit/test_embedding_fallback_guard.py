from __future__ import annotations

import os
import subprocess
import sys

import pytest

import jarvis_one.memory.embedding_compat as compat


def test_pytest_does_not_import_transformers_for_missing_model_path(monkeypatch, tmp_path):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_missing_model")
    monkeypatch.setenv("JARVIS_EMBEDDER_MODE", "local")
    missing = tmp_path / "does-not-exist"

    with pytest.raises(FileNotFoundError, match="embedding model directory does not exist"):
        compat.load_sentence_transformer(missing)


def test_auto_mode_never_imports_torch_or_sentence_transformers_when_http_unreachable(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_EMBEDDER_MODE", "auto")
    monkeypatch.setattr(compat, "_llama_swap_embedder_ready", lambda *_args, **_kwargs: False)
    compat._LLAMA_SWAP_CLIENT_CACHE.clear()

    client = compat.load_sentence_transformer(
        tmp_path / "missing_local_dir",
        base_url=f"http://127.0.0.1:18991/{tmp_path.name}/v1",
    )
    assert isinstance(client, compat.LlamaSwapEmbeddingClient)


def test_memory_api_and_module_do_not_import_torch_or_sentence_transformers(tmp_path):
    """Fresh-process check: MemoryAPI + MemoryModule init never imports torch or sentence_transformers."""
    mem_dir = tmp_path / "mem_boot"
    code = (
        "import sys\n"
        "from jarvis_one.memory import embedding_compat as compat\n"
        "compat._llama_swap_embedder_ready = lambda *_a, **_kw: False\n"
        "from jarvis_one.memory.memory_module import MemoryModule\n"
        "from jarvis_one.platform.memory_api import MemoryAPI\n"
        f"mm = MemoryModule(persist_directory={str(tmp_path / 'mm')!r}, embedding_model_path='', "
        "embedding_base_url='http://127.0.0.1:18992/v1')\n"
        "assert isinstance(mm.embedding_model, compat.LlamaSwapEmbeddingClient)\n"
        "api = MemoryAPI({'memory': {'persist_directory': "
        f"{str(mem_dir)!r}"
        "}, 'model_backends': {'llama_swap': {'enabled': True, 'base_url': 'http://127.0.0.1:18993/v1'}}})\n"
        "assert api.archival is not None\n"
        "assert isinstance(api.archival.embedding_model, compat.LlamaSwapEmbeddingClient)\n"
        "assert 'torch' not in sys.modules, 'torch was imported at MemoryAPI/MemoryModule boot'\n"
        "assert 'sentence_transformers' not in sys.modules, 'sentence_transformers was imported at boot'\n"
    )
    env = os.environ.copy()
    env.pop("JARVIS_EMBEDDER_MODE", None)
    env.pop("JARVIS_LLAMA_SWAP_URL", None)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
