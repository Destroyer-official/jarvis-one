import json, pathlib, shutil, subprocess, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.code_graph import CodeGraph

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
needle = "jarvis_ch35_unique_probe_20261227.txt"
(out / needle).write_text("ok\n", encoding="utf-8")

es_candidates = [
    pathlib.Path(__file__).resolve().parents[2] / "artifacts" / "tools" / "es" / "es.exe",
    pathlib.Path(__file__).resolve().parents[2] / "artifacts" / "tools" / "everything" / "es.exe",
]
which_es = shutil.which("es")
if which_es:
    es_candidates.insert(0, pathlib.Path(which_es))
es_path = next((str(p) for p in es_candidates if p.is_file()), str(es_candidates[0]))
es_ok = False
es_ms = -1.0
if pathlib.Path(es_path).is_file():
    t0 = time.perf_counter()
    ep = subprocess.run([es_path, "-n", "5", needle], capture_output=True, text=True, timeout=10)
    es_ms = round((time.perf_counter() - t0) * 1000, 1)
    es_ok = ep.returncode == 0 and needle in (ep.stdout or "")

t1 = time.perf_counter()
py_hits = [str(p) for p in pathlib.Path(__file__).resolve().parents[1].rglob(needle)]
py_ms = round((time.perf_counter() - t1) * 1000, 1)

cg = CodeGraph()
syms = cg.search_symbols("WorklistOrchestrator", limit=5)

print(json.dumps({
    "_http": 200, "status": "completed", "backend": "pc_search+code_graph", "model": "es+ast",
    "steps": [{"tool": "search.files", "status": "done"}, {"tool": "code_graph.search_symbols", "status": "done"}],
    "es_present": pathlib.Path(es_path).is_file(),
    "es_found": es_ok,
    "es_ms": es_ms,
    "py_fallback_found": len(py_hits) >= 1,
    "py_ms": py_ms,
    "code_graph_found": len(syms) >= 1,
}))

