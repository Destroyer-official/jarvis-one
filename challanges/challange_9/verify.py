import ast, json, pathlib, subprocess, sys
run = json.loads(open(sys.argv[1], encoding="utf-8").read())
script = pathlib.Path(__file__).resolve().parent / "output" / "top_files.py"
ast_ok, out = False, ""
if script.is_file():
    try:
        ast.parse(script.read_text(encoding="utf-8"))
        ast_ok = True
    except SyntaxError:
        pass
    pr = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=15)
    out = (pr.stdout + pr.stderr).strip()
checks = {
    "http_200": run.get("_http") == 200,
    "completed": run.get("status") == "completed",
    "script_exists": script.is_file(),
    "valid_ast": ast_ok,
    "has_alpha": "alpha.bin" in out and "12345" in out,
    "has_beta": "beta.bin" in out and "8000" in out,
    "has_gamma": "gamma.bin" in out and "4500" in out,
    "excludes_tiny": "tiny.bin" not in out,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "stdout": out[:200]}))
sys.exit(0 if ok else 1)
