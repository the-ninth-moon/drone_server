"""Launch the V1 LAN Hub with its small browser control surface."""

import os
import uvicorn

from .runtime import HubRuntime
from .web import create_app

UDP_HOST = os.getenv("V1_UDP_HOST", "0.0.0.0")
UDP_PORT = int(os.getenv("V1_UDP_PORT", "8081"))
WEB_HOST = os.getenv("V1_WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.getenv("V1_WEB_PORT", "8080"))

app = create_app(HubRuntime(UDP_HOST, UDP_PORT))


if __name__ == "__main__":
    uvicorn.run(app, host=WEB_HOST, port=WEB_PORT)
