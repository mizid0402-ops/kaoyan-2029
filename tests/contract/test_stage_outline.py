"""M42 baseline, daily adjustment and M16/M36 integration; stage_outline.md."""

import copy
import json
import tempfile
import unittest
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import yaml

from ky.daily_learning_content import build_daily_input, daily_input_data, submit_daily_content
from ky.initial_stage import active_learning_stage, record_stage_continuation
from ky.models import ContractError
from ky.stage_outline import (
    check_outline_extension, daily_outline_context, extend_stage_outline, load_stage_outlines,
    revise_outline_day, save_stage_outline,
)
from ky.workspace import load_workspace
from tests.contract.test_daily_learning_content import (
    DAY, ContinuationFixture, daily_workspace, load_baseline_package, staged_lesson,
)


class WeekTables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.weeks = {}
        self.open_weeks = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "details" and attrs.get("class") == "outline-week" and "open" in attrs:
            self.open_weeks.append(attrs["data-week-start"])
        if tag == "table" and "data-week-start" in attrs:
            self.current = attrs["data-week-start"]
            self.weeks[self.current] = []
        if tag == "tr" and "data-date" in attrs:
            self.weeks[self.current].append(date.fromisoformat(attrs["data-date"]))


class StageOutlineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.unregistered = daily_workspace(self.root)
        registry = self.root / "kaoyan.workspace.yaml"
        raw = yaml.safe_load(registry.read_text(encoding="utf-8"))
        raw["state"]["stage_outlines"] = "state/outlines"
        registry.write_text(yaml.safe_dump(raw), encoding="utf-8")
        self.workspace = load_workspace(registry)
        stage = active_learning_stage(self.workspace, as_of=DAY)
        phase = stage["current_phase"]
        self.key = stage["stage_key"]
        self.outline = {
            "stage_key": self.key, "title": "合成阶段章节大纲",
            "start": phase["start"], "end_exclusive": phase["end_exclusive"],
            "days": [{"date": (DAY + timedelta(days=index)).isoformat(), "subjects": [
                {"subject_id": "lesson", "scope": "1.1 合成基本概念"},
            ]} for index in range((
                date.fromisoformat(phase["end_exclusive"]) - DAY
            ).days)],
        }

    def save(self):
        return save_stage_outline(self.workspace, self.outline, confirmed=True)

    def test_optional_registration_and_baseline_confirmation(self):
        self.assertEqual(load_stage_outlines(self.unregistered), [])
        self.assertNotIn("stage_outline", daily_input_data(self.unregistered, DAY))
        with self.assertRaises(ContractError):
            save_stage_outline(self.workspace, self.outline, confirmed=False)
        self.assertFalse(self.workspace.stage_outlines.exists())
        saved = self.save()
        self.assertEqual(saved, self.save())
        changed = copy.deepcopy(self.outline)
        changed["days"][0]["subjects"][0]["scope"] = "不能覆盖原定内容"
        with self.assertRaises(ContractError):
            save_stage_outline(self.workspace, changed, confirmed=True)
        self.assertEqual(load_stage_outlines(self.workspace)[0]["days"][0]["subjects"],
                         self.outline["days"][0]["subjects"])

    def test_day_revisions_preserve_baseline_and_can_reduce_scope_again(self):
        saved = self.save()
        revised = [{"subject_id": "lesson", "scope": "1.1 与1.2 合并学习"}]
        first = revise_outline_day(self.workspace, saved["outline_id"], DAY, revised,
                                   reason="用户反馈练习可独立完成，合并相邻内容。")
        self.assertEqual(first, revise_outline_day(
            self.workspace, saved["outline_id"], DAY, revised, reason=first["reason"],
        ))
        context = daily_outline_context(self.workspace, DAY, self.key)
        self.assertEqual(context["subjects"], self.outline["days"][0]["subjects"])
        self.assertEqual(context["current_subjects"], revised)
        second = revise_outline_day(
            self.workspace, saved["outline_id"], DAY, context["subjects"],
            reason="用户要求减量，恢复原定范围；已有学习记录保留。",
        )
        self.assertEqual(second["revision"], first["revision"] + 1)
        self.assertEqual(daily_outline_context(self.workspace, DAY, self.key)[
            "current_subjects"], context["subjects"])
        self.assertIsNone(daily_outline_context(self.workspace, DAY, "different-stage"))

    def test_rejects_invalid_dates_subjects_and_stage_before_writing(self):
        bad_subject = copy.deepcopy(self.outline)
        bad_subject["days"][0]["subjects"][0]["subject_id"] = "unknown"
        missing_day = copy.deepcopy(self.outline)
        missing_day["days"].pop()
        bad_stage = {**self.outline, "stage_key": "not-adopted"}
        beyond_stage = copy.deepcopy(self.outline)
        end = date.fromisoformat(beyond_stage["end_exclusive"])
        beyond_stage["days"].append({"date": end.isoformat(),
                                     "subjects": self.outline["days"][0]["subjects"]})
        beyond_stage["end_exclusive"] = (end + timedelta(days=1)).isoformat()
        for proposal in (bad_subject, missing_day, bad_stage, beyond_stage):
            with self.subTest(proposal=proposal), self.assertRaises(ContractError):
                save_stage_outline(self.workspace, proposal, confirmed=True)
        self.assertFalse(self.workspace.stage_outlines.exists())
        saved = self.save()
        with self.assertRaises(ContractError):
            revise_outline_day(self.workspace, saved["outline_id"], "bad-date", [], reason="调整")

    def test_interrupted_publication_is_retryable_without_changing_baseline(self):
        saved = self.save()
        subjects = [{"subject_id": "lesson", "scope": "补练一个局部步骤"}]
        with patch("ky.stage_outline.storage.os.link", side_effect=OSError("disk full")):
            with self.assertRaises(ContractError):
                revise_outline_day(self.workspace, saved["outline_id"], DAY, subjects,
                                   reason="一个步骤仍有困难")
        self.assertEqual(daily_outline_context(self.workspace, DAY, self.key)["revision"], 0)
        result = revise_outline_day(self.workspace, saved["outline_id"], DAY, subjects,
                                    reason="一个步骤仍有困难")
        self.assertEqual(result["revision"], 1)
        self.assertEqual(load_stage_outlines(self.workspace)[0]["days"][0]["subjects"],
                         self.outline["days"][0]["subjects"])

    def test_generation_requires_outline_and_rejects_input_after_adjustment(self):
        context = daily_input_data(self.workspace, DAY)
        self.assertIsNone(context["stage_outline"])
        self.assertTrue(any("大纲" in message for message in context["blockers"]))
        saved = self.save()
        package = build_daily_input(self.workspace, DAY)
        self.assertEqual(package["context"]["stage_outline"]["outline_id"], saved["outline_id"])
        path, _ = staged_lesson(self.workspace, package)
        revise_outline_day(self.workspace, saved["outline_id"], DAY,
                           [{"subject_id": "lesson", "scope": "1.1 加一组应用练习"}],
                           reason="依据最新练习反馈加量")
        with self.assertRaises(ContractError):
            submit_daily_content(self.workspace, path)
        package = build_daily_input(self.workspace, DAY)
        path, _ = staged_lesson(self.workspace, package)
        submit_daily_content(self.workspace, path)

    def test_route_expands_baseline_adjustment_and_published_link_without_writes(self):
        saved = self.save()
        package = build_daily_input(self.workspace, DAY)
        path, _ = staged_lesson(self.workspace, package)
        submit_daily_content(self.workspace, path)
        revise_outline_day(self.workspace, saved["outline_id"], DAY,
                           [{"subject_id": "lesson", "scope": "1.1 与1.2 合并"}],
                           reason="已确认原练习能完成，补充新范围。")
        self.assertEqual(
            daily_outline_context(self.workspace, DAY, self.key)["current_subjects"],
            [{"subject_id": "lesson", "scope": "1.1 与1.2 合并"}],
        )


def outline_for(fixture, *, scope="1.1 合成基本概念"):
    """Baseline for the continued stage S: its three planned days, one lesson scope each."""
    return {"stage_key": fixture.stage_key, "title": "合成延续大纲",
            "start": DAY.isoformat(), "end_exclusive": (DAY + timedelta(days=3)).isoformat(),
            "days": [{"date": (DAY + timedelta(days=index)).isoformat(), "subjects": [
                {"subject_id": "lesson", "scope": f"{scope} {index}"}]}
                for index in range(3)]}


class OutlineExtensionTests(unittest.TestCase):
    """WP1 M42: appended days after the baseline, allowed to skip dates (extension days)."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.fixture = ContinuationFixture(Path(self.temporary.name), outlines=True)
        self.workspace = self.fixture.workspace
        record_stage_continuation(self.workspace, self.fixture.record(window_days=10))
        self.outline = outline_for(self.fixture)
        self.saved = save_stage_outline(self.workspace, self.outline, confirmed=True)
        self.outline_id = self.saved["outline_id"]

    def day(self, offset):
        return DAY + timedelta(days=offset)

    def row(self, offset, scope="追加内容"):
        return {"date": self.day(offset).isoformat(), "subjects": [
            {"subject_id": "lesson", "scope": f"{scope} {offset}"}]}

    def extend(self, *offsets, reason="延续阶段追加"):
        return extend_stage_outline(self.workspace, self.outline_id,
                                    [self.row(offset) for offset in offsets], reason=reason)

    def extension_files(self):
        return sorted(path.name for path in self.workspace.stage_outlines.glob("extension--*"))

    def merged(self):
        return load_stage_outlines(self.workspace)[0]

    def test_record_shape_name_and_gap_between_days(self):
        record = self.extend(5, 7)
        self.assertEqual(record, {"schema_version": 1, "kind": "outline_extension",
                                  "outline_id": self.outline_id,
                                  "days": [self.row(5), self.row(7)],
                                  "reason": "延续阶段追加"})
        self.assertEqual(self.extension_files(), [f"extension--{self.outline_id}--1.json"])
        second = self.extend(8)
        self.assertEqual(second["days"], [self.row(8)])
        self.assertEqual(len(self.extension_files()), 2)

    def test_same_extension_retry_returns_the_record_without_writing(self):
        record = self.extend(5)
        self.assertEqual(self.extend(5), record)
        self.assertEqual(len(self.extension_files()), 1)

    def test_invalid_days_are_rejected_before_writing(self):
        self.extend(5)
        unknown = [{"date": self.day(6).isoformat(), "subjects": [
            {"subject_id": "unknown", "scope": "x"}]}]
        duplicate = [{"date": self.day(6).isoformat(), "subjects": [
            {"subject_id": "lesson", "scope": "x"}, {"subject_id": "lesson", "scope": "y"}]}]
        cases = {
            "not later than the baseline": [self.row(2)],
            "not later than earlier extension": [self.row(5)],
            "decreasing": [self.row(8), self.row(7)],
            "same date twice": [self.row(8), self.row(8)],
            "outside the effective window": [self.row(10)],
            "unknown subject": unknown, "duplicate subject": duplicate,
            "empty": [], "not a list": "days",
            "extra key": [{**self.row(6), "extra": 1}],
        }
        for name, days in cases.items():
            with self.subTest(name), self.assertRaises(ContractError):
                extend_stage_outline(self.workspace, self.outline_id, days, reason="追加")
        with self.assertRaises(ContractError):
            extend_stage_outline(self.workspace, str(uuid4()), [self.row(6)], reason="追加")
        with self.assertRaises(ContractError):
            extend_stage_outline(self.workspace, self.outline_id, [self.row(6)], reason=" ")
        self.assertEqual(len(self.extension_files()), 1)

    def test_days_must_fall_in_the_current_stage_window(self):
        with self.assertRaises(ContractError):
            # DAY+3 and DAY+4 belong to the stage adopted later (the absorbed one).
            self.extend(3)
        (Path(self.temporary.name) / "short").mkdir()
        short = ContinuationFixture(Path(self.temporary.name) / "short", outlines=True)
        outline = save_stage_outline(short.workspace, outline_for(short), confirmed=True)
        with self.assertRaises(ContractError):
            extend_stage_outline(short.workspace, outline["outline_id"], [self.row(5)],
                                 reason="没有延续记录，窗口之外")

    def test_the_read_only_check_applies_the_writers_rules_and_writes_nothing(self):
        cases = {
            "not later than the baseline": [self.row(2)],
            "outside the effective window": [self.row(10)],
            "unknown subject": [{"date": self.day(6).isoformat(), "subjects": [
                {"subject_id": "unknown", "scope": "x"}]}],
            "stage adopted later": [self.row(3)],
        }
        for name, days in cases.items():
            with self.subTest(name):
                with self.assertRaises(ContractError):
                    check_outline_extension(self.workspace, self.outline_id, days, reason="追加")
                with self.assertRaises(ContractError):
                    extend_stage_outline(self.workspace, self.outline_id, days, reason="追加")
        days = [self.row(5), self.row(6)]
        checked = check_outline_extension(self.workspace, self.outline_id, days, reason="追加")
        self.assertEqual(self.extension_files(), [])
        self.assertEqual(extend_stage_outline(self.workspace, self.outline_id, days,
                                              reason="追加"), checked)
        self.assertEqual(check_outline_extension(
            self.workspace, self.outline_id, days, reason="追加"), checked)

    def test_the_read_only_check_can_assume_a_wider_window(self):
        late = [self.row(12)]
        with self.assertRaises(ContractError):
            check_outline_extension(self.workspace, self.outline_id, late, reason="追加")
        checked = check_outline_extension(self.workspace, self.outline_id, late, reason="追加",
                                          window_end_exclusive=self.day(13))
        self.assertEqual(checked["days"], late)
        with self.assertRaises(ContractError):
            extend_stage_outline(self.workspace, self.outline_id, late, reason="追加")
        self.assertEqual(self.extension_files(), [])
        with self.assertRaises(ContractError):
            check_outline_extension(self.workspace, self.outline_id, late, reason="追加",
                                    window_end_exclusive="2026-11-13")

    def test_merged_view_appends_days_without_filling_gaps(self):
        before = self.merged()
        self.extend(5, 7)
        outline = self.merged()
        dates = [row["date"] for row in outline["days"]]
        self.assertEqual(dates, [self.day(offset).isoformat() for offset in (0, 1, 2, 5, 7)])
        self.assertEqual(outline["days"][:3], before["days"])
        appended = outline["days"][3]
        self.assertEqual((appended["revision"], appended["reason"]), (0, None))
        self.assertEqual(appended["current_subjects"], appended["subjects"])
        self.assertEqual(outline["start"], before["start"])

    def test_merged_end_is_the_later_of_window_end_and_last_day_plus_one(self):
        self.assertEqual(self.merged()["end_exclusive"], self.day(3).isoformat())
        self.extend(5)
        self.assertEqual(self.merged()["end_exclusive"], self.day(10).isoformat())
        record_stage_continuation(self.workspace, self.fixture.record(
            window_days=12, absorbs=False))
        self.assertEqual(self.merged()["end_exclusive"], self.day(12).isoformat())
        self.extend(11)
        self.assertEqual(self.merged()["end_exclusive"], self.day(12).isoformat())

    def test_appended_and_gap_days_in_daily_outline_context(self):
        self.extend(5, 7)
        context = daily_outline_context(self.workspace, self.day(5), self.fixture.stage_key)
        self.assertEqual(context["subjects"], self.row(5)["subjects"])
        self.assertEqual(context["outline_id"], self.outline_id)
        self.assertIsNone(daily_outline_context(self.workspace, self.day(6),
                                                self.fixture.stage_key))

    def test_appended_day_can_be_revised_and_gap_day_cannot(self):
        self.extend(5, 7)
        changed = [{"subject_id": "lesson", "scope": "改后的追加范围"}]
        first = revise_outline_day(self.workspace, self.outline_id, self.day(5), changed,
                                   reason="根据反馈调整追加天")
        self.assertEqual(first["revision"], 1)
        row = next(row for row in self.merged()["days"]
                   if row["date"] == self.day(5).isoformat())
        self.assertEqual((row["current_subjects"], row["revision"]), (changed, 1))
        self.assertEqual(row["subjects"], self.row(5)["subjects"])
        with self.assertRaises(ContractError):
            revise_outline_day(self.workspace, self.outline_id, self.day(6), changed,
                               reason="空档日期没有行")
        baseline_day = revise_outline_day(self.workspace, self.outline_id, DAY, changed,
                                          reason="基线日仍可修订")
        self.assertEqual(baseline_day["revision"], 1)

    def test_baseline_stays_immutable_and_still_needs_continuous_days(self):
        self.extend(5)
        self.assertEqual(save_stage_outline(self.workspace, self.outline, confirmed=True)[
            "outline_id"], self.outline_id)
        changed = copy.deepcopy(self.outline)
        changed["days"][0]["subjects"][0]["scope"] = "不能覆盖"
        with self.assertRaises(ContractError):
            save_stage_outline(self.workspace, changed, confirmed=True)
        gap = copy.deepcopy(self.outline)
        gap["days"].pop(1)
        gap["stage_key"] = "other-stage"
        with self.assertRaises(ContractError):
            save_stage_outline(self.workspace, gap, confirmed=True)

    def test_damaged_extension_files_fail_closed(self):
        self.extend(5)
        directory = self.workspace.stage_outlines
        good = directory / f"extension--{self.outline_id}--1.json"
        original = good.read_text(encoding="utf-8")
        gap = directory / f"extension--{self.outline_id}--3.json"
        for name, change in {
            "damaged JSON": lambda: good.write_text("{broken", encoding="utf-8"),
            "wrong kind": lambda: good.write_text(
                original.replace("outline_extension", "other"), encoding="utf-8"),
            "number gap": lambda: gap.write_text(original, encoding="utf-8"),
        }.items():
            with self.subTest(name):
                change()
                with self.assertRaises(ContractError):
                    load_stage_outlines(self.workspace)
                good.write_text(original, encoding="utf-8")
                gap.unlink(missing_ok=True)
        self.assertEqual(len(self.merged()["days"]), 4)


class OutlineBaselineComparisonTests(unittest.TestCase):
    """Without extension days load_stage_outlines equals commit 692be2a (AGENTS.md 12a)."""

    def test_load_stage_outlines_is_byte_identical_without_extensions(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = ContinuationFixture(Path(directory), outlines=True)
            old = load_baseline_package(self, "stage_outline")
            self.assertFalse(hasattr(old, "extend_stage_outline"))
            workspace = fixture.workspace
            self.assertEqual(old.load_stage_outlines(workspace), [])
            saved = save_stage_outline(workspace, outline_for(fixture), confirmed=True)
            revise_outline_day(workspace, saved["outline_id"], DAY, [
                {"subject_id": "lesson", "scope": "修订后的范围"}], reason="基线对照")
            record_stage_continuation(workspace, fixture.record(window_days=10))
            expected, actual = old.load_stage_outlines(workspace), load_stage_outlines(workspace)
            self.assertEqual(len(actual), 1)
            self.assertEqual(json.dumps(actual, ensure_ascii=False),
                             json.dumps(expected, ensure_ascii=False))
