from jarvis_one.gateway.app import app

# Use OpenAPI schema to get all routes
openapi = app.openapi()
paths = sorted(openapi.get("paths", {}).keys())
with open("artifacts/routes.txt", "w") as f:
    for path in paths:
        methods = sorted(openapi["paths"][path].keys())
        f.write(f"{path} {methods}\n")
        print(f"{path} {methods}")

print(f"\nWrote {len(paths)} paths to artifacts/routes.txt")
