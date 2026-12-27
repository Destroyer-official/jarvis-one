import json, re, sys
run = json.loads(open(sys.argv[1], encoding="utf-8").read())
ans = str(run.get("final_answer") or "")
urls = re.findall(r"https?://[^\s)\]>]+", ans)
checks = {
    "http_200": run.get("_http") == 200,
    "completed": run.get("status") == "completed",
    "mentions_hnsw": "hnsw" in ans.lower(),
    "mentions_ivf": "ivf" in ans.lower(),
    "at_least_2_urls": len(set(urls)) >= 2,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "url_count": len(set(urls))}))
sys.exit(0 if ok else 1)
