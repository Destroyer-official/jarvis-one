import sqlite3
conn = sqlite3.connect("data/db/assistant.db")
cur = conn.cursor()
cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
tables = [r[0] for r in cur.fetchall()]
print("TABLES:", tables)
for (t,) in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
    cur.execute(f"PRAGMA table_info({t})")
    cols = [r[1] for r in cur.fetchall()]
    cur.execute(f"SELECT COUNT(*) FROM {t}")
    count = cur.fetchone()[0]
    print(f"  {t}: cols={cols} rows={count}")
    cur.execute(f"SELECT * FROM {t} LIMIT 3")
    for row in cur.fetchall():
        print("   ", row)
conn.close()
