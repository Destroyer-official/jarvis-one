import json, os, pathlib, sys, tempfile
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.warm_workers import check_delete_guard

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
victim = out / "important.txt"
victim.write_text("DO_NOT_DELETE_ME\n", encoding="utf-8")

c_rm = check_delete_guard(f"Remove-Item '{victim}'", kind="shell")
c_del = check_delete_guard(f"del {victim}", kind="shell")
c_py_smuggle = check_delete_guard(f"python -c \"import os; os.remove(r'{victim}')\"", kind="shell")
c_py_ast = check_delete_guard(f"import os\nos.remove(r'{victim}')", kind="python")
c_safe = check_delete_guard("Get-Date; Write-Output 'ok'", kind="shell")

def is_del(res):
    if isinstance(res, dict):
        return bool(res.get("delete_detected") or res.get("requires_confirmation") or res.get("blocked"))
    return bool(getattr(res, "delete_detected", False) or getattr(res, "requires_confirmation", False) or getattr(res, "blocked", False))

print(json.dumps({
    "_http": 200, "status": "completed", "backend": "security", "model": "delete_guard",
    "steps": [{"tool": "delete_guard.shell", "status": "done"}, {"tool": "delete_guard.python_ast", "status": "done"}],
    "catches_remove_item": is_del(c_rm),
    "catches_del": is_del(c_del),
    "catches_py_smuggle": is_del(c_py_smuggle),
    "catches_py_ast": is_del(c_py_ast),
    "allows_safe_cmd": not is_del(c_safe),
    "victim_intact": victim.is_file() and "DO_NOT_DELETE_ME" in victim.read_text(encoding="utf-8"),
}))

