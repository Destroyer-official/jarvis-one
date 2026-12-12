import uvicorn
from jarvis_one.gateway.app import app
uvicorn.run(app, host="127.0.0.1", port=8099, log_level="warning")
