import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "embed_768": r.get("embed_dim") == 768,
    "cos_margin": float(r.get("cos_rel", 0)) > float(r.get("cos_irrel", 1)) + 0.15,
    "rerank_top1": r.get("rerank_top_idx") == 1,
    "memory_remember": r.get("memory_remember_ok") is True,
    "memory_recalled": r.get("memory_recalled") is True,
    "memory_forgot": r.get("memory_forgot") is True,
    "supersede_9090": "9090" in str(r.get("memory_fact_latest")),
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "cos": [r.get("cos_rel"), r.get("cos_irrel")], "rr": r.get("rerank_top_score")}))
sys.exit(0 if ok else 1)
