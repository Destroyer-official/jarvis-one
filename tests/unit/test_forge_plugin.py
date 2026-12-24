"""Unit tests for the plugin_forge plugin (tmp dirs, fake LLM router)."""

from __future__ import annotations

import asyncio
import socket
import threading

import pytest

from jarvis_one.platform import plugin_forge as forge_ops
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext, probe_loopback_latency
from jarvis_one.plugins.plugin_forge.plugin import PluginForgePlugin


def _plugin(tmp_path, *, enabled=True, models=None, extra_cfg=None):
    cfg = {
        "enabled": enabled,
        "require_approval": True,
        "audit_log": str(tmp_path / "logs" / "forge_audit.jsonl"),
        "plugins_dir": str(tmp_path / "plugins"),
        "plugins_config": str(tmp_path / "plugins.yaml"),
        "tests_dir": str(tmp_path / "tests"),
    }
    cfg.update(extra_cfg or {})
    plugin = PluginForgePlugin()
    ctx = PluginContext(settings={"plugin_forge": cfg}, events=EventBus(), models=models)
    asyncio.run(plugin.setup(ctx))
    # tests tmp dir needs an initial valid config file
    cfg_path = tmp_path / "plugins.yaml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    if not cfg_path.exists():
        cfg_path.write_text("plugins:\n", encoding="utf-8")
    return plugin


def test_audit_tool(tmp_path):
    plugin = _plugin(tmp_path)
    result = asyncio.run(plugin._tool_audit())
    assert result["available"] is True
    assert result["plugin_count"] == 0


def test_create_template_end_to_end(tmp_path):
    plugin = _plugin(tmp_path)
    result = asyncio.run(
        plugin._tool_create(name="echo_probe", description="Echo probe", category="probe", approved=True)
    )
    assert result["ok"] is True
    assert result["enabled"] is False
    assert result["validation"]["ping"]["pong"] is True
    assert (tmp_path / "plugins" / "echo_probe" / "plugin.py").exists()
    config_text = (tmp_path / "plugins.yaml").read_text(encoding="utf-8")
    assert "echo_probe:" in config_text
    assert "enabled: false" in config_text


def test_create_gates(tmp_path):
    disabled = _plugin(tmp_path / "a", enabled=False)
    (tmp_path / "a").mkdir(exist_ok=True)
    result = asyncio.run(disabled._tool_create(name="x_probe", approved=True))
    assert result["decision"] == "disabled"

    plugin = _plugin(tmp_path / "b")
    (tmp_path / "b").mkdir(exist_ok=True)
    denied = asyncio.run(plugin._tool_create(name="x_probe", approved=False))
    assert denied["decision"] == "approval_required"
    bad_name = asyncio.run(plugin._tool_create(name="Bad Name", approved=True))
    assert bad_name["allowed"] is False


def test_probe_loopback_latency_measures_only_a_loopback_handshake():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def accept_one():
        connection, _ = listener.accept()
        connection.close()

    accept_thread = threading.Thread(target=accept_one, daemon=True)
    accept_thread.start()
    try:
        latency_ms = probe_loopback_latency(port)
    finally:
        listener.close()
        accept_thread.join(timeout=1)

    assert latency_ms >= 0
    with pytest.raises(ValueError, match="port"):
        probe_loopback_latency(0)
    with pytest.raises(ValueError, match="timeout"):
        probe_loopback_latency(port, timeout=3)


def test_create_dry_run_writes_nothing(tmp_path):
    plugin = _plugin(tmp_path)
    result = asyncio.run(plugin._tool_create(name="dry_probe", dry_run=True, approved=True))
    assert result["dry_run"] is True
    assert not (tmp_path / "plugins").exists()


def test_create_custom_banned_code_rejected(tmp_path):
    plugin = _plugin(tmp_path)
    evil = "import subprocess\nclass Evil:\n    pass\n"
    result = asyncio.run(plugin._tool_create(name="evil_probe", mode="custom", code=evil, approved=True))
    assert result["allowed"] is False
    assert result["findings"]
    assert not (tmp_path / "plugins").exists()


def test_create_custom_broken_code_rolled_back(tmp_path):
    plugin = _plugin(tmp_path, extra_cfg={})
    code = (
        "from jarvis_one.platform.plugin import JarvisPlugin, ToolSpec\n"
        "class BrokenProbePlugin(JarvisPlugin):\n"
        "    name = 'broken_probe'\n"
        "    def tools(self):\n"
        "        return [ToolSpec('other.ping', 'x', self._ping)]\n"
        "    async def _ping(self):\n"
        "        return {}\n"
    )
    result = asyncio.run(plugin._tool_create(name="broken_probe", mode="custom", code=code, approved=True))
    assert result["ok"] is False
    assert result["rolled_back"] is True
    assert not (tmp_path / "plugins" / "broken_probe").exists()


class _FakeRouter:
    def __init__(self, code: str):
        self.code = code
        self.calls: list = []

    def chat_silent(self, messages=None, **kwargs):
        self.calls.append((messages, kwargs))
        return f"```python\n{self.code}\n```"


def test_create_llm_with_fake_router(tmp_path):
    code = forge_ops.render_plugin_files("llm_probe", "LLM probe", "probe")["plugin.py"]
    code = code.replace(
        '            ToolSpec(\n                "llm_probe.info",',
        '            ToolSpec("llm_probe.perform", "Perform the operation", self._perform, safety="safe"),\n'
        '            ToolSpec(\n                "llm_probe.info",',
    )
    code += '\n    async def _perform(self) -> dict[str, Any]:\n        return {"value": "performed"}\n'
    router = _FakeRouter(code)
    plugin = _plugin(tmp_path, models=router)
    result = asyncio.run(
        plugin._tool_create(name="llm_probe", description="LLM probe", category="probe", mode="llm", approved=True)
    )
    assert result["ok"] is True
    assert result["mode"] == "llm"
    assert result["validation"]["capability_verified"] is True
    assert router.calls
    assert (tmp_path / "plugins" / "llm_probe" / "plugin.py").exists()


def test_capability_validation_uses_seeded_temporary_directory(tmp_path):
    name = "fixture_forge"
    code = forge_ops.render_plugin_files(name, "Inspect validation fixture", "probe")["plugin.py"]
    code = code.replace(
        f'            ToolSpec(\n                "{name}.info",',
        f'            ToolSpec("{name}.inspect", "Inspect files", self._inspect, safety="safe"),\n'
        f'            ToolSpec(\n                "{name}.info",',
    )
    code += (
        "\n    async def _inspect(self, directory: str) -> dict[str, Any]:\n"
        "        from pathlib import Path\n"
        '        names = sorted(path.name for path in Path(directory).glob("forge-validation-duplicate-*.txt"))\n'
        '        return {"duplicates": names}\n'
    )
    scaffold = forge_ops.scaffold_plugin(
        name,
        "Inspect validation fixture",
        "probe",
        plugins_dir=tmp_path / "plugins",
        tests_dir=None,
        code=code,
    )
    assert scaffold["ok"] is True

    result = forge_ops.validate_plugin_dir(
        tmp_path / "plugins" / name,
        require_capability=True,
    )

    assert result["ok"] is True
    assert result["capability"]["result"]["duplicates"] == [
        "forge-validation-duplicate-a.txt",
        "forge-validation-duplicate-b.txt",
    ]


def test_capability_validation_supplies_markdown_fixture(tmp_path):
    name = "markdown_fixture_forge"
    code = forge_ops.render_plugin_files(name, "Convert Markdown", "probe")["plugin.py"]
    code = code.replace(
        f'            ToolSpec(\n                "{name}.info",',
        f'            ToolSpec("{name}.convert", "Convert Markdown", self._convert, safety="safe"),\n'
        f'            ToolSpec(\n                "{name}.info",',
    )
    code += (
        "\n    async def _convert(self, markdown_text: str) -> dict[str, Any]:\n"
        '        return {"html": f"<section>{markdown_text}</section>"}\n'
    )
    scaffold = forge_ops.scaffold_plugin(
        name,
        "Convert Markdown",
        "probe",
        plugins_dir=tmp_path / "plugins",
        tests_dir=None,
        code=code,
    )
    assert scaffold["ok"] is True

    result = forge_ops.validate_plugin_dir(
        tmp_path / "plugins" / name,
        require_capability=True,
    )

    assert result["ok"] is True
    html = result["capability"]["result"]["html"]
    assert "First slide" in html
    assert "Second content" in html


def test_capability_validation_provides_context_and_domain_fixtures(tmp_path):
    name = "domain_fixture_forge"
    code = forge_ops.render_plugin_files(name, "Check validation inputs", "probe")["plugin.py"]
    code = code.replace(
        f'            ToolSpec(\n                "{name}.info",',
        f'            ToolSpec("{name}.inspect", "Inspect fixtures", self._inspect, safety="safe"),\n'
        f'            ToolSpec(\n                "{name}.info",',
    )
    code += (
        "\n    async def _inspect(self, srt_text: str, offset_seconds: int, "
        "db_path: str, context: PluginContext) -> dict[str, Any]:\n"
        "        from pathlib import Path\n"
        "        import sqlite3\n"
        "        with sqlite3.connect('file:' + db_path + '?mode=ro', uri=True) as conn:\n"
        "            tables = [row[0] for row in conn.execute(\"SELECT name FROM sqlite_master WHERE type='table'\")]\n"
        "        return {\n"
        '            "has_two_captions": srt_text.count("-->") == 2,\n'
        '            "offset": offset_seconds,\n'
        '            "fixture_db_exists": Path(db_path).is_file(),\n'
        '            "tables": tables,\n'
        '            "folder_has_duplicates": len(list(Path(context.folder).glob("forge-validation-duplicate-*.txt"))) == 2,\n'
        '            "config_attached": isinstance(context.config, dict),\n'
        "        }\n"
    )
    scaffold = forge_ops.scaffold_plugin(
        name,
        "Check validation inputs",
        "probe",
        plugins_dir=tmp_path / "plugins",
        tests_dir=None,
        code=code,
    )
    assert scaffold["ok"] is True

    result = forge_ops.validate_plugin_dir(
        tmp_path / "plugins" / name,
        require_capability=True,
    )

    assert result["ok"] is True, result.get("errors")
    details = result["capability"]["result"]
    assert details["has_two_captions"] is True
    assert details["offset"] == 65
    assert details["fixture_db_exists"] is True
    assert "forge_fixture" in details["tables"]
    assert details["folder_has_duplicates"] is True
    assert details["config_attached"] is True


@pytest.mark.parametrize("kind", ["ping_only", "no_op", "status_only"])
def test_create_llm_does_not_verify_ping_only_or_no_op_plugins(tmp_path, kind):
    name = f"{kind}_forge"
    code = forge_ops.render_plugin_files(name, "A capability", "probe")["plugin.py"]
    if kind != "ping_only":
        code = code.replace(
            f'            ToolSpec(\n                "{name}.info",',
            f'            ToolSpec("{name}.perform", "Perform operation", self._perform, safety="safe"),\n'
            f'            ToolSpec(\n                "{name}.info",',
        )
        output = '{"performed": True}' if kind == "no_op" else '{"ok": True}'
        code += f"\n    async def _perform(self):\n        return {output}\n"
    router = _FakeRouter(code)
    plugin = _plugin(tmp_path, models=router)
    plugin.llm_attempts = 1

    result = asyncio.run(plugin._tool_create(
        name=name,
        description="Perform the requested capability",
        mode="llm",
        approved=True,
    ))

    assert result["ok"] is False
    assert result["rolled_back"] is True
    assert result["validation"]["capability_verified"] is False
    assert result["errors"]
    assert not (tmp_path / "plugins" / name).exists()
    assert name not in (tmp_path / "plugins.yaml").read_text(encoding="utf-8")


def test_create_llm_without_router_unavailable(tmp_path):
    plugin = _plugin(tmp_path, models=None)
    result = asyncio.run(plugin._tool_create(name="llm_probe", mode="llm", approved=True))
    assert result["available"] is False
    assert "no model router" in result["reason"]


def test_validate_enable_disable_remove(tmp_path):
    plugin = _plugin(tmp_path)
    created = asyncio.run(plugin._tool_create(name="echo_probe", approved=True))
    assert created["ok"] is True

    validated = asyncio.run(plugin._tool_validate(name="echo_probe", approved=True))
    assert validated["ok"] is True

    denied = asyncio.run(plugin._tool_enable(name="echo_probe", approved=False))
    assert denied["decision"] == "approval_required"

    enabled = asyncio.run(plugin._tool_enable(name="echo_probe", approved=True))
    assert enabled["enabled"] is True
    disabled = asyncio.run(plugin._tool_disable(name="echo_probe", approved=True))
    assert disabled["enabled"] is False

    mismatch = asyncio.run(plugin._tool_remove(name="echo_probe", confirm="nope", approved=True))
    assert mismatch["decision"] == "confirm_mismatch"

    removed = asyncio.run(plugin._tool_remove(name="echo_probe", confirm="echo_probe", approved=True))
    assert removed["ok"] is True
    assert not (tmp_path / "plugins" / "echo_probe").exists()
    assert "echo_probe" not in (tmp_path / "plugins.yaml").read_text(encoding="utf-8")


def test_sync_config_tool(tmp_path):
    plugin = _plugin(tmp_path)
    # scaffold directly (bypassing the tool) so config is missing the entry
    forge_ops.scaffold_plugin(
        "sync_probe", "d", "probe",
        plugins_dir=tmp_path / "plugins", tests_dir=tmp_path / "tests",
    )
    result = asyncio.run(plugin._tool_sync_config(approved=True))
    assert result["added"] == ["sync_probe"]
    again = asyncio.run(plugin._tool_sync_config(approved=True))
    assert again["added"] == []


def test_create_tests_writes_and_validates(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path)
    # scaffold without tests so create_tests has something to write
    forge_ops.scaffold_plugin(
        "smoke_probe", "d", "probe",
        plugins_dir=tmp_path / "plugins", tests_dir=None,
    )
    seen: list = []

    def fake_runner(path):
        seen.append(path)
        return 0, "1 passed"

    plugin.pytest_runner = fake_runner
    result = asyncio.run(plugin._tool_create_tests(name="smoke_probe", approved=True))
    assert result["ok"] is True
    assert seen and str(seen[0]).endswith("test_smoke_probe_plugin.py")
    content = (tmp_path / "tests" / "test_smoke_probe_plugin.py").read_text(encoding="utf-8")
    assert "smoke_probe" in content
    assert "test_tools_declared" in content

    again = asyncio.run(plugin._tool_create_tests(name="smoke_probe", approved=True))
    assert again["ok"] is False  # never overwrites an existing test file


def test_create_tests_rolls_back_on_failure(tmp_path):
    plugin = _plugin(tmp_path)
    forge_ops.scaffold_plugin(
        "smoke_probe", "d", "probe",
        plugins_dir=tmp_path / "plugins", tests_dir=None,
    )
    plugin.pytest_runner = lambda path: (1, "1 failed")
    result = asyncio.run(plugin._tool_create_tests(name="smoke_probe", approved=True))
    assert result["ok"] is False
    assert result["rolled_back"] is True
    assert not (tmp_path / "tests" / "test_smoke_probe_plugin.py").exists()


def test_read_only_config_rolls_back_create(tmp_path, monkeypatch):
    """A read-only configs mount (e.g. in a container) must fail honestly."""
    plugin = _plugin(tmp_path)

    def read_only(*args, **kwargs):
        raise PermissionError("read-only filesystem")

    monkeypatch.setattr(forge_ops, "register_plugin_config", read_only)
    result = asyncio.run(plugin._tool_create(name="ro_probe", approved=True))
    assert result["ok"] is False
    assert result["rolled_back"] is True
    assert "not writable" in result["reason"]
    assert not (tmp_path / "plugins" / "ro_probe").exists()


def test_read_only_config_reports_enable_and_sync(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path)

    def read_only(*args, **kwargs):
        raise PermissionError("read-only filesystem")

    monkeypatch.setattr(forge_ops, "set_plugin_enabled", read_only)
    enabled = asyncio.run(plugin._tool_enable(name="missing_probe", approved=True))
    assert enabled["ok"] is False
    assert "not writable" in enabled["reason"]

    monkeypatch.setattr(forge_ops, "sync_plugins_config", read_only)
    synced = asyncio.run(plugin._tool_sync_config(approved=True))
    assert synced["ok"] is False
    assert "not writable" in synced["reason"]


def test_upgrade_tool_custom_llm_and_rollback(tmp_path):
    v2_code = (
        "from typing import Any\n"
        "from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec\n"
        "class UpToolPlugin(JarvisPlugin):\n"
        "    name = 'up_tool'\n"
        "    version = '0.2.0'\n"
        "    async def setup(self, context: PluginContext) -> None:\n"
        "        self.enabled = True\n"
        "    def tools(self):\n"
        "        return [\n"
        "            ToolSpec('up_tool.ping', 'ping', self._ping, safety='safe'),\n"
        "            ToolSpec('up_tool.v2', 'v2', self._v2, safety='safe'),\n"
        "        ]\n"
        "    async def _ping(self, message: str = 'ok') -> dict[str, Any]:\n"
        "        return {'pong': True, 'echo': message}\n"
        "    async def _v2(self) -> dict[str, Any]:\n"
        "        return {'v': 2}\n"
    )
    v3_code = v2_code.replace("0.2.0", "0.3.0").replace("up_tool.v2", "up_tool.v3").replace("{'v': 2}", "{'v': 3}")

    router = _FakeRouter(v3_code)
    plugin = _plugin(tmp_path, models=router)
    asyncio.run(plugin._tool_create(name="up_tool", description="initial", approved=True))

    denied = asyncio.run(plugin._tool_upgrade(name="up_tool", mode="custom", code=v2_code, approved=False))
    assert denied["decision"] == "approval_required"

    builtin = asyncio.run(plugin._tool_upgrade(name="vision_vlm", mode="custom", code=v2_code, approved=True))
    assert builtin["allowed"] is False

    custom_ok = asyncio.run(plugin._tool_upgrade(name="up_tool", description="add v2", mode="custom", code=v2_code, approved=True))
    assert custom_ok["ok"] is True
    assert "up_tool.v2" in {t["name"] for t in custom_ok["validation"]["tools"]}

    broken_code = "class UpToolPlugin:\n    pass\n"
    bad_up = asyncio.run(plugin._tool_upgrade(name="up_tool", mode="custom", code=broken_code, approved=True))
    assert bad_up["ok"] is False
    assert bad_up["rolled_back"] is True
    assert "up_tool.v2" in (tmp_path / "plugins" / "up_tool" / "plugin.py").read_text(encoding="utf-8")

    llm_ok = asyncio.run(plugin._tool_upgrade(name="up_tool", description="upgrade to v3", mode="llm", approved=True))
    assert llm_ok["ok"] is True
    assert "up_tool.v3" in {t["name"] for t in llm_ok["validation"]["tools"]}
    assert router.calls

    router.code = forge_ops.render_plugin_files("up_tool", "ping only", "probe")["plugin.py"]
    plugin.llm_attempts = 1
    ping_only = asyncio.run(plugin._tool_upgrade(name="up_tool", description="ping only", mode="llm", approved=True))
    assert ping_only["ok"] is False
    assert ping_only["rolled_back"] is True
    assert not ping_only["validation"]["capability_verified"]
    assert "up_tool.v3" in (tmp_path / "plugins" / "up_tool" / "plugin.py").read_text(encoding="utf-8")
