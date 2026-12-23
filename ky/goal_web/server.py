"""goal_web local loopback HTTP server (contracts/goal_web.md).

Public interface: create_server. Read-only, bound to 127.0.0.1.
"""

from __future__ import annotations

from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import urlparse

from ky.goal_api import GoalApiError, InvalidDay, project_context, project_day, project_days
from ky.goal_ui import asset_content_type, read_asset
from ky.models import ContractError

from .loader import list_subject_days, load_day_view


def _parse_day(raw: str) -> date | None:
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == raw else None


def create_server(
    store_root: Path, *, subject_id: str, default_day: date | None = None,
    host: str = "127.0.0.1", port: int = 8760,
) -> ThreadingHTTPServer:
    """Create a read-only local HTTP server serving goal_ui and /api/v1/."""
    if not isinstance(store_root, Path):
        raise ContractError("expected a Path", "store_root")
    if default_day is not None and type(default_day) is not date:
        raise ContractError("expected a date or None", "default_day")
    if host not in ("127.0.0.1", "localhost"):
        raise ContractError("only local loopback host is allowed", "host")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self) -> None:
            route = urlparse(self.path).path.rstrip("/") or "/"
            if route == "/api/v1" or route.startswith("/api/v1/"):
                self._api_get(route)
                return
            self._ui_get(route)

        def _json(self, status: int, payload: dict[str, object]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(status, "application/json; charset=utf-8", body)

        def _api_error(self, error: GoalApiError) -> None:
            self._json(error.http_status, {"error": {
                "code": error.code, "message": error.message, "field": error.field,
            }})

        def _api_get(self, route: str) -> None:
            try:
                payload = self._api_payload(route)
            except GoalApiError as exc:
                self._api_error(exc)
                return
            self._json(HTTPStatus.OK, payload)

        def _api_payload(self, route: str) -> dict[str, object]:
            if route == "/api/v1/context":
                days = list_subject_days(store_root, subject_id=subject_id)
                return project_context(
                    subject_id=subject_id, days=days, default_day=default_day,
                )
            if route == "/api/v1/days":
                days = list_subject_days(store_root, subject_id=subject_id)
                return project_days(subject_id=subject_id, days=days)
            if route.startswith("/api/v1/days/"):
                target_day = _parse_day(route[len("/api/v1/days/"):])
                if target_day is None:
                    raise InvalidDay()
                return project_day(load_day_view(
                    store_root, subject_id=subject_id, day=target_day,
                ))
            raise GoalApiError("API route not found", code="not_found", http_status=404)

        def _reject_method(self) -> None:
            route = urlparse(self.path).path
            if route == "/api/v1" or route.startswith("/api/v1/"):
                self._api_error(GoalApiError(
                    "only GET is supported", code="method_not_allowed", http_status=405,
                ))
                return
            self.send_error(HTTPStatus.NOT_IMPLEMENTED,
                            f"Unsupported method ({self.command!r})")

        do_POST = _reject_method
        do_PUT = _reject_method
        do_DELETE = _reject_method
        do_PATCH = _reject_method
        do_HEAD = _reject_method
        do_OPTIONS = _reject_method
        do_TRACE = _reject_method
        do_CONNECT = _reject_method

        def _ui_get(self, route: str) -> None:
            if route == "/health":
                self._send(HTTPStatus.OK, "text/plain; charset=utf-8", b"ok\n")
                return
            if route.startswith("/assets/"):
                asset_name = route[len("/assets/"):]
                try:
                    body = read_asset(asset_name)
                    ctype = asset_content_type(asset_name)
                except ContractError:
                    self._send(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"not found\n")
                    return
                self._send(HTTPStatus.OK, ctype, body)
                return
            if route == "/" or (route.startswith("/day/") and _parse_day(route[5:]) is not None):
                self._send(HTTPStatus.OK, "text/html; charset=utf-8", read_asset("index.html"))
                return
            self._send(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"not found\n")

    return ThreadingHTTPServer((host, port), Handler)
