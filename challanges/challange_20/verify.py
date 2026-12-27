import json, pathlib, subprocess, sys, zipfile
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
out = pathlib.Path(__file__).resolve().parent / "output"
tst_p = out / "test_csv_report.py"
rep_p = out / "report.json"
zip_p = out / "bundle.zip"
pytest_ok = tst_p.is_file() and subprocess.run([sys.executable, "-m", "pytest", "-q", str(tst_p)], cwd=str(out), capture_output=True, text=True, timeout=30).returncode == 0
rep = json.loads(rep_p.read_text(encoding="utf-8")) if rep_p.is_file() else {}
rt = {str(k).lower(): v for k, v in (rep.get("region_totals") or {}).items()}
zip_ok = False
if zip_p.is_file():
    with zipfile.ZipFile(zip_p) as zf:
        zip_ok = {"csv_report.py", "report.json"}.issubset(set(zf.namelist()))
checks = {
    "edited_to_prod": r.get("edited_to_prod") is True,
    "sha256_undo_exact": r.get("sha_restored") is True,
    "pytest_rc_0": pytest_ok,
    "region_totals_exact": rt.get("north") == 120 and rt.get("south") == 110 and rt.get("east") == 40,
    "top_product_gadget": str(rep.get("top_product") or "").lower() == "gadget",
    "bundle_zip_valid": zip_ok,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "report": rep}))
sys.exit(0 if ok else 1)
