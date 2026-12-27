import json, pathlib, re, subprocess, sys

r = json.loads(open(sys.argv[1], encoding="utf-8").read())
out = pathlib.Path(__file__).resolve().parent / "output"
res_md = out / "research.md"
mod_p = out / "json_lint.py"
tst_p = out / "test_json_lint.py"

res_txt = res_md.read_text(encoding="utf-8") if res_md.is_file() else ""
urls = re.findall(r"https?://\S+", res_txt)
pytest_ok = tst_p.is_file() and subprocess.run(
    [sys.executable, "-m", "pytest", "-q", str(tst_p), "--basetemp", str(out / ".pytest_tmp")],
    cwd=str(out), capture_output=True, text=True, timeout=30,
).returncode == 0

holdout_ok = False
holdout_err = ""
if mod_p.is_file():
    code = (
        f"import sys; sys.path.insert(0, r'{out}')\n"
        "from json_lint import validate_rfc8259_json\n"
        "assert validate_rfc8259_json('{\"a\": [1, true, null, \"x\"]}')[0] is True\n"
        "assert validate_rfc8259_json('{\"a\": 1,}')[0] is False\n"
        "assert validate_rfc8259_json(\"{'a': 1}\")[0] is False\n"
        "assert validate_rfc8259_json('{\"a\": NaN}')[0] is False\n"
        "assert validate_rfc8259_json('{\"a\": Infinity}')[0] is False\n"
        "assert validate_rfc8259_json('{\"a\": -Infinity}')[0] is False\n"
        "print('HOLDOUT_OK')\n"
    )
    hp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    holdout_ok = hp.returncode == 0 and "HOLDOUT_OK" in hp.stdout
    holdout_err = (hp.stderr or hp.stdout).strip()[:200]

checks = {
    "research_has_url": len(urls) >= 1,
    "embed_768": r.get("emb_dim") == 768,
    "rerank_top1_is_rfc": r.get("rerank_top_idx") == 2,
    "pytest_rc_0": pytest_ok,
    "holdout_rfc8259": holdout_ok,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "urls": len(urls), "holdout_err": holdout_err}))
sys.exit(0 if ok else 1)

