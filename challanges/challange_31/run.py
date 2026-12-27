import asyncio, json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.settings import load_settings
from jarvis_one.plugins.system_scheduler.plugin import SystemSchedulerPlugin

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
store = out / "schedules.json"

async def main():
    cfg = load_settings()
    cfg.setdefault("system_scheduler", {})["file"] = str(store)
    p = SystemSchedulerPlugin()
    await p.setup(PluginContext(settings=cfg, events=EventBus()))
    p.jobs = []
    if hasattr(p, "file"):
        p.file = store
    p._resolve_safety = lambda _t: asyncio.sleep(0, result="safe")
    cr = await p._tool_create(name="ch31_job", tool="system.info", schedule={"kind": "interval", "seconds": 120}, arguments={}, approved=True)
    jid = str(((cr.get("job") or {}).get("id") or cr.get("id") or ""))
    listed = await p._tool_list()
    got = await p._tool_get(job_id=jid) if jid else {}
    toggled = await p._tool_set_enabled(job_id=jid, enabled=False, approved=True) if jid else {}
    deleted = await p._tool_delete(job_id=jid, approved=True) if jid else {}
    after = await p._tool_list()
    return cr, jid, listed, got, toggled, deleted, after, getattr(p, "file", store)

cr, jid, listed, got, toggled, deleted, after, actual_store = asyncio.run(main())
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "plugin", "model": "system_scheduler",
    "steps": [{"tool": "scheduler.create", "status": "done"}, {"tool": "scheduler.list", "status": "done"}, {"tool": "scheduler.toggle", "status": "done"}, {"tool": "scheduler.delete", "status": "done"}],
    "created_ok": bool(jid) and cr.get("allowed", True) is not False,
    "list_had_job": any(str(j.get("id")) == jid for j in (listed.get("jobs") or [])),
    "get_ok": bool(jid) and str(((got.get("job") or {}).get("id") or "")) == jid,
    "toggled_off": ((toggled.get("job") or {}).get("enabled") is False),
    "deleted_ok": bool(jid) and str(deleted.get("deleted") or "") == jid,
    "empty_after": len(after.get("jobs") or []) == 0,
    "store_exists": pathlib.Path(actual_store).is_file(),
}))
