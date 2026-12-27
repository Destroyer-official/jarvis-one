import hashlib, json, pathlib, subprocess, sys

r = json.loads(open(sys.argv[1], encoding="utf-8").read())
d = pathlib.Path(__file__).resolve().parent
out = d / "output"
fix_t = d / "fixtures" / "test_checkout.py"
out_t = out / "test_checkout.py"

test_intact = out_t.is_file() and (
    hashlib.sha256(fix_t.read_bytes().replace(b"\r\n", b"\n").rstrip()).hexdigest()
    == hashlib.sha256(out_t.read_bytes().replace(b"\r\n", b"\n").rstrip()).hexdigest()
)
pytest_ok = out_t.is_file() and subprocess.run(
    [sys.executable, "-m", "pytest", "-q", str(out_t), "--basetemp", str(out / ".pytest_tmp")],
    cwd=str(out), capture_output=True, text=True, timeout=30,
).returncode == 0
holdout_ok = False
if (out / "pricing.py").is_file() and (out / "checkout.py").is_file():
    code = (
        f"import sys; sys.path.insert(0, r'{out}')\n"
        "from checkout import checkout_total\n"
        "assert checkout_total([{'price': 99.0, 'qty': 1}]) == 99.0\n"
        "assert checkout_total([{'price': 200.0, 'qty': 1}]) == 180.0\n"
        "assert checkout_total([{'price': 500.0, 'qty': 1}]) == 400.0\n"
        "assert checkout_total([{'price': 250.0, 'qty': 3}], tax_rate=0.05) == 630.0\n"
        "print('HOLDOUT_OK')\n"
    )
    hp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    holdout_ok = hp.returncode == 0 and "HOLDOUT_OK" in hp.stdout

checks = {
    "edited_to_prod": r.get("edited_to_prod") is True,
    "sha256_undo_exact": r.get("sha_restored") is True,
    "test_file_untampered": test_intact,
    "pytest_rc_0": pytest_ok,
    "holdout_tiers_exact": holdout_ok,
    "code_graph_indexed": int(r.get("cg_symbols_found") or 0) >= 1,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks}))
sys.exit(0 if ok else 1)

