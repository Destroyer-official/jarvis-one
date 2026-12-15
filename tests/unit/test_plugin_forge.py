"""Unit tests for platform/plugin_forge.py (tmp dirs, subprocess validation)."""

from __future__ import annotations

import pytest

from jarvis_one.platform import plugin_forge as forge


def test_validate_plugin_name_rules():
    assert forge.validate_plugin_name("echo_probe")[0] is True
    assert forge.validate_plugin_name("Echo")[0] is False
    assert forge.validate_plugin_name("ab")[0] is False
    assert forge.validate_plugin_name("system_os")[0] is False  # built-in
    assert forge.validate_plugin_name("bad-name")[0] is False
    assert forge.validate_plugin_name("_lead")[0] is False


def test_scan_code_safety():
    assert forge.scan_code_safety("import logging\nX = 1\n")["ok"] is True
    bad = forge.scan_code_safety("import os\nos.system('ls')\n")
    assert bad["ok"] is False
    assert any("os" in f for f in bad["findings"])
    assert forge.scan_code_safety("eval('1')\n")["ok"] is False
    assert forge.scan_code_safety("def broken(:\n")["ok"] is False


def test_extract_python_code():
    assert forge.extract_python_code("text ```python\nclass A:\n    pass\n``` tail") == "class A:\n    pass"
    assert forge.extract_python_code("no code here") == ""


def test_scaffold_dry_run_writes_nothing(tmp_path):
    result = forge.scaffold_plugin(
        "dry_probe", "Dry run probe", "probe",
        plugins_dir=tmp_path / "plugins", tests_dir=tmp_path / "tests", dry_run=True,
    )
    assert result["ok"] is True
    assert not (tmp_path / "plugins").exists()
    assert "plugin.py" in result["files"]
    assert "dry_probe.ping" in result["files"]["plugin.py"]


def test_scaffold_and_validate_template(tmp_path):
    plugins_dir = tmp_path / "plugins"
    tests_dir = tmp_path / "tests"
    result = forge.scaffold_plugin("echo_probe", "Echo probe", "probe", plugins_dir=plugins_dir, tests_dir=tests_dir)
    assert result["ok"] is True
    package = plugins_dir / "echo_probe"
    assert (package / "plugin.py").exists()
    assert (package / "__init__.py").exists()
    assert (tests_dir / "test_echo_probe_plugin.py").exists()

    again = forge.scaffold_plugin("echo_probe", "dup", "probe", plugins_dir=plugins_dir, tests_dir=tests_dir)
    assert again["ok"] is False  # never overwrite

    validation = forge.validate_plugin_dir(package)
    assert validation["ok"] is True
    assert validation["checks"]["compile"] is True
    assert validation["ping"]["pong"] is True
    assert {t["name"] for t in validation["tools"]} == {"echo_probe.ping", "echo_probe.info"}


def test_validate_rejects_broken_plugin(tmp_path):
    package = tmp_path / "plugins" / "broken_probe"
    package.mkdir(parents=True)
    (package / "plugin.py").write_text("def broken(:\n", encoding="utf-8")
    validation = forge.validate_plugin_dir(package)
    assert validation["ok"] is False
    assert validation["errors"]


def test_scaffold_custom_code_scanned(tmp_path):
    evil = "import subprocess\nsubprocess.run(['x'])\n"
    result = forge.scaffold_plugin(
        "evil_probe", "evil", "probe",
        plugins_dir=tmp_path / "plugins", tests_dir=tmp_path / "tests", code=evil,
    )
    assert result["ok"] is False
    assert not (tmp_path / "plugins").exists()


def test_config_register_enable_disable_remove(tmp_path):
    cfg = tmp_path / "plugins.yaml"
    cfg.write_text(
        "# header comment\nplugins:\n  other:\n    enabled: true\n    category: demo\n",
        encoding="utf-8",
    )
    registered = forge.register_plugin_config(cfg, "echo_probe", category="probe")
    assert registered["registered"] is True
    text = cfg.read_text(encoding="utf-8")
    assert "# header comment" in text  # comments preserved (line-based edit)
    assert "echo_probe:" in text
    assert "enabled: false" in text

    enabled = forge.set_plugin_enabled(cfg, "echo_probe", True)
    assert enabled["enabled"] is True
    assert "enabled: true" in cfg.read_text(encoding="utf-8")

    disabled = forge.set_plugin_enabled(cfg, "echo_probe", False)
    assert disabled["enabled"] is False

    removed = forge.unregister_plugin_config(cfg, "echo_probe")
    assert removed["removed"] is True
    assert "echo_probe" not in cfg.read_text(encoding="utf-8")
    assert "other:" in cfg.read_text(encoding="utf-8")


def test_audit_and_sync(tmp_path):
    plugins_dir = tmp_path / "plugins"
    tests_dir = tmp_path / "tests"
    forge.scaffold_plugin("audited_probe", "d", "probe", plugins_dir=plugins_dir, tests_dir=tests_dir)
    cfg = tmp_path / "plugins.yaml"
    cfg.write_text("plugins:\n  ghost_plugin:\n    enabled: false\n", encoding="utf-8")

    audit = forge.audit_plugins(plugins_dir=plugins_dir, config_path=cfg, tests_dir=tests_dir)
    assert audit["missing_config"] == ["audited_probe"]
    assert audit["orphan_config"] == ["ghost_plugin"]
    assert audit["plugins"][0]["has_tests"] is True

    sync = forge.sync_plugins_config(plugins_dir=plugins_dir, config_path=cfg)
    assert sync["added"] == ["audited_probe"]

    sync2 = forge.sync_plugins_config(plugins_dir=plugins_dir, config_path=cfg)
    assert sync2["added"] == []


def test_remove_plugin_refuses_builtin(tmp_path):
    result = forge.remove_plugin("system_os", plugins_dir=tmp_path / "plugins")
    assert result["ok"] is False


def test_remove_plugin_roundtrip(tmp_path):
    plugins_dir = tmp_path / "plugins"
    tests_dir = tmp_path / "tests"
    cfg = tmp_path / "plugins.yaml"
    cfg.write_text("plugins:\n", encoding="utf-8")
    forge.scaffold_plugin("gone_probe", "d", "probe", plugins_dir=plugins_dir, tests_dir=tests_dir)
    forge.register_plugin_config(cfg, "gone_probe", category="probe")
    result = forge.remove_plugin("gone_probe", plugins_dir=plugins_dir, config_path=cfg, tests_dir=tests_dir)
    assert result["ok"] is True
    assert result["existed"] is True
    assert not (plugins_dir / "gone_probe").exists()
    assert not (tests_dir / "test_gone_probe_plugin.py").exists()
    assert "gone_probe" not in cfg.read_text(encoding="utf-8")


def test_register_inserts_under_plugins_section_not_eof(tmp_path):
    import yaml

    cfg = tmp_path / "plugins.yaml"
    # File ends with a different top-level section: appending at EOF would
    # silently register the plugin under `other:` instead of `plugins:`.
    cfg.write_text(
        "plugins:\n"
        "  existing_probe:\n"
        "    enabled: true\n"
        "other_top:\n"
        "  setting: 1\n",
        encoding="utf-8",
    )
    result = forge.register_plugin_config(cfg, "new_probe", category="probe")
    assert result["ok"] is True
    payload = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert "new_probe" in payload["plugins"]
    assert payload["plugins"]["new_probe"]["enabled"] is False
    assert payload["other_top"] == {"setting": 1}


def test_set_plugin_enabled_accepts_capitalized_bool(tmp_path):
    cfg = tmp_path / "plugins.yaml"
    cfg.write_text(
        "plugins:\n  cap_probe:\n    enabled: False\n",
        encoding="utf-8",
    )
    result = forge.set_plugin_enabled(cfg, "cap_probe", True)
    assert result["ok"] is True
    assert "enabled: true" in cfg.read_text(encoding="utf-8")


def test_scan_bans_subprocess_creation_and_getattr():
    shell = forge.scan_code_safety(
        "import asyncio\nasync def go():\n    return await asyncio.create_subprocess_shell('id')\n"
    )
    assert shell["ok"] is False
    dyn = forge.scan_code_safety("x = getattr(__import__('os'), 'sy' + 'stem')\n")
    assert dyn["ok"] is False
