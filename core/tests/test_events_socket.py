"""The events socket over a real server: TestClient speaks WebSocket by itself and would hide a missing library."""

import json
import socket
import threading
import time

import uvicorn
from websockets.sync.client import connect

from odoodeck.api import create_app
from odoodeck.events import EventBus
from odoodeck.jobs import JobManager


def test_events_reach_a_real_websocket_client() -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    bus = EventBus()
    app = create_app("t0k3n", bus, JobManager(bus), {f"127.0.0.1:{port}"})
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="websockets-sansio"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        with connect(f"ws://127.0.0.1:{port}/api/v1/events?token=t0k3n", open_timeout=5) as ws:
            time.sleep(0.2)  # let the server subscribe this client
            bus.publish("job.done", {"id": "abc"})
            event = json.loads(ws.recv(timeout=5))
        assert (event["type"], event["data"]) == ("job.done", {"id": "abc"})
    finally:
        server.should_exit = True
        thread.join(timeout=10)
