"""
WhatsApp bridge plugin — inbound commands/chat and outbound sends via Baileys.

A small Node (Baileys) bridge process owns the WhatsApp session. This plugin
is the Python side of that split, hardened per
``artifacts/whatsapp-security-plan.md`` §2.1/§2.3/§2.4/§2.5 and the follow-up
alignment instructions:

* **Fail-closed gateway token (§2.4).** ``whatsapp.inbound`` refuses every
  message (explanatory reply + audit ``gateway_token_not_configured``) unless
  a gateway token is configured (``gateway_token()`` from
  ``JARVIS_GATEWAY_TOKEN`` / ``gateway.auth_token`` is non-empty). With no
  token the gateway is open to any local process, so any local process could
  forge an "allowlisted owner" bridge POST; WhatsApp control therefore stays
  disabled until a token is set.
* **Allowlist (§2.1).** Exact digits-only E.164 equality against
  ``whatsapp.allow_from`` (alias ``allowlist``); empty allowlist denies
  everyone (the self number is *not* implicitly allowlisted — it only
  exempts ``whatsapp.send`` to self from approval). ``@lid``-only identities
  with no resolvable phone number are denied. Groups are dropped unless
  ``whatsapp.allow_groups`` is explicitly true, and approvals are never
  honoured in groups. Forwarded/quoted payloads are treated as data: chat
  only for an allowlisted sender, never command dispatch or auto-confirm.
* **Approval codes (§2.3).** 8-character Crockford base32 codes
  (``secrets.choice``), 180 s TTL, single-use (atomically consumed before
  execution), stored only as SHA-256 hashes, bound to sender + chat + exact
  args hash, max 1 pending per sender (a new request replaces the old), and
  burned after 5 wrong attempts. Codes are the *only* internal source of
  ``approved=True``; an ``approved`` flag in an inbound payload is ignored.
* **Never-via-WhatsApp (§2.5).** ``/run`` refuses ``plugin_forge.*``,
  ``security_burp``/``security.call``, desktop automation act/arm/run_plan,
  clipboard, file trash/move, env/registry and autostart-set tools, and any
  tool whose ``ToolSpec.safety`` is ``dangerous``. Remaining safe/caution
  tools run only through the trial-call + approval-code flow (or directly
  when the target plugin itself does not demand approval).
* **Audit (§2.7).** ``SecurityAuditLog`` records sender last-4 +
  ``sha256(sender)[:12]``, chat/message-id hashes, text length, target tool,
  decision and ``approval_id`` — never message bodies, full numbers, codes
  or full args.
* **Chat quarantine (§2.5).** Free chat has no tool access and cannot trigger
  actions. Recall may read memory, but WhatsApp chat is *not* persisted
  verbatim into long-term memory unless ``whatsapp.persist_chat`` is
  explicitly true (default false).

Outbound ``whatsapp.send``/``whatsapp.status`` talk to the bridge control
API (``POST /send``, ``GET /status``); sends are approval-gated unless the
recipient is the configured self number.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import json
import logging
import re
import secrets
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

import httpx
import yaml

from jarvis_one.platform.auditlog import SecurityAuditLog
from jarvis_one.platform.paths import REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec
from jarvis_one.platform.redaction import redact

logger = logging.getLogger("jarvis_one.plugins.whatsapp_bridge")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "bridge_url": "http://127.0.0.1:18082",
    "bridge_token": "",
    "timeout_seconds": 2.0,
    "require_approval": True,
    "allow_from": [],
    "self_number": "",
    "allow_groups": False,
    "persist_chat": False,
    "auto_agent": False,
    "owner_full_control": False,
    "audit_log": "data/logs/whatsapp_audit.jsonl",
    "history_log": "data/logs/whatsapp_history.jsonl",
    "rate_limit_per_minute": 10,
    "pending_ttl_seconds": 180,
    "max_wrong_attempts": 5,
    "dedup_window_seconds": 600,
    "async_grace_seconds": 4.0,
}

HELP_TEXT = (
    "JARVIS (WhatsApp) commands:\n"
    "/help - show this help\n"
    "/status - gateway and bridge summary\n"
    "/schedules - list scheduled jobs\n"
    "/memory <query> - recall long-term memory about <query>\n"
    "/do <goal> - plan a work list and run safe/caution steps\n"
    "/run <tool.name> <json-args> - run a safe/caution tool, e.g. /run system.info {}\n"
    "YES <code> (or /approve <code>) - confirm a pending action within 3 minutes\n"
    "/cancel - discard your pending confirmation\n"
    "/clear - clear old conversation history for this WhatsApp chat\n"
    "Dangerous and sensitive tools cannot be run via WhatsApp; use the local console.\n"
    "Any other message is treated as a chat message (chat cannot trigger actions)."
)

# Crockford base32: digits + letters excluding I, L, O, U.
_CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CODE_LENGTH = 8
_YES_RE = re.compile(r"^(?:YES|/approve)\s+(\S+)$", re.IGNORECASE)
_RATE_WINDOW_SECONDS = 60.0

# Tools that can never be run via WhatsApp, whatever code is presented.
NEVER_TOOL_PREFIXES = (
    "plugin_forge.",
    "security_burp.",
    "automation_desktop.",
    "system.clipboard_",
    "system.registry_",
)
NEVER_TOOLS = frozenset(
    {
        "security.call",
        "automation.act",
        "automation.arm",
        "automation.run_plan",
        "system.file_trash",
        "system.file_move",
        "system.env_set",
        "system.autostart_set",
        "whatsapp.inbound",
    }
)

ALLOWED_CATEGORIES_TEXT = (
    "Allowed via WhatsApp: safe tools, and caution tools after approval-code "
    "confirmation in a 1:1 DM. Dangerous tools and sensitive tools "
    "(plugin forge, security tools, desktop automation act/arm, clipboard, "
    "file trash/move, env/registry, autostart) can never be run via "
    "WhatsApp — use the local console for those."
)


def normalize_number(value: Any) -> str:
    """Normalise an MSISDN or WhatsApp JID to digits-only E.164 form.

    ``+44 1234``, ``00441234`` and ``441234@s.whatsapp.net`` all normalise to
    ``441234``. Comparison is exact string equality on this form — no
    prefix/suffix/wildcard shortcuts.
    """
    raw = str(value or "").strip()
    if not raw:
        return ""
    raw = raw.split("@", 1)[0].strip()
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("00") and len(digits) > 2:
        digits = digits[2:]
    if digits:
        return digits
    return raw.lower()


def _parse_allow_from(value: Any) -> set[str]:
    entries: list[Any] = []
    if isinstance(value, str):
        entries = [part for part in re.split(r"[,\s]+", value.strip()) if part]
    elif isinstance(value, (list, tuple, set)):
        entries = list(value)
    return {n for n in (normalize_number(entry) for entry in entries) if n}


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _hash12(value: Any) -> str:
    text = str(value or "")
    return _sha256_hex(text)[:12] if text else ""


def _sender_last4(sender_norm: str) -> str:
    return sender_norm[-4:] if len(sender_norm) >= 4 else ""


def args_hash(tool: str, args: Mapping[str, Any]) -> str:
    """Canonical SHA-256 of ``tool + NUL + sorted-JSON(args)`` (binding hash)."""
    canonical = json.dumps(
        dict(args), sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return _sha256_hex(f"{tool}\0{canonical}")


def generate_code() -> str:
    """One 8-char Crockford-base32 approval code from ``secrets.choice``."""
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))


def normalize_code(value: Any) -> str:
    """Upper-case a presented code and strip grouping dashes/spaces."""
    return re.sub(r"[\s\-]", "", str(value or "")).upper()


def is_never_via_whatsapp(tool: str) -> bool:
    name = str(tool or "").strip().lower()
    if not name:
        return True
    if name in NEVER_TOOLS:
        return True
    return any(name.startswith(prefix) for prefix in NEVER_TOOL_PREFIXES)


def is_approval_required_result(result: Any) -> bool:
    """True when a tool result says it needs approval / is blocked-dangerous.

    Disabled/unavailable answers are *not* approval prompts: confirming them
    would just re-run a tool that stays off, so they never create a pending
    confirmation.
    """
    if not isinstance(result, Mapping):
        return False
    decision = str(result.get("decision") or "").strip().lower()
    if decision in {"disabled", "unavailable"}:
        return False
    if result.get("allowed") is True:
        return False
    if decision in {"approval_required", "requires_approval", "blocked_dangerous", "dangerous_blocked"}:
        return True
    if "approval" in decision:
        return True
    if result.get("requires_approval") is True:
        return True
    reason = str(result.get("reason") or result.get("error") or "").lower()
    if decision in {"blocked_policy", "blocked"} and (
        "dangerous" in reason or "approval" in reason or "approved=true" in reason
    ):
        return True
    if str(result.get("safety") or "").lower() == "dangerous" and result.get("allowed") is False:
        return True
    return "requires approved=true" in reason or "requires approval" in reason


def _resolve(path_value: str) -> Path:
    path = Path(path_value)
    return path if path.is_absolute() else REPO_ROOT / path


def _load_plugins_file(settings: Mapping[str, Any]) -> dict[str, Any]:
    section = settings.get("plugins") or {}
    if not isinstance(section, Mapping) or not section.get("config"):
        return {}
    location = _resolve(str(section["config"]))
    if not location.exists():
        return {}
    try:
        payload = yaml.safe_load(location.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read %s: %s", location, exc)
        return {}
    plugins = payload.get("plugins") if isinstance(payload, Mapping) else None
    if not isinstance(plugins, Mapping):
        return {}
    for key in ("whatsapp_bridge", "whatsapp"):
        entry = plugins.get(key)
        if isinstance(entry, Mapping):
            return dict(entry)
    return {}


def _first_present(cfg: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if cfg.get(key) is not None:
            return cfg.get(key)
    return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _expiry_to_dt(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            parsed = datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _summarise_result(tool: str, result: Any) -> str:
    """Short, honest one-message summary of a tool result for WhatsApp."""
    if isinstance(result, str):
        return f"{tool}: {result.strip()[:800]}" if result.strip() else f"{tool}: (empty result)"
    if isinstance(result, Mapping):
        for key in ("reply", "content", "text"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:1000]
        reason = result.get("reason") or result.get("error")
        try:
            body = json.dumps(redact(dict(result)), ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            body = str(redact(result))
        if result.get("allowed") is False and reason:
            return f"{tool} blocked: {reason}".strip()[:1000]
        return f"{tool}: {body[:800]}"
    return f"{tool}: {str(redact(result))[:800]}"


def _chat_key(chat_id: Any) -> str:
    """Canonical chat binding key: digits for DM JIDs, lower-cased otherwise."""
    raw = str(chat_id or "").strip()
    if not raw:
        return ""
    if "@s.whatsapp.net" in raw.lower():
        return normalize_number(raw)
    return raw.lower()


def _is_group_chat(chat_id: Any, sender_raw: Any = "", extra: Any = None) -> bool:
    if isinstance(extra, Mapping):
        for key in ("is_group", "isGroup", "group"):
            value = extra.get(key)
            if value is True or (isinstance(value, str) and value.strip().lower() in {"true", "1", "yes"}):
                return True
    for value in (chat_id, sender_raw):
        text = str(value or "").strip().lower()
        if text.endswith("@g.us") or text.endswith("@broadcast") or text == "status@broadcast":
            return True
    return False


class WhatsAppBridgePlugin(JarvisPlugin):
    name = "whatsapp_bridge"
    version = "1.0.0"
    capabilities = ("whatsapp", "messaging", "bridge")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self.enabled = False
        self.bridge_url = str(DEFAULTS["bridge_url"])
        self.bridge_token = ""
        self.timeout_seconds = float(DEFAULTS["timeout_seconds"])
        self.require_approval = True
        self.require_delete_approval = True
        self.allow_from: set[str] = set()
        self.self_number = ""
        self.allow_groups = False
        self.persist_chat = False
        self.auto_agent = False
        self.owner_full_control = False
        self.rate_limit_per_minute = 10
        self.pending_ttl_seconds = 180
        self.max_wrong_attempts = 5
        self.dedup_window_seconds = 600
        self.async_grace_seconds = float(DEFAULTS["async_grace_seconds"])
        self._seen_messages: dict[str, float] = {}
        self._inflight: dict[tuple[str, str], dict[str, Any]] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._live_feed: deque[dict[str, Any]] = deque(maxlen=100)
        self._chat_history: dict[str, deque[tuple[str, str]]] = {}
        self.audit: Optional[SecurityAuditLog] = None
        self.history_log: Optional[Path] = None
        # Pending approvals hold only SHA-256(code) — never the plaintext.
        # code_hash -> pending dict; sender_norm -> same pending dict.
        self._pending_by_hash: dict[str, dict[str, Any]] = {}
        self._pending_by_sender: dict[str, dict[str, Any]] = {}
        # normalised sender -> deque of monotonic timestamps (last minute)
        self._rate_windows: dict[str, deque[float]] = {}
        # Injectable httpx transport for tests (MockTransport).
        self.transport: Any = None
        # D12 durable transactional outbox (injectable for tests; lazy-initialized on send).
        self.outbox: Any = None
        self.outbox_path: Optional[Path] = None
        self._last_error: Optional[str] = None

    # ── lifecycle ──────────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}

        cfg: dict[str, Any] = dict(DEFAULTS)
        cfg.update(_load_plugins_file(settings))
        # Accept both whatsapp_bridge.* and whatsapp.* sections (and the
        # allow_from / allowlist spellings); whatsapp.* wins when both exist.
        for section_name in ("whatsapp_bridge", "whatsapp"):
            section = settings.get(section_name)
            if isinstance(section, Mapping):
                cfg.update(dict(section))

        self.enabled = bool(cfg.get("enabled", False))
        self.bridge_url = str(cfg.get("bridge_url") or DEFAULTS["bridge_url"]).rstrip("/")
        self.bridge_token = str(cfg.get("bridge_token") or cfg.get("token") or "")
        timeout_value = _first_present(
            cfg, "timeout_seconds", "request_timeout", "timeout", "connect_timeout"
        )
        try:
            self.timeout_seconds = float(timeout_value or DEFAULTS["timeout_seconds"])
        except (TypeError, ValueError):
            self.timeout_seconds = float(DEFAULTS["timeout_seconds"])
        self.timeout_seconds = max(0.1, min(self.timeout_seconds, 30.0))
        self.require_approval = bool(cfg.get("require_approval", True))
        self.require_delete_approval = bool(cfg.get("require_delete_approval", True))
        self.allow_from = _parse_allow_from(cfg.get("allow_from")) | _parse_allow_from(
            cfg.get("allowlist")
        )
        self.self_number = normalize_number(cfg.get("self_number"))
        self.allow_groups = bool(cfg.get("allow_groups", False))
        self.persist_chat = bool(
            _first_present(cfg, "persist_chat", "persist_whatsapp_chat") or False
        )
        self.auto_agent = bool(
            _first_present(cfg, "auto_agent", "agent_mode") or False
        )
        self.owner_full_control = bool(
            _first_present(cfg, "owner_full_control", "full_agent_control") or False
        )
        sys_cfg = settings.get("system_os") if isinstance(settings, Mapping) else None
        self.full_pc_access = bool(
            _first_present(cfg, "full_pc_access")
            or (isinstance(sys_cfg, Mapping) and sys_cfg.get("full_pc_access"))
            or False
        )
        rate_value = _first_present(cfg, "rate_limit_per_minute", "max_inbound_per_minute", "rate_limit")
        try:
            self.rate_limit_per_minute = int(rate_value or 10)
        except (TypeError, ValueError):
            self.rate_limit_per_minute = 10
        self.rate_limit_per_minute = max(1, min(self.rate_limit_per_minute, 1000))
        ttl_value = _first_present(cfg, "pending_ttl_seconds", "confirmation_ttl_seconds", "pending_ttl")
        try:
            self.pending_ttl_seconds = int(ttl_value or 180)
        except (TypeError, ValueError):
            self.pending_ttl_seconds = 180
        self.pending_ttl_seconds = max(1, min(self.pending_ttl_seconds, 300))
        wrong_value = _first_present(cfg, "max_wrong_attempts", "wrong_attempt_limit")
        try:
            self.max_wrong_attempts = int(wrong_value or 5)
        except (TypeError, ValueError):
            self.max_wrong_attempts = 5
        self.max_wrong_attempts = max(1, min(self.max_wrong_attempts, 20))
        dedup_value = _first_present(cfg, "dedup_window_seconds", "dedup_window")
        try:
            self.dedup_window_seconds = int(dedup_value or 600)
        except (TypeError, ValueError):
            self.dedup_window_seconds = 600
        self.dedup_window_seconds = max(0, min(self.dedup_window_seconds, 3600))
        grace_value = _first_present(
            cfg, "async_grace_seconds", "grace_seconds", "worklist_grace_seconds"
        )
        try:
            self.async_grace_seconds = float(
                DEFAULTS["async_grace_seconds"] if grace_value is None else grace_value
            )
        except (TypeError, ValueError):
            self.async_grace_seconds = float(DEFAULTS["async_grace_seconds"])
        self.async_grace_seconds = max(0.0, min(self.async_grace_seconds, 60.0))
        self.audit = SecurityAuditLog(_resolve(str(cfg.get("audit_log", DEFAULTS["audit_log"]))))
        self.history_log = _resolve(str(cfg.get("history_log", DEFAULTS["history_log"])))
        self._cancel_background_tasks()
        self._inflight.clear()
        self._live_feed.clear()
        self._chat_history.clear()
        if self.persist_chat:
            self._load_persisted_history()
        logger.info(
            "WhatsApp bridge ready: enabled=%s bridge=%s allow_from=%d self_number=%s "
            "gateway_token=%s allow_groups=%s persist_chat=%s",
            self.enabled,
            self.bridge_url,
            len(self.allow_from),
            "set" if self.self_number else "unset",
            "set" if self._gateway_token_configured() else "UNSET (inbound refused)",
            self.allow_groups,
            self.persist_chat,
        )

    def _cancel_background_tasks(self) -> None:
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
        self._background_tasks.clear()

    async def teardown(self) -> None:
        self._cancel_background_tasks()
        self._pending_by_hash.clear()
        self._pending_by_sender.clear()
        self._rate_windows.clear()
        self._seen_messages.clear()
        self._inflight.clear()
        self._live_feed.clear()
        self._chat_history.clear()
        self._ctx = None

    def pending_activity(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self._inflight.values()]

    def recent_activity(self, limit: int = 20) -> list[dict[str, Any]]:
        """In-memory recent allowlisted WhatsApp exchanges (never persisted to disk)."""
        return list(reversed(self._live_feed))[: max(1, int(limit or 20))]

    def clear_chat_history(self, session_id: Optional[str] = None) -> dict[str, Any]:
        """Clear WhatsApp chat history in RAM, disk history log, and memory tier."""
        cleared_feed = 0
        if session_id:
            before = len(self._live_feed)
            kept = [item for item in self._live_feed if item.get("session_id") != session_id]
            self._live_feed.clear()
            self._live_feed.extend(kept)
            cleared_feed = before - len(self._live_feed)
            self._chat_history.pop(session_id, None)
        else:
            cleared_feed = len(self._live_feed)
            self._live_feed.clear()
            self._chat_history.clear()

        if self.history_log is not None and self.history_log.is_file():
            try:
                if session_id:
                    kept_lines: list[str] = []
                    for line in self.history_log.read_text(encoding="utf-8", errors="ignore").splitlines():
                        if not line.strip():
                            continue
                        try:
                            rec = json.loads(line)
                            if isinstance(rec, Mapping) and rec.get("session_id") == session_id:
                                continue
                        except Exception:  # noqa: BLE001
                            pass
                        kept_lines.append(line)
                    self.history_log.write_text(("\n".join(kept_lines) + "\n") if kept_lines else "", encoding="utf-8")
                else:
                    self.history_log.write_text("", encoding="utf-8")
            except OSError as exc:
                logger.debug("clear_chat_history file update failed: %s", exc)

        mem = getattr(self._ctx, "memory", None) if self._ctx else None
        mem_res = {}
        if mem is not None and hasattr(mem, "clear_session"):
            try:
                mem_res = mem.clear_session(
                    session_id=session_id,
                    session_prefix=None if session_id else "whatsapp:",
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("clear_chat_history memory clear failed: %s", exc)
        return {"ok": True, "cleared_feed": cleared_feed, "memory": mem_res}

    # ── tools ──────────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="whatsapp.status",
                description=(
                    "Report WhatsApp bridge configuration and reachability "
                    "(GET bridge /status with a short timeout)."
                ),
                handler=self._tool_status,
                parameters={
                    "type": "object",
                    "properties": {"probe": {"type": "boolean"}},
                    "required": [],
                },
                safety="safe",
                category="whatsapp",
            ),
            ToolSpec(
                name="whatsapp.send",
                description=(
                    "Send a WhatsApp text message or file attachment via the bridge (POST /send). "
                    "Pass text for a message, or path (e.g. Desktop/a.txt) to attach a file (with optional text caption). "
                    "Approval-gated unless the recipient is the self number."
                ),
                handler=self._tool_send,
                parameters={
                    "type": "object",
                    "properties": {
                        "to": {"type": "string"},
                        "text": {"type": "string"},
                        "path": {"type": "string"},
                        "approved": {"type": "boolean"},
                    },
                    "required": ["to"],
                },
                safety="caution",
                category="whatsapp",
            ),
            ToolSpec(
                name="whatsapp.inbound",
                description=(
                    "Handle one inbound WhatsApp message: fail-closed gateway "
                    "token check, exact allowlist, group/forwarded gates, "
                    "/help /status /schedules /memory /run commands, hashed "
                    "approval-code confirmation, else chat. An approved flag "
                    "in the payload is ignored."
                ),
                handler=self._tool_inbound,
                parameters={
                    "type": "object",
                    "properties": {
                        "sender": {"type": "string"},
                        "text": {"type": "string"},
                        "chat_id": {"type": "string"},
                        "message_id": {"type": "string"},
                        "forwarded": {"type": "boolean"},
                        "quoted": {"type": "boolean"},
                    },
                    "required": ["sender", "text"],
                },
                safety="caution",
                category="whatsapp",
            ),
        ]

    # ── gateway token (fail-closed) ────────────────────────────────────────

    def _gateway_token_value(self) -> str:
        try:
            from jarvis_one.gateway.state import gateway_token  # noqa: PLC0415

            return str(gateway_token() or "")
        except Exception:  # noqa: BLE001 - fail closed on any doubt
            return ""

    def _gateway_token_configured(self) -> bool:
        return bool(self._gateway_token_value().strip())

    # ── audit / events ─────────────────────────────────────────────────────

    def _audit(
        self,
        *,
        decision: str,
        sender_norm: str = "",
        chat_id: str = "",
        message_id: str = "",
        text_length: int = 0,
        is_group: bool = False,
        forwarded: bool = False,
        outcome: str = "ok",
        detail: Optional[str] = None,
        extra: Optional[dict[str, Any]] = None,
    ) -> None:
        """Audit one inbound decision — derived fields only, never bodies."""
        if self.audit is None:
            return
        arguments: dict[str, Any] = {
            "sender_last4": _sender_last4(sender_norm),
            "sender_sha256_12": _hash12(sender_norm),
            "chat_kind": "group" if is_group else "dm",
            "chat_sha256_12": _hash12(str(chat_id or "").strip().lower()),
            "message_id_sha256_12": _hash12(str(message_id or "")),
            "text_length": int(text_length),
            "forwarded": bool(forwarded),
        }
        if extra:
            for key, value in extra.items():
                if key not in arguments:
                    arguments[key] = value
        try:
            self.audit.write(
                source=self.name,
                tool="whatsapp.inbound",
                decision=decision,
                arguments=arguments,
                outcome=outcome,
                detail=detail,
            )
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

    # ── helpers ────────────────────────────────────────────────────────────

    def _is_allowlisted(self, sender_norm: str) -> bool:
        # Exact equality only; an empty allowlist denies everyone (the self
        # number is not implicitly allowlisted).
        return bool(sender_norm) and sender_norm in self.allow_from

    def _check_rate_limit(self, sender_norm: str) -> bool:
        key = sender_norm or "unknown"
        now = time.monotonic()
        window = self._rate_windows.setdefault(key, deque())
        while window and window[0] <= now - _RATE_WINDOW_SECONDS:
            window.popleft()
        if len(window) >= self.rate_limit_per_minute:
            return False
        window.append(now)
        return True

    def _session_id(self, sender_norm: str, chat_id: str) -> str:
        fingerprint = _hash12(sender_norm) or _hash12(str(chat_id or "").lower()) or "unknown"
        return f"whatsapp:{fingerprint}"

    async def _recall_lines(self, query: str, session_id: str, top_k: int = 3) -> list[str]:
        memory = getattr(self._ctx, "memory", None) if self._ctx else None
        if memory is None:
            return []
        recall = getattr(memory, "recall", None)
        if not callable(recall):
            return []
        try:
            try:
                result = await _maybe_await(recall(session_id, query, top_k=top_k))
            except TypeError:
                result = await _maybe_await(recall(session_id, query))
        except Exception as exc:  # noqa: BLE001
            logger.debug("whatsapp memory recall failed: %s", exc)
            return []
        lines: list[str] = []
        for item in result or []:
            if isinstance(item, Mapping):
                text = str(item.get("summary") or item.get("content") or "").strip()
            elif isinstance(item, str):
                text = item.strip()
            else:
                text = str(getattr(item, "summary", "") or getattr(item, "content", "") or "").strip()
            if text:
                lines.append(text[:500])
        return lines[:top_k]

    def _load_persisted_history(self) -> None:
        """Restore persisted WhatsApp exchanges into RAM feed and short-term history."""
        if self.history_log is None or not self.history_log.is_file():
            return
        try:
            lines = self.history_log.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return
        for raw in lines[-60:]:
            if not raw.strip():
                continue
            try:
                entry = json.loads(raw)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(entry, dict):
                continue
            self._live_feed.append(entry)
            sid = str(entry.get("session_id") or "")
            msg = str(entry.get("message") or "").strip()
            rep = str(entry.get("reply") or "").strip()
            if sid and msg and rep:
                if (
                    rep.startswith("Confirm action (")
                    or (rep.startswith("Done ") and "Confirm action (" in rep)
                    or rep.startswith("[pending ")
                    or rep.startswith("Please confirm using the 8-character")
                ):
                    continue
                self._record_chat_turn(sid, msg, rep)

    def _append_persisted_history(self, entry: dict[str, Any]) -> None:
        if not self.persist_chat or self.history_log is None:
            return
        try:
            self.history_log.parent.mkdir(parents=True, exist_ok=True)
            with self.history_log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:  # noqa: BLE001
            logger.debug("whatsapp history write failed: %s", exc)

    async def _maybe_persist_chat(
        self, text: str, reply: str, sender_norm: str, chat_id: str
    ) -> None:
        """Persist a chat turn only when whatsapp.persist_chat is explicit."""
        if not self.persist_chat:
            return
        memory = getattr(self._ctx, "memory", None) if self._ctx else None
        remember = getattr(memory, "remember", None) if memory is not None else None
        if not callable(remember):
            return
        session_id = self._session_id(sender_norm, chat_id)
        try:
            try:
                result = remember(
                    session_id=session_id,
                    user_input=text,
                    assistant_response=reply,
                    metadata={"source": "whatsapp"},
                )
            except TypeError:
                result = remember(session_id, text, reply)
            await _maybe_await(result)
        except Exception as exc:  # noqa: BLE001
            logger.debug("whatsapp chat persist failed: %s", exc)

    def _http_client(self, *, timeout: Optional[float] = None) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {"timeout": httpx.Timeout(timeout or self.timeout_seconds)}
        if self.transport is not None:
            kwargs["transport"] = self.transport
        return httpx.AsyncClient(**kwargs)

    def _bridge_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.bridge_token:
            headers["Authorization"] = f"Bearer {self.bridge_token}"
        return headers

    async def _call_tool_runner(self, tool: str, **kwargs: Any) -> Any:
        runner = getattr(self._ctx, "tool_runner", None) if self._ctx else None
        if runner is None:
            raise LookupError("tool runner is not attached to the plugin context")
        return await _maybe_await(runner(tool, **kwargs))

    async def _resolve_tool(self, tool_name: str) -> Any:
        resolver = getattr(self._ctx, "tool_resolver", None) if self._ctx else None
        if resolver is None:
            return None
        return await _maybe_await(resolver(tool_name))

    async def _resolve_safety(self, tool_name: str) -> Optional[str]:
        try:
            spec = await self._resolve_tool(tool_name)
        except Exception:  # noqa: BLE001
            return None
        if spec is None:
            return None
        return getattr(spec, "safety", None)

    # ── pending approvals ──────────────────────────────────────────────────

    def _remove_pending(self, pending: Mapping[str, Any]) -> None:
        code_hash = str(pending.get("code_hash") or "")
        if code_hash:
            self._pending_by_hash.pop(code_hash, None)
        sender_norm = str(pending.get("sender") or "")
        current = self._pending_by_sender.get(sender_norm)
        if current is pending:
            self._pending_by_sender.pop(sender_norm, None)

    def _purge_expired_pending(self, *, now: Optional[datetime] = None) -> None:
        current = now or _now()
        for pending in list(self._pending_by_hash.values()):
            if (_expiry_to_dt(pending.get("expires_at")) or current) <= current:
                self._remove_pending(pending)

    def _store_pending(
        self,
        *,
        tool: str,
        args: dict[str, Any],
        sender_norm: str,
        chat_id: str,
        message_id: str,
        worklist_run_id: Optional[str] = None,
        simple_confirm: bool = False,
    ) -> tuple[str, str, str]:
        """Mint a code, store only its hash; returns (code, approval_id, args_hash)."""
        self._purge_expired_pending()
        # Max 1 pending per sender: a new request replaces (burns) the old.
        replaced = self._pending_by_sender.get(sender_norm)
        if replaced is not None:
            self._remove_pending(replaced)
        code = generate_code()
        code_hash = _sha256_hex(normalize_code(code))
        approval_id = uuid.uuid4().hex
        computed_hash = args_hash(tool, args)
        pending: dict[str, Any] = {
            "approval_id": approval_id,
            "code_hash": code_hash,
            "tool": tool,
            "args": dict(args),
            "args_hash": computed_hash,
            "sender": sender_norm,
            "from": sender_norm,
            "chat_id": str(chat_id or ""),
            "chat_key": _chat_key(chat_id),
            "message_id": str(message_id or ""),
            "expires_at": _now() + timedelta(seconds=self.pending_ttl_seconds),
            "attempts": 0,
            "worklist_run_id": worklist_run_id,
            "simple_confirm": bool(simple_confirm),
        }
        self._pending_by_hash[code_hash] = pending
        self._pending_by_sender[sender_norm] = pending
        return code, approval_id, computed_hash

    def _register_wrong_attempt(self, pending: dict[str, Any]) -> bool:
        """Increment the burn counter; True when the pending was burned."""
        pending["attempts"] = int(pending.get("attempts") or 0) + 1
        if pending["attempts"] >= self.max_wrong_attempts:
            self._remove_pending(pending)
            return True
        return False

    async def _update_watchdog(self, *, reachable: bool, error: Optional[str]) -> None:
        """Emit deduplicated bridge health events when an enabled bridge stays down >60s."""
        if not self.enabled:
            return
        now_m = time.monotonic()
        if reachable:
            was_degraded = getattr(self, "_bridge_degraded_emitted", False)
            self._unhealthy_since = None
            self._bridge_degraded_emitted = False
            if was_degraded and self._ctx is not None and getattr(self._ctx, "events", None) is not None:
                try:
                    await self._ctx.events.publish(
                        "whatsapp.bridge_recovered",
                        {"bridge_url": self.bridge_url},
                        source="whatsapp_bridge",
                    )
                except Exception:  # noqa: BLE001
                    pass
            return
        if getattr(self, "_unhealthy_since", None) is None:
            self._unhealthy_since = now_m
            return
        down_s = now_m - float(self._unhealthy_since)
        if down_s >= 60.0 and not getattr(self, "_bridge_degraded_emitted", False):
            self._bridge_degraded_emitted = True
            if self._ctx is not None and getattr(self._ctx, "events", None) is not None:
                try:
                    await self._ctx.events.publish(
                        "whatsapp.bridge_degraded",
                        {"bridge_url": self.bridge_url, "down_seconds": round(down_s, 1), "error": error},
                        source="whatsapp_bridge",
                    )
                except Exception:  # noqa: BLE001
                    pass

    # ── whatsapp.status ────────────────────────────────────────────────────

    async def _tool_status(self, probe: bool = True, **kwargs: Any) -> dict[str, Any]:
        if "probe" in kwargs:
            probe = bool(kwargs["probe"])
        self._purge_expired_pending()
        status: dict[str, Any] = {
            "enabled": self.enabled,
            "gateway_token_configured": self._gateway_token_configured(),
            "bridge_url": self.bridge_url,
            "require_approval": self.require_approval,
            "allow_from_count": len(self.allow_from),
            "self_number_configured": bool(self.self_number),
            "allow_groups": self.allow_groups,
            "persist_chat": self.persist_chat,
            "rate_limit_per_minute": self.rate_limit_per_minute,
            "pending_ttl_seconds": self.pending_ttl_seconds,
            "pending_confirmations": len(self._pending_by_hash),
            "audit_log": None if self.audit is None else str(self.audit.path),
            "reachable": False,
            "connected": False,
            "available": False,
            "probe_attempted": False,
            "last_error": self._last_error,
        }
        if not probe:
            return status
        status["probe_attempted"] = True
        try:
            async with self._http_client() as client:
                response = await client.get(
                    f"{self.bridge_url}/status", headers=self._bridge_headers()
                )
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc) or type(exc).__name__
            status["last_error"] = self._last_error
            status["error"] = self._last_error
            await self._update_watchdog(reachable=False, error=self._last_error)
            return status
        self._last_error = None
        body: Any
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            body = (response.text or "")[:500]
        reachable = 200 <= response.status_code < 300
        bridge = body if isinstance(body, dict) else {}
        connected = reachable and (
            bridge.get("connected") is True
            or ("connected" not in bridge and bridge.get("status") == "connected")
        )
        ready = connected and not any(bridge.get(key) for key in (
            "disabled", "gateway_auth_failed", "circuit_open",
        ))
        await self._update_watchdog(
            reachable=ready, error=None if ready else ("bridge not ready" if reachable else f"HTTP {response.status_code}"),
        )
        status.update(
            {
                "reachable": reachable,
                "available": ready,
                "connected": connected,
                "status_code": response.status_code,
                "bridge": redact(body),
                "last_error": None,
            }
        )
        if not reachable:
            status["error"] = f"bridge /status returned HTTP {response.status_code}"
        return status

    # ── whatsapp.send ──────────────────────────────────────────────────────

    def _expand_recipient_digits(self, raw: str) -> tuple[str, str]:
        """Return (send_to, normalized_digits), applying self_number country prefix for 10-digit numbers."""
        cleaned = str(raw or "").strip()
        norm = normalize_number(cleaned)
        if norm and len(norm) == 10 and self.self_number and len(self.self_number) > 10:
            prefix = self.self_number[: len(self.self_number) - 10]
            if prefix.isdigit():
                full = prefix + norm
                return full, full
        return cleaned, norm

    async def send_text(
        self,
        to: str,
        text: str,
        *,
        approved: bool = True,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Send a WhatsApp text message via the authenticated bridge /send endpoint."""
        return await self._tool_send(to=to, text=text, approved=approved, **kwargs)

    async def _tool_send(
        self, to: str = "", text: str = "", path: str = "", approved: bool = False, **kwargs: Any
    ) -> dict[str, Any]:
        file_path = str(path or kwargs.get("file_path") or "").strip()
        if file_path:
            return await self._tool_send_file(
                to=to,
                path=file_path,
                caption=text or str(kwargs.get("caption") or ""),
                approved=approved,
                **kwargs,
            )
        to_raw, to_norm = self._expand_recipient_digits(
            str(to or kwargs.get("recipient") or kwargs.get("to_number") or "")
        )
        message = str(text or "").strip()

        def _send_audit(decision: str, outcome: str, detail: Optional[str] = None) -> None:
            if self.audit is None:
                return
            try:
                self.audit.write(
                    source=self.name,
                    tool="whatsapp.send",
                    decision=decision,
                    arguments={
                        "to_last4": _sender_last4(to_norm),
                        "to_sha256_12": _hash12(to_norm),
                        "text_length": len(message),
                    },
                    outcome=outcome,
                    detail=detail,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("audit write failed: %s", exc)

        base: dict[str, Any] = {"to": to_raw}
        if not to_raw or not message:
            reason = "to and text must not be empty"
            _send_audit("invalid", "blocked", reason)
            return {**base, "allowed": False, "decision": "invalid", "reason": reason}
        if not self.enabled:
            reason = "plugin disabled; set enabled: true in whatsapp_bridge/whatsapp config"
            _send_audit("disabled", "blocked", reason)
            return {**base, "allowed": False, "decision": "disabled", "reason": reason}
        is_self = bool(self.self_number) and to_norm == self.self_number
        if self.require_approval and not approved and not is_self:
            reason = "whatsapp.send requires approved=true (sending to the self number is exempt)"
            _send_audit("approval_required", "blocked", reason)
            return {**base, "allowed": False, "decision": "approval_required", "reason": reason}
        # D12 durable transactional outbox: persist intent BEFORE hitting the bridge.
        from jarvis_one.platform.dynamic.outbox import DurableOutbox, OutboxState

        if self.outbox is None:
            if self.outbox_path is not None:
                outbox_file = self.outbox_path
            elif self.history_log is not None:
                outbox_file = Path(self.history_log).parent / "whatsapp_outbox.sqlite"
            else:
                outbox_file = _resolve("data/logs/whatsapp_outbox.sqlite")
            self.outbox = DurableOutbox(outbox_file)
        outbox = self.outbox
        outbox.reconcile_expired_leases()
        explicit_key = str(kwargs.get("idempotency_key") or "").strip()
        run_id = str(kwargs.get("run_id") or "").strip()
        step_id = kwargs.get("step_id", 1)
        # Only deduplicate across calls when the caller supplied a stable run_id or idempotency_key.
        # Distinct standalone direct sends get their own unique run_id so repeating "hi" later still sends,
        # while still writing a durable outbox intent/receipt row for every send.
        effective_run_id = run_id or (explicit_key and "explicit") or f"direct-{uuid.uuid4().hex[:12]}"
        record, created = outbox.enqueue(
            run_id=effective_run_id,
            step_id=step_id,
            channel="whatsapp",
            recipient=to_norm or to_raw,
            payload={"to": to_raw, "text": message},
            idempotency_key=explicit_key,
        )
        outbox_meta: dict[str, Any] = {
            "outbox_id": record.outbox_id,
            "idempotency_key": record.idempotency_key,
            "delivery_state": record.state.value,
        }
        if not created:
            if record.state in {OutboxState.ACCEPTED, OutboxState.DELIVERED}:
                return {
                    **base,
                    **outbox_meta,
                    "allowed": True,
                    "available": True,
                    "decision": "sent",
                    "deduplicated": True,
                    "provider_ref": record.provider_ref,
                }
            if record.state is OutboxState.UNKNOWN:
                return {
                    **base,
                    **outbox_meta,
                    "allowed": False,
                    "available": False,
                    "decision": "reconcile_required",
                    "deduplicated": True,
                    "error": "previous send outcome is unknown; reconcile before resending",
                }
            if record.state is OutboxState.SENDING:
                return {
                    **base,
                    **outbox_meta,
                    "allowed": False,
                    "available": True,
                    "decision": "in_flight",
                    "deduplicated": True,
                }
        leased = outbox.claim_by_id(
            record.outbox_id,
            worker_id=f"wa-{self.name}",
            lease_seconds=max(10.0, float(self.timeout_seconds) * 3.0),
        )
        if leased is None:
            return {
                **base,
                **outbox_meta,
                "allowed": False,
                "available": False,
                "decision": "reconcile_required",
                "error": "outbox row could not be leased",
            }
        try:
            async with self._http_client() as client:
                response = await client.post(
                    f"{self.bridge_url}/send",
                    json={"to": to_raw, "text": message},
                    headers={
                        **self._bridge_headers(),
                        "Idempotency-Key": record.idempotency_key,
                    },
                )
        except httpx.TimeoutException as exc:
            reason = str(exc) or type(exc).__name__
            self._last_error = reason
            updated = outbox.mark_send_outcome_unknown(record.outbox_id, error=reason)
            _send_audit("unavailable", "error", reason)
            return {
                **base,
                "outbox_id": record.outbox_id,
                "idempotency_key": record.idempotency_key,
                "delivery_state": updated.state.value if updated else OutboxState.UNKNOWN.value,
                "allowed": False,
                "available": False,
                "decision": "unavailable",
                "reconcile_required": True,
                "error": reason,
            }
        except Exception as exc:  # noqa: BLE001
            reason = str(exc) or type(exc).__name__
            self._last_error = reason
            updated = outbox.mark_pre_send_failure(record.outbox_id, error=reason, retryable=True)
            _send_audit("unavailable", "error", reason)
            return {
                **base,
                "outbox_id": record.outbox_id,
                "idempotency_key": record.idempotency_key,
                "delivery_state": updated.state.value if updated else OutboxState.QUEUED.value,
                "allowed": False,
                "available": False,
                "decision": "unavailable",
                "error": reason,
            }
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            body = (response.text or "")[:500]
        if 200 <= response.status_code < 300:
            provider_ref = ""
            if isinstance(body, Mapping):
                provider_ref = str(body.get("id") or body.get("message_id") or body.get("key") or "")
            updated = outbox.mark_accepted(record.outbox_id, provider_ref=provider_ref)
            _send_audit("sent", "ok")
            await self._publish(
                "whatsapp.sent",
                {"to_sha256_12": _hash12(to_norm), "chars": len(message)},
            )
            return {
                **base,
                "outbox_id": record.outbox_id,
                "idempotency_key": record.idempotency_key,
                "delivery_state": updated.state.value if updated else OutboxState.ACCEPTED.value,
                "provider_ref": provider_ref,
                "allowed": True,
                "available": True,
                "decision": "sent",
                "status_code": response.status_code,
                "bridge": redact(body),
            }
        reason = f"bridge /send returned HTTP {response.status_code}"
        if response.status_code >= 500:
            updated = outbox.mark_send_outcome_unknown(record.outbox_id, error=reason)
        else:
            updated = outbox.record_receipt(record.outbox_id, delivered=False, error=reason)
        _send_audit("bridge_error", "error", reason)
        return {
            **base,
            "outbox_id": record.outbox_id,
            "idempotency_key": record.idempotency_key,
            "delivery_state": updated.state.value if updated else OutboxState.FAILED.value,
            "allowed": False,
            "available": False,
            "decision": "bridge_error",
            "status_code": response.status_code,
            "error": reason,
            "bridge": redact(body),
        }

    # ── whatsapp.send_file ─────────────────────────────────────────────────

    async def _tool_send_file(
        self,
        to: str = "",
        path: str = "",
        caption: str = "",
        approved: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        import base64 as _b64
        import mimetypes as _mimetypes
        from jarvis_one.platform import system_ops as _sysops

        to_raw, to_norm = self._expand_recipient_digits(
            str(to or kwargs.get("recipient") or kwargs.get("to_number") or "")
        )
        raw_path = str(path or "").strip()
        cap = str(caption or kwargs.get("text") or "").strip()

        def _file_audit(decision: str, outcome: str, detail: Optional[str] = None, byte_len: int = 0) -> None:
            if self.audit is None:
                return
            try:
                self.audit.write(
                    source=self.name,
                    tool="whatsapp.send_file",
                    decision=decision,
                    arguments={
                        "to_last4": _sender_last4(to_norm),
                        "to_sha256_12": _hash12(to_norm),
                        "file_sha256_12": _hash12(raw_path),
                        "bytes": byte_len,
                    },
                    outcome=outcome,
                    detail=detail,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("audit write failed: %s", exc)

        base: dict[str, Any] = {"to": to_raw, "path": raw_path}
        if not to_raw or not raw_path:
            reason = "to and path must not be empty"
            _file_audit("invalid", "blocked", reason)
            return {**base, "allowed": False, "decision": "invalid", "reason": reason}
        if not self.enabled:
            reason = "plugin disabled; set enabled: true in whatsapp_bridge/whatsapp config"
            _file_audit("disabled", "blocked", reason)
            return {**base, "allowed": False, "decision": "disabled", "reason": reason}
        is_self = bool(self.self_number) and to_norm == self.self_number
        if self.require_approval and not approved and not is_self:
            reason = "whatsapp.send_file requires approved=true (sending to the self number is exempt)"
            _file_audit("approval_required", "blocked", reason)
            return {**base, "allowed": False, "decision": "approval_required", "reason": reason}

        resolved = _sysops._resolve_readable_file(
            raw_path,
            **({"full_pc_access": True} if getattr(self, "full_pc_access", False) else {}),
        )
        if resolved is None:
            reason = f"file not found or outside repo/home roots: {raw_path}"
            _file_audit("invalid", "blocked", reason)
            return {**base, "allowed": False, "decision": "not_found", "reason": reason}
        if _sysops._is_sensitive_path(resolved):
            reason = f"refusing to send sensitive path: {resolved.name}"
            _file_audit("blocked_policy", "blocked", reason)
            return {**base, "allowed": False, "decision": "blocked_policy", "reason": reason}
        try:
            raw_bytes = resolved.read_bytes()
        except OSError as exc:
            reason = str(exc)
            _file_audit("io_error", "error", reason)
            return {**base, "allowed": False, "decision": "error", "error": reason}
        if len(raw_bytes) > 10 * 1024 * 1024:
            reason = "file exceeds 10 MiB limit for WhatsApp attachment"
            _file_audit("invalid", "blocked", reason, len(raw_bytes))
            return {**base, "allowed": False, "decision": "too_large", "reason": reason}

        mime = _mimetypes.guess_type(str(resolved))[0] or "application/octet-stream"
        payload: dict[str, Any] = {
            "to": to_raw,
            "fileBase64": _b64.b64encode(raw_bytes).decode("ascii"),
            "fileName": resolved.name,
            "mimetype": mime,
        }
        if cap:
            payload["text"] = cap
        try:
            async with self._http_client() as client:
                response = await client.post(
                    f"{self.bridge_url}/send",
                    json=payload,
                    headers=self._bridge_headers(),
                )
        except Exception as exc:  # noqa: BLE001
            reason = str(exc) or type(exc).__name__
            self._last_error = reason
            _file_audit("unavailable", "error", reason, len(raw_bytes))
            return {
                **base,
                "allowed": False,
                "available": False,
                "decision": "unavailable",
                "error": reason,
            }
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            body = (response.text or "")[:500]
        if 200 <= response.status_code < 300:
            _file_audit("sent", "ok", byte_len=len(raw_bytes))
            await self._publish(
                "whatsapp.sent_file",
                {"to_sha256_12": _hash12(to_norm), "bytes": len(raw_bytes), "name": resolved.name},
            )
            return {
                **base,
                "path": str(resolved),
                "file_name": resolved.name,
                "bytes": len(raw_bytes),
                "allowed": True,
                "available": True,
                "decision": "sent",
                "status_code": response.status_code,
                "bridge": redact(body),
            }
        reason = f"bridge /send returned HTTP {response.status_code}"
        _file_audit("bridge_error", "error", reason, len(raw_bytes))
        return {
            **base,
            "allowed": False,
            "available": True,
            "decision": "bridge_error",
            "status_code": response.status_code,
            "reason": reason,
            "bridge": redact(body),
        }

    # ── whatsapp.inbound ───────────────────────────────────────────────────

    async def _tool_inbound(
        self,
        sender: str = "",
        text: str = "",
        chat_id: str = "",
        message_id: str = "",
        forwarded: bool = False,
        quoted: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        # NOTE: an "approved" key in the payload is deliberately never read;
        # approval codes consumed in _handle_confirmation are the only
        # internal source of approved=True for /run executions.
        sender_raw = str(
            sender
            or kwargs.get("from")
            or kwargs.get("from_")
            or kwargs.get("from_number")
            or kwargs.get("wa_from")
            or kwargs.get("participant")
            or ""
        )
        message = str(text or kwargs.get("message") or "")
        chat_id_str = str(chat_id or kwargs.get("chatId") or kwargs.get("chat") or "")
        message_id_str = str(message_id or kwargs.get("messageId") or "")

        identity_raw, no_identity = self._resolve_identity(sender_raw, kwargs)
        sender_norm = normalize_number(identity_raw)
        is_group = _is_group_chat(chat_id_str, sender_raw, kwargs) or _is_group_chat(
            "", identity_raw, kwargs
        )
        is_forwarded = bool(forwarded or quoted) or self._payload_forwarded(kwargs)
        stripped = message.strip()
        sent_at = _now().isoformat()
        t_inbound = time.monotonic()
        key = (self._session_id(sender_norm, chat_id_str), sent_at)
        try:
            if self._is_allowlisted(sender_norm) and not is_group and stripped:
                row = {
                    "session_id": key[0],
                    "sender_last4": _sender_last4(sender_norm),
                    "message": redact(stripped[:300]),
                    "sent_at": sent_at,
                }
                self._inflight[key] = row
                await self._publish("whatsapp.received", row)

            result = await self._dispatch_inbound(
                sender_norm=sender_norm,
                text=stripped,
                chat_id=chat_id_str,
                message_id=message_id_str,
                is_group=is_group,
                forwarded=is_forwarded,
                no_identity=no_identity,
            )
        finally:
            self._inflight.pop(key, None)
        replied_at = _now().isoformat()
        duration_ms = round((time.monotonic() - t_inbound) * 1000.0, 1)
        reply = result["reply"]
        decision = result["decision"]
        outcome = result["outcome"]
        run_id_val = (
            (result.get("extra") or {}).get("run_id")
            if isinstance(result.get("extra"), Mapping)
            else None
        )
        if not run_id_val and getattr(self, "_last_fallback_run_id", None):
            run_id_val = self._last_fallback_run_id
            self._last_fallback_run_id = None
            if isinstance(result.get("extra"), dict):
                result["extra"].setdefault("run_id", run_id_val)
            else:
                result["extra"] = {"run_id": run_id_val}
        self._audit(
            decision=decision,
            sender_norm=sender_norm,
            chat_id=chat_id_str,
            message_id=message_id_str,
            text_length=len(message),
            is_group=is_group,
            forwarded=is_forwarded,
            outcome=outcome,
            detail=result.get("detail"),
            extra=result.get("extra"),
        )
        if self._is_allowlisted(sender_norm) and decision not in {
            "gateway_token_not_configured",
            "duplicate",
            "blocked_not_allowlisted",
            "blocked_no_identity",
            "blocked_group",
        }:
            feed_entry = {
                "timestamp": replied_at,
                "sent_at": sent_at,
                "replied_at": replied_at,
                "duration_ms": duration_ms,
                "session_id": self._session_id(sender_norm, chat_id_str),
                "sender_last4": _sender_last4(sender_norm),
                "message": redact(stripped[:500]),
                "reply": redact(str(reply or "")[:1000]),
                "decision": decision,
                "outcome": outcome,
                "run_id": run_id_val,
            }
            self._live_feed.append(feed_entry)
            self._append_persisted_history(feed_entry)
        await self._publish(
            "whatsapp.inbound",
            {
                "sender_sha256_12": _hash12(sender_norm),
                "sender_last4": _sender_last4(sender_norm),
                "session_id": self._session_id(sender_norm, chat_id_str),
                "message": redact(stripped[:300]) if self._is_allowlisted(sender_norm) else "",
                "reply": redact(str(reply or "")[:500]) if self._is_allowlisted(sender_norm) else "",
                "decision": decision,
                "outcome": outcome,
                "run_id": run_id_val,
                "sent_at": sent_at,
                "replied_at": replied_at,
                "duration_ms": duration_ms,
            },
        )
        return {
            "reply": reply,
            "allowed": outcome != "blocked",
            "decision": decision,
            "from": sender_norm,
            "chatId": chat_id_str,
            "messageId": message_id_str,
            "sent_at": sent_at,
            "replied_at": replied_at,
        }

    @staticmethod
    def _resolve_identity(sender_raw: str, kwargs: Mapping[str, Any]) -> tuple[str, bool]:
        """Resolve the canonical phone identity, or flag a @lid-only sender."""
        raw = str(sender_raw or "").strip()
        lowered = raw.lower()
        alt_keys = (
            "participant_pn",
            "participantPn",
            "remote_jid_alt",
            "remoteJidAlt",
            "sender_pn",
            "phone_number",
        )
        if "@lid" in lowered:
            for key in alt_keys:
                alt = str(kwargs.get(key) or "").strip()
                if alt:
                    return alt, False
            return "", True
        if lowered.endswith("@g.us"):
            # Group JID as sender: prefer an explicit participant identity.
            for key in ("participant", *alt_keys):
                alt = str(kwargs.get(key) or "").strip()
                if alt:
                    return alt, False
        return raw, False

    @staticmethod
    def _payload_forwarded(kwargs: Mapping[str, Any]) -> bool:
        for key in ("forwarded", "is_forwarded", "isForwarded", "quoted", "is_quoted", "has_quoted"):
            value = kwargs.get(key)
            if value is True or (isinstance(value, str) and value.strip().lower() in {"true", "1", "yes"}):
                return True
        score = kwargs.get("forwarding_score") or kwargs.get("forwardingScore")
        try:
            if score is not None and float(score) > 0:
                return True
        except (TypeError, ValueError):
            pass
        return False

    async def _dispatch_inbound(
        self,
        *,
        sender_norm: str,
        text: str,
        chat_id: str,
        message_id: str,
        is_group: bool,
        forwarded: bool,
        no_identity: bool,
    ) -> dict[str, Any]:
        def _result(
            reply: str,
            decision: str,
            outcome: str = "ok",
            detail: Optional[str] = None,
            extra: Optional[dict[str, Any]] = None,
        ) -> dict[str, Any]:
            return {
                "reply": reply,
                "decision": decision,
                "outcome": outcome,
                "detail": detail,
                "extra": extra,
            }

        # Rate limit first: flooding senders are throttled regardless, and
        # every attempt still lands (in minimised form) in the audit log.
        if not self._check_rate_limit(sender_norm):
            return _result(
                f"Rate limit exceeded: max {self.rate_limit_per_minute} inbound "
                "messages per minute per sender. Please wait and retry.",
                "rate_limited",
                "blocked",
                "rate limit exceeded",
            )
        # Fail-closed token gate (§2.4): no gateway token, no WhatsApp control.
        if not self._gateway_token_configured():
            return _result(
                "WhatsApp control is disabled: no gateway token is configured. "
                "Set JARVIS_GATEWAY_TOKEN (or gateway.auth_token) to a long "
                "random token and restart the gateway and the bridge.",
                "gateway_token_not_configured",
                "blocked",
                "gateway token not configured",
            )
        if no_identity or not sender_norm:
            return _result("", "blocked_no_identity", "blocked", "no resolvable phone identity")
        if is_group and not self.allow_groups:
            return _result("", "blocked_group", "blocked", "group messages dropped")
        if not self._is_allowlisted(sender_norm):
            # Silent denial: empty reply means the bridge sends nothing back.
            return _result("", "blocked_not_allowlisted", "blocked", "sender not allowlisted")
        if not self.enabled:
            return _result(
                "WhatsApp bridge plugin is disabled; enable it in the whatsapp config to use this channel.",
                "disabled",
                "blocked",
                "plugin disabled",
            )
        # Server-side replay dedup (defence in depth on top of the bridge's
        # message-id cache): the same message id from the same sender/chat
        # within the window is dropped without dispatching or executing.
        if message_id and self.dedup_window_seconds > 0:
            now_mono = time.monotonic()
            window = float(self.dedup_window_seconds)
            if len(self._seen_messages) > 2000:
                self._seen_messages = {
                    key: seen
                    for key, seen in self._seen_messages.items()
                    if now_mono - seen <= window
                }
            dedup_key = f"{sender_norm}|{_chat_key(chat_id)}|{message_id}"
            seen_at = self._seen_messages.get(dedup_key)
            if seen_at is not None and now_mono - seen_at <= window:
                return _result("", "duplicate", "blocked", "duplicate message id")
            self._seen_messages[dedup_key] = now_mono
        if forwarded:
            # Forwarded/quoted content is data, never a command or a
            # confirmation: allowlisted-sender chat only.
            summary = await self._chat_reply(text or "(forwarded message)", sender_norm, chat_id)
            outcome = "blocked" if summary.startswith("Chat is unavailable") else "ok"
            return _result(summary, "forwarded_chat_only", outcome, "forwarded/quoted treated as chat data")
        if not text:
            return _result(HELP_TEXT, "empty")

        yes_match = _YES_RE.match(text)
        if yes_match:
            return await self._handle_confirmation(
                yes_match.group(1), sender_norm=sender_norm, chat_id=chat_id, is_group=is_group
            )

        if not is_group and text.lower() in {"yes", "y", "ok", "okay", "confirm", "approve", "do it"}:
            self._purge_expired_pending()
            pending = self._pending_by_sender.get(sender_norm)
            if pending is not None and _chat_key(chat_id) == str(pending.get("chat_key") or ""):
                if pending.get("simple_confirm"):
                    return await self._handle_confirmation(
                        "",
                        sender_norm=sender_norm,
                        chat_id=chat_id,
                        is_group=is_group,
                        simple_pending=pending,
                    )
                return _result(
                    f"Please confirm using the 8-character code shown above (reply YES <CODE>), "
                    f"or send /cancel to discard ({pending.get('tool')}).",
                    "approval_needs_code",
                    "blocked",
                    {"tool": pending.get("tool"), "approval_id": pending.get("approval_id")},
                )

        if not is_group and text.lower() in {"no", "n", "deny", "abort"}:
            self._purge_expired_pending()
            pending = self._pending_by_sender.get(sender_norm)
            if (
                pending is not None
                and pending.get("simple_confirm")
                and _chat_key(chat_id) == str(pending.get("chat_key") or "")
            ):
                worklist_run_id = pending.get("worklist_run_id")
                if worklist_run_id:
                    orch = self._get_orchestrator()
                    if orch is not None:
                        try:
                            await orch.approve(
                                str(worklist_run_id), approved=False, persist_memory=self.persist_chat
                            )
                        except Exception:  # noqa: BLE001
                            pass
                return self._handle_cancel(sender_norm=sender_norm, chat_id=chat_id)

        if text.startswith("/"):
            parts = text.split(None, 2)
            command = parts[0].lower()
            if command == "/help":
                return _result(HELP_TEXT, "help")
            if command == "/status":
                return _result(await self._status_text(), "status")
            if command == "/schedules":
                summary = await self._schedules_text()
                outcome = "blocked" if summary.startswith("Schedules are unavailable") else "ok"
                return _result(summary, "schedules", outcome)
            if command == "/memory":
                query = text[len(parts[0]) :].strip()
                summary, outcome = await self._memory_text(query, sender_norm, chat_id)
                return _result(summary, "memory", outcome)
            if command == "/cancel":
                return self._handle_cancel(sender_norm=sender_norm, chat_id=chat_id)
            if command in {"/clear", "/reset"}:
                sid = self._session_id(sender_norm, chat_id)
                self.clear_chat_history(sid)
                return _result("Cleared your WhatsApp conversation history. Starting fresh!", "cleared")
            if command == "/do":
                goal = text[len(parts[0]) :].strip()
                return await self._handle_do(
                    goal,
                    sender_norm=sender_norm,
                    chat_id=chat_id,
                    message_id=message_id,
                    is_group=is_group,
                )
            if command == "/run":
                return await self._handle_run(
                    parts,
                    sender_norm=sender_norm,
                    chat_id=chat_id,
                    message_id=message_id,
                    is_group=is_group,
                )
            return _result(
                f"Unknown command {parts[0]!r}. Send /help for available commands.",
                "unknown_command",
                "blocked",
                f"unknown command {parts[0]}",
            )

        if not is_group and text.lower() in {"clear history", "clear chat", "clear old history", "reset chat"}:
            sid = self._session_id(sender_norm, chat_id)
            self.clear_chat_history(sid)
            return _result("Cleared your WhatsApp conversation history. Starting fresh!", "cleared")

        if self.auto_agent and not is_group:
            auto_res = await self._run_worklist_goal(
                text,
                sender_norm=sender_norm,
                chat_id=chat_id,
                message_id=message_id,
                is_group=is_group,
                fallback_chat_on_chat_intent=True,
            )
            if auto_res is not None:
                return auto_res

        summary = await self._chat_reply(text, sender_norm, chat_id)
        outcome = "blocked" if summary.startswith("Chat is unavailable") else "ok"
        return _result(summary, "chat", outcome)

    def _handle_cancel(self, *, sender_norm: str, chat_id: str) -> dict[str, Any]:
        pending = self._pending_by_sender.get(sender_norm)
        if pending is None:
            return {
                "reply": "No pending confirmation to cancel.",
                "decision": "approval_cancelled",
                "outcome": "ok",
                "detail": None,
                "extra": None,
            }
        if _chat_key(chat_id) != str(pending.get("chat_key") or ""):
            return {
                "reply": "That pending confirmation belongs to a different chat; nothing was cancelled.",
                "decision": "approval_denied",
                "outcome": "blocked",
                "detail": "cancel from wrong chat",
                "extra": {"approval_id": pending.get("approval_id")},
            }
        approval_id = pending.get("approval_id")
        self._remove_pending(pending)
        return {
            "reply": "Pending confirmation cancelled. Nothing was executed.",
            "decision": "approval_cancelled",
            "outcome": "ok",
            "detail": None,
            "extra": {"approval_id": approval_id},
        }

    async def _status_text(self) -> str:
        lines = [
            "JARVIS gateway status:",
            f"- WhatsApp plugin enabled: {self.enabled}",
            f"- Gateway token configured: {self._gateway_token_configured()}",
            f"- Bridge URL: {self.bridge_url}",
            f"- Approval required for sends/runs: {self.require_approval}",
            f"- Pending confirmations: {len(self._pending_by_hash)}",
        ]
        memory = getattr(self._ctx, "memory", None) if self._ctx else None
        if memory is not None:
            health = getattr(memory, "health", None)
            if callable(health):
                try:
                    info = await _maybe_await(health())
                    rendered = json.dumps(redact(info), ensure_ascii=False, sort_keys=True)[:400]
                    lines.append(f"- Memory health: {rendered}")
                except Exception as exc:  # noqa: BLE001
                    lines.append(f"- Memory health: unavailable ({exc})")
            else:
                lines.append("- Memory health: attached (no health method)")
        else:
            lines.append("- Memory health: unavailable (memory not attached)")
        models = getattr(self._ctx, "models", None) if self._ctx else None
        lines.append(f"- Model router attached: {models is not None}")
        return "\n".join(lines)

    async def _schedules_text(self) -> str:
        result: Any = None
        spec = None
        try:
            spec = await self._resolve_tool("schedules.list")
        except Exception as exc:  # noqa: BLE001
            logger.debug("resolving schedules.list failed: %s", exc)
        if spec is not None:
            handler = getattr(spec, "handler", None)
            if callable(handler):
                try:
                    result = await _maybe_await(handler())
                except Exception as exc:  # noqa: BLE001
                    return f"Schedules are unavailable: schedules.list failed ({exc})."
        if result is None:
            runner = getattr(self._ctx, "tool_runner", None) if self._ctx else None
            if runner is not None:
                try:
                    result = await _maybe_await(runner("schedules.list"))
                except Exception:  # noqa: BLE001
                    result = None
        if result is None:
            return (
                "Schedules are unavailable: the scheduler plugin tool "
                "'schedules.list' could not be resolved."
            )
        if isinstance(result, Mapping) and result.get("allowed") is False:
            reason = result.get("reason") or result.get("decision") or "blocked"
            return f"Schedules are unavailable: {reason}."
        jobs: Any = None
        if isinstance(result, Mapping):
            jobs = result.get("jobs")
        elif isinstance(result, list):
            jobs = result
        if not isinstance(jobs, list) or not jobs:
            return "No scheduled jobs."
        lines = [f"Scheduled jobs ({len(jobs)}):"]
        for job in jobs[:20]:
            if isinstance(job, Mapping):
                name = job.get("name") or job.get("id") or "job"
                tool = job.get("tool") or "?"
                next_run = job.get("next_run_at") or job.get("next_run") or "unscheduled"
                enabled = job.get("enabled", "?")
                lines.append(f"- {name} ({tool}) next={next_run} enabled={enabled}")
            else:
                lines.append(f"- {str(job)[:200]}")
        return "\n".join(lines)

    async def _memory_text(
        self, query: str, sender_norm: str, chat_id: str
    ) -> tuple[str, str]:
        if not query:
            return ("Usage: /memory <query>", "blocked")
        memory = getattr(self._ctx, "memory", None) if self._ctx else None
        if memory is None:
            return ("Memory is unavailable: no memory service is attached.", "blocked")
        lines = await self._recall_lines(query, self._session_id(sender_norm, chat_id), top_k=3)
        if not lines:
            return (f"No memories matched {query!r}.", "ok")
        return ("Relevant memories:\n" + "\n".join(f"- {line}" for line in lines), "ok")

    @staticmethod
    def _never_reply(tool: str) -> str:
        return f"Refused: {tool} can never be run via WhatsApp. {ALLOWED_CATEGORIES_TEXT}"

    def _get_orchestrator(self) -> Any:
        local_orch = getattr(self, "_local_orchestrator", None)
        if local_orch is not None:
            return local_orch
        models = getattr(self._ctx, "models", None) if self._ctx else None
        try:
            from jarvis_one.gateway.state import get_models, get_orchestrator  # noqa: PLC0415

            orch = get_orchestrator()
            if orch is not None and (models is None or get_models() is models):
                return orch
        except Exception:  # noqa: BLE001
            pass
        if models is None:
            return None
        from jarvis_one.platform.orchestrator import WorklistOrchestrator  # noqa: PLC0415

        registry = getattr(getattr(self._ctx, "tool_runner", None), "__self__", None)
        orch = WorklistOrchestrator(
            settings=(self._ctx.settings if self._ctx else {}),
            registry=registry,
            models=models,
            memory=(self._ctx.memory if self._ctx else None),
            events=(self._ctx.events if self._ctx else None),
        )
        self._local_orchestrator = orch
        return orch

    def _format_worklist_reply(
        self,
        run: Any,
        *,
        sender_norm: str,
        chat_id: str,
        message_id: str,
        is_group: bool,
        decision_override: Optional[str] = None,
    ) -> dict[str, Any]:
        def _result(reply: str, decision: str, outcome: str = "ok", extra=None) -> dict[str, Any]:
            return {"reply": reply, "decision": decision, "outcome": outcome, "detail": None, "extra": extra}

        data = run.to_dict() if hasattr(run, "to_dict") else dict(run)
        if data.get("status") == "awaiting_approval" and data.get("pending_step"):
            ps = data["pending_step"]
            tool = str(ps.get("tool") or "")
            if is_group:
                return _result(
                    f"Refused: {tool} requires approval, and approvals are never "
                    "honoured in groups — use a 1:1 DM with the owner.",
                    "do_refused_group",
                    "blocked",
                    {"run_id": data.get("run_id"), "tool": tool},
                )
            args = dict(ps.get("arguments") or {})
            simple_confirm = not self.require_approval and not is_group
            code, approval_id, computed_hash = self._store_pending(
                tool=tool,
                args=args,
                sender_norm=sender_norm,
                chat_id=chat_id,
                message_id=message_id,
                worklist_run_id=str(data.get("run_id") or ""),
                simple_confirm=simple_confirm,
            )
            done_count = sum(1 for s in (data.get("steps") or []) if s.get("status") == "done")
            prefix = f"Done {done_count} step(s). " if done_count else ""
            title = str(ps.get("title") or "").strip()
            detail_items: list[str] = []
            if title and title != tool:
                detail_items.append(title)
            if tool == "whatsapp.send":
                if args.get("path"):
                    detail_items.append(f"file={Path(str(args['path'])).name}")
                if args.get("to"):
                    tail4 = normalize_number(str(args["to"]))[-4:]
                    if tail4:
                        detail_items.append(f"to=..{tail4}")
            detail_part = f" ({'; '.join(detail_items)})" if detail_items else ""
            if simple_confirm:
                target = str(args.get("path") or args.get("command") or "").strip()
                if not target and isinstance(args.get("argv"), list):
                    target = " ".join(str(x) for x in args["argv"])
                target_label = target or (title if title and title != tool else tool)
                prompt_msg = f"{prefix}Confirm delete ({target_label}): reply y (yes) or n (no)"
            else:
                prompt_msg = f"{prefix}Confirm action ({tool}){detail_part}: reply YES {code} within 3 min"
            return _result(
                prompt_msg,
                "approval_required",
                "blocked",
                {
                    "run_id": data.get("run_id"),
                    "tool": tool,
                    "approval_id": approval_id,
                    "args_hash": computed_hash[:16],
                    "safety": ps.get("safety"),
                },
            )

        lines = []
        for step in data.get("steps") or []:
            lines.append(f"{step['id']}. [{step['status']}] {step['title']} ({step['tool']})")
        summary = data.get("final_answer") or data.get("goal_summary") or "Done."
        body = summary if not lines else f"{summary}\n\nSteps:\n" + "\n".join(lines[:10])
        decision = decision_override or ("do_executed" if data.get("status") == "completed" else "do_partial")
        outcome = "ok" if data.get("status") == "completed" else "error"
        return _result(body[:3500], decision, outcome, {"run_id": data.get("run_id"), "status": data.get("status")})

    def _session_messages(self, session_id: str, current_text: str) -> list[dict[str, str]]:
        """Build multi-turn chat messages from recent in-RAM turns + persistent memory."""
        messages: list[dict[str, str]] = []
        turns = list(self._chat_history.get(session_id) or [])
        if not turns and self.persist_chat:
            memory = getattr(self._ctx, "memory", None) if self._ctx else None
            recent_fn = getattr(memory, "recent_turns", None) if memory is not None else None
            if callable(recent_fn):
                try:
                    turns = [
                        (str(t.get("user_input") or ""), str(t.get("assistant_response") or ""))
                        for t in recent_fn(session_id, limit=6)
                    ]
                except Exception:  # noqa: BLE001
                    turns = []
        for u, a in turns[-6:]:
            low_a = a.strip().lower()
            if low_a.startswith("step 1: greeting via ") or low_a == "[pending user confirmation]":
                continue
            if u.strip():
                messages.append({"role": "user", "content": u.strip()[:800]})
            if a.strip():
                messages.append({"role": "assistant", "content": a.strip()[:800]})
        messages.append({"role": "user", "content": current_text})
        return messages

    def _record_chat_turn(self, session_id: str, user_text: str, reply_text: str) -> None:
        buf = self._chat_history.get(session_id)
        if buf is None:
            buf = deque(maxlen=8)
            self._chat_history[session_id] = buf
        buf.append((user_text, reply_text))

    def _worklist_policy(self, *, is_group: bool) -> dict[str, Any]:
        """Return tool restrictions for a WhatsApp WorklistOrchestrator run."""
        if self.owner_full_control and not is_group:
            return {
                "forbidden_tools": ("whatsapp.inbound",),
                "forbidden_prefixes": (),
                "forbid_dangerous": False,
            }
        return {
            "forbidden_tools": tuple(NEVER_TOOLS),
            "forbidden_prefixes": NEVER_TOOL_PREFIXES,
            "forbid_dangerous": True,
        }

    async def _execute_worklist_goal(
        self,
        orch: Any,
        goal: str,
        *,
        sid: str,
        history: list[dict[str, str]],
        run_kwargs: dict[str, Any],
        sender_norm: str,
        chat_id: str,
        message_id: str,
        is_group: bool,
        fallback_chat_on_chat_intent: bool,
    ) -> Optional[dict[str, Any]]:
        run = await orch.run(
            goal,
            session_id=sid,
            persist_memory=self.persist_chat,
            history=history,
            **run_kwargs,
        )
        if fallback_chat_on_chat_intent and run.intent == "chat" and not run.steps:
            if not run.available:
                self._last_fallback_run_id = run.run_id
                reason = str(getattr(run, "degraded_reason", "") or "").strip()
                if reason and reason not in {"No local model backend is available", "model router unavailable"}:
                    return {
                        "reply": f"Could not plan/execute that task ({reason}). Please try again.",
                        "decision": "do_failed",
                        "outcome": "error",
                        "detail": reason,
                        "extra": {"run_id": run.run_id},
                    }
                return None
            reply = str(run.final_answer or "").strip()
            if reply:
                self._record_chat_turn(sid, goal, reply)
            return {
                "reply": reply or "I could not generate a response.",
                "decision": "chat",
                "outcome": "ok" if reply else "error",
                "detail": None,
                "extra": {"run_id": run.run_id},
            }
        res = self._format_worklist_reply(
            run,
            sender_norm=sender_norm,
            chat_id=chat_id,
            message_id=message_id,
            is_group=is_group,
        )
        if res.get("decision") in {"do_executed", "do_partial"}:
            self._record_chat_turn(sid, goal, str(res.get("reply") or ""))
        return res

    async def _pushback_worklist_result(
        self,
        task: asyncio.Task[Optional[dict[str, Any]]],
        *,
        goal: str,
        sender_norm: str,
        chat_id: str,
        message_id: str,
    ) -> None:
        recipient = chat_id or sender_norm
        res: Optional[dict[str, Any]] = None
        try:
            res = await task
            if res is None:
                summary = await self._chat_reply(goal, sender_norm, chat_id)
                outcome = "blocked" if summary.startswith("Chat is unavailable") else "ok"
                res = {
                    "reply": summary,
                    "decision": "chat",
                    "outcome": outcome,
                    "detail": None,
                    "extra": None,
                }
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Async WhatsApp worklist task failed: %s", exc)
            res = {
                "reply": f"Task failed: {type(exc).__name__}: {exc}"[:1000],
                "decision": "do_failed",
                "outcome": "error",
                "detail": str(exc),
                "extra": None,
            }

        reply_text = str((res or {}).get("reply") or "").strip()
        if not reply_text:
            return

        send_res = await self.send_text(to=recipient, text=reply_text, approved=True)
        run_id_val = (
            (res.get("extra") or {}).get("run_id")
            if isinstance(res.get("extra"), Mapping)
            else None
        )
        now_iso = _now().isoformat()
        self._audit(
            decision=str(res.get("decision") or "do_async_pushed"),
            sender_norm=sender_norm,
            chat_id=chat_id,
            message_id=message_id,
            text_length=len(reply_text),
            is_group=False,
            forwarded=False,
            outcome=str(res.get("outcome") or "ok"),
            detail=res.get("detail"),
            extra={
                **(res.get("extra") or {}),
                "async_pushback": True,
                "send_decision": send_res.get("decision"),
            },
        )
        feed_entry = {
            "timestamp": now_iso,
            "sent_at": now_iso,
            "replied_at": now_iso,
            "session_id": self._session_id(sender_norm, chat_id),
            "sender_last4": _sender_last4(sender_norm),
            "message": redact(goal[:500]),
            "reply": redact(reply_text[:1000]),
            "decision": res.get("decision"),
            "outcome": res.get("outcome"),
            "run_id": run_id_val,
            "async_pushback": True,
        }
        self._live_feed.append(feed_entry)
        self._append_persisted_history(feed_entry)
        await self._publish(
            "whatsapp.async_result",
            {
                "sender_sha256_12": _hash12(sender_norm),
                "sender_last4": _sender_last4(sender_norm),
                "session_id": self._session_id(sender_norm, chat_id),
                "reply": redact(reply_text[:500]),
                "decision": res.get("decision"),
                "outcome": res.get("outcome"),
                "run_id": run_id_val,
                "send_decision": send_res.get("decision"),
            },
        )

    async def _run_worklist_goal(
        self,
        goal: str,
        *,
        sender_norm: str,
        chat_id: str,
        message_id: str,
        is_group: bool,
        fallback_chat_on_chat_intent: bool = False,
    ) -> Optional[dict[str, Any]]:
        orch = self._get_orchestrator()
        if not is_group and not str(goal).strip().startswith("/"):
            try:
                from jarvis_one.gateway.state import get_unified_agent  # noqa: PLC0415

                uni = get_unified_agent()
                if (
                    uni is not None
                    and (getattr(uni, "_llm_call", None) is not None or not os.environ.get("PYTEST_CURRENT_TEST"))
                    and (orch is None or type(orch).__module__ == "jarvis_one.platform.orchestrator")
                ):
                    sid = self._session_id(sender_norm, chat_id)
                    uni_res = await uni.run(goal, session_id=sid)
                    return {
                        "reply": str(getattr(uni_res, "response", "") or "Done."),
                        "decision": "do_executed",
                        "outcome": "ok" if getattr(uni_res, "available", True) else "error",
                        "detail": None,
                        "extra": {"run_id": getattr(uni_res, "run_id", None), "unified": True},
                    }
            except Exception:  # noqa: BLE001
                pass
        if orch is None:
            if fallback_chat_on_chat_intent:
                return None
            return {
                "reply": "Worklist orchestrator is unavailable (no model router attached).",
                "decision": "do_unavailable",
                "outcome": "blocked",
                "detail": None,
                "extra": None,
            }
        sid = self._session_id(sender_norm, chat_id)
        history = self._session_messages(sid, goal)[:-1]
        policy = self._worklist_policy(is_group=is_group)
        run_kwargs: dict[str, Any] = dict(policy)
        if not self.require_approval and not is_group:
            run_kwargs["auto_approve_caution"] = True
            run_kwargs["approved_dangerous"] = True
            run_kwargs["delete_only_approval"] = self.require_delete_approval

        coro = self._execute_worklist_goal(
            orch,
            goal,
            sid=sid,
            history=history,
            run_kwargs=run_kwargs,
            sender_norm=sender_norm,
            chat_id=chat_id,
            message_id=message_id,
            is_group=is_group,
            fallback_chat_on_chat_intent=fallback_chat_on_chat_intent,
        )
        if is_group:
            return await coro

        task = asyncio.create_task(coro)
        done, _ = await asyncio.wait({task}, timeout=self.async_grace_seconds)
        if task in done:
            return await task

        push_task = asyncio.create_task(
            self._pushback_worklist_result(
                task,
                goal=goal,
                sender_norm=sender_norm,
                chat_id=chat_id,
                message_id=message_id,
            )
        )
        self._background_tasks.add(push_task)
        push_task.add_done_callback(self._background_tasks.discard)
        return {
            "reply": "Working on it...",
            "decision": "do_accepted_async",
            "outcome": "ok",
            "detail": "async grace timer elapsed; result will be pushed via /send",
            "extra": {"async": True},
        }

    async def _handle_do(
        self,
        goal: str,
        *,
        sender_norm: str,
        chat_id: str,
        message_id: str,
        is_group: bool,
    ) -> dict[str, Any]:
        if not goal:
            return {
                "reply": "Usage: /do <goal>, e.g. /do check system info and disk space",
                "decision": "do_invalid",
                "outcome": "blocked",
                "detail": None,
                "extra": None,
            }
        res = await self._run_worklist_goal(
            goal,
            sender_norm=sender_norm,
            chat_id=chat_id,
            message_id=message_id,
            is_group=is_group,
            fallback_chat_on_chat_intent=False,
        )
        assert res is not None
        return res

    async def _handle_run(
        self,
        parts: list[str],
        *,
        sender_norm: str,
        chat_id: str,
        message_id: str,
        is_group: bool,
    ) -> dict[str, Any]:
        def _result(reply: str, decision: str, outcome: str = "ok", extra=None) -> dict[str, Any]:
            return {"reply": reply, "decision": decision, "outcome": outcome, "detail": None, "extra": extra}

        if len(parts) < 2 or not parts[1].strip():
            return _result(
                "Usage: /run <tool.name> <json-args>, e.g. /run system.info {}",
                "run_invalid",
                "blocked",
            )
        tool = parts[1].strip()
        args_text = parts[2].strip() if len(parts) > 2 else "{}"
        try:
            args = json.loads(args_text) if args_text else {}
        except (json.JSONDecodeError, ValueError) as exc:
            return _result(
                f"Invalid JSON arguments for {tool}: {exc}. Example: /run system.info {{}}",
                "run_invalid",
                "blocked",
                {"tool": tool},
            )
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _result(
                f"Arguments for {tool} must be a JSON object, e.g. /run {tool} {{}}",
                "run_invalid",
                "blocked",
                {"tool": tool},
            )
        # The /run entry point always starts unapproved, and any approved
        # flag inside the JSON args is stripped: approval codes consumed in
        # _handle_confirmation are the only source of approved=True.
        args.pop("approved", None)

        full_dm = self.owner_full_control and not is_group
        if tool == "whatsapp.inbound" or (not full_dm and is_never_via_whatsapp(tool)):
            return _result(self._never_reply(tool), "run_refused_never", "blocked", {"tool": tool})

        runner = getattr(self._ctx, "tool_runner", None) if self._ctx else None
        if runner is None:
            return _result(
                "Tool runner is unavailable: no tool runner is attached to the plugin context.",
                "run_unavailable",
                "blocked",
                {"tool": tool},
            )

        safety = await self._resolve_safety(tool)
        if safety == "dangerous" and not full_dm:
            return _result(self._never_reply(tool), "run_refused_dangerous", "blocked", {"tool": tool})
        if is_group and safety != "safe":
            # Approvals are never honoured in groups: only safe read-only
            # tools may run there (and only when allow_groups enabled the
            # group in the first place). Unknown safety fails closed.
            return _result(
                f"Refused: {tool} cannot be run in a group chat. Approvals are "
                "never honoured in groups — use a 1:1 DM with the owner.",
                "run_refused_group",
                "blocked",
                {"tool": tool},
            )
        try:
            result = await self._call_tool_runner(tool, **args, approved=False)
        except LookupError:
            return _result(
                f"Unknown tool {tool!r}: the tool could not be resolved.",
                "run_unknown_tool",
                "blocked",
                {"tool": tool},
            )
        except KeyError:
            return _result(
                f"Unknown tool {tool!r}: the tool could not be resolved.",
                "run_unknown_tool",
                "blocked",
                {"tool": tool},
            )
        except Exception as exc:  # noqa: BLE001
            return _result(
                f"{tool} failed: {type(exc).__name__}: {exc}"[:1000],
                "run_error",
                "error",
                {"tool": tool},
            )
        if is_approval_required_result(result):
            if is_group:
                return _result(
                    f"Refused: {tool} requires approval, and approvals are never "
                    "honoured in groups — use a 1:1 DM with the owner.",
                    "run_refused_group",
                    "blocked",
                    {"tool": tool},
                )
            code, approval_id, computed_hash = self._store_pending(
                tool=tool,
                args=dict(args),
                sender_norm=sender_norm,
                chat_id=chat_id,
                message_id=message_id,
            )
            return _result(
                f"Confirm dangerous action: reply YES {code} within 3 min",
                "approval_required",
                "blocked",
                {
                    "tool": tool,
                    "approval_id": approval_id,
                    "args_hash": computed_hash[:16],
                    "safety": safety,
                },
            )
        return _result(
            _summarise_result(tool, result),
            "run_executed",
            "ok",
            {"tool": tool, "safety": safety},
        )

    async def _handle_confirmation(
        self,
        presented: str,
        *,
        sender_norm: str,
        chat_id: str,
        is_group: bool,
        simple_pending: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        def _result(reply: str, decision: str, outcome: str = "blocked", extra=None) -> dict[str, Any]:
            return {"reply": reply, "decision": decision, "outcome": outcome, "detail": None, "extra": extra}

        generic_invalid = "That confirmation code is invalid or expired. Nothing was executed."
        pending: Optional[dict[str, Any]] = None
        if simple_pending is not None:
            pending = simple_pending
        else:
            normalized = normalize_code(presented)
            valid_format = len(normalized) == _CODE_LENGTH and all(
                ch in _CODE_ALPHABET for ch in normalized
            )
            if valid_format:
                candidate_hash = _sha256_hex(normalized)
                found = self._pending_by_hash.get(candidate_hash)
                # Constant-time comparison on the stored hash (defence in depth
                # on top of the dict lookup).
                if found is not None and hmac.compare_digest(
                    str(found.get("code_hash") or ""), candidate_hash
                ):
                    pending = found

        if pending is not None:
            approval_id = pending.get("approval_id")
            extra_base = {
                "tool": pending.get("tool"),
                "approval_id": approval_id,
                "args_hash": str(pending.get("args_hash") or "")[:16],
            }
            expires_at = _expiry_to_dt(pending.get("expires_at"))
            if expires_at is None or expires_at <= _now():
                self._remove_pending(pending)
                return _result(
                    "That confirmation code has expired. Nothing was executed. "
                    "Start again with /run <tool.name> <json-args>.",
                    "approval_expired",
                    "blocked",
                    extra_base,
                )
            chat_mismatch = _chat_key(chat_id) != str(pending.get("chat_key") or "")
            sender_mismatch = normalize_number(pending.get("sender")) != sender_norm
            if sender_mismatch or chat_mismatch or is_group:
                burned = self._register_wrong_attempt(pending)
                extra = {
                    **extra_base,
                    "attempts": pending.get("attempts"),
                    "wrong_sender": sender_mismatch,
                    "wrong_chat": chat_mismatch,
                }
                if burned:
                    return _result(
                        "That confirmation code is invalid or expired, and the "
                        "pending action has been discarded after too many wrong "
                        "attempts. Nothing was executed.",
                        "approval_burned",
                        "blocked",
                        extra,
                    )
                return _result(generic_invalid, "approval_denied", "blocked", extra)
            # Exact-args binding: refuse if the stored args no longer match
            # the hash minted at issue time (edited/tampered replay).
            tool = str(pending.get("tool") or "")
            current_args = dict(pending.get("args") or {})
            current_args.pop("approved", None)
            if not hmac.compare_digest(
                args_hash(tool, current_args), str(pending.get("args_hash") or "")
            ):
                burned = self._register_wrong_attempt(pending)
                extra = {**extra_base, "attempts": pending.get("attempts")}
                decision = "approval_burned" if burned else "approval_denied"
                return _result(generic_invalid, decision, "blocked", extra)
            # Single-use: atomically consume before any await/execution.
            worklist_run_id = pending.get("worklist_run_id")
            pending_message_id = str(pending.get("message_id") or "")
            self._remove_pending(pending)
            if worklist_run_id:
                orch = self._get_orchestrator()
                if orch is None:
                    return _result(
                        "Worklist orchestrator is unavailable; nothing was executed.",
                        "approval_denied",
                        "blocked",
                        extra_base,
                    )
                try:
                    run = await orch.approve(
                        str(worklist_run_id), approved=True, persist_memory=self.persist_chat
                    )
                except Exception as exc:  # noqa: BLE001
                    return _result(
                        f"{tool} failed after confirmation: {type(exc).__name__}: {exc}"[:1000],
                        "approval_consumed",
                        "error",
                        extra_base,
                    )
                res = self._format_worklist_reply(
                    run,
                    sender_norm=sender_norm,
                    chat_id=chat_id,
                    message_id=pending_message_id,
                    is_group=is_group,
                    decision_override="approval_consumed",
                )
                if res.get("outcome") == "ok":
                    self._record_chat_turn(
                        self._session_id(sender_norm, chat_id),
                        str(getattr(run, "goal", "") or tool),
                        str(res.get("reply") or ""),
                    )
                return res
            try:
                result = await self._call_tool_runner(tool, **current_args, approved=True)
            except (LookupError, KeyError):
                return _result(
                    f"Tool {tool!r} could not be resolved; nothing was executed.",
                    "approval_denied",
                    "blocked",
                    extra_base,
                )
            except Exception as exc:  # noqa: BLE001
                return _result(
                    f"{tool} failed after confirmation: {type(exc).__name__}: {exc}"[:1000],
                    "approval_consumed",
                    "error",
                    extra_base,
                )
            return _result(
                _summarise_result(tool, result), "approval_consumed", "ok", extra_base
            )

        # Unknown/wrong code: count it against the presenter's own pending
        # approval (if any) so guessing burns that pending after 5 tries.
        own = self._pending_by_sender.get(sender_norm)
        if own is not None:
            own_expiry = _expiry_to_dt(own.get("expires_at"))
            if own_expiry is None or own_expiry <= _now():
                approval_id = own.get("approval_id")
                self._remove_pending(own)
                return _result(
                    generic_invalid,
                    "approval_expired",
                    "blocked",
                    {"tool": own.get("tool"), "approval_id": approval_id},
                )
            burned = self._register_wrong_attempt(own)
            extra = {
                "tool": own.get("tool"),
                "approval_id": own.get("approval_id"),
                "attempts": own.get("attempts"),
            }
            if burned:
                return _result(
                    "That confirmation code is invalid or expired, and the "
                    "pending action has been discarded after too many wrong "
                    "attempts. Nothing was executed.",
                    "approval_burned",
                    "blocked",
                    extra,
                )
            return _result(generic_invalid, "approval_denied", "blocked", extra)
        return _result(generic_invalid, "approval_denied", "blocked")

    async def _chat_reply(self, text: str, sender_norm: str, chat_id: str) -> str:
        models = getattr(self._ctx, "models", None) if self._ctx else None
        if models is None:
            return (
                "Chat is unavailable: no model router is attached, so I cannot "
                "generate a reply. Your message was not executed as an action."
            )
        chat_fn = getattr(models, "chat", None)
        generate_fn = getattr(models, "generate", None)
        if not callable(chat_fn) and not callable(generate_fn):
            return (
                "Chat is unavailable: the attached model service has no chat/generate method."
            )
        session_id = self._session_id(sender_norm, chat_id)
        context_lines = await self._recall_lines(
            text, session_id, top_k=3
        )
        if self.auto_agent:
            system = (
                "You are JARVIS ONE, a concise, intelligent local-first AI assistant replying on WhatsApp. "
                "Use the conversation history to understand follow-up questions and answer clearly. "
                "No tool ran for this specific turn; if this is a greeting or question, answer naturally "
                "in plain text, and if the user asked for a PC action with an unclear target, ask briefly "
                "for the exact target rather than claiming JARVIS has no PC access."
            )
        else:
            system = (
                "You are JARVIS ONE, a concise, intelligent local-first AI assistant replying on WhatsApp. "
                "Use the conversation history to understand follow-up questions and answer clearly. "
                "This WhatsApp chat path has NO tool access and cannot trigger actions directly; "
                "if the user wants a PC action, tell them to send /do <goal> or /run <tool.name> {}."
            )
        if context_lines:
            system += "\n\nRelevant long-term memory:\n" + "\n".join(
                context_lines
            )
        messages = self._session_messages(session_id, text)
        try:
            if callable(chat_fn):
                try:
                    result = chat_fn(
                        messages, system=system, temperature=0.5, max_tokens=512
                    )
                except TypeError:
                    try:
                        result = chat_fn(messages, system=system)
                    except TypeError:
                        result = chat_fn(messages)
                result = await _maybe_await(result)
            else:
                try:
                    result = generate_fn(
                        text, system=system, temperature=0.7, max_tokens=512
                    )
                except TypeError:
                    try:
                        result = generate_fn(text, system=system)
                    except TypeError:
                        result = generate_fn(text)
                result = await _maybe_await(result)
        except Exception as exc:  # noqa: BLE001
            logger.debug("whatsapp chat generation failed: %s", exc)
            return (
                "Chat is unavailable: no local model backend could answer "
                f"({type(exc).__name__}: {exc}). Nothing was executed."
            )[:1000]
        content = ""
        if isinstance(result, Mapping):
            for key in ("content", "text", "response", "reply", "output"):
                value = result.get(key)
                if isinstance(value, str) and value.strip():
                    content = value.strip()
                    break
        elif isinstance(result, str):
            content = result.strip()
        else:
            content = str(
                getattr(result, "content", "") or getattr(result, "text", "") or ""
            ).strip()
        if not content:
            return (
                "Chat is unavailable: the model returned an empty reply. "
                "Nothing was executed."
            )
        content = content[:4000]
        self._record_chat_turn(session_id, text, content)
        # Memory quarantine: persist only on explicit opt-in (default off).
        await self._maybe_persist_chat(text, content, sender_norm, chat_id)
        return content


# Export the plugin class for discovery
Plugin = WhatsAppBridgePlugin
