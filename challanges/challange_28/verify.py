import json, pathlib, subprocess, sys

r = json.loads(open(sys.argv[1], encoding="utf-8").read())
out = pathlib.Path(__file__).resolve().parent / "output"
mod_p = out / "intervals.py"
tst_p = out / "test_intervals.py"

pytest_ok = tst_p.is_file() and subprocess.run(
    [sys.executable, "-m", "pytest", "-q", str(tst_p), "--basetemp", str(out / ".pytest_tmp")],
    cwd=str(out), capture_output=True, text=True, timeout=30,
).returncode == 0
holdout_ok = False
holdout_err = ""
if mod_p.is_file():
    code = (
        f"import sys; sys.path.insert(0, r'{out}')\n"
        "from intervals import analyze_intervals\n"
        "res = analyze_intervals([[15,18],[1,4],[10,12],[2,6],[8,10]])\n"
        "assert res['merged'] == [[1,6],[8,12],[15,18]], res\n"
        "assert res['covered'] == 12, res\n"
        "assert res['gaps'] == [[6,8],[12,15]], res\n"
        "assert analyze_intervals([]) == {'merged': [], 'covered': 0, 'gaps': []}\n"
        "assert analyze_intervals([[1,10],[3,5]])['covered'] == 9\n"
        "print('HOLDOUT_OK')\n"
    )
    hp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    holdout_ok = hp.returncode == 0 and "HOLDOUT_OK" in hp.stdout
    holdout_err = (hp.stderr or hp.stdout).strip()[:200]

checks = {
    "fast_nonempty": r.get("fast_ok") is True,
    "lfm_chose_python": r.get("lfm_chose_python") is True,
    "thinker_got_12": r.get("thinker_got_12") is True,
    "brain_cited_12": r.get("brain_cited_12") is True,
    "pytest_rc_0": pytest_ok,
    "holdout_intervals": holdout_ok,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "holdout_err": holdout_err}))
sys.exit(0 if ok else 1)

