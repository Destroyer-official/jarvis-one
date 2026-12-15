"""Adversarial corpus for `plugin_forge.scan_code_safety`.

Each row pins the scan's *current* verdict for one bypass attempt (or one
legitimate pattern). Rows marked "allowed by design" are honest residuals:
the scan is defence-in-depth for reviewed code, not a sandbox, so powerful
but legitimate primitives (pathlib file I/O, the MCP client submodule) stay
allowed and are documented in the `scan_code_safety` docstring. Rows marked
"blocked" must stay blocked — including the `jarvis_one.platform` submodule
denylist, which stops a forged plugin from importing gated capabilities
(OS control, backup/restore, forge self-extension, MCP hosting, registry)
straight past the built-in plugins that own them.
"""

from __future__ import annotations

import pytest

from jarvis_one.platform import plugin_forge as forge

# (id, code, expected_ok, substring expected in some finding when blocked)
CORPUS: list[tuple[str, str, bool, str]] = [
    # ── blocked: non-allowlisted roots ──────────────────────────────────────
    ("subprocess_import_and_run",
     "import subprocess\nsubprocess.run(['x'])\n", False, "subprocess"),
    ("os_import_and_system",
     "import os\nos.system('ls')\n", False, "os"),
    ("importlib_import",
     "import importlib\nimportlib.import_module('os')\n", False, "importlib"),
    # ── blocked: banned builtins, direct and aliased ────────────────────────
    ("eval_call",
     "eval('1 + 1')\n", False, "eval"),
    ("eval_aliased_then_called",
     "f = eval\nf('1 + 1')\n", False, "eval"),
    ("getattr_string_concat",
     "x = getattr(__import__('os'), 'sy' + 'stem')\n", False, "getattr"),
    ("getattribute_dunder",
     "y = obj.__getattribute__('sy' + 'stem')\n", False, "__getattribute__"),
    ("vars_with_dunder_import",
     "x = vars(__import__('os'))\n", False, "__import__"),
    # ── blocked: subprocess creation via asyncio (direct and aliased) ───────
    ("create_subprocess_shell_call",
     "import asyncio\nasync def go():\n    return await asyncio.create_subprocess_shell('id')\n",
     False, "create_subprocess_shell"),
    ("create_subprocess_shell_aliased",
     "import asyncio\nshell = asyncio.create_subprocess_shell\n",
     False, "create_subprocess_shell"),
    # ── blocked: sandbox-escape dunder attributes ───────────────────────────
    ("dunder_subclasses_chain",
     "subs = ().__class__.__base__.__subclasses__()\n", False, "__subclasses__"),
    # ── blocked: denied jarvis_one.platform submodules (all spellings) ──────
    ("system_ops_from_import",
     "from jarvis_one.platform.system_ops import terminate_process\n",
     False, "system_ops"),
    ("system_ops_plain_import",
     "import jarvis_one.platform.system_ops\n", False, "system_ops"),
    ("system_ops_via_platform_alias",
     "from jarvis_one.platform import system_ops\n", False, "system_ops"),
    ("system_ops_relative_spelling",
     "from ...platform.system_ops import open_target\n", False, "system_ops"),
    ("system_ops_via_relative_platform_alias",
     "from ...platform import system_ops\n", False, "system_ops"),
    ("backup_plain_import",
     "import jarvis_one.platform.backup\n", False, "backup"),
    ("plugin_forge_self_import",
     "from jarvis_one.platform.plugin_forge import scaffold_plugin\n",
     False, "plugin_forge"),
    ("mcp_server_import",
     "from jarvis_one.platform.mcp_server import main\n", False, "mcp_server"),
    ("registry_import",
     "from jarvis_one.platform.registry import PluginRegistry\n",
     False, "registry"),
    # ── allowed by design: legitimate / residual (documented) ───────────────
    ("pathlib_write_text_is_legit_file_io",
     "from pathlib import Path\ndef go(p):\n    return Path(p).write_text('x')\n",
     True, ""),
    ("pathlib_read_text_is_legit_file_io",
     "from pathlib import Path\ndef go(p):\n    return Path(p).read_text()\n",
     True, ""),
    ("mcp_client_submodule_not_denied",
     "from jarvis_one.platform.mcp_client import MCPSSEClient\n", True, ""),
    ("vars_on_own_object",
     "def go(obj):\n    return vars(obj)\n", True, ""),
    ("relative_own_package_import",
     "from . import helper\n", True, ""),
    ("relative_platform_plugin_spelling",
     "from ...platform.plugin import JarvisPlugin\n", True, ""),
    ("platform_module_import_not_overblocked",
     "from jarvis_one.platform import plugin\n", True, ""),
    ("legit_plugin_shape",
     "import logging\n"
     "from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec\n"
     "from jarvis_one.platform.events import EventBus\n"
     "class P(JarvisPlugin):\n"
     "    def __init__(self):\n"
     "        super().__init__()\n",
     True, ""),
]


@pytest.mark.parametrize(
    ("label", "code", "expected_ok", "finding_hint"),
    CORPUS,
    ids=[row[0] for row in CORPUS],
)
def test_scan_corpus(label, code, expected_ok, finding_hint):
    result = forge.scan_code_safety(code)
    assert result["ok"] is expected_ok, (label, result)
    if not expected_ok:
        assert result["findings"], (label, result)
        assert any(finding_hint in finding for finding in result["findings"]), (label, result)
    else:
        assert result["findings"] == [], (label, result)


def test_generated_template_passes_scan():
    """The denylist/alias/dunder rules must not break the shipped template."""
    files = forge.render_plugin_files("corpus_probe", "Corpus probe", "probe")
    scan = forge.scan_code_safety(files["plugin.py"])
    assert scan["ok"] is True, scan


def test_scaffold_rejects_denied_submodule_and_writes_nothing(tmp_path):
    """End-to-end: scaffold refuses code importing a denied submodule."""
    code = "from jarvis_one.platform.system_ops import terminate_process\n"
    result = forge.scaffold_plugin(
        "denied_probe", "denied", "probe",
        plugins_dir=tmp_path / "plugins", tests_dir=tmp_path / "tests", code=code,
    )
    assert result["ok"] is False
    assert any("system_ops" in finding for finding in result["findings"])
    assert not (tmp_path / "plugins").exists()
