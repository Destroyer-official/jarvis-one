import json, math, pathlib, shutil, sys, tempfile, urllib.request
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.memory_api import MemoryAPI

out = {"_http": 200, "status": "completed", "backend": "llama-swap", "model": "embedder+reranker+MemoryAPI", "steps": []}
def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())
def cos(a, b):
    dot = sum(x*y for x, y in zip(a, b))
    na = math.sqrt(sum(x*x for x in a)) or 1.0
    nb = math.sqrt(sum(y*y for y in b)) or 1.0
    return dot / (na * nb)

emb = post("http://127.0.0.1:8080/v1/embeddings", {
    "model": "embedder",
    "input": [
        "search_query: how to configure SQLite WAL mode",
        "search_document: Enable write-ahead logging in SQLite using PRAGMA journal_mode=WAL.",
        "search_document: Banana bread recipe with walnuts and cinnamon.",
    ],
})
vecs = [item["embedding"] for item in emb["data"]]
out["embed_dim"] = len(vecs[0])
out["cos_rel"] = round(cos(vecs[0], vecs[1]), 4)
out["cos_irrel"] = round(cos(vecs[0], vecs[2]), 4)
out["steps"].append({"tool": "embedder.embeddings", "status": "done"})

rr = post("http://127.0.0.1:8080/v1/rerank", {
    "model": "reranker",
    "query": "Which database setting prevents SQLite reader-writer blocking?",
    "documents": [
        "Fresh orange juice has vitamin C.",
        "Setting PRAGMA journal_mode=WAL lets SQLite readers run concurrently with writers.",
        "CSS flexbox aligns boxes along a main axis.",
    ],
    "top_n": 3,
})
results = rr.get("results") or []
out["rerank_top_idx"] = results[0].get("index") if results else -1
out["rerank_top_score"] = round(float(results[0].get("relevance_score", 0.0)), 4) if results else 0.0
out["steps"].append({"tool": "reranker.rerank", "status": "done"})

tmp = pathlib.Path(tempfile.mkdtemp(prefix="jarvis_ch11_"))
api = MemoryAPI(settings={"memory": {"persist_directory": str(tmp)}})
sid = "ch11-iso"
api.semantic.add_fact("config", "ch11_port", "8081")
api.semantic.add_fact("config", "ch11_port", "9090")
facts = api.semantic.get_facts("config")
mid = api.remember(sid, "Project Codename is HELIOS-42", "Noted, codename HELIOS-42.")
rec_before = api.recall(sid, "HELIOS-42")
api.forget(sid, mid)
rec_after = api.recall(sid, "HELIOS-42")
out["memory_fact_latest"] = [f.get("value") for f in facts] if isinstance(facts, list) else str(facts)
out["memory_remember_ok"] = bool(mid)
out["memory_recalled"] = "HELIOS-42" in json.dumps([getattr(m, "content", str(m)) for m in rec_before], default=str)
out["memory_forgot"] = "HELIOS-42" not in json.dumps([getattr(m, "content", str(m)) for m in rec_after], default=str)
out["steps"].append({"tool": "memory.lifecycle", "status": "done"})
shutil.rmtree(tmp, ignore_errors=True)
print(json.dumps(out))
