import json, pathlib, re, subprocess, sys, time, urllib.request

def chat(model, prompt, system="", max_tokens=256, temp=0.0, enable_thinking=None):
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    body = {"model": model, "messages": msgs, "temperature": temp, "max_tokens": max_tokens}
    if enable_thinking is not None:
        body["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
    req = urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=180) as r:
        d = json.loads(r.read().decode())
    msg = d["choices"][0]["message"] or {}
    content = str(msg.get("content") or "").strip()
    reasoning = str(msg.get("reasoning_content") or "").strip()
    return (content or reasoning), round(time.perf_counter() - t0, 2)

out_dir = pathlib.Path(__file__).resolve().parent / "output"
out_dir.mkdir(parents=True, exist_ok=True)
t_fast, s_fast = chat("gguf-fast", "Classify in ONE word (math, code, or chat): Find the smallest positive integer x where x%3==2, x%5==1, x%7==1.", system="Reply with one word only.", max_tokens=32)
t_lfm, s_lfm = chat(
    "gguf-lfm",
    "Tools:\n- exec_python: run Python code for math, congruences, JSON, data\n- system.time: current clock\n- system.open: launch desktop app\n\n"
    'Task: solve a modular arithmetic puzzle. Reply ONLY JSON {"tool":"<name>"}.',
    system="Output valid JSON only.",
    max_tokens=64,
)
t_think, s_think = chat(
    "gguf-thinker",
    "Solve step by step and give the final integer: smallest positive integer x such that x % 3 == 2, x % 5 == 1, and x % 7 == 1.",
    max_tokens=1024,
)
t_code, s_code = chat("gguf-coder", "Write ONLY a Python script (in a ```python block) that finds and prints the smallest positive integer x with x%3==2 and x%5==1 and x%7==1.", max_tokens=256)
m = re.search(r"```(?:python|py)?\s*\n(.*?)```", t_code, re.S | re.I)
sp = out_dir / "solve.py"
sp.write_text(((m.group(1) if m else t_code).strip()) + "\n", encoding="utf-8")
pr = subprocess.run([sys.executable, str(sp)], capture_output=True, text=True, timeout=15)
py_out = (pr.stdout + pr.stderr).strip()
t_brain, s_brain = chat(
    "gguf-brain",
    f"Summarize in 3 short bullets: triage={t_fast!r}, tool={t_lfm!r}, python_output={py_out!r}.",
    system="Be concise and include exact verified numbers.",
    max_tokens=256,
    enable_thinking=False,
)
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "llama-swap", "model": "5-gguf-relay",
    "steps": [{"tool": f"model.{m}", "status": "done"} for m in ("gguf-fast", "gguf-lfm", "gguf-thinker", "gguf-coder", "gguf-brain")],
    "timings_s": {"fast": s_fast, "lfm": s_lfm, "thinker": s_think, "coder": s_code, "brain": s_brain},
    "fast": t_fast[:80], "lfm": t_lfm[:120], "thinker_has_71": "71" in t_think,
    "coder_rc": pr.returncode, "coder_out": py_out[:80], "brain": t_brain[:400],
}))
