import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from odoodeck import health
from odoodeck.api import create_app
from odoodeck.events import EventBus
from odoodeck.jobs import JobManager

TOKEN = "t0k3n"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setattr(
        health,
        "run_all",
        lambda **_: [
            health.CheckResult("git", "Git", health.Status.OK, "git version 2.52"),
        ],
    )
    bus = EventBus()
    jobs = JobManager(bus)
    app = create_app(TOKEN, bus, jobs, {"127.0.0.1:8765"})
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield client, bus, jobs


def test_health_requires_token(ctx):
    client, _, _ = ctx
    r = client.get("/api/v1/health")
    assert r.status_code == 401
    assert r.headers["content-type"] == "application/problem+json"
    assert r.json()["code"] == "UNAUTHORIZED"


def test_health_with_token(ctx):
    client, _, _ = ctx
    r = client.get("/api/v1/health", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["checks"] == [
        {"id": "git", "label": "Git", "status": "ok", "detail": "git version 2.52", "fix": None}
    ]


def test_foreign_host_is_rejected(ctx):
    client, _, _ = ctx
    r = client.get("/api/v1/health", headers={**AUTH, "Host": "evil.example:8765"})
    assert r.status_code == 400
    assert r.json()["code"] == "BAD_HOST"


def test_cors_allows_tauri_origin_only(ctx):
    client, _, _ = ctx
    pre = {"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"}
    ok = client.options("/api/v1/health", headers={**pre, "Origin": "http://tauri.localhost"})
    assert ok.headers.get("access-control-allow-origin") == "http://tauri.localhost"
    bad = client.options("/api/v1/health", headers={**pre, "Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in bad.headers


def test_unknown_job_is_a_problem(ctx):
    client, _, _ = ctx
    r = client.get("/api/v1/jobs/nope", headers=AUTH)
    assert r.status_code == 404
    assert r.json()["type"] == "urn:odoodeck:error:job-not-found"


def test_events_socket_needs_token(ctx):
    client, _, _ = ctx
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/api/v1/events?token=wrong", headers={"host": "127.0.0.1:8765"}) as ws,
    ):
        ws.receive_json()


def test_events_socket_streams_events(ctx):
    client, bus, _ = ctx
    # The test client sends Host: testserver on WebSockets; a real browser sends the core's address.
    with client.websocket_connect(f"/api/v1/events?token={TOKEN}", headers={"host": "127.0.0.1:8765"}) as ws:
        bus.publish("health.changed", {"id": "git"})
        event = ws.receive_json()
    assert event["type"] == "health.changed"
    assert event["data"] == {"id": "git"}
