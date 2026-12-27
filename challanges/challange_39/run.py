import json, pathlib, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.biomimetic_memory import BiomimeticMemory
from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.sleep_compute import SleepTimeCompute

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
mem = MemoryAPI(settings={"memory": {"persist_directory": str(out / "mem")}})
mem.remember(session_id="ch39", user_input="My preferred editor is VS Code.", assistant_response="Noted: VS Code.", metadata={})
bm = BiomimeticMemory(db_path=out / "bio.sqlite")
stc = SleepTimeCompute(db_path=out / "working_brief.sqlite") if "db_path" in SleepTimeCompute.__init__.__code__.co_varnames else SleepTimeCompute()
brief = stc.compile_deterministic(mem)
t0 = time.perf_counter()
maint = stc.consolidate_and_maintain(mem, biomimetic=bm)
dt_ms = round((time.perf_counter() - t0) * 1000, 1)

print(json.dumps({
    "_http": 200, "status": "completed", "backend": "sleep_compute", "model": "SleepTimeCompute",
    "steps": [{"tool": "sleep.compile_deterministic", "status": "done"}, {"tool": "sleep.consolidate_and_maintain", "status": "done"}],
    "brief_is_dict": isinstance(brief, dict) and bool(brief),
    "maint_is_dict": isinstance(maint, dict) and bool(maint),
    "maint_ms": dt_ms,
    "maint_keys": sorted(maint.keys()) if isinstance(maint, dict) else [],
}))

