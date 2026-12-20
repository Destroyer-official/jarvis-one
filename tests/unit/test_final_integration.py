"""Legacy integration gating (no module boot required)."""

from __future__ import annotations

import importlib.util
import os
import sys

from jarvis_one.core.final_integration import FinalSystemIntegration, IntegrationStatus


def _integration(voice: dict | None) -> FinalSystemIntegration:
    return FinalSystemIntegration(settings={"voice": voice or {}})


def test_ambient_audio_is_skipped_when_voice_is_disabled():
    integration = _integration({"enabled": False, "microphone_enabled": True})
    assert integration._module_skip_reason("ambient_audio") == "voice.enabled is false"


def test_ambient_audio_is_skipped_without_a_microphone():
    integration = _integration({"enabled": True, "microphone_enabled": False})
    assert (
        integration._module_skip_reason("ambient_audio")
        == "voice.microphone_enabled is false"
    )


def test_ambient_audio_is_allowed_only_with_voice_and_microphone():
    integration = _integration({"enabled": True, "microphone_enabled": True})
    assert integration._module_skip_reason("ambient_audio") is None


def test_other_legacy_modules_are_not_gated():
    integration = _integration({"enabled": False})
    desktop_reason = integration._module_skip_reason("desktop_control")
    if importlib.util.find_spec("pyautogui") is None:
        assert desktop_reason == "optional dependency pyautogui is not installed"
    elif sys.platform != "win32" and not os.environ.get("DISPLAY"):
        assert desktop_reason == "headless environment without DISPLAY"
    else:
        assert desktop_reason is None
    assert integration._module_skip_reason("web_scraper") is None


def test_disabled_modules_are_not_shared_between_status_objects():
    first = IntegrationStatus()
    second = IntegrationStatus()
    first.disabled_modules["ambient_audio"] = "test"
    assert second.disabled_modules == {}
