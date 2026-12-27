import ast, json, pathlib, re, subprocess, sys

r = json.loads(open(sys.argv[1], encoding="utf-8").read())
out = pathlib.Path(__file__).resolve().parent / "output"
res_md = out / "research.md"
mod_p = out / "semver_util.py"
tst_p = out / "test_semver_util.py"

res_txt = res_md.read_text(encoding="utf-8") if res_md.is_file() else ""
urls = re.findall(r"https?://\S+", res_txt)
valid_ast = False
if mod_p.is_file():
    try:
        ast.parse(mod_p.read_text(encoding="utf-8"))
        valid_ast = True
    except SyntaxError:
        pass
pytest_ok = tst_p.is_file() and subprocess.run(
    [sys.executable, "-m", "pytest", "-q", str(tst_p), "--basetemp", str(out / ".pytest_tmp")],
    cwd=str(out), capture_output=True, text=True, timeout=30,
).returncode == 0

holdout_ok = False
holdout_err = ""
if valid_ast:
    code = (
        f"import sys; sys.path.insert(0, r'{out}')\n"
        "from semver_util import compare_semver, is_prerelease, parse_semver\n"
        "order = ['1.0.0-alpha', '1.0.0-alpha.1', '1.0.0-alpha.beta', '1.0.0-beta', '1.0.0-beta.2', '1.0.0-beta.11', '1.0.0-rc.1', '1.0.0', '1.0.1']\n"
        "for i in range(len(order)-1):\n"
        "    assert compare_semver(order[i], order[i+1]) == -1, f'{order[i]} vs {order[i+1]}'\n"
        "    assert compare_semver(order[i+1], order[i]) == 1\n"
        "assert compare_semver('1.0.0+build.1', '1.0.0+build.2') == 0\n"
        "assert is_prerelease('1.0.0-alpha') is True\n"
        "assert is_prerelease('1.0.0') is False\n"
        "print('HOLDOUT_OK')\n"
    )
    hp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    holdout_ok = hp.returncode == 0 and "HOLDOUT_OK" in hp.stdout
    holdout_err = (hp.stderr or hp.stdout).strip()[:200]

checks = {
    "research_has_url": len(urls) >= 1,
    "research_mentions_semver": "semver" in res_txt.lower() or "precedence" in res_txt.lower(),
    "module_valid_ast": valid_ast,
    "pytest_rc_0": pytest_ok,
    "holdout_semver_order": holdout_ok,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "urls": len(urls), "holdout_err": holdout_err}))
sys.exit(0 if ok else 1)

