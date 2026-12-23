"""goal_web contract tests (contracts/goal_web.md).

Uses synthetic temporary directories only.
"""

from __future__ import annotations

from datetime import date
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
from types import ModuleType
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ky.__main__ import main
from ky.goal_api import DayNotFound
from ky.goal_ui import read_asset
from ky.goal_web import (
    create_server, list_subject_days, load_day_view, render_day_html,
)
from ky.models import ContractError

DAY = date(2026, 12, 15)
BASELINE = "db43e0e7fbdbbfdecd5422ef1d0c85d7aafdca00"


def _write_day(
    store: Path, subject: str, day: date, *, with_pacing: bool = True,
    legacy_draft: bool = False,
) -> None:
    day_dir = store / "subjects" / subject / "days" / day.isoformat()
    day_dir.mkdir(parents=True, exist_ok=True)
    plan = {
        "plan_id": f"{subject}:{day.isoformat()}:g@r1:l@r1:s1",
        "subject_id": subject,
        "as_of": day.isoformat(),
        "current_stage_id": "s1",
        "available_minutes": 85,
        "total_allocated_minutes": 20,
        "unused_minutes": 65,
        "channels": [
            {"channel": "mainline", "allocated_minutes": 20,
             "selected_ids": ["r.demo"], "deferred_ids": []},
        ],
        "training_items": [
            {
                "channel": "mainline", "requirement_id": "r.demo",
                "knowledge_point_id": f"{subject}.demo", "kind": "new",
                "estimated_minutes": 20,
                "practice_spec": {"focus_action": "理解核心概念"},
            },
        ],
    }
    if with_pacing:
        plan["deadline_pacing"] = {
            "deadline": "2026-12-20", "mode": "hard",
            "remaining_total_days": 6, "remaining_plan_days": 4, "buffer_days": 2,
            "remaining_requirement_count": 1, "remaining_requirement_minutes": 20,
            "recommended_daily_minutes": 85, "min_daily_minutes": 55,
            "budget_source": "deadline_auto", "pace_status": "on_track", "gap_minutes": 0,
        }
    (day_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    draft = {
        "plan_id": plan["plan_id"],
        "items": [{
            "requirement_id": "r.demo",
            "lesson_blocks": [
                {"id": "concept", "content": "概念讲解正文"},
                {"id": "principle", "content": "原理步骤正文"},
                {"id": "worked_example", "content": "示范例题正文"},
                {"id": "transfer_and_pitfalls", "content": "易错点正文"},
            ],
            "variant_id": "v1", "prompt": "请回答核心问题", "pass_criterion": "答案正确",
        }],
    }
    if legacy_draft:
        del draft["items"][0]["lesson_blocks"]
        draft["items"][0]["explanation"] = "历史单段讲解正文"
    (day_dir / "draft_accepted.json").write_text(
        json.dumps(draft, ensure_ascii=False), encoding="utf-8",
    )
    (day_dir / "response_template.yaml").write_text(
        "attempts:\n- id: resp-1\n  requirement_id: r.demo\n"
        "  outcome: '<fill: correct|incorrect|stuck>'\n",
        encoding="utf-8",
    )


class GoalWebTests(unittest.TestCase):
    def baseline_ports(self) -> tuple[ModuleType, ModuleType]:
        repo = Path(__file__).resolve().parents[2]
        modules = {"_goal_web_baseline": ModuleType("_goal_web_baseline")}
        sources = {}
        for name in ("loader", "render"):
            sources[name] = subprocess.check_output([
                "git", "show", f"{BASELINE}:ky/goal_web/{name}.py",
            ], cwd=repo).decode("utf-8")
            full_name = f"_goal_web_baseline.{name}"
            modules[full_name] = ModuleType(full_name)
        self.assertIn("@dataclass(frozen=True)", sources["loader"])
        self.assertNotIn("ky.goal_api", sources["loader"])
        with mock.patch.dict(sys.modules, modules):
            for name in ("loader", "render"):
                exec(compile(sources[name], f"{BASELINE}/{name}.py", "exec"),
                     modules[f"_goal_web_baseline.{name}"].__dict__)
        return modules["_goal_web_baseline.loader"], modules["_goal_web_baseline.render"]

    def test_load_render_and_cli_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "store"
            _write_day(store, "demo", DAY)
            self.assertEqual(list_subject_days(store, subject_id="demo"), (DAY,))
            view = load_day_view(store, subject_id="demo", day=DAY)
            html_text = render_day_html(view, days=(DAY,))
            for marker in ("window.__GOAL_EMBEDDED__", "截止日与进度控速",
                           "1. 概念与直觉", "查看 / 收起参考答案", "复制回执 YAML",
                           "概念讲解正文"):
                self.assertIn(marker, html_text)
            out_file = Path(tmp) / "out.html"
            code = main([
                "goal-web", "render", "--store-root", str(store),
                "--subject", "demo", "--day", DAY.isoformat(), "--out", str(out_file),
            ])
            self.assertEqual(code, 0)
            self.assertEqual(out_file.read_text(encoding="utf-8"), html_text)

    def test_local_loopback_server_serves_goal_ui_and_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "store"
            _write_day(store, "demo", DAY, with_pacing=False)
            with self.assertRaises(ContractError):
                create_server(store, subject_id="demo", host="0.0.0.0", port=0)
            server = create_server(store, subject_id="demo", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urlopen(f"http://127.0.0.1:{port}/health") as resp:
                    self.assertEqual(resp.status, 200)
                with urlopen(f"http://127.0.0.1:{port}/") as resp:
                    self.assertEqual(resp.read(), read_asset("index.html"))
                with urlopen(f"http://127.0.0.1:{port}/assets/style.css") as resp:
                    self.assertEqual(resp.headers["Content-Type"], "text/css; charset=utf-8")
                    self.assertIn(b"#f8f3ed", resp.read())
                with self.assertRaises(HTTPError) as missing_asset:
                    urlopen(f"http://127.0.0.1:{port}/assets/does-not-exist.js")
                self.assertEqual(missing_asset.exception.code, 404)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


class GoalWebApiTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Path(temporary.name) / "store"
        _write_day(self.store, "demo", DAY)
        self.root = self.store / "subjects/demo/days" / DAY.isoformat()

    def start_server(self, *, subject: str = "demo", default_day: date | None = None) -> None:
        server = create_server(
            self.store, subject_id=subject, default_day=default_day, port=0,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.base_url = f"http://127.0.0.1:{server.server_address[1]}"

        def stop() -> None:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        self.addCleanup(stop)

    def request_json(self, route: str, *, method: str = "GET") -> tuple[int, dict]:
        request = Request(self.base_url + route, method=method)
        try:
            response = urlopen(request)
        except HTTPError as error:
            response = error
        with response:
            self.assertEqual(response.headers["Content-Type"],
                             "application/json; charset=utf-8")
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_context_days_day_and_legacy_routes_are_readonly(self) -> None:
        before = {path.name: path.read_bytes() for path in self.root.iterdir()}
        self.start_server()
        status, context = self.request_json("/api/v1/context")
        self.assertEqual(status, 200)
        self.assertEqual(context, {
            "api_version": 1, "subject_id": "demo", "default_day": DAY.isoformat(),
            "latest_day": DAY.isoformat(), "day_count": len((DAY,)), "read_only": True,
        })
        self.assertEqual(self.request_json("/api/v1/days"), (200, {
            "api_version": 1, "subject_id": "demo", "days": [DAY.isoformat()],
        }))
        status, payload = self.request_json(f"/api/v1/days/{DAY.isoformat()}")
        self.assertEqual(status, 200)
        self.assertEqual(payload["day"], DAY.isoformat())
        self.assertTrue(payload["receipt"]["available"])
        self.assertEqual(payload["training_items"][0]["lesson"]["variant_id"], "v1")
        for route in ("/", f"/day/{DAY.isoformat()}"):
            with urlopen(self.base_url + route) as response:
                self.assertEqual(response.read(), read_asset("index.html"))
        with urlopen(self.base_url + "/health") as response:
            self.assertEqual(response.read(), b"ok\n")
        self.assertEqual({path.name: path.read_bytes() for path in self.root.iterdir()}, before)

    def test_empty_context_and_days(self) -> None:
        self.start_server(subject="empty")
        status, payload = self.request_json("/api/v1/context")
        self.assertEqual(status, 200)
        self.assertIsNone(payload["default_day"])
        self.assertIsNone(payload["latest_day"])
        self.assertEqual(self.request_json("/api/v1/days"), (200, {
            "api_version": 1, "subject_id": "empty", "days": [],
        }))

    def test_explicit_default_day(self) -> None:
        explicit = date(2026, 12, 14)
        self.start_server(default_day=explicit)
        status, payload = self.request_json("/api/v1/context")
        self.assertEqual(status, 200)
        self.assertEqual(payload["default_day"], explicit.isoformat())
        self.assertEqual(payload["latest_day"], DAY.isoformat())

    def test_invalid_and_missing_day(self) -> None:
        self.start_server()
        for raw in ("not-a-date", "2026-02-30", "20261215"):
            with self.subTest(day=raw):
                status, payload = self.request_json(f"/api/v1/days/{raw}")
                self.assertEqual(status, 400)
                self.assertEqual(payload["error"]["code"], "invalid_day")
                self.assertEqual(payload["error"]["field"], "day")
        status, payload = self.request_json("/api/v1/days/2026-12-14")
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "day_not_found")
        self.assertEqual(payload["error"]["field"], "day")
        self.assertEqual(payload["error"]["message"], "frozen day plan not found")
        with urlopen(self.base_url + "/day/2026-12-14") as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), read_asset("index.html"))
        with self.assertRaises(HTTPError) as bad_route:
            urlopen(self.base_url + "/day/not-a-date")
        self.assertEqual(bad_route.exception.code, 404)

    def test_legacy_explanation_api_returns_422_and_ui_shell_serves(self) -> None:
        _write_day(self.store, "demo", DAY, legacy_draft=True)
        self.start_server()
        status, payload = self.request_json(f"/api/v1/days/{DAY.isoformat()}")
        self.assertEqual(status, 422)
        self.assertEqual(payload["error"]["code"], "invalid_frozen_data")
        for route in ("/", f"/day/{DAY.isoformat()}"):
            with urlopen(self.base_url + route) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), read_asset("index.html"))

    def test_corrupt_frozen_data_and_mismatched_plan_id(self) -> None:
        self.start_server()
        route = f"/api/v1/days/{DAY.isoformat()}"
        path = self.root / "draft_accepted.json"
        draft = json.loads(path.read_text(encoding="utf-8"))
        (self.root / "draft.json").write_text(json.dumps(draft), encoding="utf-8")
        draft["plan_id"] = "another-plan"
        for content in ("{broken", json.dumps(draft)):
            with self.subTest(content=content):
                path.write_text(content, encoding="utf-8")
                status, payload = self.request_json(route)
                self.assertEqual(status, 422)
                self.assertEqual(payload["error"]["code"], "invalid_frozen_data")

    def test_non_get_methods(self) -> None:
        self.start_server()
        before = {path.name: path.read_bytes() for path in self.root.iterdir()}
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
            for route in ("/api/v1/context", "/api/v1/days",
                          f"/api/v1/days/{DAY.isoformat()}"):
                with self.subTest(method=method, route=route):
                    status, payload = self.request_json(route, method=method)
                    self.assertEqual(status, 405)
                    self.assertEqual(payload["error"], {
                        "code": "method_not_allowed", "message": "only GET is supported",
                        "field": None,
                    })
        self.assertEqual({path.name: path.read_bytes() for path in self.root.iterdir()}, before)

    def test_head_keeps_error_headers_without_writing_body(self) -> None:
        self.start_server()
        address = ("127.0.0.1", int(self.base_url.rsplit(":", 1)[1]))
        with socket.create_connection(address, timeout=5) as connection:
            connection.sendall(b"HEAD /api/v1/context HTTP/1.0\r\nHost: localhost\r\n\r\n")
            with connection.makefile("rb") as response:
                headers, body = response.read().split(b"\r\n\r\n", 1)
        expected_body = json.dumps({"error": {
            "code": "method_not_allowed", "message": "only GET is supported", "field": None,
        }}, ensure_ascii=False).encode("utf-8")
        self.assertTrue(headers.startswith(b"HTTP/1.0 405 "))
        self.assertIn(b"Content-Type: application/json; charset=utf-8\r\n", headers)
        self.assertIn(f"Content-Length: {len(expected_body)}".encode("ascii"), headers)
        self.assertEqual(body, b"")
