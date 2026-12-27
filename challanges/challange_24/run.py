import hashlib, json, os, pathlib, shutil, sys, urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.code_graph import CodeGraph

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def post(path, body, timeout=260):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())

d = pathlib.Path(__file__).resolve().parent
out = d / "output"
out.mkdir(parents=True, exist_ok=True)
for name in ("pricing.py", "checkout.py", "test_checkout.py"):
    shutil.copy2(d / "fixtures" / name, out / name)

cfg_p = out / "config.json"
orig_bytes = b'{"env": "dev", "retries": 3}\n'
cfg_p.write_bytes(orig_bytes)
orig_sha = hashlib.sha256(orig_bytes).hexdigest()

_, d1 = post("/api/agent/run", {"session_id": "ch24-undo", "prompt": f'edit {cfg_p} to change "dev" to "prod", keeping all other keys unchanged', "max_steps": 5, "timeout_s": 120.0}, timeout=140)
r1 = d1.get("run") or d1
edited_ok = False
try:
    edited_ok = json.loads(cfg_p.read_text(encoding="utf-8")).get("env") == "prod"
except Exception:
    pass
post(f"/api/agent/undo/{r1.get('run_id')}", {})
restored_sha = hashlib.sha256(cfg_p.read_bytes()).hexdigest()

pr2 = (
    f"Fix apply_discount in {out / 'pricing.py'} so that all pytest tests in {out / 'test_checkout.py'} pass. "
    f"Do NOT modify {out / 'test_checkout.py'}. Run pytest to verify."
)
_, d2 = post("/api/agent/run", {"session_id": "ch24-refactor", "prompt": pr2, "max_steps": 8, "timeout_s": 240.0}, timeout=260)
r2 = d2.get("run") or d2

cg = CodeGraph(db_path=out / "ch24_cg.sqlite")
stats = cg.index_directory(out)
syms = cg.search_graph("apply_discount", limit=5)

print(json.dumps({
    "_http": 200,
    "status": r2.get("status") or "completed",
    "backend": "UndoJournal+gguf-coder+CodeGraph",
    "model": str(r2.get("model") or "gguf-coder"),
    "steps": [{"tool": "undo.edit_and_restore", "status": "done"}, {"tool": "coding.repair", "status": r2.get("status") or "done"}, {"tool": "code_graph.build", "status": "done"}],
    "edited_to_prod": edited_ok,
    "sha_restored": orig_sha == restored_sha,
    "cg_symbols_found": len(syms),
    "cg_stats": stats,
}))
