import json, pathlib, subprocess, sys, zipfile
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
out = pathlib.Path(__file__).resolve().parent / "output"
mod_p = out / "rate_gate.py"
tst_p = out / "test_rate_gate.py"
zip_p = out / "boss50_bundle.zip"
pytest_ok = tst_p.is_file() and subprocess.run(
    [sys.executable, "-m", "pytest", "-q", str(tst_p), "--basetemp", str(out / ".pytest_tmp")],
    cwd=str(out), capture_output=True, text=True, timeout=30,
).returncode == 0
holdout_ok = False
holdout_err = ""
if mod_p.is_file():
    code = (
        f"import sys; sys.path.insert(0, r'{out}')\n"
        "from rate_gate import TokenBucket\n"
        "tb = TokenBucket(5, 2)\n"
        "assert all(tb.allow(1, now=0.0) for _ in range(5))\n"
        "assert tb.allow(1, now=0.0) is False\n"
        "assert tb.allow(2, now=1.0) is True\n"
        "assert tb.allow(1, now=1.0) is False\n"
        "print('HOLDOUT_OK')\n"
    )
    hp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    holdout_ok = hp.returncode == 0 and "HOLDOUT_OK" in hp.stdout
    holdout_err = (hp.stderr or hp.stdout).strip()[:200]
zip_ok = False
if zip_p.is_file():
    with zipfile.ZipFile(zip_p) as zf:
        zip_ok = {"rate_gate.py", "test_rate_gate.py", "research.md", "spec50_ocr.txt"}.issubset(set(zf.namelist()))
checks = {
    "research_has_url": int(r.get("url_count") or 0) >= 1,
    "memory_iso_and_cross": r.get("memory_iso_and_cross") is True,
    "ocr_has_spec": r.get("ocr_has_spec") is True,
    "undo_sha_ok": r.get("undo_sha_ok") is True,
    "pytest_rc_0": pytest_ok,
    "holdout_token_bucket": holdout_ok,
    "code_graph_ok": r.get("cg_ok") is True,
    "bundle_zip_valid": zip_ok,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "holdout_err": holdout_err}))
sys.exit(0 if ok else 1)

