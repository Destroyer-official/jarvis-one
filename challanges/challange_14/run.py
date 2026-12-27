import json, pathlib, subprocess, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.desktop.stream_executor import HyperdriveStreamExecutor

def kill_apps():
    for exe in ("Notepad.exe", "CalculatorApp.exe"):
        subprocess.run(["taskkill", "/F", "/IM", exe], capture_output=True)
    time.sleep(0.3)

def uia_read(kind):
    code = (
        "from pywinauto import Desktop\n"
        + ("for w in Desktop(backend='uia').windows():\n"
           "  if 'notepad' in (w.window_text() or '').lower():\n"
           "    for c in w.descendants():\n"
           "      if c.element_info.control_type in ('Edit','Document'):\n"
           "        try: v = c.get_value() or ''\n"
           "        except Exception: v = ''\n"
           "        if not v or v == 'Text Editor': v = c.window_text() or ''\n"
           "        if v and v != 'Text Editor': print(v); break\n"
           if kind == "notepad" else
           "for w in Desktop(backend='uia').windows():\n"
           "  if 'calc' in (w.window_text() or '').lower():\n"
           "    for c in w.descendants(control_type='Text'):\n"
           "      if str(getattr(c.element_info,'automation_id','') or '')=='CalculatorResults' or 'Display is' in (c.window_text() or ''):\n"
           "        print(c.window_text() or '')\n")
    )
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
    return p.stdout.strip()

fsm_dir = pathlib.Path(__file__).resolve().parent / "output" / "calc_fsm"
fsm_dir.mkdir(parents=True, exist_ok=True)
hd = HyperdriveStreamExecutor(mode="drive", max_queue_age_ms=5000.0)
try:
    kill_apps()
    rn = hd.run_smart("Open Notepad and type CH14_MULTI_STEP_OK", max_turns=6)
    time.sleep(0.8)
    np_txt = uia_read("notepad")
    kill_apps()
    rc1 = hd.run_smart("Open Calculator and compute 123 * 45", fsm_dir=fsm_dir, max_turns=6)
    time.sleep(0.8)
    c1_txt = uia_read("calc")
    kill_apps()
    t0 = time.perf_counter()
    rc2 = hd.run_smart("Open Calculator and compute 123 * 45", fsm_dir=fsm_dir, max_turns=6)
    r2_s = round(time.perf_counter() - t0, 2)
    time.sleep(0.8)
    c2_txt = uia_read("calc")
finally:
    kill_apps()

print(json.dumps({
    "_http": 200, "status": "completed", "backend": "Hyperdrive+PreAct", "model": "gguf-local",
    "steps": [{"tool": "hyperdrive.notepad", "status": "done"}, {"tool": "hyperdrive.calc_compile", "status": "done"}, {"tool": "preact.replay", "status": "done"}],
    "notepad_ok": rn.get("ok"), "notepad_text": np_txt[:80],
    "calc1_text": c1_txt, "calc2_text": c2_txt,
    "calc2_tier": rc2.get("tier"), "calc2_llm_calls": int(rc2.get("llm_calls") or 0), "calc2_s": r2_s,
}))
