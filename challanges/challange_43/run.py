import json, pathlib, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.semantic_router import SemanticRouter

sr = SemanticRouter()
queries = [
    "check CPU and RAM usage",
    "search the web for latest Python release",
    "write a Python function and run pytest",
    "remember my favorite editor is VS Code",
    "open calculator app",
    "take a screenshot of my desktop",
]
lats = []
hits = 0
details = []
for q in queries:
    t0 = time.perf_counter()
    m = sr.route(q)
    dt = (time.perf_counter() - t0) * 1000
    lats.append(dt)
    ok = m is not None
    if ok:
        hits += 1
    details.append({"q": q[:30], "hit": getattr(m, "name", None) or getattr(m, "route", None) or str(m)[:40], "ms": round(dt, 2)})

avg_ms = round(sum(lats) / len(lats), 2)
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "layer0", "model": "SemanticRouter",
    "steps": [{"tool": "semantic_router.route", "status": "done"}],
    "hits": hits, "total": len(queries), "avg_ms": avg_ms, "details": details,
}))

