import asyncio, json, pathlib, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.settings import load_settings
from jarvis_one.plugins.system_watcher.plugin import SystemWatcherPlugin

out = pathlib.Path(__file__).resolve().parent / "output"
watch_dir = out / "watched"
watch_dir.mkdir(parents=True, exist_ok=True)
trig = watch_dir / "ch32_trigger.txt"

async def main():
    cfg = load_settings()
    cfg.setdefault("system_watcher", {})["paths"] = [str(watch_dir)]
    p = SystemWatcherPlugin()
    await p.setup(PluginContext(settings=cfg, events=EventBus()))
    p.watch_paths = [watch_dir]
    st = await p._tool_start(approved=True)
    await asyncio.sleep(0.5)
    trig.write_text("CH32_WATCH_EVENT_OK\n", encoding="utf-8")
    found = False
    events = []
    for _ in range(15):
        await asyncio.sleep(0.3)
        ev = await p._tool_events(limit=50)
        events = list(ev.get("events") or [])
        if any("ch32_trigger.txt" in json.dumps(e) for e in events):
            found = True
            break
    sp = await p._tool_stop(approved=True)
    return st, found, len(events), sp

st, found, ev_n, sp = asyncio.run(main())
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "plugin", "model": "system_watcher",
    "steps": [{"tool": "watcher.start", "status": "done"}, {"tool": "watcher.detect", "status": "done"}, {"tool": "watcher.stop", "status": "done"}],
    "started": bool(st.get("running") or st.get("watching") or st.get("allowed")),
    "event_detected": found,
    "event_count": ev_n,
    "stopped_ok": bool(sp.get("ok", True) is not False),
}))

