"""M64 contract tests for recoverable writes (``contracts/unit_landing.md``)."""

from __future__ import annotations

import copy
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from ky.models import ContractError
from ky.unit_landing import (
    FileTarget,
    LandingConflict,
    LandingResult,
    UnitKey,
    file_item,
    open_units,
    prepare_unit,
    resume_unit,
)
from tests.contract.test_workspace import BASE_DOCUMENT


class FakeTarget:
    def __init__(self) -> None:
        self.values = {}
        self.observed = []
        self.applied = []
        self.fail_on = None

    def observe(self, item):
        name = item["target"]["name"]
        self.observed.append(name)
        current = self.values.get(name)
        if current == item["after"]:
            return "after"
        if current == item["before"]:
            return "before"
        return "other"

    def apply(self, item):
        name = item["target"]["name"]
        if name == self.fail_on:
            raise OSError("injected interruption")
        self.applied.append(name)
        self.values[name] = item["after"]

    def describe(self, item):
        return f"fake {item['target']['name']}"


def fake_item(name):
    return {"target": {"kind": "fake", "name": name}, "before": None, "after": "planned"}


class UnitLandingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.unit = UnitKey.parse("sample/example")
        self.fake = FakeTarget()
        self.targets = {"fake": self.fake}
        self.items = [fake_item(name) for name in ("first", "second", "third")]

    def prepare(self) -> Path:
        return prepare_unit(self.root, self.unit, self.items, self.targets)

    def resume(self, *, dry_run=False) -> LandingResult:
        return resume_unit(self.root, self.unit, self.targets, dry_run=dry_run)

    def test_prepare_is_write_once(self) -> None:
        plan = self.prepare()
        original = plan.read_bytes()
        self.assertEqual(self.prepare(), plan)
        with self.assertRaisesRegex(ContractError, "已有清单，请续做"):
            prepare_unit(self.root, self.unit, [fake_item("different")], self.targets)
        self.assertEqual(plan.read_bytes(), original)

    def test_prepare_tells_false_from_zero(self) -> None:
        flag = {"target": {"kind": "fake", "name": "flag"}, "before": None, "after": False}
        prepare_unit(self.root, self.unit, [flag], self.targets)
        with self.assertRaisesRegex(ContractError, "已有清单，请续做"):
            prepare_unit(self.root, self.unit, [dict(flag, after=0)], self.targets)

    def test_third_state_stops_in_order(self) -> None:
        plan = self.prepare()
        self.fake.values["second"] = "edited"
        with self.assertRaisesRegex(LandingConflict, "fake second.*other") as conflict:
            self.resume()
        self.assertEqual(conflict.exception.path, f"{plan}.items[1]")
        self.assertEqual(self.fake.applied, ["first"])
        self.assertNotIn("third", self.fake.observed)
        self.assertFalse(plan.with_name("done.json").exists())
        del self.fake.values["second"]
        self.assertEqual(self.resume().outcomes, ((0, "already"), (1, "applied"), (2, "applied")))

    def test_resume_after_interruption(self) -> None:
        plan = self.prepare()
        self.fake.fail_on = "second"
        with self.assertRaisesRegex(OSError, "injected interruption"):
            self.resume()
        self.assertFalse(plan.with_name("done.json").exists())
        self.fake.fail_on = None
        self.assertEqual(self.resume().outcomes, ((0, "already"), (1, "applied"), (2, "applied")))
        self.assertEqual(self.fake.applied, [item["target"]["name"] for item in self.items])
        self.assertTrue(plan.with_name("done.json").is_file())

    def test_resume_publishes_missing_done_record(self) -> None:
        plan = self.prepare()
        for item in self.items:
            self.fake.apply(item)
        expected = tuple((i, "already") for i in range(len(self.items)))
        self.assertEqual(self.resume(), LandingResult(self.unit, expected, True))
        self.assertTrue(plan.with_name("done.json").is_file())

    def test_dry_run_does_not_write(self) -> None:
        target = FileTarget(lambda target: self.root / target["name"])
        targets = {"file": target}
        items = [file_item("staging", "new", b"new", previous=None),
                 file_item("staging", "existing", b"finished", previous=b"old")]
        existing = self.root / "existing"
        existing.write_bytes(b"finished")
        plan = prepare_unit(self.root, self.unit, items, targets)
        result = resume_unit(self.root, self.unit, targets, dry_run=True)
        self.assertEqual(result, LandingResult(self.unit, ((0, "pending"), (1, "already")), False))
        self.assertFalse((self.root / "new").exists())
        self.assertEqual(existing.read_bytes(), b"finished")
        self.assertFalse(plan.with_name("done.json").exists())

    def test_done_skips_changed_target(self) -> None:
        target = FileTarget(lambda target: self.root / target["name"])
        targets = {"file": target}
        existing = self.root / "existing"
        existing.write_bytes(b"old")
        items = [file_item("staging", "new", b"new", previous=None),
                 file_item("staging", "existing", b"finished", previous=b"old")]
        prepare_unit(self.root, self.unit, items, targets)
        result = resume_unit(self.root, self.unit, targets)
        self.assertEqual(result.outcomes, tuple((i, "applied") for i in range(len(items))))
        existing.write_bytes(b"advanced")
        self.assertEqual(resume_unit(self.root, self.unit, {}), LandingResult(self.unit, (), True))
        self.assertEqual(existing.read_bytes(), b"advanced")

    def test_units_are_independent(self) -> None:
        self.prepare()
        other = UnitKey.parse("sample/other")
        prepare_unit(self.root, other, [fake_item("independent")], self.targets)
        self.fake.values["first"] = "edited"
        with self.assertRaises(LandingConflict):
            self.resume()
        self.assertTrue(resume_unit(self.root, other, self.targets).done)
        self.assertEqual(open_units(self.root), (self.unit,))

    def test_cli_status_and_resume_conflict(self) -> None:
        registry = self.root / "kaoyan.workspace.yaml"
        document = copy.deepcopy(BASE_DOCUMENT)
        document["state"]["unit_landings"] = "landings"
        registry.write_text(yaml.safe_dump(document), encoding="utf-8")
        staging = self.root / document["staging"]
        staging.mkdir()
        (staging / "result").write_bytes(b"edited")
        prepare_unit(
            self.root / "landings", self.unit,
            [file_item("staging", "result", b"planned", previous=None)],
            {"file": FileTarget(lambda target: staging / target["name"])},
        )

        def cli(*args):
            return subprocess.run(
                [sys.executable, "-m", "ky", "landing", *args, "--workspace", str(registry)],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )

        conflict = cli("resume", self.unit.as_text())
        self.assertEqual(conflict.returncode, 2, conflict.stderr)
        self.assertIn("plan.json.items[0]", conflict.stderr)
        self.assertIn("other", conflict.stderr)
        self.assertNotIn("Traceback", conflict.stderr)
        status = cli("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(status.stdout.splitlines(), [self.unit.as_text()])

        # A file-only unit never touches the queue, so a misregistered queue must not stop it.
        queue = self.root / document["state"]["review_queue"]
        queue.parent.mkdir(parents=True, exist_ok=True)
        queue.write_bytes(b"not a directory")
        (staging / "result").write_bytes(b"planned")
        resumed = cli("resume", self.unit.as_text())
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(resumed.stdout.splitlines(), ["0: already"])
