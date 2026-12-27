import asyncio, json, os, pathlib, re, sys, urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.model_router import ModelRouter
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.plugin_forge import scan_code_safety
from jarvis_one.platform.settings import load_settings
from jarvis_one.plugins.plugin_forge.plugin import PluginForgePlugin

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
req = urllib.request.Request(
    "http://127.0.0.1:8000/api/agent/run",
    data=json.dumps({
        "session_id": "ch27-res",
        "prompt": "Research Shannon information entropy formula H(X) in bits per symbol and cite official sources/URLs.",
        "max_steps": 4,
        "timeout_s": 150.0,
    }).encode(),
    headers=hdr,
    method="POST",
)
with urllib.request.urlopen(req, timeout=170) as r:
    d_res = json.loads(r.read().decode())
run_r = d_res.get("run") or d_res
ans = str(run_r.get("final_answer") or "")
urls = re.findall(r"https?://\S+", ans)

eval_rej = not bool(scan_code_safety("def f(x): return eval(x)\n").get("ok"))
rm_rej = not bool(scan_code_safety("import os\ndef f(p): os.remove(p)\n").get("ok"))
sub_rej = not bool(scan_code_safety("import subprocess\ndef f(c): subprocess.Popen(c)\n").get("ok"))

d = pathlib.Path(__file__).resolve().parent / "output"
iso = d / "iso_plugins"
iso.mkdir(parents=True, exist_ok=True)
cfg = load_settings()
pf = PluginForgePlugin()
repo_root = pathlib.Path(__file__).resolve().parents[2]
repo_cfg = repo_root / "configs" / "plugins.yaml"
orig_bytes = repo_cfg.read_bytes() if repo_cfg.is_file() else None
repo_test = repo_root / "tests" / "unit" / "test_ch27_entropy_plugin.py"
try:
    async def _run():
        await pf.setup(PluginContext(settings=cfg, events=EventBus(), models=ModelRouter(cfg)))
        pf.plugins_dir = iso
        return await pf._tool_create(
            name="ch27_entropy",
            description="Compute Shannon entropy in bits per symbol for a given input string using math.log2 and return a float rounded to 4 decimals.",
            mode="llm",
            approved=True,
        )
    res = asyncio.run(_run())
finally:
    if orig_bytes is not None and repo_cfg.read_bytes() != orig_bytes:
        repo_cfg.write_bytes(orig_bytes)
    if repo_test.exists():
        repo_test.unlink()

val = res.get("validation") or {}
print(json.dumps({
    "_http": 200,
    "status": "completed" if res.get("ok") else "failed",
    "backend": "research+plugin_forge",
    "model": "gguf-lfm+gguf-coder",
    "steps": [{"tool": "research.deep_run", "status": "done"}, {"tool": "forge.ast_scan", "status": "done"}, {"tool": "forge.create", "status": "done" if res.get("ok") else "failed"}],
    "url_count": len(set(urls)),
    "mentions_entropy": "entropy" in ans.lower() and ("log" in ans.lower() or "bit" in ans.lower()),
    "ast_rejects_all": eval_rej and rm_rej and sub_rej,
    "forge_ok": bool(res.get("ok")),
    "validation_ok": bool(val.get("ok")),
    "created_py": (iso / "ch27_entropy" / "plugin.py").is_file(),
    "err": str(res.get("error") or res.get("reason") or "")[:200],
}))

