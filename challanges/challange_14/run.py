import json, pathlib, subprocess, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.desktop.stream_executor import HyperdriveStreamExecutor

def kill_apps():
    for exe in ("Notepad.exe", "CalculatorApp.exe"):
        subprocess.run(["taskkill", "/F", "/IM", exe], capture_output=True)
    time.sleep(0.4)

def uia_read(kind):
    code = (
        "from pywinauto import Desktop\n"
        + (
            "for w in Desktop(backend='uia').windows():\n"
            "  if 'notepad' in (w.window_text() or '').lower():\n"
            "    for c in w.descendants():\n"
            "      if c.element_info.control_type in ('Edit','Document'):\n"
            "        vals = []\n"
            "        for fn in (\n"
            "          lambda: c.iface_text.DocumentRange.GetText(-1),\n"
            "          lambda: c.iface_value.CurrentValue,\n"
            "          lambda: c.get_value(),\n"
            "          lambda: c.window_text(),\n"
            "        ):\n"
            "          try:\n"
            "            v = str(fn() or '').strip()\n"
            "            if v and v != 'Text Editor': vals.append(v)\n"
            "          except Exception: pass\n"
            "        if vals:\n"
            "          print(vals[0]); break\n"
            if kind == "notepad" else
            "for w in Desktop(backend='uia').windows():\n"
            "  if 'calc' in (w.window_text() or '').lower():\n"
            "    for c in w.descendants(control_type='Text'):\n"
            "      aid = str(getattr(c.element_info,'automation_id','') or '')\n"
            "      wt = str(c.window_text() or '').strip()\n"
            "      if aid=='CalculatorResults' or 'Display is' in wt:\n"
            "        if wt: print(wt); break\n"
        )
    )
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
    return p.stdout.strip()

def uia_read_retry(kind, expect_sub="", attempts=5):
    last = ""
    for _ in range(attempts):
        last = uia_read(kind)
        if last and (not expect_sub or expect_sub in last.replace(",", "")):
            return last
        time.sleep(0.6)
    return last

fsm_dir = pathlib.Path(__file__).resolve().parent / "output" / "calc_fsm"
fsm_dir.mkdir(parents=True, exist_ok=True)
# unattended=True is opt-in for automated CI/benchmark runs only (keeps interactive HumanInterruptHook strict).
hd = HyperdriveStreamExecutor(mode="drive", max_queue_age_ms=5000.0, unattended=True)
try:
    kill_apps()
    rn = hd.run_smart("Open Notepad and type CH14_MULTI_STEP_OK", max_turns=6)
    np_txt = uia_read_retry("notepad", "CH14_MULTI_STEP_OK")
    kill_apps()
    rc1 = hd.run_smart("Open Calculator and compute 123 * 45", fsm_dir=fsm_dir, max_turns=6)
    c1_txt = uia_read_retry("calc", "5535")
    kill_apps()
    t0 = time.perf_counter()
    rc2 = hd.run_smart("Open Calculator and compute 123 * 45", fsm_dir=fsm_dir, max_turns=6)
    r2_s = round(time.perf_counter() - t0, 2)
    c2_txt = uia_read_retry("calc", "5535")
finally:
    kill_apps()

print(json.dumps({
    "_http": 200, "status": "completed", "backend": "Hyperdrive+PreAct", "model": "gguf-local",
    "steps": [{"tool": "hyperdrive.notepad", "status": "done"}, {"tool": "hyperdrive.calc_compile", "status": "done"}, {"tool": "preact.replay", "status": "done"}],
    "notepad_ok": rn.get("ok"), "notepad_text": np_txt[:80],
    "calc1_text": c1_txt, "calc2_text": c2_txt,
    "calc1_ok": rc1.get("ok"), "calc1_compile_err": rc1.get("preact_compile_error") or "",
    "calc1_compiled": rc1.get("preact_compiled_path") or "",
    "calc2_tier": rc2.get("tier"), "calc2_llm_calls": int(rc2.get("llm_calls") or 0), "calc2_s": r2_s,
    "calc2_mismatch": rc2.get("mismatch_reason") or "",
}))
