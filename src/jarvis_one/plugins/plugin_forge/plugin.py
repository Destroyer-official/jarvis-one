"""Self-creation plugin: forge, validate, enable and remove new plugins.

Creation modes:
  * `template` — deterministic scaffold (ping/info tools), always available.
  * `custom`   — caller supplies the full `plugin.py`; AST-scanned, then
                 validated in a subprocess before anything is registered.
  * `llm`      — the attached model router drafts `plugin.py` from a
                 description (same scan + validation pipeline, up to two
                 repairs with the validation errors fed back).

Created plugins are registered in `configs/plugins.yaml` **disabled**.
Nothing generated here is auto-enabled, and built-in plugins cannot be
removed or overwritten. Every mutating call is approval-gated and audited
(generated code itself is never written to the audit log).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

from jarvis_one.platform import plugin_forge as forge_ops
from jarvis_one.platform.auditlog import SecurityAuditLog
from jarvis_one.platform.paths import REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.plugin_forge")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "require_approval": True,
    "audit_log": "data/logs/forge_audit.jsonl",
    "plugins_dir": "src/jarvis_one/plugins",
    "plugins_config": "configs/plugins.yaml",
    "tests_dir": "tests/unit",
    "llm_max_tokens": 1200,
    "llm_attempts": 3,
}

_LLM_SYSTEM_PROMPT = """You write a JARVIS ONE plugin. Output ONLY one ```python code block containing the complete plugin.py file. No explanation.

Hard rules:
- Define exactly one class subclassing JarvisPlugin with class attribute name = "{name}" and version = "0.1.0".
- It must expose tools() returning ToolSpec entries named "{name}.<tool>", including "{name}.ping" and at least one real operation beyond ping/health/probe/info/status.
- The capability operation must do the requested work and return a substantive result; a no-op, empty result, or status-only response is not a capability.
- Imports allowed ONLY from: jarvis_one.platform.plugin, jarvis_one.platform.events, typing, logging, json, re, math, datetime, collections, dataclasses, asyncio, pathlib, csv, sqlite3, hashlib, base64, uuid, secrets, xml, html, yaml.
- No os/sys/subprocess/socket/network access. For requested read-only file analysis, use pathlib only; do not write or delete user files. No open(), eval, exec, getattr(), setattr(), delattr(), or globals().
- A local port-latency tool may import `probe_loopback_latency` from `jarvis_one.platform.plugin`; it only times TCP handshakes to 127.0.0.1, sends no application data, and raises on invalid ports or unreachable listeners. Never probe non-loopback hosts.
- For each requested port-latency measurement, take five successful samples and compute p50/p95 from the sorted observed samples; report failed attempts as errors and never fill missing measurements with fabricated values.
- Duplicate-file finders must stream file bytes with `Path.open("rb")`, bucket by SHA-256 content digest rather than pathname, report only groups containing at least two distinct paths, and never delete or modify files.
- Markdown-to-HTML slide converters must split on standalone `---` lines and emit a complete document with one `<section>` per nonempty slide. For every heading line, remove its leading `#` characters and whitespace, HTML-escape the heading, and emit it as an `<h1>`–`<h6>` element instead of appending the source line. Emit other nonempty lines as escaped paragraphs; do not retain raw Markdown or raw HTML in the generated slide body or result metadata. Add `import html` at module scope and call `html.escape`; do not call an undefined `html_escape`.
- Commit-message utilities must accept raw message text or prefix/body inputs, validate conventional prefixes, and reject scoped prefixes unless explicitly required.
- `.srt` utilities must accept an offset parameter and update every timestamp with rollover across 60 seconds and 60 minutes.
- SQLite utilities must open supplied databases read-only (URI mode=ro) and query only metadata/schema, never mutate or create files.
- Markdown link utilities must resolve relative `[label](./path.md)` links from the Markdown file's directory and report missing local targets.
- `PluginContext` exposes `settings`, `config`, and optional `folder`; use the supplied operation arguments as the source of truth, and use the context's folder only as an explicit fallback rather than assuming a `folder` attribute exists on another object.
- setup(self, context) is async and stores context; handlers are async and return dicts.
- Lazy and honest: never download models; return {{"available": False, "reason": "..."}} when something is missing.

Skeleton:

from __future__ import annotations
import logging
from typing import Any, Optional
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.{name}")

class {class_name}(JarvisPlugin):
    name = "{name}"
    version = "0.1.0"
    capabilities = ("{category}",)
    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec("{name}.ping", "Ping", self._ping, safety="safe", category="{category}"),
            # Add a capability ToolSpec and handler matching the requested purpose.
        ]
    async def _ping(self, message: str = "ping") -> dict[str, Any]:
        return {{"pong": True, "echo": message}}
"""


def _resolve(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else REPO_ROOT / path


def _load_plugins_file(settings: dict[str, Any]) -> dict[str, Any]:
    path = _resolve("configs/plugins.yaml")
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read %s: %s", path, exc)
        return {}
    entry = (payload.get("plugins") or {}).get("plugin_forge") if isinstance(payload, dict) else None
    return dict(entry) if isinstance(entry, dict) else {}


class PluginForgePlugin(JarvisPlugin):
    name = "plugin_forge"
    version = "1.0.0"
    capabilities = ("self-create", "plugins", "forge")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self.enabled = False
        self.require_approval = True
        self.audit: Optional[SecurityAuditLog] = None
        self.plugins_dir: Path = REPO_ROOT / "src" / "jarvis_one" / "plugins"
        self.config_path: Path = REPO_ROOT / "configs" / "plugins.yaml"
        self.tests_dir: Path = REPO_ROOT / "tests" / "unit"
        self.llm_max_tokens = 1200
        self.llm_attempts = 3
        # Injectable seam for tests: run a pytest file, return (rc, tail).
        self.pytest_runner: Callable[[Path], tuple[int, str]] = self._default_pytest_runner

    @staticmethod
    def _default_pytest_runner(test_path: Path) -> tuple[int, str]:
        env = {**os.environ}
        src = str(REPO_ROOT / "src")
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = src + (os.pathsep + existing if existing else "")
        try:
            completed = subprocess.run(
                [sys.executable, "-m", "pytest", str(test_path), "-q"],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            tail = ((completed.stdout or "") + (completed.stderr or ""))[-1200:]
            return completed.returncode, tail
        except Exception as exc:  # noqa: BLE001
            return 1, f"{type(exc).__name__}: {exc}"

    # ── lifecycle ───────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}
        cfg = dict(DEFAULTS)
        cfg.update(_load_plugins_file(settings))
        cfg.update(dict(settings.get("plugin_forge") or {}))
        self.enabled = bool(cfg.get("enabled", False))
        self.require_approval = bool(cfg.get("require_approval", True))
        self.audit = SecurityAuditLog(_resolve(str(cfg.get("audit_log", DEFAULTS["audit_log"]))))
        self.plugins_dir = _resolve(str(cfg.get("plugins_dir", DEFAULTS["plugins_dir"])))
        self.config_path = _resolve(str(cfg.get("plugins_config", DEFAULTS["plugins_config"])))
        self.tests_dir = _resolve(str(cfg.get("tests_dir", DEFAULTS["tests_dir"])))
        self.llm_max_tokens = max(128, min(int(cfg.get("llm_max_tokens", 1200) or 1200), 4000))
        self.llm_attempts = max(1, min(int(cfg.get("llm_attempts", 3) or 3), 3))
        logger.info("Plugin forge ready: enabled=%s plugins_dir=%s", self.enabled, self.plugins_dir)

    async def teardown(self) -> None:
        self._ctx = None

    def tools(self) -> list[ToolSpec]:
        name_schema = {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Valid snake_case plugin name (3-40 chars)"},
                "approved": {"type": "boolean"},
            },
            "required": ["name"],
        }
        return [
            ToolSpec("forge.audit", "Audit plugin dirs vs config vs tests (self-diagnostics).", self._tool_audit, safety="safe", category="forge"),
            ToolSpec(
                "forge.create",
                "Scaffold/draft a new plugin/tool (mode: template|custom|llm), validate in subprocess, register disabled.",
                self._tool_create,
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Valid snake_case package name"},
                        "description": {"type": "string", "description": "What tools and behavior to generate"},
                        "category": {"type": "string"},
                        "safety": {"type": "string", "enum": ["safe", "caution", "dangerous"]},
                        "mode": {"type": "string", "enum": ["template", "custom", "llm"]},
                        "code": {"type": "string"},
                        "functional_test": {
                            "type": "object",
                            "description": "Functional test: exact tool and arguments plus JSON assertions (contains, not_contains, min_counts, min_lengths, numeric_paths, sample_statistics).",
                        },
                        "isolated": {
                            "type": "boolean",
                            "description": "Generate and validate in a temporary directory without registering or retaining the plugin.",
                        },
                    },
                    "required": ["name", "description"],
                },
                safety="dangerous",
                category="forge",
            ),
            ToolSpec(
                "forge.upgrade",
                "Safely upgrade a self-created plugin's code (mode: custom|llm) with AST check + subprocess validation + rollback on failure.",
                self._tool_upgrade,
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Self-created snake_case plugin name"},
                        "description": {"type": "string", "description": "What to improve, fix, or add"},
                        "mode": {"type": "string", "enum": ["custom", "llm"]},
                        "code": {"type": "string"},
                        "update_test": {"type": "boolean"},
                        "approved": {"type": "boolean"},
                    },
                    "required": ["name"],
                },
                safety="dangerous",
                category="forge",
            ),
            ToolSpec("forge.validate", "Validate an existing plugin package in a subprocess.", self._tool_validate, parameters=name_schema, safety="dangerous", category="forge"),
            ToolSpec("forge.enable", "Set enabled: true for a plugin in configs/plugins.yaml.", self._tool_enable, parameters=name_schema, safety="dangerous", category="forge"),
            ToolSpec("forge.disable", "Set enabled: false for a plugin in configs/plugins.yaml.", self._tool_disable, parameters=name_schema, safety="dangerous", category="forge"),
            ToolSpec(
                "forge.remove",
                "Remove a self-created plugin package, its test and config entry.",
                self._tool_remove,
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "confirm": {"type": "string", "description": "Must match name"},
                        "approved": {"type": "boolean"},
                    },
                    "required": ["name", "confirm"],
                },
                safety="dangerous",
                category="forge",
            ),
            ToolSpec("forge.sync_config", "Add missing disabled config entries for discovered plugins.", self._tool_sync_config, safety="caution", category="forge"),
            ToolSpec("forge.create_tests", "Generate + run a smoke test for an existing plugin (rolled back on failure).", self._tool_create_tests, parameters=name_schema, safety="caution", category="forge"),
        ]

    # ── helpers ─────────────────────────────────────────────────────────

    def _guard(self, action: str, approved: bool) -> Optional[dict[str, Any]]:
        if not self.enabled:
            return {"allowed": False, "decision": "disabled", "reason": "plugin disabled; set enabled: true in configs/plugins.yaml", "action": action}
        if self.require_approval and not approved:
            return {"allowed": False, "decision": "approval_required", "reason": f"{action} requires approved=true", "action": action}
        return None

    def _block(self, action: str, blocked: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        self._audit(action=action, decision=blocked["decision"], params=params, outcome="blocked", detail=blocked["reason"])
        return blocked

    def _audit(self, *, action: str, decision: str, params: dict[str, Any], outcome: str, detail: Optional[str] = None) -> None:
        if self.audit is None:
            return
        try:
            self.audit.write(source=self.name, tool=action, decision=decision, arguments=params, outcome=outcome, detail=detail)
        except Exception as exc:  # noqa: BLE001
            logger.debug("audit write failed: %s", exc)

    async def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None:
            return
        try:
            await events.publish(event_type, payload, source=self.name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish %s: %s", event_type, exc)

    async def _validate(
        self,
        name: str,
        *,
        require_capability: bool = False,
        functional_test: Optional[dict[str, Any]] = None,
        plugins_dir: Optional[Path] = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            forge_ops.validate_plugin_dir,
            (plugins_dir or self.plugins_dir) / name,
            require_capability=require_capability,
            functional_test=functional_test,
        )

    def _register(self, name: str, category: str, safety: str) -> dict[str, Any]:
        try:
            return forge_ops.register_plugin_config(self.config_path, name, category=category, safety=safety if safety in ("safe", "caution", "dangerous") else "safe")
        except OSError as exc:
            # e.g. read-only configs mount inside a container
            return {"ok": False, "registered": False, "reason": f"plugin config is not writable ({self.config_path}): {exc}"}

    # ── tools ───────────────────────────────────────────────────────────

    async def _tool_audit(self) -> dict[str, Any]:
        result = forge_ops.audit_plugins(
            plugins_dir=self.plugins_dir,
            config_path=self.config_path,
            tests_dir=self.tests_dir,
        )
        active_settings = getattr(self._ctx, "settings", None) if self._ctx else None
        if isinstance(active_settings, dict):
            for entry in result.get("plugins") or []:
                pname = entry.get("name")
                section = active_settings.get(pname) if pname else None
                if isinstance(section, dict) and "enabled" in section:
                    entry["profile_enabled"] = bool(section.get("enabled"))
                else:
                    entry["profile_enabled"] = bool(entry.get("config_enabled"))
        return {"enabled": self.enabled, **result}

    async def _tool_create(
        self,
        name: str = "",
        description: str = "",
        category: str = "custom",
        safety: str = "safe",
        mode: str = "template",
        code: Optional[str] = None,
        dry_run: bool = False,
        approved: bool = False,
        functional_test: Optional[dict[str, Any]] = None,
        isolated: bool = False,
    ) -> dict[str, Any]:
        action = "create"
        mode = (mode or "template").lower()
        if code and mode == "template":
            mode = "custom"
        params = {
            "name": name,
            "mode": mode,
            "dry_run": bool(dry_run),
            "code_chars": len(code or ""),
            "functional_test_supplied": functional_test is not None,
            "isolated": bool(isolated),
        }
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)

        if mode == "llm":
            if isolated:
                with tempfile.TemporaryDirectory(prefix="jarvis-forge-isolated-") as temp_dir:
                    plugins_dir = Path(temp_dir) / "plugins"
                    tests_dir = Path(temp_dir) / "tests"
                    plugins_dir.mkdir()
                    tests_dir.mkdir()
                    return await self._create_llm(
                        name,
                        description,
                        category,
                        safety,
                        params,
                        functional_test,
                        plugins_dir=plugins_dir,
                        tests_dir=tests_dir,
                        isolated=True,
                    )
            return await self._create_llm(
                name, description, category, safety, params, functional_test
            )

        scaffold = forge_ops.scaffold_plugin(
            name,
            description=str(description or ""),
            category=str(category or "custom"),
            safety=str(safety or "safe"),
            plugins_dir=self.plugins_dir,
            tests_dir=self.tests_dir,
            code=code if mode == "custom" else None,
            dry_run=bool(dry_run),
        )
        if not scaffold.get("ok"):
            self._audit(action=action, decision="invalid", params=params, outcome="blocked", detail=scaffold.get("reason"))
            return {"allowed": False, "decision": "invalid", "reason": scaffold.get("reason"), "findings": scaffold.get("findings"), "action": action}
        if dry_run:
            self._audit(action=action, decision="dry_run", params=params, outcome="ok")
            return {"allowed": True, "ok": True, "dry_run": True, "name": name, "mode": mode, "files": scaffold.get("files"), "validation": "skipped (dry run)"}

        validation = await self._validate(name)
        if not validation.get("ok"):
            removed = forge_ops.remove_plugin(name, plugins_dir=self.plugins_dir, tests_dir=self.tests_dir)
            self._audit(action=action, decision="validation_failed", params=params, outcome="blocked", detail="; ".join(validation.get("errors") or [])[:300])
            return {
                "allowed": True,
                "ok": False,
                "name": name,
                "mode": mode,
                "validation": validation,
                "rolled_back": bool(removed.get("existed")),
            }

        registered = self._register(name, str(category or "custom"), str(safety or "safe"))
        if not registered.get("ok"):
            removed = forge_ops.remove_plugin(name, plugins_dir=self.plugins_dir, tests_dir=self.tests_dir)
            self._audit(action=action, decision="config_write_failed", params=params, outcome="error", detail=str(registered.get("reason"))[:300])
            return {
                "allowed": True,
                "ok": False,
                "name": name,
                "mode": mode,
                "validation": validation,
                "config": registered,
                "rolled_back": bool(removed.get("existed")),
                "reason": registered.get("reason"),
            }
        self._audit(action=action, decision="allowed", params={**params, "tools": len(validation.get("tools") or [])}, outcome="ok")
        await self._publish("forge.created", {"name": name, "mode": mode, "registered": registered.get("registered")})
        return {
            "allowed": True,
            "ok": True,
            "name": name,
            "mode": mode,
            "validation": validation,
            "config": registered,
            "enabled": False,
            "note": "created disabled; review the code, then forge.enable (gateway restart or lazy setup picks it up)",
        }

    async def _create_llm(
        self,
        name: str,
        description: str,
        category: str,
        safety: str,
        params: dict[str, Any],
        functional_test: Optional[dict[str, Any]] = None,
        *,
        plugins_dir: Optional[Path] = None,
        tests_dir: Optional[Path] = None,
        isolated: bool = False,
    ) -> dict[str, Any]:
        action = "create_llm"
        router = getattr(self._ctx, "models", None) if self._ctx else None
        if router is None or not hasattr(router, "chat_silent"):
            reason = "no model router attached (PluginContext.models); LLM drafting unavailable"
            self._audit(action=action, decision="unavailable", params=params, outcome="error", detail=reason)
            return {"allowed": True, "ok": False, "available": False, "reason": reason, "name": name, "mode": "llm"}
        ok_name, name_reason = forge_ops.validate_plugin_name(name)
        if not ok_name:
            self._audit(action=action, decision="invalid", params=params, outcome="blocked", detail=name_reason)
            return {"allowed": False, "decision": "invalid", "reason": name_reason, "action": action}

        system_prompt = _LLM_SYSTEM_PROMPT.format(
            name=name,
            class_name="".join(p.capitalize() for p in name.split("_")) + "Plugin",
            category=category or "custom",
        )
        target_plugins_dir = plugins_dir or self.plugins_dir
        target_tests_dir = tests_dir or self.tests_dir
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": (
                    f"Write the plugin {name!r} (category {category or 'custom'}). "
                    f"Purpose: {description or 'a small utility plugin'}"
                    + (
                        "\nThe isolated validator will execute this exact functional test: "
                        + json.dumps(functional_test, ensure_ascii=False)
                        if functional_test else
                        "\nInclude a real capability operation that works with the validator's supplied sample inputs."
                    )
                ),
            },
        ]
        last_errors: list[str] = []
        last_validation: dict[str, Any] = {}
        for attempt in range(1, self.llm_attempts + 1):
            try:
                text = await asyncio.to_thread(
                    router.chat_silent,
                    messages,
                    max_tokens=self.llm_max_tokens,
                    smart=True,
                    task_hint="coding",
                )
            except Exception as exc:  # noqa: BLE001
                reason = f"model generation failed: {exc}"
                self._audit(action=action, decision="error", params=params, outcome="error", detail=reason[:300])
                return {"allowed": True, "ok": False, "available": False, "name": name, "mode": "llm", "attempt": attempt, "reason": reason}
            code = forge_ops.extract_python_code(str(text or ""))
            code_chars = len(code)
            params = {**params, "attempt": attempt, "code_chars": code_chars}
            if not code:
                last_errors = ["model reply contained no python code block"]
                messages.append({"role": "assistant", "content": str(text)[:2000]})
                messages.append({"role": "user", "content": "That reply had no ```python code block. Return ONLY the complete plugin.py in one python code block."})
                continue
            scan = forge_ops.scan_code_safety(code)
            if not scan["ok"]:
                last_errors = list(scan["findings"])
                messages.append({"role": "assistant", "content": code[:2000]})
                messages.append({"role": "user", "content": f"Safety scan rejected that code: {'; '.join(last_errors)}. Rewrite without the banned imports/calls."})
                continue
            scaffold = forge_ops.scaffold_plugin(
                name,
                description=str(description or ""),
                category=str(category or "custom"),
                safety=str(safety or "safe"),
                plugins_dir=target_plugins_dir,
                tests_dir=target_tests_dir,
                code=code,
            )
            if not scaffold.get("ok"):
                last_errors = [str(scaffold.get("reason"))]
                continue
            validation = await self._validate(
                name,
                require_capability=True,
                functional_test=functional_test,
                plugins_dir=target_plugins_dir,
            )
            last_validation = validation
            if validation.get("ok"):
                if isolated:
                    self._audit(action=action, decision="isolated_validated", params=params, outcome="ok")
                    return {
                        "allowed": True,
                        "ok": True,
                        "name": name,
                        "mode": "llm",
                        "attempt": attempt,
                        "isolated": True,
                        "validation": validation,
                        "enabled": False,
                        "note": "generated and validated in a temporary directory; no plugin was retained or registered",
                    }
                registered = self._register(name, str(category or "custom"), str(safety or "safe"))
                if not registered.get("ok"):
                    removed = forge_ops.remove_plugin(name, plugins_dir=self.plugins_dir, tests_dir=self.tests_dir)
                    self._audit(action=action, decision="config_write_failed", params=params, outcome="error", detail=str(registered.get("reason"))[:300])
                    return {
                        "allowed": True,
                        "ok": False,
                        "name": name,
                        "mode": "llm",
                        "attempt": attempt,
                        "validation": validation,
                        "config": registered,
                        "rolled_back": bool(removed.get("existed")),
                        "reason": registered.get("reason"),
                    }
                self._audit(action=action, decision="allowed", params=params, outcome="ok")
                await self._publish("forge.created", {"name": name, "mode": "llm", "attempt": attempt})
                return {
                    "allowed": True,
                    "ok": True,
                    "name": name,
                    "mode": "llm",
                    "attempt": attempt,
                    "validation": validation,
                    "config": registered,
                    "enabled": False,
                    "note": "LLM-drafted and validated; created disabled — review before forge.enable",
                }
            last_errors = list(validation.get("errors") or ["validation failed"])
            forge_ops.remove_plugin(
                name,
                plugins_dir=target_plugins_dir,
                tests_dir=target_tests_dir,
            )
            messages.append({"role": "assistant", "content": code[:2000]})
            messages.append({"role": "user", "content": f"Validation failed: {'; '.join(last_errors)}. Fix the code and return the complete corrected plugin.py in one python block."})

        self._audit(action=action, decision="validation_failed", params=params, outcome="blocked", detail="; ".join(last_errors)[:300])
        return {
            "allowed": True,
            "ok": False,
            "name": name,
            "mode": "llm",
            "attempts": self.llm_attempts,
            "errors": last_errors,
            "validation": last_validation,
            "rolled_back": True,
            "reason": "LLM draft did not pass scan+validation; nothing was registered",
        }

    async def _tool_upgrade(
        self,
        name: str = "",
        description: str = "",
        mode: str = "",
        code: Optional[str] = None,
        update_test: bool = False,
        run_tests: Optional[bool] = None,
        auto_git_commit: bool = False,
        approved: bool = False,
    ) -> dict[str, Any]:
        action = "upgrade"
        effective_run_tests = (
            (Path(self.plugins_dir).resolve() == (forge_ops.REPO_ROOT / "src" / "jarvis_one" / "plugins").resolve())
            if run_tests is None
            else bool(run_tests)
        )
        chosen_mode = str(mode or ("custom" if code is not None else "llm")).lower()
        params = {
            "name": name,
            "description": str(description or "")[:120],
            "mode": chosen_mode,
            "update_test": bool(update_test),
        }
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)

        ok_name, reason = forge_ops.validate_plugin_name(name)
        if not ok_name:
            return self._block(action, {"allowed": False, "decision": "invalid_name", "reason": reason}, params)

        plugin_py = self.plugins_dir / name / "plugin.py"
        if not plugin_py.is_file():
            self._audit(action=action, decision="not_found", params=params, outcome="error", detail=f"{name} missing")
            return {"allowed": True, "ok": False, "name": name, "reason": f"plugin {name!r} does not exist"}
        existing_code = plugin_py.read_text(encoding="utf-8")

        if chosen_mode not in {"custom", "llm"}:
            return self._block(
                action,
                {"allowed": False, "decision": "invalid_mode", "reason": "mode must be custom or llm"},
                params,
            )

        if chosen_mode == "custom":
            if not code or not str(code).strip():
                return self._block(
                    action,
                    {"allowed": False, "decision": "missing_code", "reason": "custom upgrade requires code"},
                    params,
                )
            scan = forge_ops.scan_code_safety(code)
            if not scan["ok"]:
                return self._block(
                    action,
                    {
                        "allowed": False,
                        "decision": "unsafe_code",
                        "reason": "generated code failed the safety scan",
                        "findings": scan["findings"],
                    },
                    params,
                )
            upgraded = await asyncio.to_thread(
                forge_ops.upgrade_plugin,
                name,
                plugins_dir=self.plugins_dir,
                tests_dir=self.tests_dir,
                code=code,
                description=str(description or ""),
                update_test=bool(update_test),
                run_tests=effective_run_tests,
                auto_git_commit=bool(auto_git_commit),
            )
            if not upgraded.get("ok"):
                self._audit(
                    action=action,
                    decision="validation_failed",
                    params=params,
                    outcome="error",
                    detail=str(upgraded.get("reason") or "")[:300],
                )
                return {"allowed": True, "mode": "custom", **upgraded}
            self._audit(action=action, decision="allowed", params=params, outcome="ok")
            await self._publish("forge.upgraded", {"name": name, "mode": "custom"})
            return {"allowed": True, "mode": "custom", **upgraded}

        router = getattr(self._ctx, "models", None) if self._ctx else None
        if router is None:
            self._audit(action=action, decision="unavailable", params=params, outcome="error", detail="no model router")
            return {"allowed": True, "ok": False, "available": False, "name": name, "mode": "llm", "reason": "no model router attached"}

        class_name = "".join(part.capitalize() for part in name.split("_")) + "Plugin"
        messages = [
            {
                "role": "system",
                "content": (
                    "You are upgrading an existing JARVIS ONE plugin's plugin.py. Return ONLY one ```python code block "
                    f"defining class {class_name}(JarvisPlugin) with name = {name!r} and setup(context). "
                    f"Every tool name MUST start with '{name}.'. Preserve working existing tools unless explicitly replaced. "
                    "Import ONLY from jarvis_one.platform.plugin, logging, typing, dataclasses, json, re, math, datetime, collections, pathlib, asyncio, enum, time. "
                    "NEVER import os, sys, subprocess, socket, urllib, requests, jarvis_one.platform.system_ops, or call eval/exec/open/getattr."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Upgrade plugin {name!r}.\n"
                    f"Requested changes: {description or 'improve diagnostics and keep existing tools'}\n\n"
                    f"Current plugin.py:\n```python\n{existing_code[:3500]}\n```"
                ),
            },
        ]
        last_errors: list[str] = []
        last_validation: dict[str, Any] = {}
        for attempt in range(1, self.llm_attempts + 1):
            try:
                text = await asyncio.to_thread(
                    router.chat_silent,
                    messages,
                    max_tokens=self.llm_max_tokens,
                    smart=True,
                    task_hint="coding",
                )
            except Exception as exc:  # noqa: BLE001
                reason = f"model generation failed: {exc}"
                self._audit(action=action, decision="error", params=params, outcome="error", detail=reason[:300])
                return {"allowed": True, "ok": False, "available": False, "name": name, "mode": "llm", "attempt": attempt, "reason": reason}
            candidate_code = forge_ops.extract_python_code(str(text or ""))
            if not candidate_code:
                last_errors = ["model reply contained no python code block"]
                messages.append({"role": "assistant", "content": str(text)[:2000]})
                messages.append({"role": "user", "content": "Return ONLY the complete upgraded plugin.py in one ```python code block."})
                continue
            upgraded = await asyncio.to_thread(
                forge_ops.upgrade_plugin,
                name,
                plugins_dir=self.plugins_dir,
                tests_dir=self.tests_dir,
                code=candidate_code,
                description=str(description or ""),
                update_test=bool(update_test),
                run_tests=effective_run_tests,
                require_capability=True,
                auto_git_commit=bool(auto_git_commit),
            )
            last_validation = upgraded.get("validation") or {}
            if upgraded.get("ok"):
                self._audit(action=action, decision="allowed", params={**params, "attempt": attempt}, outcome="ok")
                await self._publish("forge.upgraded", {"name": name, "mode": "llm", "attempt": attempt})
                return {"allowed": True, "mode": "llm", "attempt": attempt, **upgraded}
            last_errors = list(upgraded.get("findings") or upgraded.get("errors") or [str(upgraded.get("reason"))])
            messages.append({"role": "assistant", "content": candidate_code[:2000]})
            messages.append({"role": "user", "content": f"Upgrade failed checks: {'; '.join(last_errors)}. Fix those errors and emit the full plugin.py."})
        self._audit(action=action, decision="validation_failed", params=params, outcome="blocked", detail="; ".join(last_errors)[:300])
        return {
            "allowed": True,
            "ok": False,
            "name": name,
            "mode": "llm",
            "attempts": self.llm_attempts,
            "errors": last_errors,
            "validation": last_validation,
            "rolled_back": True,
            "reason": "; ".join(last_errors) or "llm upgrade failed validation",
        }

    async def _tool_validate(self, name: str = "", approved: bool = False) -> dict[str, Any]:
        action = "validate"
        params = {"name": name}
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)
        validation = await self._validate(str(name or ""))
        self._audit(action=action, decision="allowed", params=params, outcome="ok" if validation.get("ok") else "error", detail="; ".join(validation.get("errors") or [])[:300] or None)
        return {"allowed": True, **validation}

    async def _tool_enable(self, name: str = "", approved: bool = False) -> dict[str, Any]:
        return await self._set_enabled("enable", str(name or ""), True, approved)

    async def _tool_disable(self, name: str = "", approved: bool = False) -> dict[str, Any]:
        return await self._set_enabled("disable", str(name or ""), False, approved)

    async def _set_enabled(self, action: str, name: str, enabled: bool, approved: bool) -> dict[str, Any]:
        params = {"name": name, "enabled": enabled}
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)
        try:
            result = forge_ops.set_plugin_enabled(self.config_path, name, enabled)
        except OSError as exc:
            result = {"ok": False, "reason": f"plugin config is not writable ({self.config_path}): {exc}"}
        self._audit(action=action, decision="allowed" if result.get("ok") else "error", params=params, outcome="ok" if result.get("ok") else "error", detail=result.get("reason"))
        await self._publish(f"forge.{action}d", params)
        return {"allowed": True, **result}

    async def _tool_remove(self, name: str = "", confirm: str = "", approved: bool = False) -> dict[str, Any]:
        action = "remove"
        params = {"name": name}
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)
        if (confirm or "") != (name or ""):
            reason = "confirm must equal the plugin name"
            self._audit(action=action, decision="confirm_mismatch", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "confirm_mismatch", "reason": reason, "action": action}
        try:
            result = forge_ops.remove_plugin(
                str(name or ""),
                plugins_dir=self.plugins_dir,
                config_path=self.config_path,
                tests_dir=self.tests_dir,
            )
        except OSError as exc:
            reason = f"plugin config is not writable ({self.config_path}): {exc}"
            self._audit(action=action, decision="error", params=params, outcome="error", detail=reason[:300])
            return {"allowed": True, "ok": False, "reason": reason}
        self._audit(action=action, decision="allowed" if result.get("ok") else "error", params=params, outcome="ok" if result.get("ok") else "error", detail=result.get("reason"))
        await self._publish("forge.removed", {"name": name, "existed": result.get("existed")})
        return {"allowed": True, **result}

    async def _tool_sync_config(self, approved: bool = False) -> dict[str, Any]:
        action = "sync_config"
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, {})
        try:
            result = forge_ops.sync_plugins_config(plugins_dir=self.plugins_dir, config_path=self.config_path)
        except OSError as exc:
            reason = f"plugin config is not writable ({self.config_path}): {exc}"
            self._audit(action=action, decision="error", params={}, outcome="error", detail=reason[:300])
            return {"allowed": True, "ok": False, "reason": reason}
        self._audit(action=action, decision="allowed", params={}, outcome="ok", detail=f"added={result.get('added')}")
        await self._publish("forge.sync_config", {"added": result.get("added")})
        return {"allowed": True, **result}

    async def _tool_create_tests(self, name: str = "", approved: bool = False) -> dict[str, Any]:
        action = "create_tests"
        params = {"name": name}
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)
        import re as _re

        if not _re.match(r"^[a-z][a-z0-9_]{2,40}$", str(name or "")):
            reason = "name must be a valid plugin package name"
            self._audit(action=action, decision="invalid", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "invalid", "reason": reason, "action": action}
        if not (self.plugins_dir / str(name) / "plugin.py").exists():
            reason = f"no plugin package found: {self.plugins_dir / str(name)}"
            self._audit(action=action, decision="not_found", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "not_found", "reason": reason, "action": action}
        written = forge_ops.write_smoke_test(str(name), self.tests_dir)
        if not written.get("ok"):
            self._audit(action=action, decision="exists", params=params, outcome="blocked", detail=str(written.get("path")))
            return {"allowed": True, "ok": False, "name": name, "path": written.get("path"), "reason": "smoke test already exists; not overwritten"}
        test_path = Path(written["path"])
        returncode, tail = await asyncio.to_thread(self.pytest_runner, test_path)
        if returncode != 0:
            test_path.unlink(missing_ok=True)
            self._audit(action=action, decision="validation_failed", params=params, outcome="blocked", detail=tail[:300])
            return {"allowed": True, "ok": False, "name": name, "path": str(test_path), "rolled_back": True, "pytest_tail": tail}
        self._audit(action=action, decision="allowed", params=params, outcome="ok")
        await self._publish("forge.tests_created", {"name": name, "path": str(test_path)})
        return {"allowed": True, "ok": True, "name": name, "path": str(test_path), "pytest_tail": tail}
