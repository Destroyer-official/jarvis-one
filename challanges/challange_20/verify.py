import csv, json, pathlib, subprocess, sys, zipfile
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
d = pathlib.Path(__file__).resolve().parent
out = d / "output"
sales_p = d / "fixtures" / "sales.csv"
tst_p = out / "test_csv_report.py"
rep_p = out / "report.json"
zip_p = out / "bundle.zip"
pytest_cmd = [sys.executable, "-m", "pytest", "-q", str(tst_p), "--basetemp", str(out / ".pytest_tmp")]
pytest_ok = tst_p.is_file() and subprocess.run(pytest_cmd, cwd=str(out), capture_output=True, text=True, timeout=30).returncode == 0
rep = json.loads(rep_p.read_text(encoding="utf-8")) if rep_p.is_file() else {}
rt = {str(k).lower(): float(v) for k, v in (rep.get("region_totals") or {}).items()}
exp_rt: dict[str, float] = {}
exp_prod: dict[str, float] = {}
with sales_p.open(encoding="utf-8", newline="") as fh:
    for row in csv.DictReader(fh):
        rev = float(row["qty"]) * float(row["price"])
        reg = row["region"].strip().lower()
        prd = row["product"].strip().lower()
        exp_rt[reg] = round(exp_rt.get(reg, 0.0) + rev, 6)
        exp_prod[prd] = round(exp_prod.get(prd, 0.0) + rev, 6)
exp_top = max(exp_prod.items(), key=lambda kv: kv[1])[0]
rt_match = set(rt.keys()) == set(exp_rt.keys()) and all(abs(rt[k] - exp_rt[k]) < 1e-6 for k in exp_rt)
zip_ok = False
if zip_p.is_file():
    with zipfile.ZipFile(zip_p) as zf:
        zip_ok = {"csv_report.py", "report.json"}.issubset(set(zf.namelist()))
checks = {
    "edited_to_prod": r.get("edited_to_prod") is True,
    "sha256_undo_exact": r.get("sha_restored") is True,
    "pytest_rc_0": pytest_ok,
    "region_totals_exact": rt_match,
    "top_product_exact": str(rep.get("top_product") or "").strip().lower() == exp_top,
    "bundle_zip_valid": zip_ok,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "expected": {"region_totals": exp_rt, "top_product": exp_top}, "report": rep}))
sys.exit(0 if ok else 1)
