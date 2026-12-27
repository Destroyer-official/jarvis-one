import json, pathlib, subprocess, sys, zipfile

r = json.loads(open(sys.argv[1], encoding="utf-8").read())
out = pathlib.Path(__file__).resolve().parent / "output"
mod_p = out / "task_store.py"
tst_p = out / "test_task_store.py"
zip_p = out / "boss30_bundle.zip"

pytest_ok = tst_p.is_file() and subprocess.run(
    [sys.executable, "-m", "pytest", "-q", str(tst_p), "--basetemp", str(out / ".pytest_tmp")],
    cwd=str(out), capture_output=True, text=True, timeout=30,
).returncode == 0
holdout_ok = False
holdout_err = ""
if mod_p.is_file():
    code = (
        f"import sqlite3, sys, pathlib; sys.path.insert(0, r'{out}')\n"
        "from task_store import init_db, enqueue, claim_next, complete, fail\n"
        f"db = str(pathlib.Path(r'{out}') / 'holdout.sqlite')\n"
        "init_db(db)\n"
        "c = sqlite3.connect(db)\n"
        "mode = c.execute('PRAGMA journal_mode').fetchone()[0].lower()\n"
        "c.close()\n"
        "assert mode == 'wal', mode\n"
        "tid = enqueue(db, 'job-a')\n"
        "t1 = claim_next(db); assert t1 and t1['id'] == tid and t1['attempts'] == 1, t1\n"
        "assert fail(db, tid, 3) == 'pending'\n"
        "t2 = claim_next(db); assert t2 and t2['attempts'] == 2, t2\n"
        "assert fail(db, tid, 3) == 'pending'\n"
        "t3 = claim_next(db); assert t3 and t3['attempts'] == 3, t3\n"
        "assert fail(db, tid, 3) == 'dead'\n"
        "assert claim_next(db) is None\n"
        "tid2 = enqueue(db, 'job-b')\n"
        "claim_next(db); complete(db, tid2)\n"
        "assert claim_next(db) is None\n"
        "print('HOLDOUT_OK')\n"
    )
    hp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    holdout_ok = hp.returncode == 0 and "HOLDOUT_OK" in hp.stdout
    holdout_err = (hp.stderr or hp.stdout).strip()[:240]

zip_ok = False
if zip_p.is_file():
    with zipfile.ZipFile(zip_p) as zf:
        zip_ok = {"task_store.py", "test_task_store.py", "research.md", "spec_ocr.txt"}.issubset(set(zf.namelist()))

checks = {
    "research_has_url": int(r.get("url_count") or 0) >= 1,
    "rerank_top1_is_wal": r.get("rerank_top_idx") == 1,
    "ocr_has_spec": r.get("ocr_has_spec") is True,
    "fast_lfm_brain_ok": r.get("models_ok") is True,
    "undo_sha256_exact": r.get("edited_to_prod") is True and r.get("sha_restored") is True,
    "pytest_rc_0": pytest_ok,
    "holdout_wal_retry_queue": holdout_ok,
    "code_graph_indexed": r.get("cg_found") is True,
    "bundle_zip_valid": zip_ok,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "holdout_err": holdout_err}))
sys.exit(0 if ok else 1)

