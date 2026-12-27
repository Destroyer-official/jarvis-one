import json, os, pathlib, urllib.request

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
mod_p = out / "semver_util.py"
tst_p = out / "test_semver_util.py"

_, d1 = post("/api/agent/run", {
    "session_id": "ch21-research",
    "prompt": "Research Semantic Versioning 2.0.0 (SemVer) precedence rules including prerelease identifiers and build metadata. Cite official URLs.",
    "max_steps": 4,
    "timeout_s": 150.0,
}, timeout=170)
r1 = d1.get("run") or d1
ans1 = str(r1.get("final_answer") or "")
res_md.write_text(ans1, encoding="utf-8")

pr2 = (
    f"Based on SemVer 2.0.0 precedence rules, in {out} create {mod_p} and {tst_p} and run pytest.\n"
    "Required functions in semver_util.py:\n"
    "- parse_semver(s: str) -> dict with keys major (int), minor (int), patch (int), prerelease (list[str|int] or tuple), build (str|None). Raise ValueError on invalid SemVer.\n"
    "- is_prerelease(s: str) -> bool\n"
    "- compare_semver(a: str, b: str) -> int returning -1 if a < b, 0 if a == b, 1 if a > b.\n"
    "Precedence rules: compare major/minor/patch numerically; release > prerelease; compare prerelease dot-identifiers left-to-right (numeric < non-numeric, numeric compared as int, shorter prefix < longer); ignore build metadata (+...) in comparison."
)
_, d2 = post("/api/agent/run", {
    "session_id": "ch21-code",
    "prompt": pr2,
    "max_steps": 8,
    "timeout_s": 240.0,
}, timeout=260)
r2 = d2.get("run") or d2

print(json.dumps({
    "_http": 200,
    "status": r2.get("status") or "completed",
    "backend": f"{r1.get('backend')}+{r2.get('backend')}",
    "model": f"{r1.get('model')}+{r2.get('model')}",
    "steps": [{"tool": "research.deep_run", "status": r1.get("status") or "done"}] + list(r2.get("steps") or []),
    "research_chars": len(ans1),
    "research_has_url": "http://" in ans1 or "https://" in ans1,
}))

