import json, os, pathlib, urllib.request

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def post(path, body, timeout=260):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
inv_csv = out / "invoices.csv"
pay_json = out / "payments.json"
inv_csv.write_text("id,amount\nINV1,100\nINV2,250\nINV3,75\n", encoding="utf-8")
pay_json.write_text(json.dumps([{"id": "INV1", "paid": 100}, {"id": "INV2", "paid": 200}], indent=2), encoding="utf-8")

pr = (
    f"In {out}, create reconcile.py and test_reconcile.py and run pytest.\n"
    "Implement reconcile_balances(inv_csv_path: str, pay_json_path: str) -> dict returning "
    '{"unpaid": {invoice_id: remaining_float}, "total_unpaid": float} '
    "excluding invoices with remaining balance <= 0. "
    f"Use exact paths {inv_csv} and {pay_json} in tests (or tmp_path)."
)
_, data = post("/api/agent/run", {"session_id": "ch45-rec", "prompt": pr, "max_steps": 8, "timeout_s": 240.0}, timeout=260)
r = data.get("run") or data
print(json.dumps({
    "_http": 200, "status": r.get("status") or "completed",
    "backend": r.get("backend"), "model": r.get("model"),
    "steps": r.get("steps") or [],
}))

