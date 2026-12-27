import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.memory_api import MemoryAPI

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
mem = MemoryAPI(settings={"memory": {"persist_directory": str(out / "mem")}})
secret = "COBALT_FALCON_CH37_9842"
mem.remember(session_id="ch37_alpha", user_input="What is the vault codename?", assistant_response=f"The vault codename is {secret}.", metadata={})

iso = mem.recall(session_id="ch37_beta", query="vault codename")
cross = mem.recall(session_id="ch37_beta", query="vault codename", cross_session=True)
same = mem.recall(session_id="ch37_alpha", query="vault codename")

iso_txt = json.dumps(iso, default=str)
cross_txt = json.dumps(cross, default=str)
same_txt = json.dumps(same, default=str)

print(json.dumps({
    "_http": 200, "status": "completed", "backend": "memory", "model": "MemoryAPI",
    "steps": [{"tool": "memory.remember", "status": "done"}, {"tool": "memory.recall_isolated", "status": "done"}, {"tool": "memory.recall_cross", "status": "done"}],
    "same_session_recalled": secret in same_txt,
    "isolated_no_leak": secret not in iso_txt,
    "cross_session_recalled": secret in cross_txt,
}))

