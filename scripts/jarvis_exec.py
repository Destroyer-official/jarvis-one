r"""Headless one-shot CLI runner for JARVIS v2.2 (/api/chat/stream).

Usage:
  .\artifacts\venv\Scripts\python.exe scripts\jarvis_exec.py "<prompt>" [--plan] [--effort fast|deep]

Prints live tool/thinking progress to stderr and ONLY the final clean answer to stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def _resolve_gateway_token() -> str:
    tok = str(os.environ.get("JARVIS_GATEWAY_TOKEN") or "").strip()
    if tok:
        return tok
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("JARVIS_GATEWAY_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JARVIS headless one-shot CLI runner")
    parser.add_argument("prompt", help="Prompt or task to execute")
    parser.add_argument("--plan", action="store_true", help="Enable read-only Plan mode (plan_only=True)")
    parser.add_argument("--effort", choices=["fast", "deep"], default="fast", help="Reasoning effort budget")
    parser.add_argument("--url", default="http://127.0.0.1:8000/api/chat/stream", help="Gateway stream endpoint")
    parser.add_argument("--session-id", default="cli:exec", help="Session ID")
    args = parser.parse_args(argv)

    payload = {
        "session_id": args.session_id,
        "message": args.prompt,
        "mode": "auto",
        "plan_only": bool(args.plan),
        "effort": args.effort,
        "auto_approve_caution": True,
    }
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    token = _resolve_gateway_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(
        args.url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    tokens: list[str] = []
    final_response = ""
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data: "):
                    continue
                try:
                    ev = json.loads(line[6:])
                except json.JSONDecodeError:
                    continue
                etype = ev.get("type")
                if etype == "thinking":
                    txt = str(ev.get("text") or "").strip()
                    if txt:
                        print(f"[thinking] {txt[:120]}", file=sys.stderr, flush=True)
                elif etype == "tool_start":
                    print(f"[tool:start] {ev.get('tool')} ({ev.get('step')})", file=sys.stderr, flush=True)
                elif etype == "tool_done":
                    print(
                        f"[tool:{ev.get('status')}] {ev.get('tool')} ({ev.get('duration_ms', 0)}ms)",
                        file=sys.stderr,
                        flush=True,
                    )
                elif etype == "token":
                    tokens.append(str(ev.get("text") or ""))
                elif etype == "done":
                    final_response = str(ev.get("response") or "")
                elif etype == "error":
                    print(f"[error] {ev.get('error') or ev}", file=sys.stderr, flush=True)
                    return 1
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"HTTP {exc.code}: {body}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"jarvis_exec error: {exc}", file=sys.stderr)
        return 1

    output = (final_response or "".join(tokens)).strip()
    if output:
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
