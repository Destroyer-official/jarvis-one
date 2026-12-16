"""Shared pytest fixtures.

The test suite must be deterministic on a developer/operator machine where
the real gateway token is configured in the environment (for example after
enabling the WhatsApp bridge, which requires ``JARVIS_GATEWAY_TOKEN``). Tests
that want a token set it explicitly (``monkeypatch.setenv`` or their own
module fixture); every test session starts with the token variables cleared.
"""

from __future__ import annotations

import os

import pytest

_GATEWAY_TOKEN_ENV = (
    "JARVIS_GATEWAY_TOKEN",
    "JARVIS__GATEWAY__AUTH_TOKEN",
)


@pytest.fixture(scope="session", autouse=True)
def _clear_gateway_token_env() -> None:
    saved = {name: os.environ.pop(name) for name in _GATEWAY_TOKEN_ENV if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)
