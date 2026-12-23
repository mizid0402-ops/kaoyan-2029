"""M43 single-course moves and shared M18 budgets; timetable_changes.md."""

import copy
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import yaml

from ky.models import ContractError
from ky.timetable import timetable_for_workspace
from ky.timetable_changes import move_course, undo_course_move, reset_course_changes
from ky.workspace import WORKSPACE_FILENAME, load_workspace

DAY = date(2026, 9, 7)


def _write_yaml(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _workspace(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _write_yaml(root / "data/schools/demo.yaml", {
        "schema_version": 1,
        "school_id": "demo",
        "name": "示例校历",
        "aliases": [],
        "system": "sample_system",
        "source": {"kind": "user_statement", "recorded_on": "2026-09-30"},
        "periods": {
            1: {"start": "08:00", "end": "08:45"},
            2: {"start": "08:55", "end": "09:40"},
            3: {"start": "10:10", "end": "10:55"},
        },
        "blocks": [[1, 2], [3]],
    })
    _write_yaml(root / "data/timetable.yaml", {
        "schema_version": 1,
        "rules": {
            "study_window": {"start": "08:00", "end": "22:00"},
            "buffer_minutes": 0,
            "min_gap_minutes": 10,
            "block_deduction_minutes": 0,
        },
        "semesters": [{
            "label": "示例学期",
            "school": "demo",
            "week1_monday": "2026-09-07",
            "weeks": 2,
            "courses": [
                {"name": "数学基础", "weekday": 1, "periods": "1-2", "weeks": "1"},
                {"name": "数学基础", "weekday": 1, "periods": "3", "weeks": "1"},
            ],
            "exceptions": [
                {"kind": "no_class", "date": "2026-09-08"},
                {"kind": "follow", "date": "2026-09-11", "follow": "2026-09-07"},
            ],
        }],
    })
    registry = {
        "schema_version": 2,
        "subjects": {"alpha": {"name": "Alpha"}},
        "reference": {
            "knowledge_trees": {}, "exam_indexes": {}, "paper_shapes": {},
            "topic_weights": "data/topic_weights.json", "vocabulary_db": "data/vocabulary.sqlite",
            "ledger": "data/ledger.yaml", "timetable_schools": {"demo": "data/schools/demo.yaml"},
        },
        "materials": {"raw_root": "data/raw"},
        "products": {},
        "settings": {},
        "state": {"review_queue": "data/queue", "plans": "data/plans",
                  "timetable": "data/timetable.yaml"},
        "staging": "staging",
        "projection": "data/projection.sqlite",
    }
    registry_path = root / WORKSPACE_FILENAME
    _write_yaml(registry_path, registry)
    return registry_path


def changes_workspace(root):
    registry = _workspace(root)
    raw = yaml.safe_load(registry.read_text(encoding="utf-8"))
    raw["state"]["timetable_changes"] = "state/course-changes"
    registry.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    timetable = root / "data/timetable.yaml"
    raw = yaml.safe_load(timetable.read_text(encoding="utf-8"))
    raw["rules"]["block_deduction_minutes"] = 15
    timetable.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return load_workspace(registry)


def move_request(calendar, source=DAY, target=None, *, period=1, target_period=1, count=1):
    slot = next(slot for slot in calendar.course_slots(source) if slot.period == period)
    return {"origin": list(slot.key), "source_date": source.isoformat(),
            "source_period": period, "target_date": (target or source + timedelta(days=7)).isoformat(),
            "target_period": target_period, "count": count}


class TimetableChangesTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.workspace = changes_workspace(self.root)
        self.base = self.workspace.timetable.read_bytes()

    def calendar(self):
        return timetable_for_workspace(self.workspace)

    def move(self, request, *, request_id=None, sources=None):
        return move_course(self.workspace, self.calendar(), request,
                           request_id=request_id or uuid4().hex, expected_sources=sources)

    def test_single_period_cross_week_updates_budget_and_keeps_original_file(self):
        calendar = self.calendar()
        before = calendar.day(DAY, 180)
        target = DAY + timedelta(days=7)
        old_target = calendar.day(target, 180)
        request = move_request(calendar, count=2)
        self.move(request)
        after = self.calendar()
        self.assertEqual(after.day(DAY, 180).periods, (3,))
        self.assertEqual(after.day(target, 180).periods, (1, 2))
        self.assertGreater(after.day(DAY, 180).minutes, before.minutes)
        self.assertLess(after.day(target, 180).minutes, old_target.minutes)
        self.assertGreater(after.day(DAY, 180).free_minutes, before.free_minutes)
        self.assertNotEqual(dict(after.sources), dict(calendar.sources))
        self.assertEqual(self.workspace.timetable.read_bytes(), self.base)

    def test_single_period_can_move_again_and_undo_each_move(self):
        self.move(move_request(self.calendar()))
        target = DAY + timedelta(days=7)
        calendar = self.calendar()
        request = move_request(calendar, source=target, target=target + timedelta(days=1),
                               target_period=2)
        self.move(request)
        self.assertFalse(self.calendar().course_slots(target))
        undo_course_move(self.workspace, self.calendar(), request_id=uuid4().hex)
        self.assertTrue(self.calendar().course_slots(target))
        undo_course_move(self.workspace, self.calendar(), request_id=uuid4().hex)
        self.assertEqual(self.calendar().day(DAY, 180).periods, (1, 2, 3))
        self.assertFalse(self.calendar().course_changes.positions)

    def test_conflict_bounds_and_invalid_fields_never_publish(self):
        initial = move_request(self.calendar(), target=DAY, target_period=3)
        cases = [initial, {**initial, "target_period": 4},
                 {**initial, "target_date": (DAY + timedelta(weeks=3)).isoformat()},
                 {**initial, "count": True}, {**initial, "target_date": None}]
        for request in cases:
            with self.subTest(request=request), self.assertRaises(ContractError):
                self.move(request)
        self.assertFalse(self.workspace.timetable_changes.exists())
        self.assertEqual(self.workspace.timetable.read_bytes(), self.base)

    def test_idempotency_stale_page_and_write_failure_recovery(self):
        original = self.calendar()
        request = move_request(original)
        request_id = uuid4().hex
        self.move(request, request_id=request_id)
        current = self.calendar()
        raw = current.course_changes.raw
        self.move(request, request_id=request_id, sources=dict(original.sources))
        self.assertEqual(self.calendar().course_changes.raw, raw)
        with self.assertRaises(ContractError):
            self.move({**request, "target_period": 2}, request_id=request_id)
        with self.assertRaises(ContractError):
            self.move(move_request(current, period=2), sources=dict(original.sources))
        retry = move_request(current, period=2, target_period=2)
        with patch("ky.timetable_changes.storage.replace_bytes", side_effect=OSError("disk full")):
            with self.assertRaises(ContractError):
                self.move(retry)
        self.assertEqual(self.calendar().course_changes.raw, raw)
        self.move(retry)
        self.assertEqual(self.calendar().day(DAY + timedelta(days=7), 180).periods, (1, 2))

    def test_follow_days_are_isolated_in_both_directions(self):
        followed = DAY + timedelta(days=4)
        before_follow = self.calendar().day(followed, 180)
        self.move(move_request(self.calendar()))
        self.assertEqual(self.calendar().day(followed, 180), before_follow)
        before_original = self.calendar().day(DAY, 180)
        self.move(move_request(self.calendar(), source=followed,
                               target=followed + timedelta(days=7)))
        self.assertEqual(self.calendar().day(DAY, 180), before_original)
        self.assertEqual(self.calendar().day(followed, 180).periods, (2, 3))

    def test_undo_restores_preexisting_overlap_and_single_period_split(self):
        path = self.workspace.timetable
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        duplicate = copy.deepcopy(document["semesters"][0]["courses"][0])
        duplicate["periods"] = "1"
        duplicate["name"] = "原本重叠的另一门课"
        document["semesters"][0]["courses"].append(duplicate)
        path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
        before = self.calendar().day(DAY, 180)
        self.move(move_request(self.calendar()))
        self.assertTrue(any(first == last == 2 for _name, first, last, _start, _end
                            in self.calendar().day(DAY, 180).classes))
        undo_course_move(self.workspace, self.calendar(), request_id=uuid4().hex)
        self.assertEqual(self.calendar().day(DAY, 180), before)

    def test_no_class_target_and_changed_import_have_recoverable_reset(self):
        target = DAY + timedelta(days=1)
        self.move(move_request(self.calendar(), target=target))
        self.assertEqual(self.calendar().day(target, 180).periods, (1,))
        self.assertFalse(self.calendar().day(target, 180).no_class)
        path = self.workspace.timetable
        path.write_bytes(self.base + b"\n")
        with self.assertRaises(ContractError):
            self.calendar()
        reset_course_changes(self.workspace)
        self.assertFalse(self.calendar().course_changes.positions)
        self.assertTrue(list(self.workspace.timetable_changes.glob("backup--*.json")))

    def test_same_day_move_and_original_position_noop(self):
        path = self.workspace.timetable
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        document["semesters"][0]["courses"].pop()
        path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
        self.assertEqual(self.move(move_request(self.calendar(), target=DAY)), 0)
        self.assertFalse(self.workspace.timetable_changes.exists())
        self.move(move_request(self.calendar(), target=DAY, target_period=3))
        slots = self.calendar().course_slots(DAY)
        self.assertEqual([(item.origin_period, item.period) for item in slots], [(2, 2), (1, 3)])


if __name__ == "__main__":
    unittest.main()
