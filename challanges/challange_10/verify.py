import importlib.util, json, pathlib, subprocess, sys
run = json.loads(open(sys.argv[1], encoding="utf-8").read())
out_dir = pathlib.Path(__file__).resolve().parent / "output"
mod_p = out_dir / "stats_util.py"
tst_p = out_dir / "test_stats_util.py"
pytest_ok = False
holdout_ok = False
holdout_err = ""
if mod_p.is_file() and tst_p.is_file():
    pr = subprocess.run([sys.executable, "-m", "pytest", "-q", str(tst_p)], cwd=str(out_dir), capture_output=True, text=True, timeout=30)
    pytest_ok = pr.returncode == 0
    try:
        spec = importlib.util.spec_from_file_location("stats_util_chk", str(mod_p))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        ma = m.moving_average([2, 4, 6, 8], 2)
        assert [round(x, 4) for x in ma] == [3.0, 5.0, 7.0], f"ma={ma}"
        assert m.median([9, 1, 5]) == 5
        assert m.median([1, 2, 3, 4]) == 2.5
        for fn, args in ((m.moving_average, ([1, 2], 0)), (m.moving_average, ([1, 2], 5)), (m.median, ([],))):
            try:
                fn(*args)
                raise AssertionError(f"Expected ValueError for {fn.__name__}{args}")
            except ValueError:
                pass
        holdout_ok = True
    except Exception as exc:
        holdout_err = f"{type(exc).__name__}: {exc}"
checks = {
    "http_200": run.get("_http") == 200,
    "completed": run.get("status") == "completed",
    "module_exists": mod_p.is_file(),
    "tests_exist": tst_p.is_file(),
    "pytest_rc_0": pytest_ok,
    "hidden_holdout_pass": holdout_ok,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "holdout_err": holdout_err}))
sys.exit(0 if ok else 1)
