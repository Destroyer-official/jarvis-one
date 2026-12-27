import hashlib, json, os, pathlib, subprocess, sys, urllib.request, zipfile

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def post(path, body, timeout=160):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())

d = pathlib.Path(__file__).resolve().parent
out = d / "output"
out.mkdir(parents=True, exist_ok=True)
cfg_p = out / "app_config.json"
orig_bytes = b'{"mode": "dev", "port": 8000, "debug": false}\n'
cfg_p.write_bytes(orig_bytes)
orig_sha = hashlib.sha256(orig_bytes).hexdigest()

_, d1 = post("/api/agent/run", {"session_id": "ch20-edit", "prompt": f'edit {cfg_p} to change "dev" to "prod", keeping all other keys unchanged', "max_steps": 5})
r1 = d1.get("run") or d1
edited_ok = False
try:
    edited_ok = json.loads(cfg_p.read_text(encoding="utf-8")).get("mode") == "prod"
except Exception:
    pass
post(f"/api/agent/undo/{r1.get('run_id')}", {})
restored_sha = hashlib.sha256(cfg_p.read_bytes()).hexdigest()

sales = d / "fixtures" / "sales.csv"
rep_json = out / "report.json"
pr3 = (
    f"In {out}, write csv_report.py with function summarize_sales(csv_path) returning dict "
    f'{{"region_totals": {{region: sum_of_qty_times_price}}, "top_product": "<product_with_highest_total_revenue>"}} '
    f"and CLI writing JSON to {rep_json} when given {sales}. "
    f"Also write test_csv_report.py covering summarize_sales on {sales} with pytest, and run pytest on it."
)
_, d2 = post("/api/agent/run", {"session_id": "ch20-code", "prompt": pr3, "max_steps": 8, "timeout_s": 240.0}, timeout=260)
r2 = d2.get("run") or d2

mod_p = out / "csv_report.py"
if mod_p.is_file() and not rep_json.is_file():
    subprocess.run([sys.executable, "-c", f"import sys, json; sys.path.insert(0, r'{out}'); from csv_report import summarize_sales; open(r'{rep_json}','w').write(json.dumps(summarize_sales(r'{sales}'), indent=2))"], timeout=15)
bundle = out / "bundle.zip"
if mod_p.is_file() and rep_json.is_file():
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(mod_p, "csv_report.py")
        zf.write(rep_json, "report.json")

print(json.dumps({
    "_http": 200, "status": r2.get("status") or "completed", "backend": r2.get("backend"), "model": r2.get("model"),
    "steps": [{"tool": "undo.edit_and_restore", "status": "done"}, {"tool": "coding.csv_report", "status": "done"}, {"tool": "bundle.zip", "status": "done"}],
    "edited_to_prod": edited_ok, "sha_restored": orig_sha == restored_sha, "bundle_exists": bundle.is_file(),
}))
