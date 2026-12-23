"""M74 contract tests (contracts/ai_draft.md), using only synthetic task inputs."""

import io
import json
import os
import tempfile
import threading
import time
import unittest
from collections import deque
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import yaml

from ky.__main__ import main
from ky.ai_draft import (
    AiDraftProblems, Problem, TaskSpec, collect_result, load_profiles, prepare_pack,
    resolve_executor, run_pack,
)
from ky.models import ContractError
from ky.workspace import WORKSPACE_FILENAME, load_workspace

_KIND = "synthetic.points.v1"
_ENV = "KY_M74_TEST_API_KEY"
_SPEC = TaskSpec(_KIND, "按合成输入起草。", {"type": "object"}, {"ok": True})
_PAYLOAD = {"source": "synthetic source text"}
_PROBLEM = Problem("wrong_value", "ok", "请把 ok 改为 true")


@contextmanager
def _server(*responses):
    replies = deque(responses)
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers, data))
            status, reply = replies.popleft() if replies else (500, {})
            body = json.dumps(reply).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/", requests
        finally:
            server.shutdown()
            thread.join()


def _openai(text):
    return 200, {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


def _command(processing="local", *, argv=None, timeout=10):
    return {"type": "command", "processing": processing, "timeout_seconds": timeout,
            "argv": ["synthetic"] if argv is None else argv}


def _http(base, kind="openai_chat", **kwargs):
    return {"type": kind, "processing": "remote", "timeout_seconds": 3,
            "base_url": base, "model": "synthetic-model", **kwargs}


def _validate(obj):
    return [] if obj.get("ok") is True else [_PROBLEM]


class AiDraftContractTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.registry = self.root / WORKSPACE_FILENAME
        self.document = {
            "schema_version": 2,
            "subjects": {"alpha": {"name": "Alpha", "tree_grammar": "flat"}},
            "reference": {"knowledge_trees": {}, "exam_indexes": {}, "ledger": "ledger.yaml"},
            "materials": {"raw_root": "raw"},
            "state": {"review_queue": "queue", "plans": "plans"},
            "settings": {},
            "staging": "staging",
            "projection": "projection.sqlite",
        }

    def _yaml(self, name, document):
        (self.root / name).write_text(yaml.safe_dump(document), encoding="utf-8")

    def _workspace(self):
        self._yaml(self.registry.name, self.document)
        return load_workspace(self.registry)

    def _profiles(self, profiles, **fields):
        self.document["settings"]["ai_draft_profiles"] = "profiles.yaml"
        self._yaml("profiles.yaml", {"schema_version": 1, "profiles": profiles, **fields})
        return self._workspace()

    def _preferences(self, **choice):
        self.document["settings"]["preferences"] = "prefs.yaml"
        self._yaml("prefs.yaml", {
            "schema_version": 1, "evidence_rule": "mentioned_only", "timezone": "UTC",
            "run": {"mode": "manual"}, "sync": "local",
            "ai_draft": {"tasks": {_KIND: choice}},
        })
        return self._workspace()

    def _pack(self, ws, pack_id="draft"):
        return prepare_pack(ws, pack_id=pack_id, spec=_SPEC, payload=_PAYLOAD)

    def _run(self, pack, ws):
        return run_pack(pack, resolve_executor(ws, _KIND), validate=_validate)

    def _check_problem(self, outcome, code, attempts):
        self.assertEqual(outcome.status, "needs_action")
        self.assertIsNone(outcome.result)
        self.assertEqual(outcome.problems[0].code, code)
        self.assertEqual(outcome.attempts, attempts)

    def test_prepare_pack_and_reprepare(self):
        ws = self._workspace()
        pack = self._pack(ws)
        self.assertEqual(pack.path, self.root / "staging" / "ai_draft" / "draft")
        for file, expected in [("input.json", _PAYLOAD), ("output.schema.json", _SPEC.schema),
                               ("example.json", _SPEC.example)]:
            self.assertEqual(json.loads((pack.path / file).read_bytes()), expected)
        task = (pack.path / "TASK.md").read_text(encoding="utf-8")
        self.assertIn(_SPEC.instructions, task)
        reply = self._run(pack, ws).reply_path
        self.assertIn(str(reply), task)
        reply.write_text('{"ok": true}', encoding="utf-8")
        before = {file.name: file.read_bytes() for file in reply.parent.iterdir()}
        prepare_pack(ws, pack_id=pack.pack_id, spec=_SPEC, payload={"source": "new input"})
        self.assertEqual({file.name: file.read_bytes() for file in reply.parent.iterdir()}, before)
        current = json.loads((pack.path / "input.json").read_bytes())
        self.assertEqual(current, {"source": "new input"})

    def test_executor_selection_and_local_only(self):
        ws = self._profiles({"near": _command(), "far": _command("remote")}, default="near")
        self.assertEqual(resolve_executor(ws, _KIND).name, "near")
        ws = self._preferences(executor="far")
        self.assertEqual(resolve_executor(ws, _KIND).name, "far")
        self.assertEqual(resolve_executor(ws, _KIND, override="near").name, "near")
        self.assertFalse(resolve_executor(ws, _KIND, override="manual").unconfigured)
        with self.assertRaises(AiDraftProblems):
            resolve_executor(ws, _KIND, override="missing")
        ws = self._preferences(executor="far", local_only=True)
        with self.assertRaises(AiDraftProblems):
            resolve_executor(ws, _KIND)
        self.assertEqual(resolve_executor(ws, _KIND, override="near").processing, "local")
        ws = self._preferences(executor="near", local_only=True)
        with self.assertRaises(AiDraftProblems):
            resolve_executor(ws, _KIND, override="far")
        self.assertEqual(resolve_executor(ws, _KIND).processing, "local")

    def test_unconfigured_manual(self):
        for ws in (self._workspace(), self._profiles({"near": _command()})):
            executor = resolve_executor(ws, _KIND)
            self.assertEqual(executor.name, "manual")
            self.assertTrue(executor.unconfigured)
            self.assertEqual(self._run(self._pack(ws), ws).status, "awaiting_result")

    def test_profile_file_rules(self):
        profiles = {"near": _command()}
        self.assertEqual(load_profiles(self._workspace()).profiles, {})
        loaded = load_profiles(self._profiles(profiles, default="near"))
        self.assertEqual(loaded.default, "near")
        self.assertEqual(loaded.profiles, profiles)
        for name, profile, path in [
            ("near", _command() | {"unknown": True}, "profiles.near.unknown"),
            ("near", _http("https://api.example.com", api_key="placeholder"),
             "profiles.near.api_key"),
            ("manual", _command(), "profiles.manual"),
        ]:
            with self.subTest(path=path), self.assertRaises(ContractError) as caught:
                load_profiles(self._profiles({name: profile}))
            self.assertEqual(caught.exception.path, path)

    def test_missing_api_key_prevents_request(self):
        with _server() as (base, requests), patch.dict(os.environ, {_ENV: "synthetic"}):
            del os.environ[_ENV]
            ws = self._profiles({"remote": _http(base, api_key_env=_ENV)}, default="remote")
            pack = self._pack(ws)
            with self.assertRaises(ContractError):
                self._run(pack, ws)
            self.assertEqual(requests, [])
            self.assertFalse((pack.path / "status.json").exists())

    def test_manual_result_can_be_fixed_without_a_call(self):
        ws = self._workspace()
        pack = self._pack(ws)
        pending = self._run(pack, ws)
        self.assertEqual(pending.status, "awaiting_result")
        self.assertEqual(pending.attempts, 0)
        pending.reply_path.write_text("not a JSON document", encoding="utf-8")
        self._check_problem(collect_result(pack, validate=_validate), "not_json", 0)
        pending.reply_path.write_text('{"ok": true}', encoding="utf-8")
        outcome = collect_result(pack, validate=_validate)
        self.assertEqual(outcome.status, "accepted")
        self.assertEqual(outcome.attempts, 0)
        self.assertEqual(outcome.result, _SPEC.example)

    def test_run_pack_finishes_running_attempt_with_existing_reply(self):
        ws = self._profiles({"near": _command()}, default="near")
        pack = self._pack(ws)
        ledger = pack.path / "status.json"
        entry = {"n": 1, "executor": "near", "outcome": "running", "code": None}
        ledger.write_text(json.dumps([entry]), encoding="utf-8")
        reply = pack.path / "attempts" / "01" / "result.json"
        reply.parent.mkdir(parents=True)
        reply.write_text(json.dumps(_SPEC.example), encoding="utf-8")

        self.assertEqual(self._run(pack, ws).status, "accepted")
        self.assertEqual(json.loads(ledger.read_bytes()), [dict(entry, outcome="accepted")])

    def test_openai_chat(self):
        text = '```json\n{"ok": true}\n```'
        with _server(_openai(text)) as (base, requests), patch.dict(os.environ, {_ENV: "test-key"}):
            ws = self._profiles({"remote": _http(base, api_key_env=_ENV)}, default="remote")
            outcome = self._run(self._pack(ws), ws)
        self.assertEqual(outcome.status, "accepted")
        self.assertEqual(outcome.reply_path.read_bytes(), text.encode("utf-8"))
        (path, headers, body), = requests
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer test-key")
        system, user = body["messages"]
        self.assertEqual(system, {"role": "system", "content": _SPEC.instructions})
        self.assertEqual(user["role"], "user")
        self.assertIn(_PAYLOAD["source"], user["content"])

    def test_openai_empty_content_is_not_retried(self):
        with _server(_openai("")) as (base, requests):
            ws = self._profiles({"remote": _http(base)}, default="remote")
            self._check_problem(self._run(self._pack(ws), ws), "no_result", 1)
            self.assertEqual(len(requests), 1)

    def test_anthropic_messages(self):
        content = [{"type": "text", "text": '{"ok": '}, {"type": "thinking"},
                   {"type": "text", "text": 'true}'}]
        for reason in ("end_turn", "max_tokens"):
            with self.subTest(reason=reason), _server((200, {
                "content": content, "stop_reason": reason,
            })) as (base, requests), patch.dict(os.environ, {_ENV: "test-key"}):
                profile = _http(base, "anthropic_messages", api_key_env=_ENV, max_tokens=45)
                ws = self._profiles({"remote": profile}, default="remote")
                outcome = self._run(self._pack(ws, reason), ws)
                if reason == "max_tokens":
                    self._check_problem(outcome, "truncated", 1)
                else:
                    self.assertEqual(outcome.result, _SPEC.example)
                (path, headers, body), = requests
                self.assertEqual(path, "/v1/messages")
                self.assertEqual(headers["x-api-key"], "test-key")
                self.assertEqual(headers["anthropic-version"], "2023-06-01")
                self.assertEqual(body["system"], _SPEC.instructions)
                self.assertEqual(body["max_tokens"], 45)

    def test_validation_retry_and_call_limit(self):
        rejected = _openai('{"ok": false}')
        for label, second in [("accepted", _openai('{"ok": true}')), ("needs_action", rejected)]:
            with self.subTest(label=label), _server(rejected, second) as (base, requests):
                ws = self._profiles({"remote": _http(base)}, default="remote")
                pack = self._pack(ws, label)
                outcome = self._run(pack, ws)
                self.assertEqual(outcome.status, label)
                self.assertEqual(outcome.attempts, 2)
                self.assertEqual(len(requests), 2)
                self.assertIn(_PROBLEM.hint, requests[1][2]["messages"][1]["content"])
                error_file = outcome.reply_path.parent / "error.json"
                self.assertEqual(json.loads(error_file.read_bytes()), [
                    {"code": _PROBLEM.code, "field": "ok", "hint": _PROBLEM.hint},
                ])
                if label == "needs_action":
                    self._check_problem(outcome, _PROBLEM.code, 2)
                    self._check_problem(self._run(pack, ws), "attempts_exhausted", 2)
                else:
                    self.assertEqual(self._run(pack, ws).status, "accepted")
                self.assertEqual(len(requests), 2)

    def test_http_failure_is_not_retried(self):
        with _server((500, {"private": "synthetic body"})) as (base, requests):
            ws = self._profiles({"remote": _http(base)}, default="remote")
            pack = self._pack(ws)
            self._check_problem(self._run(pack, ws), "http_500", 1)
            self.assertEqual(len(requests), 1)
            self.assertEqual(json.loads((pack.path / "status.json").read_bytes()), [
                {"n": 1, "executor": "remote", "outcome": "failed", "code": "http_500"},
            ])

    def test_exhausted_after_failed_calls_points_to_manual(self):
        with _server((500, {}), (500, {})) as (base, requests):
            ws = self._profiles({"remote": _http(base)}, default="remote")
            pack = self._pack(ws)
            self._check_problem(self._run(pack, ws), "http_500", 1)
            self._check_problem(self._run(pack, ws), "http_500", 2)
            exhausted = self._run(pack, ws)
            self._check_problem(exhausted, "attempts_exhausted", 2)
            self.assertIn("手填", exhausted.problems[0].hint)
            self.assertEqual(len(requests), 2)

    def test_caller_code_named_like_transport_failure_stays_fixable(self):
        def validate(obj):
            return [] if obj.get("ok") is True else [Problem("truncated", "ok", "请补全")]

        with _server(_openai('{"ok": false}'), _openai('{"ok": false}')) as (base, _):
            ws = self._profiles({"remote": _http(base)}, default="remote")
            pack = self._pack(ws)
            outcome = run_pack(pack, resolve_executor(ws, _KIND), validate=validate)
        self._check_problem(outcome, "truncated", 2)
        outcome.reply_path.write_text('{"ok": true}', encoding="utf-8")
        self.assertEqual(collect_result(pack, validate=validate).status, "accepted")

    def test_stop(self):
        reason = "原因" * 120
        with _server(_openai(json.dumps({"stop": reason}))) as (base, requests):
            ws = self._profiles({"remote": _http(base)}, default="remote")
            outcome = self._run(self._pack(ws), ws)
            self._check_problem(outcome, "stopped", 1)
            self.assertEqual(outcome.problems[0].hint, reason[:200])
            self.assertEqual(len(requests), 1)

    def _script(self, source):
        script = self.root / "命令 脚本.py"
        script.write_text(source, encoding="utf-8")
        return str(script)

    def test_command_with_spaces_and_unicode(self):
        script = self._script(
            "import sys\nfrom pathlib import Path\n"
            "task, reply = map(Path, sys.argv[1:])\n"
            "assert task.is_file() and Path.cwd() == task.parent\n"
            "assert str(reply) in task.read_text(encoding='utf-8')\n"
            "reply.write_text('{\"ok\": true}', encoding='utf-8')\n"
        )
        ws = self._profiles({"near": _command(argv=[script, "{task_file}", "{reply_file}"])},
                            default="near")
        outcome = self._run(self._pack(ws, "中文 任务"), ws)
        self.assertEqual(outcome.status, "accepted")
        self.assertEqual(outcome.attempts, 1)

    def test_command_without_reply(self):
        ws = self._profiles({"near": _command(argv=[self._script("pass\n")])}, default="near")
        self._check_problem(self._run(self._pack(ws), ws), "no_result", 1)

    def test_command_failed_reply_cannot_be_collected(self):
        script = self._script(
            "import sys\nfrom pathlib import Path\n"
            "Path(sys.argv[1]).write_text('{\"ok\": true}', encoding='utf-8')\n"
            "sys.exit(1)\n"
        )
        ws = self._profiles({"near": _command(argv=[script, "{reply_file}"])}, default="near")
        pack = self._pack(ws)
        outcome = self._run(pack, ws)
        self._check_problem(outcome, "exit_1", 1)
        self.assertEqual(collect_result(pack, validate=_validate).status, "needs_action")
        self.assertTrue(outcome.reply_path.with_name("result.failed.json").is_file())

    def test_late_reply_after_failed_call_is_not_collected(self):
        script = self._script("import sys\nsys.exit(1)\n")
        ws = self._profiles({"near": _command(argv=[script])}, default="near")
        pack = self._pack(ws)
        outcome = self._run(pack, ws)
        self._check_problem(outcome, "exit_1", 1)
        # A worker the wrapper left behind writes a valid reply after the wrapper failed.
        outcome.reply_path.write_text('{"ok": true}', encoding="utf-8")
        late = collect_result(pack, validate=_validate)
        self.assertEqual((late.status, late.problems[0].code), ("needs_action", "exit_1"))
        manual = run_pack(pack, resolve_executor(ws, _KIND, override="manual"),
                          validate=_validate)
        self.assertEqual(manual.status, "awaiting_result")
        self.assertNotEqual(manual.reply_path.parent, outcome.reply_path.parent)
        manual.reply_path.write_text('{"ok": true}', encoding="utf-8")
        self.assertEqual(collect_result(pack, validate=_validate).status, "accepted")

    def test_command_gets_error_file_on_retry(self):
        script = self._script(
            "import json, sys\nfrom pathlib import Path\n"
            "reply, error = map(Path, sys.argv[1:3])\n"
            "assert error == Path.cwd() / 'error.json'\n"
            "if error.is_file():\n"
            "    issues = json.loads(error.read_text(encoding='utf-8'))\n"
            "    assert issues[0]['code'] == sys.argv[3]\n"
            "reply.write_text(json.dumps({'ok': error.is_file()}), encoding='utf-8')\n"
        )
        profile = _command(argv=[script, "{reply_file}", "{error_file}", _PROBLEM.code])
        ws = self._profiles({"near": profile}, default="near")
        outcome = self._run(self._pack(ws), ws)
        self.assertEqual(outcome.status, "accepted")
        self.assertEqual(outcome.attempts, 2)

    def test_command_does_not_wait_for_child_after_exit(self):
        pending = self.root / "child-pending"
        pending.touch()
        script = self._script(
            "import subprocess, sys\n"
            "code = 'import sys, time; from pathlib import Path; time.sleep(5); ' "
            "'Path(sys.argv[1]).unlink(missing_ok=True)'\n"
            "subprocess.Popen([sys.executable, '-c', code, sys.argv[1]], "
            "cwd=sys.base_exec_prefix)\n"
        )
        profile = _command(argv=[script, str(pending)], timeout=30)
        ws = self._profiles({"near": profile}, default="near")
        pack = self._pack(ws)
        started = time.monotonic()
        outcome = self._run(pack, ws)
        elapsed = time.monotonic() - started
        # A five-second wait for the child would also fit under the ten-second bound.
        self.assertTrue(pending.exists())
        self.assertLess(elapsed, 10)
        self._check_problem(outcome, "no_result", 1)

    def test_command_timeout_kills_process_tree(self):
        marker = self.root / "grandchild-finished"
        script = self._script(
            "import subprocess, sys, time\n"
            "code = 'import sys, time; from pathlib import Path; time.sleep(5); ' "
            "'Path(sys.argv[1]).touch()'\n"
            "subprocess.Popen([sys.executable, '-c', code, sys.argv[1]])\n"
            "time.sleep(30)\n"
        )
        profile = _command(argv=[script, str(marker)], timeout=2)
        ws = self._profiles({"near": profile}, default="near")
        self._check_problem(self._run(self._pack(ws), ws), "timeout", 1)
        time.sleep(6)
        self.assertFalse(marker.exists())

    def _show(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["ai-draft", "show", "--workspace", str(self.registry), *args])
        return code, out.getvalue() + err.getvalue()

    def test_show_only_displays_key_state(self):
        self._workspace()
        code, text = self._show("--task", _KIND)
        self.assertEqual(code, 0)
        self.assertIn("未登记", text)
        self.assertIn("manual", text)
        ws = self._profiles({"remote": _http("https://api.example.com/v1", api_key_env=_ENV)},
                            default="remote")
        with patch.dict(os.environ, {_ENV: "synthetic-secret-value"}):
            code, text = self._show("--task", _KIND)
            self.assertEqual(code, 0)
            self.assertIn("已设置", text)
            self.assertNotIn("synthetic-secret-value", text)
            del os.environ[_ENV]
            code, text = self._show()
        self.assertEqual(code, 0)
        self.assertIn(str(ws.ai_draft_profiles), text)
        self.assertIn("remote：openai_chat", text)
        self.assertIn("外发", text)
        self.assertIn("未设置", text)
