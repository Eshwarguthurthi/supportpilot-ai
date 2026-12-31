import os

import uvicorn

from .api import create_app

app = create_app()
host = os.getenv("HOST", "127.0.0.1")
port = int(os.getenv("PORT", "8000"))
print(f"SupportPilot:  http://localhost:{port}/   (model: {app.state.model_name})", flush=True)
uvicorn.run(app, host=host, port=port, log_level="warning")
