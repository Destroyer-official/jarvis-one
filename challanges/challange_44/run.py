import asyncio, json, pathlib, sys, urllib.error, urllib.request
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.settings import load_settings
from jarvis_one.plugins.security_burp.plugin import BurpSecurityPlugin

def http_code(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0

mcp_no_auth = http_code("POST", "http://127.0.0.1:8765/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"Content-Type": "application/json"})
mcp_bad_origin = http_code("POST", "http://127.0.0.1:8765/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"Content-Type": "application/json", "Origin": "https://evil.example"})
wa_no_auth = http_code("POST", "http://127.0.0.1:8000/api/whatsapp/inbound", {"from": "123@c.us", "body": "hi"}, {"Content-Type": "application/json"})

async def burp_check():
    p = BurpSecurityPlugin()
    await p.setup(PluginContext(settings=load_settings(), events=EventBus()))
    return await p._tool_status(probe=False)

bh = asyncio.run(burp_check())
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "security", "model": "auth+origin+whatsapp",
    "steps": [{"tool": "mcp.auth_check", "status": "done"}, {"tool": "whatsapp.fail_closed", "status": "done"}, {"tool": "burp.honest_health", "status": "done"}],
    "mcp_no_auth_code": mcp_no_auth,
    "mcp_bad_origin_code": mcp_bad_origin,
    "wa_no_auth_code": wa_no_auth,
    "burp_health_dict": isinstance(bh, dict) and bool(bh),
}))
