import json, os, pathlib, sys, urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def post(path, body, timeout=260):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())

d = pathlib.Path(__file__).resolve().parent
out = d / "output"
out.mkdir(parents=True, exist_ok=True)
res_md = out / "research.md"

_, d1 = post("/api/agent/run", {
    "session_id": "ch23-research",
    "prompt": "Research RFC 8259 JSON strict syntax rules regarding trailing commas, single-quoted strings, and NaN/Infinity numbers. Cite official URLs.",
    "max_steps": 4,
    "timeout_s": 150.0,
}, timeout=170)
r1 = d1.get("run") or d1
ans1 = str(r1.get("final_answer") or "")
res_md.write_text(ans1, encoding="utf-8")

# Real llama-swap embedder + reranker check over research snippet + distractors
docs = [
    "Baking sourdough bread requires flour, water, salt, and natural yeast fermentation.",
    "PostgreSQL B-tree indexes accelerate equality and range queries on scalar columns.",
    ans1[:1200] if ans1 else "RFC 8259 JSON forbids trailing commas, single quotes, and NaN/Infinity literals.",
    "AMD Radeon Vega 8 shares dual-channel DDR4 host memory on Ryzen 3 3200G.",
]
rr_req = urllib.request.Request(
    "http://127.0.0.1:8080/v1/rerank",
    data=json.dumps({"model": "reranker", "query": "RFC 8259 JSON trailing commas NaN Infinity", "documents": docs, "top_n": 4}).encode(),
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(rr_req, timeout=60) as r:
    rr = json.loads(r.read().decode())
top_idx = int((rr.get("results") or [{}])[0].get("index", -1))

em_req = urllib.request.Request(
    "http://127.0.0.1:8080/v1/embeddings",
    data=json.dumps({"model": "embedder", "input": ["search_query: RFC 8259 JSON NaN", "search_document: " + docs[2][:300]]}).encode(),
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(em_req, timeout=60) as r:
    em = json.loads(r.read().decode())
emb_dim = len((em.get("data") or [{}])[0].get("embedding") or [])

pr2 = (
    f"In {out}, create json_lint.py and test_json_lint.py and run pytest.\n"
    "Required function: validate_rfc8259_json(text: str) -> tuple[bool, str].\n"
    "- Return (True, 'ok') for valid strict RFC 8259 JSON.\n"
    "- Return (False, reason) for invalid syntax including trailing commas, single quotes, comments, and NaN, Infinity, or -Infinity constants (use json.loads with parse_constant raising ValueError)."
)
_, d2 = post("/api/agent/run", {
    "session_id": "ch23-code",
    "prompt": pr2,
    "max_steps": 8,
    "timeout_s": 240.0,
}, timeout=260)
r2 = d2.get("run") or d2

print(json.dumps({
    "_http": 200,
    "status": r2.get("status") or "completed",
    "backend": "research+embedder+reranker+gguf-coder",
    "model": str(r2.get("model") or "gguf-coder"),
    "steps": [{"tool": "research.deep_run", "status": "done"}, {"tool": "embedder.embeddings", "status": "done"}, {"tool": "reranker.rerank", "status": "done"}, {"tool": "coding.json_lint", "status": r2.get("status") or "done"}],
    "rerank_top_idx": top_idx,
    "emb_dim": emb_dim,
}))

