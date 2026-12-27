import json, pathlib, subprocess, sys
out = pathlib.Path(__file__).resolve().parent / "output"
mod_p = out / "migrate_db.py"
tst_p = out / "test_migrate_db.py"
pytest_ok = tst_p.is_file() and subprocess.run(
    [sys.executable, "-m", "pytest", "-q", str(tst_p), "--basetemp", str(out / ".pytest_tmp")],
    cwd=str(out), capture_output=True, text=True, timeout=30,
).returncode == 0
holdout_ok = False
holdout_err = ""
if mod_p.is_file():
    code = (
        f"import shutil, sqlite3, sys; sys.path.insert(0, r'{out}')\n"
        "from migrate_db import migrate_v1_to_v2\n"
        f"db = r'{out / 'holdout_run.sqlite'}'; bk = r'{out / 'holdout_bak.sqlite'}'\n"
        f"shutil.copy2(r'{out / 'users_v1.sqlite'}', db)\n"
        "r1 = migrate_v1_to_v2(db, bk)\n"
        "r2 = migrate_v1_to_v2(db, bk)\n"
        "c = sqlite3.connect(db)\n"
        "cols = [x[1] for x in c.execute('PRAGMA table_info(users)').fetchall()]\n"
        "rows = c.execute('SELECT count(*) FROM users').fetchone()[0]\n"
        "chk = c.execute('PRAGMA integrity_check').fetchone()[0]\n"
        "c.close()\n"
        "assert 'email' in cols and rows == 3 and chk == 'ok', (cols, rows, chk, r1, r2)\n"
        "print('HOLDOUT_OK')\n"
    )
    hp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    holdout_ok = hp.returncode == 0 and "HOLDOUT_OK" in hp.stdout
    holdout_err = (hp.stderr or hp.stdout).strip()[:200]
checks = {"pytest_rc_0": pytest_ok, "holdout_migration_idempotent": holdout_ok}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "holdout_err": holdout_err}))
sys.exit(0 if ok else 1)

