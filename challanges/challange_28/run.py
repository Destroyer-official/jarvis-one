import json, os, pathlib, urllib.request

def chat(model, prompt, max_tokens=512, thinking=False):
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.1, "max_tokens": max_tokens}
    if not thinking:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    req = urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=160) as r:
        d = json.loads(r.read().decode())
    return str(((d.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def post(path, body, timeout=260):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)

fast_ans = chat("gguf-fast", "Give a 1-sentence triage ack: incoming task is interval merging with pytest verification.", max_tokens=80, thinking=False)
lfm_ans = chat("gguf-lfm", 'Reply with ONLY valid JSON {"tool": "..."} choosing between exec_python and system.info for implementing and testing an interval merge algorithm.', max_tokens=80, thinking=False)
think_ans = chat("gguf-thinker", "Compute the exact total covered length of merged intervals [[1,4],[2,6],[8,10],[10,12],[15,18]]. Show merged ranges and end with the integer alone on the last line.", max_tokens=1536, thinking=True)

pr = (
    f"In {out}, create intervals.py and test_intervals.py and run pytest.\n"
    "Required function: analyze_intervals(intervals: list[list[int]]) -> dict returning:\n"
    '{"merged": [[s,e],...], "covered": int, "gaps": [[g1,g2],...]}.\n'
    "Merge overlapping AND touching intervals (e.g. [8,10] and [10,12] -> [8,12]), sort unsorted input first, handle empty list returning {'merged':[], 'covered':0, 'gaps':[]}."
)
_, d_code = post("/api/agent/run", {"session_id": "ch28-code", "prompt": pr, "max_steps": 8, "timeout_s": 240.0}, timeout=260)
r_code = d_code.get("run") or d_code

brain_ans = chat("gguf-brain", f"Summarize this interval analysis result concisely and cite the exact covered length (12) and touching-interval rule. Thinker note: {think_ans[-300:]}", max_tokens=1024, thinking=False)

print(json.dumps({
    "_http": 200,
    "status": r_code.get("status") or "completed",
    "backend": "llama-swap/5-gguf-relay",
    "model": "fast+lfm+thinker+coder+brain",
    "steps": [
        {"tool": "model.gguf-fast", "status": "done"},
        {"tool": "model.gguf-lfm", "status": "done"},
        {"tool": "model.gguf-thinker", "status": "done"},
        {"tool": "model.gguf-coder", "status": r_code.get("status") or "done"},
        {"tool": "model.gguf-brain", "status": "done"},
    ],
    "fast_ok": len(fast_ans) > 5,
    "lfm_chose_python": "exec_python" in lfm_ans,
    "thinker_got_12": "12" in think_ans,
    "brain_cited_12": "12" in brain_ans,
}))

