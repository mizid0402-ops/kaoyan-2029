"""M37 stage continuation records; see contracts/initial_stage.md.

Everything here is synthetic. The baseline test pins commit 692be2a (AGENTS.md 12a).
"""

import copy
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from ky.initial_stage import (
    active_learning_stage, active_learning_stage_if_extended, continuing_stage,
    record_stage_continuation, stage_continuations, stage_lineage,
)
from ky.models import ContractError
from tests.contract.test_daily_learning_content import (
    DAY, ContinuationFixture, daily_workspace, load_baseline_package, write_stage_plan,
)


class ContinuationCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.fixture = ContinuationFixture(Path(self.directory.name))
        self.workspace = self.fixture.workspace
        self.stage_dir = self.workspace.initial_stage

    def day(self, offset):
        return DAY + timedelta(days=offset)

    def files(self):
        return sorted(path.name for path in self.stage_dir.glob("continuation--*.json"))

    def write_raw(self, name, value):
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        (self.stage_dir / name).write_text(text, encoding="utf-8")


class RecordTests(ContinuationCase):
    def test_first_record_is_written_once_under_a_consecutive_number(self):
        record = self.fixture.record(window_days=8)
        saved = record_stage_continuation(self.workspace, record)
        self.assertEqual(saved, record)
        self.assertEqual(self.files(), [f"continuation--{self.fixture.s_id}--1.json"])
        later = self.fixture.record(window_days=10, absorbs=False)
        record_stage_continuation(self.workspace, later)
        self.assertEqual(self.files(), [f"continuation--{self.fixture.s_id}--1.json",
                                        f"continuation--{self.fixture.s_id}--2.json"])
        self.assertEqual(stage_continuations(self.workspace), [record, later])

    def test_same_content_and_covered_window_do_not_write(self):
        first = record_stage_continuation(self.workspace, self.fixture.record(window_days=10))
        before = self.files()
        self.assertEqual(record_stage_continuation(
            self.workspace, self.fixture.record(window_days=10)), first)
        covered = self.fixture.record(window_days=9, absorbs=False, reason="另一个原因")
        self.assertEqual(record_stage_continuation(self.workspace, covered), first)
        self.assertEqual(self.files(), before)

    def test_invalid_records_are_contract_errors_and_write_nothing(self):
        base = self.fixture.record(window_days=8)

        def mutate(change):
            value = copy.deepcopy(base)
            change(value)
            return value

        absorbed = lambda value: value["absorbs"][0]
        lesson = lambda value: value["absorbs"][0]["lessons"][0]
        cases = {
            "not a mapping": ["x"],
            "extra field": mutate(lambda v: v.update(extra=1)),
            "missing reason": {k: v for k, v in base.items() if k != "reason"},
            "kind": mutate(lambda v: v.update(kind="other")),
            "schema": mutate(lambda v: v.update(schema_version=2)),
            "key shape": mutate(lambda v: v.update(stage_key="dgn/1/0/2026-10-12")),
            "key revision zero": mutate(
                lambda v: v.update(stage_key=f"self_report/{self.fixture.s_id}/0/0")),
            "window not ISO": mutate(lambda v: v.update(window_end_exclusive="2026-1-1")),
            "empty reason": mutate(lambda v: v.update(reason=" ")),
            "recorded_on": mutate(lambda v: v.update(recorded_on="soon")),
            "absorbs empty": mutate(lambda v: v.update(absorbs=[])),
            "absorbs missing": self.fixture.record(window_days=8, absorbs=False),
            "absorbed is root": mutate(
                lambda v: absorbed(v).update(stage_key=self.fixture.stage_key)),
            "absorbed duplicated": mutate(
                lambda v: v["absorbs"].append(copy.deepcopy(absorbed(v)))),
            "absorbed key shape": mutate(lambda v: absorbed(v).update(stage_key="x/1/0/z")),
            "lessons empty": mutate(lambda v: absorbed(v).update(lessons=[])),
            "lesson extra": mutate(lambda v: lesson(v).update(extra=1)),
            "lesson index": mutate(lambda v: lesson(v).update(task_index=-1)),
            "lesson bool index": mutate(lambda v: lesson(v).update(stage_item_index=True)),
            "lesson date": mutate(lambda v: lesson(v).update(date="2026-13-01")),
            "lesson repeated": mutate(
                lambda v: absorbed(v)["lessons"].append(copy.deepcopy(lesson(v)))),
            "anchor inside absorbed window": mutate(
                lambda v: lesson(v).update(outline_date=self.day(3).isoformat())),
        }
        for name, record in cases.items():
            with self.subTest(name), self.assertRaises(ContractError):
                record_stage_continuation(self.workspace, record)
        self.assertEqual(self.files(), [])

    def test_unreadable_absorbed_plan_is_a_contract_error(self):
        record = self.fixture.record(window_days=8)
        record["absorbs"][0]["stage_key"] = f"self_report/{'0' * 32}/1/0"
        with self.assertRaises(ContractError):
            record_stage_continuation(self.workspace, record)

    def test_later_records_cannot_carry_absorbs_or_change_the_stage(self):
        record_stage_continuation(self.workspace, self.fixture.record(window_days=8))
        with self.assertRaisesRegex(ContractError, "first record"):
            record_stage_continuation(self.workspace, self.fixture.record(window_days=10))
        other = self.fixture.record(window_days=10, absorbs=False,
                                    stage_key=f"self_report/{self.fixture.s_id}/2/0")
        with self.assertRaisesRegex(ContractError, "one stage"):
            record_stage_continuation(self.workspace, other)
        changed = self.fixture.record(window_days=8)
        changed["absorbs"][0]["lessons"][0]["stage_item_index"] = 1
        with self.assertRaisesRegex(ContractError, "absorbs differ"):
            record_stage_continuation(self.workspace, changed)
        self.assertEqual(len(self.files()), 1)

    def test_number_race_is_a_contract_error(self):
        with patch("ky.initial_stage.storage.os.link", side_effect=FileExistsError("taken")):
            with self.assertRaises(ContractError):
                record_stage_continuation(self.workspace, self.fixture.record(window_days=8))
        self.assertEqual(self.files(), [])
        record_stage_continuation(self.workspace, self.fixture.record(window_days=8))

    def test_unregistered_workspace_reads_empty_and_refuses_to_write(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = daily_workspace(Path(directory))
            self.assertEqual(stage_continuations(workspace), [])
            self.assertIsNone(stage_lineage(workspace, self.fixture.stage_key))
            self.assertIsNone(continuing_stage(workspace, DAY))
            with self.assertRaisesRegex(ContractError, "not registered"):
                record_stage_continuation(workspace, self.fixture.record(window_days=8))

    def test_bad_arguments_are_contract_errors(self):
        with self.assertRaises(ContractError):
            record_stage_continuation("workspace", self.fixture.record(window_days=8))
        for key in (None, 3, " "):
            with self.subTest(key=key), self.assertRaises(ContractError):
                stage_lineage(self.workspace, key)
        with self.assertRaises(ContractError):
            continuing_stage(self.workspace, "2026-10-12")


class FailClosedTests(ContinuationCase):
    def setUp(self):
        super().setUp()
        self.record = self.fixture.record(window_days=8)
        self.name = f"continuation--{self.fixture.s_id}--1.json"

    def assert_unreadable(self):
        for call in (lambda: stage_continuations(self.workspace),
                     lambda: active_learning_stage(self.workspace, as_of=DAY),
                     lambda: stage_lineage(self.workspace, self.fixture.stage_key)):
            with self.assertRaises(ContractError):
                call()

    def test_damaged_json(self):
        self.write_raw(self.name, "{not json")
        self.assert_unreadable()

    def test_content_that_breaks_the_shape(self):
        self.write_raw(self.name, {**self.record, "kind": "other"})
        self.assert_unreadable()

    def test_filename_that_does_not_match_the_stage_key(self):
        self.write_raw(f"continuation--{self.fixture.t_id}--1.json", self.record)
        self.assert_unreadable()

    def test_filename_outside_the_pattern(self):
        self.write_raw("continuation--notes.json", self.record)
        self.assert_unreadable()

    def test_number_gap_and_non_increasing_windows(self):
        self.write_raw(f"continuation--{self.fixture.s_id}--2.json",
                       self.fixture.record(window_days=10, absorbs=False))
        self.assert_unreadable()
        self.write_raw(self.name, self.record)
        self.write_raw(f"continuation--{self.fixture.s_id}--2.json",
                       self.fixture.record(window_days=8, absorbs=False))
        self.assert_unreadable()

    def test_absorbs_in_a_later_record(self):
        self.write_raw(self.name, self.record)
        self.write_raw(f"continuation--{self.fixture.s_id}--2.json",
                       self.fixture.record(window_days=10))
        self.assert_unreadable()


class ActiveStageTests(ContinuationCase):
    def test_window_widens_the_phase_and_keeps_key_and_plan_fields(self):
        before = active_learning_stage(self.workspace, as_of=self.day(6))
        self.assertIsNone(before)
        record_stage_continuation(self.workspace, self.fixture.record(window_days=8))
        stage = active_learning_stage(self.workspace, as_of=self.day(6))
        self.assertEqual(stage["stage_key"], self.fixture.stage_key)
        self.assertEqual(stage["current_phase"]["end_exclusive"], self.day(8).isoformat())
        self.assertEqual(stage["end_exclusive"], self.day(3).isoformat())
        self.assertEqual(stage["revision"], 1)
        self.assertIsNone(active_learning_stage(self.workspace, as_of=self.day(8)))

    def test_largest_window_wins(self):
        record_stage_continuation(self.workspace, self.fixture.record(window_days=8))
        record_stage_continuation(self.workspace, self.fixture.record(
            window_days=11, absorbs=False))
        stage = active_learning_stage(self.workspace, as_of=self.day(10))
        self.assertEqual(stage["current_phase"]["end_exclusive"], self.day(11).isoformat())

    def test_later_adopted_plan_still_wins_its_own_days(self):
        record_stage_continuation(self.workspace, self.fixture.record(window_days=8))
        for offset in (3, 4):
            stage = active_learning_stage(self.workspace, as_of=self.day(offset))
            self.assertEqual(stage["stage_key"], self.fixture.absorbed_key)
        self.assertEqual(active_learning_stage(self.workspace, as_of=self.day(5))[
            "stage_key"], self.fixture.stage_key)

    def test_days_inside_the_baseline_keep_key_and_only_the_phase_end_changes(self):
        expected = active_learning_stage(self.workspace, as_of=self.day(1))
        record_stage_continuation(self.workspace, self.fixture.record(window_days=8))
        actual = active_learning_stage(self.workspace, as_of=self.day(1))
        widened = {**expected, "current_phase": {
            **expected["current_phase"], "end_exclusive": self.day(8).isoformat()}}
        self.assertEqual(actual, widened)


class LineageTests(ContinuationCase):
    def test_lineage_of_absorbed_root_and_unrelated_keys(self):
        record = self.fixture.record(window_days=8)
        record_stage_continuation(self.workspace, record)
        lessons = record["absorbs"][0]["lessons"]
        self.assertEqual(stage_lineage(self.workspace, self.fixture.absorbed_key),
                         {"root_key": self.fixture.stage_key, "lessons": lessons})
        self.assertEqual(stage_lineage(self.workspace, self.fixture.stage_key),
                         {"root_key": self.fixture.stage_key, "lessons": []})
        self.assertIsNone(stage_lineage(self.workspace, "self_report/other/1/0"))

    def test_lineage_is_none_without_records(self):
        self.assertIsNone(stage_lineage(self.workspace, self.fixture.absorbed_key))

    def test_returned_lessons_are_copies(self):
        record_stage_continuation(self.workspace, self.fixture.record(window_days=8))
        stage_lineage(self.workspace, self.fixture.absorbed_key)["lessons"].clear()
        self.assertTrue(stage_lineage(self.workspace, self.fixture.absorbed_key)["lessons"])


class ContinuingStageTests(ContinuationCase):
    def setUp(self):
        super().setUp()
        record_stage_continuation(self.workspace, self.fixture.record(window_days=8))

    def test_chain_is_returned_from_its_window_end_on(self):
        for offset in (8, 9, 20):
            with self.subTest(offset=offset):
                self.assertEqual(continuing_stage(self.workspace, self.day(offset)), {
                    "root_key": self.fixture.stage_key,
                    "window_end_exclusive": self.day(8).isoformat()})

    def test_no_chain_while_a_stage_is_active(self):
        for offset in (0, 3, 6, 7):
            with self.subTest(offset=offset):
                self.assertIsNone(continuing_stage(self.workspace, self.day(offset)))

    def test_widened_window_moves_the_return_day(self):
        record_stage_continuation(self.workspace, self.fixture.record(
            window_days=12, absorbs=False))
        self.assertIsNone(continuing_stage(self.workspace, self.day(10)))
        self.assertEqual(continuing_stage(self.workspace, self.day(12))[
            "window_end_exclusive"], self.day(12).isoformat())

    def test_a_plan_adopted_afterwards_retires_the_chain(self):
        write_stage_plan(self.workspace, "f" * 32, 1, self.day(30), self.day(33))
        self.assertIsNone(continuing_stage(self.workspace, self.day(20)))

    def test_a_plan_of_the_chain_adopted_again_keeps_it(self):
        write_stage_plan(self.workspace, self.fixture.t_id, 2, self.day(3), self.day(5))
        self.assertIsNotNone(continuing_stage(self.workspace, self.day(20)))


class StageIfExtendedTests(ContinuationCase):
    """The read-only "as if the window were extended" lookup (checks a planned extension)."""

    def stage(self, offset, window_days):
        return active_learning_stage_if_extended(
            self.workspace, as_of=self.day(offset), stage_key=self.fixture.stage_key,
            window_end_exclusive=self.day(window_days))

    def test_a_day_after_the_window_belongs_to_the_extended_stage_and_nothing_is_written(self):
        before = sorted(path.name for path in self.stage_dir.iterdir())
        self.assertIsNone(active_learning_stage(self.workspace, as_of=self.day(6)))
        stage = self.stage(6, 8)
        self.assertEqual(stage["stage_key"], self.fixture.stage_key)
        self.assertEqual(stage["current_phase"]["end_exclusive"], self.day(8).isoformat())
        self.assertEqual(sorted(path.name for path in self.stage_dir.iterdir()), before)
        self.assertEqual(stage_continuations(self.workspace), [])

    def test_a_stage_adopted_later_still_wins_its_own_days(self):
        self.assertEqual(self.stage(4, 8)["stage_key"], self.fixture.absorbed_key)

    def test_it_never_shortens_a_registered_window_and_matches_the_plain_lookup_inside(self):
        record_stage_continuation(self.workspace, self.fixture.record(window_days=10))
        self.assertEqual(self.stage(8, 6), active_learning_stage(self.workspace, as_of=self.day(8)))
        self.assertEqual(self.stage(1, 2), active_learning_stage(self.workspace, as_of=self.day(1)))

    def test_bad_arguments_are_contract_errors(self):
        for kwargs in ({"as_of": "2026-11-01"}, {"stage_key": ""},
                       {"window_end_exclusive": "2026-11-09"}):
            arguments = {"as_of": self.day(6), "stage_key": self.fixture.stage_key,
                         "window_end_exclusive": self.day(8), **kwargs}
            with self.subTest(kwargs), self.assertRaises(ContractError):
                active_learning_stage_if_extended(self.workspace, **arguments)
        with self.assertRaises(ContractError):
            active_learning_stage_if_extended(
                "workspace", as_of=self.day(6), stage_key=self.fixture.stage_key,
                window_end_exclusive=self.day(8))


class BaselineComparisonTests(ContinuationCase):
    """With no continuation records active_learning_stage equals commit 692be2a."""

    def test_baseline_is_the_old_implementation(self):
        old = load_baseline_package(self, "initial_stage")
        self.assertFalse(hasattr(old, "record_stage_continuation"))
        self.assertFalse(hasattr(old, "continuing_stage"))
        self.assertFalse(hasattr(sys.modules[old.__name__ + ".storage"],
                                 "load_initial_stage_with_windows"))

    def test_output_is_identical_before_during_and_after_every_window(self):
        old = load_baseline_package(self, "initial_stage")
        for offset in range(-2, 9):
            with self.subTest(offset=offset):
                day = self.day(offset)
                expected = old.active_learning_stage(self.workspace, as_of=day)
                actual = active_learning_stage(self.workspace, as_of=day)
                self.assertEqual(json.dumps(actual, ensure_ascii=False, sort_keys=True),
                                 json.dumps(expected, ensure_ascii=False, sort_keys=True))
        self.assertIsNone(active_learning_stage(self.workspace, as_of=self.day(6)))


if __name__ == "__main__":
    unittest.main()
