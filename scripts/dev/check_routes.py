from jarvis_one.gateway.app import app
from jarvis_one.gateway import routes

app.include_router(routes.router)

for i, r in enumerate(app.routes):
    if type(r).__name__ == "_IncludedRouter":
        print(f"Router {i}: {len(r.routes)} sub-routes")
        for j, sub in enumerate(r.routes):
            path = getattr(sub, 'path', 'N/A')
            methods = getattr(sub, 'methods', 'N/A')
            print(f"   {j}: {type(sub).__name__} {path} {methods}")
