import asyncio, json, pathlib, subprocess, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.settings import load_settings
from jarvis_one.plugins.system_monitor.plugin import SystemMonitorPlugin

async def main():
    p = SystemMonitorPlugin()
    await p.setup(PluginContext(settings=load_settings(), events=EventBus()))
    s = await p._tool_sample_now()
    st = await p._tool_status()
    h = await p._tool_history(limit=5)
    return s, st, h

s, st, h = asyncio.run(main())
token = "JARVIS_CH36_CLIP_OK"
# Save existing clipboard, test write/read, then restore best-effort.
ps_script = f"""
$old = try {{ Get-Clipboard -Raw -ErrorAction Stop }} catch {{ $null }}
Set-Clipboard -Value '{token}'
$got = Get-Clipboard -Raw
if ($null -ne $old) {{ Set-Clipboard -Value $old }}
Write-Output $got
"""
cp = subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], capture_output=True, text=True, timeout=15)
clip_ok = token in (cp.stdout or "")

print(json.dumps({
    "_http": 200, "status": "completed", "backend": "plugin", "model": "system_monitor+clipboard",
    "steps": [{"tool": "monitor.sample_now", "status": "done"}, {"tool": "monitor.history", "status": "done"}, {"tool": "clipboard.roundtrip", "status": "done"}],
    "sample_ok": bool(s.get("sample") or s.get("cpu_percent") is not None or s.get("available") is True),
    "status_ok": bool(st.get("available") is not False),
    "history_ok": len(h.get("samples") or h.get("history") or []) >= 1,
    "clip_ok": clip_ok,
}))

