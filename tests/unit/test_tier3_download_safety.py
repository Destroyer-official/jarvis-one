"""Focused Tier 3 download-safety regressions."""

from __future__ import annotations

import hashlib

import pytest

from jarvis_one.plugins.plugin_forge.plugin import _LLM_SYSTEM_PROMPT
from scripts.setup import download_models


def test_llm_forge_prompt_has_tier3_utilities():
    prompt = _LLM_SYSTEM_PROMPT
    assert "conventional prefixes" in prompt
    assert "rollover" in prompt
    assert "mode=ro" in prompt
    assert "resolve relative" in prompt
    assert 'Path.open("rb")' in prompt
    assert "SHA-256 content digest rather than pathname" in prompt
    assert "never delete or modify files" in prompt
    assert "one `<section>` per nonempty slide" in prompt
    assert "html.escape" in prompt
    assert "instead of appending the source line" in prompt
    assert "do not retain raw Markdown" in prompt
    assert "Add `import html` at module scope" in prompt
    assert "PluginContext` exposes `settings`, `config`, and optional `folder`" in prompt
    assert "probe_loopback_latency" in prompt
    assert "Never probe non-loopback hosts" in prompt
    assert "five successful samples" in prompt
    assert "never fill missing measurements with fabricated values" in prompt


def test_download_http_rejects_wrong_checksum_before_rename(tmp_path, monkeypatch):
    target = tmp_path / "artifact.bin"
    payload = b"downloaded-but-wrong"

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, size=-1):
            data = getattr(self, "_data", payload)
            if getattr(self, "_sent", False):
                return b""
            self._sent = True
            self._data = b""
            return data

    monkeypatch.setattr(
        download_models.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response(),
    )

    spec = {
        "url": "https://example.invalid/artifact.bin",
        "sha256": "0" * 64,
        "bytes": len(payload),
    }

    with pytest.raises(ValueError, match="integrity check"):
        download_models._download_http(spec, target)
    assert not target.exists()


def test_download_http_aborts_when_free_space_is_below_reserve(tmp_path, monkeypatch):
    target = tmp_path / "artifact.bin"
    called = False

    def fake_urlopen(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("network download must not start")

    monkeypatch.setattr(download_models.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(
        download_models.shutil,
        "disk_usage",
        lambda _path: type("Usage", (), {"free": 512 * 1024 * 1024})(),
    )

    spec = {
        "url": "https://example.invalid/artifact.bin",
        "sha256": hashlib.sha256(b"small").hexdigest(),
        "bytes": 600 * 1024 * 1024,
    }

    with pytest.raises(ValueError, match="Insufficient disk space"):
        download_models._download_http(spec, target)
    assert called is False
