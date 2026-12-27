"""Async GoalQueue delegation helpers and WhatsApp completion push-back (Pack A)."""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Mapping, Optional

import httpx

logger = logging.getLogger("jarvis_one.platform.async_delegation")

# Structural cues that strongly indicate a long-running background task rather than
# an instant everyday command. Kept broad and task-oriented (no fragile exact phrases).
_EXPLICIT_ASYNC_RE = re.compile(
    r"\b(in\s+the\s+background|run\s+(?:this\s+)?async(?:hronously)?|queue\s+(?:this|it|the\s+task)|"
    r"long[\s\-]running|overnight|when\s+(?:you(?:'re|\s+are)\s+)?done\s+(?:notify|message|text|ping|whatsapp)|"
    r"(?:notify|message|text|ping|whatsapp)\s+me\s+when\s+(?:it(?:'s|\s+is)\s+)?(?:done|finished|complete))\b",
    re.IGNORECASE,
)

_HEAVY_WORK_RE = re.compile(
    r"\b(deep\s+research|full\s+audit|security\s+audit|migrate|migration|refactor|"
    r"rebuild|compile\s+all|benchmark|scrape|crawl|backfill|batch\s+process|"
    r"full\s+test\s+suite|end[\s\-]to[\s\-]end|e2e\s+suite|fine[\s\-]?tune|"
    r"train\s+(?:a\s+)?model|index\s+all|download\s+all|entire\s+repo(?:sitory)?|"
    r"whole\s+codebase|entire\s+project|multi[\s\-]step|comprehensive\s+report)\b",
    re.IGNORECASE,
)

_ACTION_VERB_RE = re.compile(
    r"\b(build|implement|generate|rewrite|convert|analyze|compare|verify|audit|"
    r"deploy|install|migrate|refactor|research|summarize|test|fix|create|update|export)\b",
    re.IGNORECASE,
)

_BROAD_SCOPE_RE = re.compile(
    r"\b(all\s+files|all\s+modules|all\s+packages|all\s+tests|every\s+file|every\s+module|"
    r"across\s+the\s+(?:repo|codebase|project)|multiple\s+(?:files|modules|sources|sites|pages)|"
    r"end[\s\-]to[\s\-]end|from\s+scratch|detailed\s+report|literature\s+review)\b",
    re.IGNORECASE,
)

_STEP_LIST_RE = re.compile(r"(?:^|\n)\s*(?:\d+[\.\)]|[-*])\s+\S+", re.MULTILINE)
_SEQUENTIAL_CLAUSE_RE = re.compile(
    r"\b(?:and\s+then|after\s+that|once\s+(?:that|it)(?:'s|\s+is)\s+done|followed\s+by|finally)\b",
    re.IGNORECASE,
)


def should_delegate_async(
    prompt: str,
    timeout_s: Optional[float] = None,
    explicit: Optional[bool] = None,
) -> bool:
    """Return True when a goal should run asynchronously on DurableGoalQueue.

    Decision order:
      1. Honor an explicit boolean override if provided.
      2. Honor ``timeout_s >= 180`` (3+ minute budget).
      3. Detect explicit async/background intent, heavy multi-step/build/research/
         migration workloads, or clearly multi-stage task specifications.
    """
    if explicit is not None:
        return bool(explicit)

    if timeout_s is not None:
        try:
            if float(timeout_s) >= 180.0:
                return True
        except (TypeError, ValueError):
            pass

    text = str(prompt or "").strip()
    if len(text) < 15:
        return False

    if _EXPLICIT_ASYNC_RE.search(text):
        return True

    if _HEAVY_WORK_RE.search(text):
        return True

    action_hits = len(_ACTION_VERB_RE.findall(text))
    if action_hits >= 1 and _BROAD_SCOPE_RE.search(text):
        return True

    step_items = len(_STEP_LIST_RE.findall(text))
    if step_items >= 3:
        return True

    seq_clauses = len(_SEQUENTIAL_CLAUSE_RE.findall(text))
    if seq_clauses >= 2 and action_hits >= 2:
        return True

    if len(text) >= 260 and action_hits >= 3:
        return True

    return False


def build_whatsapp_completion_message(
    goal_id: str,
    title: str,
    status: str,
    summary: str,
    *,
    max_chars: int = 900,
) -> str:
    """Build a concise, capped human-readable WhatsApp completion message."""
    gid = str(goal_id or "unknown").strip() or "unknown"
    clean_status = str(status or "completed").strip().upper() or "COMPLETED"
    clean_title = " ".join(str(title or "").split()) or "(untitled goal)"
    clean_summary = " ".join(str(summary or "").split())

    limit = max(80, int(max_chars))
    if len(clean_title) > 120:
        clean_title = clean_title[:117].rstrip() + "..."

    header = f"[JARVIS {clean_status}] {gid}: {clean_title}"
    if not clean_summary:
        return header[:limit]

    body_prefix = "\n"
    remaining = limit - len(header) - len(body_prefix)
    if remaining <= 4:
        return header[:limit]

    if len(clean_summary) > remaining:
        clean_summary = clean_summary[: max(1, remaining - 3)].rstrip() + "..."

    return f"{header}{body_prefix}{clean_summary}"


def _normalize_whatsapp_target(recipient: str) -> str:
    raw = str(recipient or "").strip()
    if not raw:
        return ""
    if raw.lower().startswith("whatsapp:"):
        raw = raw.split(":", 1)[1].strip()
    if not raw:
        return ""
    if "@" in raw:
        return raw
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("00") and len(digits) > 2:
        digits = digits[2:]
    return f"{digits}@s.whatsapp.net" if digits else raw


def _extract_goal_summary(goal: Mapping[str, Any]) -> str:
    result = goal.get("result")
    if isinstance(result, Mapping):
        for key in ("final_answer", "summary", "message", "output"):
            val = str(result.get(key) or "").strip()
            if val:
                return val
    err = str(goal.get("error") or "").strip()
    if err:
        return f"Error: {err}"
    return str(goal.get("progress_note") or "").strip()


def notify_whatsapp_completion(
    goal: dict[str, Any],
    *,
    bridge_url: str = "http://127.0.0.1:18082",
    recipient: str = "",
    bridge_token: str = "",
    timeout_seconds: float = 5.0,
    transport: Any = None,
) -> dict[str, Any]:
    """Best-effort HTTP push-back to the local WhatsApp bridge (``POST /send``).

    Never fabricates success: returns ``{"ok": False, "reason": ...}`` when
    unconfigured, missing recipient/bridge URL, unreachable, or rejected.
    """
    if not isinstance(goal, Mapping):
        return {"ok": False, "reason": "invalid goal payload"}

    raw_recipient = str(recipient or "").strip()
    if not raw_recipient and str(goal.get("notify_channel") or "").strip().lower() == "whatsapp":
        raw_recipient = str(goal.get("notify_target") or "").strip()

    target = _normalize_whatsapp_target(raw_recipient)
    if not target:
        return {"ok": False, "reason": "whatsapp recipient not configured"}

    base_url = str(bridge_url or "").strip().rstrip("/")
    if not base_url or not base_url.startswith(("http://", "https://")):
        return {"ok": False, "reason": "invalid bridge_url"}

    token = str(
        bridge_token
        or os.environ.get("JARVIS_WHATSAPP_BRIDGE_TOKEN")
        or os.environ.get("WHATSAPP_BRIDGE_TOKEN")
        or ""
    ).strip()

    message = build_whatsapp_completion_message(
        goal_id=str(goal.get("goal_id") or ""),
        title=str(goal.get("goal") or ""),
        status=str(goal.get("status") or ""),
        summary=_extract_goal_summary(goal),
    )

    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    client_kwargs: dict[str, Any] = {"timeout": max(0.2, float(timeout_seconds))}
    if transport is not None:
        client_kwargs["transport"] = transport

    try:
        with httpx.Client(**client_kwargs) as client:
            resp = client.post(
                f"{base_url}/send",
                json={"to": target, "text": message},
                headers=headers,
            )
    except Exception as exc:  # noqa: BLE001
        reason = f"bridge unreachable: {type(exc).__name__}: {exc}"
        logger.debug("WhatsApp completion push-back failed: %s", reason)
        return {"ok": False, "reason": reason, "to": target}

    body: Any
    try:
        body = resp.json()
    except Exception:
        body = None

    if resp.status_code >= 400:
        detail = body.get("error") if isinstance(body, Mapping) else (resp.text or "")[:200]
        return {
            "ok": False,
            "reason": f"bridge HTTP {resp.status_code}" + (f": {detail}" if detail else ""),
            "status_code": resp.status_code,
            "to": target,
        }

    if isinstance(body, Mapping) and body.get("ok") is False:
        return {
            "ok": False,
            "reason": str(body.get("error") or body.get("reason") or "bridge reported ok=false"),
            "status_code": resp.status_code,
            "to": target,
        }

    msg_id = str(body.get("id") or "") if isinstance(body, Mapping) else ""
    return {
        "ok": True,
        "status_code": resp.status_code,
        "to": target,
        "message_id": msg_id,
        "text": message,
    }
