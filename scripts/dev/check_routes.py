from jarvis_one.gateway.app import app

for i, r in enumerate(app.routes):
    path = getattr(r, "path", "N/A")
    methods = sorted(getattr(r, "methods", []) or [])
    print(f"{i:03d}: {type(r).__name__} {path} {methods}")
