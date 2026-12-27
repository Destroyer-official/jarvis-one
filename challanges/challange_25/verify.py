import json, pathlib, subprocess, sys
from PIL import Image

r = json.loads(open(sys.argv[1], encoding="utf-8").read())
out = pathlib.Path(__file__).resolve().parent / "output"
shot_p = out / "urllib_docs.png"
mod_p = out / "url_helper.py"
tst_p = out / "test_url_helper.py"

size = Image.open(shot_p).size if shot_p.is_file() else (0, 0)
pytest_ok = tst_p.is_file() and subprocess.run(
    [sys.executable, "-m", "pytest", "-q", str(tst_p), "--basetemp", str(out / ".pytest_tmp")],
    cwd=str(out), capture_output=True, text=True, timeout=30,
).returncode == 0
holdout_ok = False
holdout_err = ""
if mod_p.is_file():
    code = (
        f"import sys; sys.path.insert(0, r'{out}')\n"
        "from url_helper import normalize_url\n"
        "assert normalize_url('HTTPS://Example.COM:443?b=2&a=1#frag') == 'https://example.com/?a=1&b=2'\n"
        "assert normalize_url('http://Example.com:80/path?z=9&a=1&a=0') == 'http://example.com/path?a=0&a=1&z=9'\n"
        "assert normalize_url('http://example.com:8080/api') == 'http://example.com:8080/api'\n"
        "print('HOLDOUT_OK')\n"
    )
    hp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    holdout_ok = hp.returncode == 0 and "HOLDOUT_OK" in hp.stdout
    holdout_err = (hp.stderr or hp.stdout).strip()[:200]

checks = {
    "headings_ge_5": int(r.get("headings_count") or 0) >= 5,
    "code_blocks_ge_3": int(r.get("code_blocks_count") or 0) >= 3,
    "screenshot_1440x900": tuple(size) == (1440, 900),
    "zero_leftover_chromium": int(r.get("leftover_chromium") or 0) == 0,
    "pytest_rc_0": pytest_ok,
    "holdout_url_norm": holdout_ok,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "holdout_err": holdout_err}))
sys.exit(0 if ok else 1)

