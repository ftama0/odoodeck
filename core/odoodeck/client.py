"""The CLI's way into a running core: instances live in the core, so start/stop/logs go through its API."""

import json
import urllib.error
import urllib.request
from typing import Any

import psutil

from odoodeck import paths


class CoreNotRunning(Exception):
    pass


class ApiError(Exception):
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        super().__init__(body.get("title", f"HTTP {status}"))
        self.status, self.body = status, body
        self.code: str = body.get("code", "")


class Core:
    def __init__(self) -> None:
        session = paths.app_home() / "core.json"
        try:
            data = json.loads(session.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CoreNotRunning() from exc
        # A force-killed core leaves core.json behind: trust it only while its process lives.
        if not psutil.pid_exists(int(data.get("pid", 0))):
            raise CoreNotRunning()
        self.base = f"http://127.0.0.1:{data['port']}/api/v1"
        self.token = data["token"]

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        request = urllib.request.Request(
            self.base + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - fixed 127.0.0.1 URL
                return json.loads(response.read() or b"null")
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read() or b"{}")
            except ValueError:
                payload = {}
            raise ApiError(exc.code, payload) from exc
        except urllib.error.URLError as exc:
            raise CoreNotRunning() from exc
