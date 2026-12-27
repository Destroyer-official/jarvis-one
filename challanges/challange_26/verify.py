import json, pathlib, subprocess, sys

r = json.loads(open(sys.argv[1], encoding="utf-8").read())
out = pathlib.Path(__file__).resolve().parent / "output"
mod_p = out / "invoice_calc.py"
tst_p = out / "test_invoice_calc.py"
ocr_txt = str(r.get("ocr_text") or "")

pytest_ok = tst_p.is_file() and subprocess.run(
    [sys.executable, "-m", "pytest", "-q", str(tst_p), "--basetemp", str(out / ".pytest_tmp")],
    cwd=str(out), capture_output=True, text=True, timeout=30,
).returncode == 0

calc_ok = False
calc_res = {}
if mod_p.is_file():
    code = (
        f"import json, sys; sys.path.insert(0, r'{out}')\n"
        "from invoice_calc import parse_and_total\n"
        f"res = parse_and_total({ocr_txt!r})\n"
        "print(json.dumps(res))\n"
    )
    cp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    if cp.returncode == 0 and cp.stdout.strip():
        try:
            calc_res = json.loads(cp.stdout.strip().splitlines()[-1])
            gt = float(calc_res.get("grand_total") or 0)
            calc_ok = abs(gt - 280.0) < 1e-6
        except Exception:
            pass

checks = {
    "ocr_has_inv_id": "INV-2026-26" in ocr_txt,
    "no_think_tags": not r.get("has_think"),
    "detectors_3x_ok": bool(r.get("yolo_ok")) and bool(r.get("rfdetr_ok")) and bool(r.get("omni_ok")),
    "pytest_rc_0": pytest_ok,
    "grand_total_280": calc_ok,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "calc": calc_res}))
sys.exit(0 if ok else 1)

