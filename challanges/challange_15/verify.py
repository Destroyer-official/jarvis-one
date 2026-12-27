import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
ans = str(r.get("final_answer") or "")
checks = {
    "has_routes_py": "routes.py" in ans,
    "has_orchestrator_py": "orchestrator.py" in ans,
    "has_agent_run": "agent_run" in ans,
    "has_worklist_orch": "WorklistOrchestrator" in ans,
    "has_cancel_deadline": "_run_with_cancel_and_deadline" in ans,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks}))
sys.exit(0 if ok else 1)
