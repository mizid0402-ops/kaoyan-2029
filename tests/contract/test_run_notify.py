"""M52 run notice acceptance; see contracts/run_notify.md.

Every workspace is a synthetic temporary fixture and the script runner is a recording fake:
no process is started and no notification is shown.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

from ky.models import ContractError
from ky.run_notify import Notice, send_notice
from ky.run_notify.port import (
    DUPLICATE, FAILED_EXIT, FAILED_TIMEOUT, NOT_REGISTERED, SCRIPT_TIMEOUT_SECONDS, SENT,
)
from ky.run_notify.store import ledger_path
from ky.workspace import WORKSPACE_FILENAME, load_workspace

DAY = date(2026, 11, 8)
NOW = datetime(2026, 11, 8, 12, 0, tzinfo=timezone(timedelta(hours=8)))
SCRIPT = "scripts/notify.py"


def make_workspace(root: Path, *, registered: bool = True, script_exists: bool = True):
    settings = {"notify_script": SCRIPT} if registered else {}
    document = {
        "schema_version": 2,
        "subjects": {"alpha": {"name": "Alpha"}},
        "reference": {
            "knowledge_trees": {}, "exam_indexes": {}, "paper_shapes": {},
            "topic_weights": "data/weights.json", "vocabulary_db": "data/vocabulary.sqlite",
            "ledger": "data/materials.yaml",
        },
        "materials": {"raw_root": "data/raw"},
        "products": {},
        "settings": settings,
        "state": {"review_queue": "data/queue", "plans": "data/plans"},
        "staging": "staging",
        "projection": "data/projection.sqlite",
    }
    if registered and script_exists:
        (root / "scripts").mkdir(parents=True, exist_ok=True)
        (root / SCRIPT).write_text("# fixture script\n", encoding="utf-8")
    (root / WORKSPACE_FILENAME).write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return load_workspace(root / WORKSPACE_FILENAME)


class FakeScript:
    """Records each call; ``result`` is the exit code, or ``None`` for a timeout."""

    def __init__(self) -> None:
        self.calls: list[tuple[Path, list[str], float]] = []
        self.result: int | None = 0

    def __call__(self, script: Path, args, timeout_seconds: float) -> int | None:
        self.calls.append((script, list(args), timeout_seconds))
        return self.result


class RunNotifyTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name)
        self.script = FakeScript()
        self.notice = Notice("daily-run", DAY, "needs_user", "release_declined",
                             self.root / "staging" / "daily_run" / "2026-11-08.json")

    def workspace(self, **kwargs):
        return make_workspace(self.root, **kwargs)

    def send(self, workspace, notice: Notice | None = None) -> str:
        return send_notice(workspace, notice or self.notice, run_script=self.script, now=NOW)

    def ledger(self, workspace, day: date = DAY) -> dict:
        return json.loads(ledger_path(workspace, day).read_text(encoding="utf-8"))


class SendTests(RunNotifyTestCase):
    def test_an_unregistered_script_does_nothing_and_creates_nothing(self) -> None:
        workspace = self.workspace(registered=False)
        self.assertEqual(self.send(workspace), NOT_REGISTERED)
        self.assertEqual(self.script.calls, [])
        self.assertFalse((self.root / "staging").exists())

    def test_the_first_notice_calls_the_script_once_and_is_recorded(self) -> None:
        workspace = self.workspace()
        self.assertEqual(self.send(workspace), SENT)
        script, args, timeout = self.script.calls[0]
        self.assertEqual(len(self.script.calls), 1)
        self.assertEqual(script, self.root / SCRIPT)
        self.assertEqual(args, ["--source", "daily-run", "--date", "2026-11-08",
                                "--status", "needs_user", "--reason", "release_declined",
                                "--log-file", str(self.notice.log_file)])
        self.assertEqual(timeout, SCRIPT_TIMEOUT_SECONDS)
        self.assertEqual(self.ledger(workspace), {
            "schema_version": 1, "date": "2026-11-08",
            "sent": [{"source": "daily-run", "status": "needs_user",
                      "reason": "release_declined", "at": NOW.isoformat()}],
        })

    def test_the_same_key_again_is_a_duplicate_and_does_not_call(self) -> None:
        workspace = self.workspace()
        self.send(workspace)
        self.assertEqual(self.send(workspace), DUPLICATE)
        self.assertEqual(len(self.script.calls), 1)

    def test_a_different_source_status_reason_or_day_notifies_again(self) -> None:
        workspace = self.workspace()
        self.send(workspace)
        variants = {
            "source": replace(self.notice, source="other"),
            "status": replace(self.notice, status="failed"),
            "reason": replace(self.notice, reason="other_reason"),
            "day": replace(self.notice, day=DAY + timedelta(days=1)),
        }
        for name, notice in variants.items():
            with self.subTest(changed=name):
                before = len(self.script.calls)
                self.assertEqual(self.send(workspace, notice), SENT)
                self.assertEqual(len(self.script.calls), before + 1)

    def test_a_failing_script_is_not_recorded_and_is_tried_again(self) -> None:
        workspace = self.workspace()
        for result, expected in ((3, FAILED_EXIT), (None, FAILED_TIMEOUT)):
            with self.subTest(result=result):
                self.script.result = result
                before = len(self.script.calls)
                self.assertEqual(self.send(workspace), expected)
                self.assertFalse(ledger_path(workspace, DAY).exists())
                self.assertEqual(self.send(workspace), expected)
                self.assertEqual(len(self.script.calls), before + 2)

    def test_without_a_log_file_the_argument_is_left_out(self) -> None:
        workspace = self.workspace()
        self.send(workspace, replace(self.notice, log_file=None))
        self.assertNotIn("--log-file", self.script.calls[0][1])


class FailureTests(RunNotifyTestCase):
    def test_a_damaged_ledger_is_a_contract_error_with_the_path(self) -> None:
        workspace = self.workspace()
        path = ledger_path(workspace, DAY)
        path.parent.mkdir(parents=True)
        bodies = {"not json": "{", "wrong shape": json.dumps({"schema_version": 1}),
                  "wrong date": json.dumps({"schema_version": 1, "date": "2000-01-01",
                                            "sent": []})}
        for name, body in bodies.items():
            with self.subTest(damage=name):
                path.write_text(body, encoding="utf-8")
                with self.assertRaises(ContractError) as caught:
                    self.send(workspace)
                self.assertEqual(caught.exception.path, path.as_posix())
        self.assertEqual(self.script.calls, [])

    def test_a_registered_but_missing_script_is_a_contract_error(self) -> None:
        workspace = self.workspace(script_exists=False)
        with self.assertRaises(ContractError) as caught:
            self.send(workspace)
        self.assertEqual(caught.exception.path, "settings.notify_script")
        self.assertEqual(self.script.calls, [])

    def test_every_illegal_argument_is_a_contract_error_naming_it(self) -> None:
        workspace = self.workspace()
        cases = {
            "workspace": (object(), self.notice, self.script, NOW),
            "notice": (workspace, object(), self.script, NOW),
            "notice.source": (workspace, replace(self.notice, source=""), self.script, NOW),
            "notice.status": (workspace, replace(self.notice, status="a\nb"), self.script, NOW),
            "notice.reason": (workspace, replace(self.notice, reason="x" * 201), self.script, NOW),
            "notice.day": (workspace, replace(self.notice, day="2026-11-08"), self.script, NOW),
            "notice.log_file": (workspace, replace(self.notice, log_file="x"), self.script, NOW),
            "now": (workspace, self.notice, self.script, datetime(2026, 11, 8, 12, 0)),
            "run_script": (workspace, self.notice, "not callable", NOW),
        }
        for name, (workspace_arg, notice, run_script, now) in cases.items():
            with self.subTest(argument=name):
                with self.assertRaises(ContractError) as caught:
                    send_notice(workspace_arg, notice, run_script=run_script, now=now)
                self.assertEqual(caught.exception.path, name)
        self.assertEqual(self.script.calls, [])
        self.assertFalse((self.root / "staging").exists())


if __name__ == "__main__":
    unittest.main()
