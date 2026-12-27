import asyncio, base64, hashlib, json, os, pathlib, re, sys, urllib.request, zipfile
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.code_graph import CodeGraph
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.settings import load_settings
from jarvis_one.plugins.vision_vlm.plugin import VLMVisionPlugin

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def post(path, body, timeout=260):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())

def swap_chat(model, prompt, max_tokens=256):
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.1, "max_tokens": max_tokens, "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=160) as r:
        d = json.loads(r.read().decode())
    return str(((d.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)

# 1. Web research
_, d1 = post("/api/agent/run", {
    "session_id": "ch30-res",
    "prompt": "Research SQLite WAL mode PRAGMA journal_mode=WAL benefits for concurrent readers and writers. Cite official URLs.",
    "max_steps": 4,
    "timeout_s": 150.0,
}, timeout=170)
r1 = d1.get("run") or d1
res_txt = str(r1.get("final_answer") or "")
res_md = out / "research.md"
res_md.write_text(res_txt, encoding="utf-8")

# 2. Embedder + Reranker
docs = [
    "Citrus fruits like oranges and lemons contain vitamin C.",
    res_txt[:1200] if res_txt else "SQLite WAL mode allows concurrent readers while writing.",
    "Windows DPI scaling adjusts font size on 4K displays.",
]
rr_req = urllib.request.Request("http://127.0.0.1:8080/v1/rerank", data=json.dumps({"model": "reranker", "query": "SQLite WAL concurrent readers writers", "documents": docs, "top_n": 3}).encode(), headers={"Content-Type": "application/json"}, method="POST")
with urllib.request.urlopen(rr_req, timeout=60) as r:
    top_idx = int(((json.loads(r.read().decode()).get("results") or [{}])[0]).get("index", -1))

# 3. Vision OCR spec card
spec_p = out / "spec_card.png"
img = Image.new("RGB", (1024, 512), (255, 255, 255))
dr = ImageDraw.Draw(img)
try:
    f_lg = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 52)
    f_md = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 40)
except Exception:
    f_lg = f_md = ImageFont.load_default()
dr.text((50, 40), "BOSS-SPEC-30", fill=(10, 20, 60), font=f_lg)
dr.text((50, 150), "DB_TABLE=tasks", fill=(20, 20, 20), font=f_md)
dr.text((50, 230), "MAX_RETRIES=3", fill=(20, 20, 20), font=f_md)
dr.text((50, 310), "MODE=wal", fill=(20, 20, 20), font=f_md)
img.save(spec_p)
spec_b64 = base64.b64encode(spec_p.read_bytes()).decode("ascii")

async def _ocr():
    v = VLMVisionPlugin()
    await v.setup(PluginContext(settings=load_settings(), events=EventBus()))
    return await v._tool_ocr(image_b64=spec_b64)
ocr_res = asyncio.run(_ocr())
ocr_txt = str(ocr_res.get("text") or ocr_res.get("description") or "")
spec_txt_p = out / "spec_ocr.txt"
spec_txt_p.write_text(ocr_txt, encoding="utf-8")

# 4. fast + lfm + brain triage
fast_ok = len(swap_chat("gguf-fast", "Acknowledge task queue build in 1 short sentence.", 60)) > 4
lfm_ok = len(swap_chat("gguf-lfm", "Name 2 fields needed in a SQLite task queue table.", 80)) > 4
brain_ok = "wal" in swap_chat("gguf-brain", "Briefly explain why a SQLite task queue benefits from WAL mode.", 120).lower()

# 5. UndoJournal test
cfg_p = out / "settings.json"
orig_b = b'{"env": "dev", "workers": 2}\n'
cfg_p.write_bytes(orig_b)
orig_sha = hashlib.sha256(orig_b).hexdigest()
_, du = post("/api/agent/run", {"session_id": "ch30-undo", "prompt": f'edit {cfg_p} to change "dev" to "prod", keeping all other keys unchanged', "max_steps": 5, "timeout_s": 120.0}, timeout=140)
ru = du.get("run") or du
edited_ok = False
try:
    edited_ok = json.loads(cfg_p.read_text(encoding="utf-8")).get("env") == "prod"
except Exception:
    pass
post(f"/api/agent/undo/{ru.get('run_id')}", {})
sha_ok = hashlib.sha256(cfg_p.read_bytes()).hexdigest() == orig_sha

# 6. Coder builds SQLite WAL task queue + pytest
pr_code = (
    f"Using spec:\n{ocr_txt}\n\n"
    f"In {out}, create task_store.py and test_task_store.py and run pytest.\n"
    "Implement in task_store.py (using stdlib sqlite3 only):\n"
    "- init_db(db_path: str) -> None: enables PRAGMA journal_mode=WAL and creates table tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0).\n"
    "- enqueue(db_path: str, payload: str) -> int: inserts status='pending', attempts=0, returns task id.\n"
    "- claim_next(db_path: str) -> dict|None: finds oldest status='pending', sets status='running', increments attempts by 1, returns {'id','payload','status','attempts'} or None.\n"
    "- complete(db_path: str, task_id: int) -> None: sets status='done'.\n"
    "- fail(db_path: str, task_id: int, max_retries: int = 3) -> str: reads current attempts; if attempts >= max_retries sets status='dead' and returns 'dead', else sets status='pending' and returns 'pending'."
)
_, dc = post("/api/agent/run", {"session_id": "ch30-code", "prompt": pr_code, "max_steps": 8, "timeout_s": 260.0}, timeout=280)
rc = dc.get("run") or dc

# 7. CodeGraph + Bundle
cg = CodeGraph(db_path=out / "boss30_cg.sqlite")
cg.index_directory(out)
syms = cg.search_graph("claim_next", limit=5)

bundle_p = out / "boss30_bundle.zip"
with zipfile.ZipFile(bundle_p, "w", zipfile.ZIP_DEFLATED) as zf:
    for p in (out / "task_store.py", out / "test_task_store.py", res_md, spec_txt_p):
        if p.is_file():
            zf.write(p, p.name)

print(json.dumps({
    "_http": 200,
    "status": rc.get("status") or "completed",
    "backend": "ALL-NON-VOICE-MODELS",
    "model": "boss30",
    "steps": [
        {"tool": "research.deep_run", "status": "done"},
        {"tool": "reranker.rerank", "status": "done"},
        {"tool": "vision_vlm.ocr", "status": "done"},
        {"tool": "gguf.fast_lfm_brain", "status": "done"},
        {"tool": "undo.edit_restore", "status": "done"},
        {"tool": "coding.task_store", "status": rc.get("status") or "done"},
        {"tool": "code_graph+bundle", "status": "done"},
    ],
    "url_count": len(set(re.findall(r"https?://\S+", res_txt))),
    "rerank_top_idx": top_idx,
    "ocr_has_spec": "DB_TABLE=tasks" in ocr_txt and "MAX_RETRIES=3" in ocr_txt,
    "models_ok": fast_ok and lfm_ok and brain_ok,
    "edited_to_prod": edited_ok,
    "sha_restored": sha_ok,
    "cg_found": len(syms) >= 1,
    "bundle_exists": bundle_p.is_file(),
}))
