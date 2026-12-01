"""Launch the LAN Hub with its browser control surface."""

import os

import uvicorn

from .runtime import HubRuntime
from .web import create_app

UDP_HOST = os.getenv("HUB_UDP_HOST", "0.0.0.0")
UDP_PORT = int(os.getenv("HUB_UDP_PORT", "8081"))
WEB_HOST = os.getenv("HUB_WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.getenv("HUB_WEB_PORT", "8080"))

app = create_app(HubRuntime(UDP_HOST, UDP_PORT))


if __name__ == "__main__":
    uvicorn.run(app, host=WEB_HOST, port=WEB_PORT)
