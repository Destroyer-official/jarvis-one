import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "heartbeat_status_200": r.get("heartbeat_status_200") is True,
    "heartbeat_tick_200": r.get("heartbeat_tick_200") is True,
    "enqueued_id": r.get("enqueued_id") is True,
    "goal_completed": r.get("goal_final_status") in ("completed", "done"),
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "final": r.get("goal_final_status")}))
sys.exit(0 if ok else 1)

