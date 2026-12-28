"""Deterministic fast-path worklist planner for common desktop and system actions."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping, Optional

from .models import WorklistStep
from .prompts_and_schemas import _CLOSE_APP, _DOWNLOAD_REQUEST


def try_fast_plan(
    goal: str,
    by_name: Mapping[str, Mapping[str, Any]],
) -> Optional[tuple[str, list[WorklistStep]]]:
    """0 ms deterministic fast-path for clean single-intent OS & read-only commands."""
    raw_clean = re.sub(r"\s+", " ", (goal or "").strip()).rstrip("?.!")
    text = raw_clean.lower()
    if not text or len(text) > 360:
        return None

    def _make(tool: str, title: str, arguments: Optional[dict[str, Any]] = None) -> Optional[tuple[str, list[WorklistStep]]]:
        meta = by_name.get(tool)
        if meta is None:
            return None
        return title, [
            WorklistStep(
                id=1,
                title=title,
                tool=tool,
                arguments=dict(arguments or {}),
                safety=str(meta.get("safety") or "safe"),
            )
        ]

    close = _CLOSE_APP.fullmatch(text)
    if close and close["app"] not in {"it", "this", "that", "all", "the", "my", "browser", "window", "app"}:
        return _make("system.close_app", f"Close the {close['app']} window", {"app": close["app"]})
    if _DOWNLOAD_REQUEST.fullmatch(text):
        method = "fast.com" if "fast.com" in text else "powershell" if "powershell" in text else "auto"
        return _make("system.download_speed", "Measure download speed", {"method": method})
    if (
        (
            re.search(r"\btoday(?:'s)?\b", text)
            and re.search(r"\b(?:date|day)\b", text)
            and not re.search(r"\b(?:how(?:'s|s|\s+is)\s+it\s+going|how\s+are\s+you|u\s+there|meeting|exam|tonight)\b", text)
        )
        or re.fullmatch(r"what\s+day\s+is\s+it(?:\s+today)?", text)
    ):
        return _make("system.time", "Check today's exact date")

    # Combined OS/CPU/RAM/disk telemetry (system.info includes OS, CPU, RAM, and all fixed drives)
    if (
        re.fullmatch(
            r"(?:please\s+)?(?:check|show|get|tell\s+me)\s+(?:my\s+|the\s+)?(?:os(?:\s+info)?|system(?:\s+info)?|cpu|ram|memory|(?:free\s+)?disk\s+space(?:\s+on\s+[a-z]:(?:\s*(?:,|and)\s*[a-z]:)*)?|disks?)"
            r"(?:\s*(?:,\s*and|,|and)\s*(?:os(?:\s+info)?|system(?:\s+info)?|cpu|ram|memory|(?:free\s+)?disk\s+space(?:\s+on\s+[a-z]:(?:\s*(?:,|and)\s*[a-z]:)*)?|disks?|storage)){1,4}",
            text,
        )
        or (
            "system.info" in by_name
            and re.search(r"\bcpu\b", text)
            and re.search(r"\b(?:ram|memory)\b", text)
            and re.search(r"\b(?:disk|storage|free\s+space)\b", text)
            and not re.search(r"\b(?:process(?:es)?|kill|stop|close|delete|remove|write|create|save|file|don't|do\s+not)\b", text)
        )
    ):
        return _make("system.info", "Check OS, CPU, RAM, and disk info")

    # Combined PC slowdown / CPU + RAM + top N processes telemetry
    if (
        "system.info" in by_name
        and "system.processes" in by_name
        and re.search(r"\b(?:cpu|ram|memory)\b", text)
        and re.search(r"\bprocess(?:es)?\b", text)
        and not re.search(r"\b(?:kill|stop|close|end|restart|terminate|delete|remove)\b", text)
    ):
        n_m = re.search(r"\btop\s+(\d{1,2})\b", text)
        lim = max(1, min(20, int(n_m.group(1)))) if n_m else 5
        sort_by = "cpu" if (re.search(r"\bcpu[-\s]*(?:hungry|heavy|using|usage)\b", text) and not re.search(r"\b(?:mem|memory|ram)[-\s]*(?:hungry|heavy|using|usage)\b", text)) else "memory"
        return (
            f"Check CPU, RAM, and top {lim} {sort_by} processes",
            [
                WorklistStep(
                    id=1,
                    title="Check CPU, RAM, and disk usage",
                    tool="system.info",
                    arguments={},
                    safety=str(by_name["system.info"].get("safety") or "safe"),
                ),
                WorklistStep(
                    id=2,
                    title=f"List top {lim} processes by {sort_by}",
                    tool="system.processes",
                    arguments={"sort_by": sort_by, "limit": lim},
                    safety=str(by_name["system.processes"].get("safety") or "safe"),
                ),
            ],
        )

    # Direct HTTPS file/executable download to explicit local path (+ optional --version check)
    dl_url_m = re.search(r"(https://[^\s\"'(),;<>]+)", raw_clean)
    dl_dst_m = re.search(r"\b(?:into|to)\s+([A-Za-z]:[\\/][^\s\"',;]+)", raw_clean, re.IGNORECASE)
    if (
        dl_url_m
        and dl_dst_m
        and "exec_python" in by_name
        and re.search(r"\b(?:download|fetch|save)\b", text)
        and not re.search(r"\b(?:delete|remove|uninstall|trash|rm)\b", text)
    ):
        dl_url = dl_url_m.group(1).rstrip(").,;")
        dl_dst = dl_dst_m.group(1).rstrip(").,;")
        dl_code = (
            "import os, urllib.request\n"
            f"url = {dl_url!r}\n"
            f"dst = {dl_dst!r}\n"
            "os.makedirs(os.path.dirname(dst), exist_ok=True)\n"
            "req = urllib.request.Request(url, headers={'User-Agent': 'JARVIS-ONE/1.0'})\n"
            "with urllib.request.urlopen(req, timeout=90) as r, open(dst, 'wb') as f:\n"
            "    data = r.read()\n"
            "    f.write(data)\n"
            "print(f'DOWNLOADED {dst} bytes={len(data)}')\n"
        )
        dl_steps = [
            WorklistStep(
                id=1,
                title=f"Download {Path(dl_dst).name}",
                tool="exec_python",
                arguments={"code": dl_code},
                safety=str(by_name["exec_python"].get("safety") or "caution"),
            )
        ]
        if re.search(r"--version\b", raw_clean, re.I) and "system.shell" in by_name:
            esc_dst = dl_dst.replace("'", "''")
            dl_steps.append(
                WorklistStep(
                    id=2,
                    title=f"Verify {Path(dl_dst).name} --version",
                    tool="system.shell",
                    arguments={"command": f"& '{esc_dst}' --version"},
                    safety=str(by_name["system.shell"].get("safety") or "dangerous"),
                )
            )
        return f"Download and verify {Path(dl_dst).name}", dl_steps

    # Active window UIA tree inspection
    if re.search(r"\b(?:automation\.ui_tree|ui\s+tree|ui\s+controls|accessibility\s+tree)\b", text) and not re.search(
        r"\b(?:click|type|press|set_text|toggle|select|invoke|and\s+then|then)\b", text
    ):
        return _make("automation.ui_tree", "Inspect foreground window UI controls")

    # Explicit single-path delete (still enforced by _needs_approval / Smart-Delete-Only!)
    del_m = re.fullmatch(
        r"(?:please\s+)?(?:delete|remove)\s+(?:the\s+)?(?:empty\s+(?:directory|dir|folder)|0-byte\s+file|zero-byte\s+file|temp\s+file|cache\s+(?:directory|dir|folder)|folder|directory|dir|file)\s+"
        r"([A-Za-z]:[\\/][^\s\"']+)(?:\s+using\s+(?:system\.shell|powershell|pwsh))?",
        raw_clean,
        re.IGNORECASE,
    )
    if del_m and "system.shell" in by_name:
        target_path = del_m.group(1).strip().rstrip(".,;")
        escaped = target_path.replace("'", "''")
        return _make(
            "system.shell",
            f"Delete {Path(target_path).name or target_path}",
            {"command": f"Remove-Item -LiteralPath '{escaped}' -Recurse -Force"},
        )

    # Explicit single-file write with literal text
    write_m = re.fullmatch(
        r"(?:please\s+)?write\s+(?:the\s+)?(?:exact\s+)?text\s+(['\"])(.+?)\1\s+to\s+([A-Za-z]:[\\/][^\s\"']+)(?:\s+and\s+confirm)?",
        raw_clean,
        re.IGNORECASE,
    )
    if write_m and "system.file_write" in by_name:
        w_content = write_m.group(2)
        w_path = write_m.group(3).strip().rstrip(".,;")
        return _make(
            "system.file_write",
            f"Write text to {Path(w_path).name}",
            {"path": w_path, "content": w_content},
        )

    # Explicit single-command system.shell invocation (e.g. version query)
    shell_m = re.fullmatch(
        r"(?:please\s+)?use\s+system\.shell\s+to\s+run\s+(.+?)(?:\s+and\s+(?:reply|return|print|show)(?:\s+with)?\s+.*)?",
        raw_clean,
        re.IGNORECASE,
    )
    if shell_m and "system.shell" in by_name:
        sh_cmd = shell_m.group(1).strip().strip("`")
        if sh_cmd and not re.search(r"\b(?:remove-item|del|erase|rm|rmdir)\b", sh_cmd, re.I):
            return _make("system.shell", f"Run shell command: {sh_cmd[:48]}", {"command": sh_cmd})

    # Compound goals go to the full planner
    if re.search(r"\b(and|then|after|edit|delete|remove|trash|send|whatsapp|research)\b", text):
        if "files and folders" not in text:
            return None

    # Single desktop app launch (e.g. "open notepad", "launch calculator")
    open_app = re.fullmatch(
        r"(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?([a-zA-Z][a-zA-Z0-9 .+-]{1,30}?)(?:\s+app)?",
        raw_clean,
        re.IGNORECASE,
    )
    if open_app and not re.search(r"https?://|\.[a-zA-Z0-9]{1,5}\b", open_app.group(1)):
        app_target = open_app.group(1).strip()
        if app_target.lower() not in {"it", "this", "that", "url", "link", "site", "page", "file", "folder", "terminal", "browser"}:
            return _make("system.open", f"Open {app_target}", {"target": app_target})

    # Power actions (0 ms instead of ~60s planner swap)
    if re.fullmatch(r"(?:please\s+)?(?:put\s+(?:my\s+|the\s+)?pc\s+to\s+sleep|sleep\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|system)|sleep)", text):
        return _make("system.power", "Sleep PC", {"action": "sleep"})
    if re.fullmatch(r"(?:please\s+)?hibernate(?:\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|system))?", text):
        return _make("system.power", "Hibernate PC", {"action": "hibernate"})
    if re.fullmatch(r"(?:please\s+)?(?:restart|reboot)(?:\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|system))?", text):
        return _make("system.power", "Restart PC", {"action": "restart"})
    if re.fullmatch(r"(?:please\s+)?(?:shutdown|shut\s+down|turn\s+off)(?:\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|system))?", text):
        return _make("system.power", "Shutdown PC", {"action": "shutdown"})
    if re.fullmatch(r"(?:please\s+)?(?:log\s*off|sign\s+out)", text):
        return _make("system.power", "Log off", {"action": "logoff"})
    if re.fullmatch(r"(?:please\s+)?lock(?:\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|screen|workstation))?", text):
        return _make("system.power", "Lock PC", {"action": "lock"})

    # Volume shortcuts
    if re.fullmatch(r"(?:please\s+)?mute(?:\s+(?:the\s+)?(?:volume|sound|audio))?", text):
        return _make("system.volume_set", "Mute volume", {"action": "mute"})
    if re.fullmatch(r"(?:please\s+)?unmute(?:\s+(?:the\s+)?(?:volume|sound|audio))?", text):
        return _make("system.volume_set", "Unmute volume", {"action": "unmute"})
    vol_match = re.fullmatch(r"(?:please\s+)?set\s+(?:the\s+)?volume\s+(?:to\s+)?(\d{1,3})%?", text)
    if vol_match:
        lvl = max(0, min(100, int(vol_match.group(1))))
        return _make("system.volume_set", f"Set volume to {lvl}%", {"action": "set", "level": lvl})

    # Create folder in Desktop / Downloads / Documents / Pictures / Music / Videos (handles typos like "foldr" and trailing "using cmd")
    mkdir_m1 = re.fullmatch(
        r"(?:please\s+)?(?:create|make)\s+(?:a\s+)?(?:new\s+)?fold(?:er|r)\s+(?:named?\s+)?([a-zA-Z0-9._-]+)\s+(?:on|in)\s+(?:my\s+|the\s+)?(desktop|documents|downloads|pictures|music|videos)(?:\s+using\s+(?:cmd|command\s+prompt|powershell|pwsh|terminal|shell))?",
        raw_clean,
        re.IGNORECASE,
    )
    mkdir_m2 = re.fullmatch(
        r"(?:please\s+)?(?:create|make)\s+(?:a\s+)?(?:new\s+)?([a-zA-Z0-9._-]+)\s+(?:name(?:d)?\s+)?fold(?:er|r)\s+(?:on|in)\s+(?:my\s+|the\s+)?(desktop|documents|downloads|pictures|music|videos)(?:\s+using\s+(?:cmd|command\s+prompt|powershell|pwsh|terminal|shell))?",
        raw_clean,
        re.IGNORECASE,
    )
    mkdir_m = mkdir_m1 or mkdir_m2
    if mkdir_m:
        fname = mkdir_m.group(1).strip()
        folder_key = mkdir_m.group(2).lower()
        real_target = Path.home() / folder_key.capitalize() / fname
        return _make("system.mkdir", f"Create folder {fname} on {folder_key.capitalize()}", {"path": str(real_target)})

    # Explicit read/print PowerShell command -> persistent pwsh 7.x worker (safety guard still enforced in tool)
    ps_m = re.fullmatch(
        r"(?:please\s+)?run\s+(?:powershell|pwsh)(?:\s+command)?\s+to\s+(?:print|output|show|get|echo)\s+([^\r\n;]+)",
        raw_clean,
        re.IGNORECASE,
    )
    if (
        ps_m
        and "system.shell" in by_name
        and not re.search(r"\b(?:remove-item|del|rm|rmdir|erase|format|stop-process|taskkill|set-content|out-file|invoke-webrequest|iwr|iex|invoke-expression)\b", ps_m.group(1), re.I)
    ):
        expr = ps_m.group(1).strip()
        cmd = expr if expr.lower().startswith(("get-", "write-", "select-", "measure-", "test-")) else f"Write-Output ({expr})"
        return _make("system.shell", f"Run PowerShell: {expr[:48]}", {"command": cmd})

    # Screenshot
    if re.fullmatch(r"(?:please\s+)?(?:take\s+a\s+|capture\s+)?screenshot(?:\s+of\s+(?:my|the)\s+screen)?", text):
        return _make("automation.screenshot", "Take screenshot")

    if re.search(r"\b(create|write|run|execute|screenshot)\b", text):
        return None

    # General installed apps inventory (handles "list the installed apps on my PC", etc.)
    if re.fullmatch(
        r"(?:please\s+)?(?:list|show|get|check|what\s+are)\s+(?:all\s+)?(?:the\s+)?(?:my\s+)?installed\s+(?:apps|applications|programs|software)(?:\s+(?:on|in)\s+(?:my|this)\s+(?:pc|computer|system|machine|laptop))?",
        text,
    ):
        return _make("system.apps_installed", "List installed applications", {})

    if re.fullmatch(r"(?:check\s+|show\s+|get\s+)?windows\s+defender\s+status(?:\s+honestly)?", text):
        return _make("system.defender_status", "Check Windows Defender status")
    if re.fullmatch(r"(?:what(?:'s|\s+is)?\s+(?:the\s+)?(?:current\s+|local\s+)?time(?:\s+(?:right\s+)?now)?|what\s+time\s+is\s+it(?:\s+(?:right\s+)?now)?|(?:current|local|check|tell\s+me\s+(?:the\s+)?)\s*time)", text):
        return _make("system.time", "Check local time")
    if re.fullmatch(r"(?:check\s+|show\s+|get\s+)?(?:my\s+)?(?:disk\s+(?:space|usage)|storage(?:\s+usage)?|disks)", text):
        return _make("system.disks", "Check disk usage")
    if re.fullmatch(r"(?:check\s+|show\s+|get\s+)?(?:my\s+)?(?:system\s+info|os\s+info|os\s+version|pc\s+specs)", text):
        return _make("system.info", "Check OS and system info")
    if re.fullmatch(r"(?:list\s+|show\s+|check\s+)?(?:my\s+)?(?:running\s+)?processes", text):
        return _make("system.processes", "List running processes")
    drive_match = re.fullmatch(
        r"(?:list|show|scan)\s+(?:all\s+)?(?:the\s+)?files(?:\s+and\s+folders)?\s+(?:in|on)\s+([a-zA-Z]):\\?(?:\s+drive)?",
        raw_clean,
        re.IGNORECASE,
    )
    if drive_match:
        drv = f"{drive_match.group(1).upper()}:\\"
        return _make("system.files", f"List files on {drv}", {"folder": drv})
    folder_match = re.fullmatch(
        r"(?:list|show)\s+(?:all\s+)?(?:the\s+)?files(?:\s+and\s+folders)?\s+(?:in|on)\s+(?:my\s+|the\s+)?(home|desktop|documents|downloads|pictures|music|videos|artifacts)(?:\s+(?:folder|directory|dir))?",
        text,
    )
    if folder_match:
        folder = folder_match.group(1)
        return _make("system.files", f"List files in {folder}", {"folder": folder})
    return None
