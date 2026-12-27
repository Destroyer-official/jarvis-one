import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.biomimetic_memory import BiomimeticMemory, SurprisalGate

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
bm = BiomimeticMemory(db_path=out / "bio.sqlite")
gate = SurprisalGate()
g_ok = hasattr(gate, "evaluate")

bm.add_triple("gateway", "listens_on", "port_8000", wing="world")
bm.add_triple("gateway", "listens_on", "port_9091", wing="world")
bm.add_triple("port_9091", "protected_by", "bearer_token", wing="world")
qt = bm.query_triples(subject="gateway")
qt_txt = json.dumps(qt, default=str)
qt2 = bm.query_triples(subject="port_9091")
qt2_txt = json.dumps(qt2, default=str)

print(json.dumps({
    "_http": 200, "status": "completed", "backend": "biomimetic", "model": "BiomimeticMemory",
    "steps": [{"tool": "bio.add_triple", "status": "done"}, {"tool": "bio.query_triples", "status": "done"}],
    "gate_ok": g_ok,
    "has_new_port": "port_9091" in qt_txt,
    "has_hop2": "bearer_token" in qt2_txt,
    "recalled_count": len(qt) if isinstance(qt, list) else 0,
}))
