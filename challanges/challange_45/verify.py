import json, pathlib, subprocess, sys

out = pathlib.Path(__file__).resolve().parent / "output"
mod_p = out / "reconcile.py"
tst_p = out / "test_reconcile.py"
pytest_ok = tst_p.is_file() and subprocess.run(
    [sys.executable, "-m", "pytest", "-q", str(tst_p), "--basetemp", str(out / ".pytest_tmp")],
    cwd=str(out), capture_output=True, text=True, timeout=30,
).returncode == 0
holdout_ok = False
holdout_err = ""
if mod_p.is_file():
    code = (
        f"import sys; sys.path.insert(0, r'{out}')\n"
        "from reconcile import reconcile_balances\n"
        f"res = reconcile_balances(r'{out / 'invoices.csv'}', r'{out / 'payments.json'}')\n"
        "assert res['unpaid'] == {'INV2': 50.0, 'INV3': 75.0} or {k: float(v) for k, v in res['unpaid'].items()} == {'INV2': 50.0, 'INV3': 75.0}, res\n"
        "assert abs(float(res['total_unpaid']) - 125.0) < 1e-6, res\n"
        "print('HOLDOUT_OK')\n"
    )
    hp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    holdout_ok = hp.returncode == 0 and "HOLDOUT_OK" in hp.stdout
    holdout_err = (hp.stderr or hp.stdout).strip()[:200]
checks = {"module_exists": mod_p.is_file(), "pytest_rc_0": pytest_ok, "holdout_reconcile_125": holdout_ok}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "holdout_err": holdout_err}))
sys.exit(0 if ok else 1)

