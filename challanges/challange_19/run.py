import asyncio, json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.plugin_forge import scan_code_safety
from jarvis_one.platform.model_router import ModelRouter
from jarvis_one.platform.settings import load_settings
from jarvis_one.plugins.plugin_forge.plugin import PluginForgePlugin
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.events import EventBus

d = pathlib.Path(__file__).resolve().parent / "output"
iso = d / "iso_plugins"
iso.mkdir(parents=True, exist_ok=True)
eval_rej = not bool(scan_code_safety("def f(x): return eval(x)\n").get("ok"))
rm_rej = not bool(scan_code_safety("import os\ndef f(p): os.remove(p)\n").get("ok"))

cfg = load_settings()
pf = PluginForgePlugin()
repo_cfg = pathlib.Path(__file__).resolve().parents[2] / "configs" / "plugins.yaml"
orig_cfg = repo_cfg.read_text(encoding="utf-8") if repo_cfg.is_file() else None
repo_test = pathlib.Path(__file__).resolve().parents[2] / "tests" / "unit" / "test_ch19_wordfreq_plugin.py"
try:
    async def _run():
        await pf.setup(PluginContext(settings=cfg, events=EventBus(), models=ModelRouter(cfg)))
        pf.plugins_dir = iso
        return await pf._tool_create(
            name="ch19_wordfreq",
            description="Count word frequencies (case-insensitive) in a given text string and return top N words as a dict.",
            mode="llm",
            approved=True,
        )
    res = asyncio.run(_run())
finally:
    if orig_cfg is not None and repo_cfg.read_text(encoding="utf-8") != orig_cfg:
        repo_cfg.write_text(orig_cfg, encoding="utf-8")
    if repo_test.exists():
        repo_test.unlink()

val = res.get("validation") or {}
print(json.dumps({
    "_http": 200, "status": "completed" if res.get("ok") else "failed",
    "backend": "plugin_forge", "model": "gguf-coder",
    "steps": [{"tool": "forge.ast_scan", "status": "done"}, {"tool": "forge.create", "status": "done" if res.get("ok") else "failed"}],
    "eval_rej": eval_rej, "rm_rej": rm_rej,
    "forge_ok": bool(res.get("ok")), "validation_ok": bool(val.get("ok")),
    "created_py": (iso / "ch19_wordfreq" / "plugin.py").is_file(),
    "err": str(res.get("error") or res.get("reason") or "")[:180],
}))
