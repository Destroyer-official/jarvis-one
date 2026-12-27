import json, os, pathlib, sqlite3, urllib.request

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def post(path, body, timeout=260):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
seed_db = out / "users_v1.sqlite"
c = sqlite3.connect(seed_db)
c.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
c.executemany("INSERT INTO users (id, name) VALUES (?, ?)", [(1, "Alice"), (2, "Bob"), (3, "Carol")])
c.commit(); c.close()

pr = (
    f"In {out}, create migrate_db.py and test_migrate_db.py and run pytest.\n"
    "Implement migrate_v1_to_v2(db_path: str, backup_path: str) -> dict (stdlib sqlite3 + shutil ONLY):\n"
    "- Copy db_path to backup_path before modifying.\n"
    "- Enable PRAGMA journal_mode=WAL.\n"
    "- Idempotently add column `email TEXT NOT NULL DEFAULT ''` to table `users` if missing (check PRAGMA table_info(users)).\n"
    "- Create index `idx_users_name` ON `users(name)` IF NOT EXISTS.\n"
    "- Return {'rows': row_count, 'integrity': integrity_check_result}."
)
_, data = post("/api/agent/run", {"session_id": "ch48-mig", "prompt": pr, "max_steps": 8, "timeout_s": 240.0}, timeout=260)
r = data.get("run") or data
print(json.dumps({"_http": 200, "status": r.get("status") or "completed", "backend": r.get("backend"), "model": r.get("model"), "steps": r.get("steps") or []}))

