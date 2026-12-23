"""M54 slider stage contract tests; spec: contracts/slider_stage.md (细则 §11.3 第 1–9 条).

Expected values come from the fixture (days, budgets, blocks), never from data-size
literals (AGENTS.md 7).
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from fractions import Fraction
from itertools import cycle, islice
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

import ky.slider_stage as slider_stage
from ky.models import ContractError
from ky.slider_stage import (
    REVIEW_SHARE, backlog, baseline_outline, block_of, check_slider_plan, default_buffer_days,
    default_parameters, load_slider_plan, next_block, relay_window, save_slider_plan,
    slider_revisions, split_learning_review, subject_block_kinds,
)
from ky.workspace import load_workspace
from tests.contract.test_workspace import BASE_DOCUMENT

ROOT = Path(__file__).resolve().parents[2]
START = date(2027, 1, 4)
KEY = "self_report/" + "a" * 32 + "/1/0"
OTHER_KEY = "self_report/" + "b" * 32 + "/1/0"
SUBJECTS = ("alpha", "beta")
# One learn item and one review item per subject, in M37 order; the plan itself declares
# which indexes are review items.
STAGE_ITEMS = [{"subject_id": subject, "activity": kind}
               for subject in SUBJECTS for kind in ("learn", "review")]
REVIEW_ITEM_INDEXES = [2 * position + 1 for position in range(len(SUBJECTS))]


def full_days(count: int, *, total: int = 180, base: int = 180) -> list[dict]:
    return [{"total_minutes": total, "base_minutes": base} for _ in range(count)]


def expected_caps(budgets: list[int]) -> list[int]:
    """Block ceiling per seq: the day's budget, or the smaller-middle non-zero median."""
    nonzero = sorted(value for value in budgets if value)
    median = nonzero[(len(nonzero) - 1) // 2]
    return [value or median for value in budgets]


def build_plan(
    count: int = 10,
    *,
    budgets: dict[str, list[int]] | None = None,
    totals: list[int] | None = None,
    parameters: dict | None = None,
    succeeds_window_end: date | None = None,
) -> dict:
    """A valid plan; blocks use the full cap, so the tests can mutate one thing at a time."""
    budgets = budgets or {"alpha": [40] * count, "beta": [30] * count}
    totals = totals or [180] * count
    parameters = parameters or default_parameters()
    days = [{"total_minutes": total, "base_minutes": 180} for total in totals]
    learning, review = split_learning_review(days, parameters)
    planned_end = START + timedelta(days=count)
    if succeeds_window_end is None:
        buffer_days = default_buffer_days(count)
        succeeds = None
    else:
        buffer_days = (succeeds_window_end - planned_end).days
        succeeds = {"stage_key": OTHER_KEY,
                    "window_end_exclusive": succeeds_window_end.isoformat()}
    subjects = []
    for position, subject in enumerate(SUBJECTS):
        caps = expected_caps(budgets[subject])
        blocks = [{"seq": seq, "kind": "learn" if seq < learning else "review",
                   "scope": f"{subject} 范围 {seq}",
                   "stage_item_index": 2 * position + (0 if seq < learning else 1),
                   "minutes": caps[seq], "origin": "plan"} for seq in range(count)]
        subjects.append({"subject_id": subject, "blocks": blocks})
    substituted = []
    for offset in range(count):
        for subject in SUBJECTS:
            if budgets[subject][offset] == 0:
                substituted.append({
                    "date": (START + timedelta(days=offset)).isoformat(),
                    "subject_id": subject, "from": 0,
                    "to": expected_caps(budgets[subject])[offset]})
    return {
        "schema_version": 1, "kind": "slider_plan", "stage_key": KEY,
        "start": START.isoformat(), "planned_days": count,
        "planned_end_exclusive": planned_end.isoformat(), "buffer_days": buffer_days,
        "window_end_exclusive": (planned_end + timedelta(days=buffer_days)).isoformat(),
        "succeeds": succeeds, "learning_days": learning, "review_days": review,
        "parameters": parameters,
        "daily_minutes": [{
            "date": (START + timedelta(days=offset)).isoformat(),
            "total_minutes": totals[offset], "base_minutes": 180,
            "new_minutes_by_subject": {subject: budgets[subject][offset] for subject in SUBJECTS},
        } for offset in range(count)],
        "minutes_substituted": substituted, "excluded_relay": [],
        "review_item_indexes": REVIEW_ITEM_INDEXES, "subjects": subjects,
    }


def workspace_at(root: Path, *, registered: bool = True):
    document = copy.deepcopy(BASE_DOCUMENT)
    if registered:
        document["state"]["slider_plans"] = "state/slider"
    source = root / "kaoyan.workspace.yaml"
    source.write_text(yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
                      encoding="utf-8")
    return load_workspace(source)


class SplitTests(unittest.TestCase):
    """细则 §11.3 第 1 条。"""

    def test_full_days_give_ceil_of_the_share(self) -> None:
        share = Fraction(*REVIEW_SHARE)
        for count in (10, 29, 30):
            learning, review = split_learning_review(full_days(count), default_parameters())
            self.assertEqual(review, math.ceil(share * count))
            self.assertEqual(learning, count - review)

    def test_low_load_tail_adds_review_days(self) -> None:
        share = Fraction(*REVIEW_SHARE)
        totals = [180] * 20 + [140] * 10
        days = [{"total_minutes": total, "base_minutes": 180} for total in totals]
        need = share * 180 * len(totals)
        expected = next(count for count in range(1, len(totals) + 1)
                        if sum(totals[-count:]) >= need)
        learning, review = split_learning_review(days, default_parameters())
        self.assertEqual(review, expected)
        self.assertGreater(review, math.ceil(share * len(totals)))
        self.assertEqual(learning + review, len(totals))

    def test_no_solution_and_no_learning_day_are_refused(self) -> None:
        everything = {**default_parameters(), "review_share": [1, 1]}
        with self.assertRaises(ContractError) as caught:
            split_learning_review(full_days(10, total=100), everything)
        self.assertIn("stage too short", str(caught.exception))
        nearly_all = {**default_parameters(), "review_share": [29, 30]}
        with self.assertRaises(ContractError) as caught:
            split_learning_review(full_days(10), nearly_all)
        self.assertIn("stage too short", str(caught.exception))
        with self.assertRaises(ContractError):
            split_learning_review([], default_parameters())

    def test_exact_arithmetic_at_the_boundary(self) -> None:
        parameters = {**default_parameters(), "review_share": [1, 10]}
        count = 30
        base = 10
        need = Fraction(1, 10) * base * count
        exact = [{"total_minutes": base, "base_minutes": base} for _ in range(count - 1)]
        exact.append({"total_minutes": int(need), "base_minutes": base})
        self.assertEqual(split_learning_review(exact, parameters), (count - 1, 1))
        short = exact[:-1] + [{"total_minutes": int(need) - 1, "base_minutes": base}]
        self.assertEqual(split_learning_review(short, parameters), (count - 2, 2))

    def test_recorded_parameters_are_used_for_recalculation(self) -> None:
        parameters = {**default_parameters(), "review_share": [1, 5]}
        plan = build_plan(parameters=parameters)
        self.assertNotEqual(
            (plan["learning_days"], plan["review_days"]),
            split_learning_review(full_days(10), default_parameters()))
        check_slider_plan(plan, stage_items=STAGE_ITEMS)
        stale = copy.deepcopy(plan)
        stale["learning_days"], stale["review_days"] = split_learning_review(
            full_days(10), default_parameters())
        with self.assertRaises(ContractError):
            check_slider_plan(stale, stage_items=STAGE_ITEMS)

    def test_bad_parameters_are_contract_errors(self) -> None:
        for parameters in ({}, {**default_parameters(), "review_rule": "other"},
                           {**default_parameters(), "review_share": [0, 5]},
                           {**default_parameters(), "review_share": "8/30"}):
            with self.assertRaises(ContractError):
                split_learning_review(full_days(10), parameters)


class PlanValidationTests(unittest.TestCase):
    """细则 §11.3 第 2、3 条。"""

    def rejected(self, mutate, *, path: str = "") -> ContractError:
        plan = build_plan()
        mutate(plan)
        with self.assertRaises(ContractError) as caught:
            check_slider_plan(plan, stage_items=STAGE_ITEMS)
        self.assertIn(path, caught.exception.path)
        return caught.exception

    def test_valid_plan_passes_and_is_copied(self) -> None:
        plan = build_plan()
        checked = check_slider_plan(plan, stage_items=STAGE_ITEMS)
        self.assertEqual(checked, plan)
        checked["subjects"][0]["blocks"][0]["scope"] = "changed"
        self.assertNotEqual(plan["subjects"][0]["blocks"][0]["scope"], "changed")

    def test_v2_cards_have_n_learning_positions_and_no_review_items(self) -> None:
        plan = build_plan()
        entry = plan["subjects"][0]
        subject, blocks = entry["subject_id"], entry["blocks"]
        check_slider_plan(plan, stage_items=STAGE_ITEMS)
        plan["schema_version"] = 2
        plan["card_subjects"] = []
        self.assertEqual(check_slider_plan(plan, stage_items=STAGE_ITEMS), plan)
        plan["card_subjects"] = [subject]
        with self.assertRaisesRegex(ContractError, "block kind must be 'learn'"):
            check_slider_plan(plan, stage_items=STAGE_ITEMS)
        for block in blocks:
            block.update(kind="learn", stage_item_index=0)
        with self.assertRaisesRegex(ContractError, "cards subjects must not have review items"):
            check_slider_plan(plan, stage_items=STAGE_ITEMS)
        plan["review_item_indexes"] = REVIEW_ITEM_INDEXES[1:]
        checked = check_slider_plan(plan, stage_items=STAGE_ITEMS)
        self.assertEqual(checked, plan)
        blocks[-1]["stage_item_index"] = plan["review_item_indexes"][0]
        with self.assertRaisesRegex(ContractError, "must not point to a review"):
            check_slider_plan(plan, stage_items=STAGE_ITEMS)

    def test_card_subjects_are_required_only_in_v2_and_must_be_sorted_plan_subjects(self):
        v1 = build_plan()
        v2 = {**v1, "schema_version": 2}
        cases = (
            (v2, "card_subjects"),
            ({**v1, "card_subjects": []}, "expected exactly the fields"),
            ({**v2, "card_subjects": sorted(SUBJECTS, reverse=True)}, "ascending"),
            ({**v2, "card_subjects": [SUBJECTS[0]] * 2}, "without duplicates"),
            ({**v2, "card_subjects": ["not-in-plan"]}, "subject is not in the slider plan"),
        )
        for plan, message in cases:
            with self.subTest(plan_version=plan["schema_version"], message=message):
                with self.assertRaisesRegex(ContractError, message):
                    check_slider_plan(plan)

    def test_v2_cards_total_uses_n_actual_budgets_and_each_block_still_uses_its_cap(self):
        count = 10
        subject, lesson = SUBJECTS
        budgets = {subject: [0] + [5] * (count - 1), lesson: [8] * count}
        plan = build_plan(count, budgets=budgets)
        plan["schema_version"] = 2
        plan["card_subjects"] = [subject]
        plan["review_item_indexes"] = REVIEW_ITEM_INDEXES[1:]
        blocks = plan["subjects"][0]["blocks"]
        for block in blocks:
            block.update(kind="learn", stage_item_index=0)
        with self.assertRaisesRegex(ContractError, "cards blocks exceed"):
            check_slider_plan(plan)
        for block in blocks:
            block["minutes"] = 1
        check_slider_plan(plan)
        blocks[0]["minutes"] = 6
        with self.assertRaisesRegex(ContractError, "exceed the projected day's budget"):
            check_slider_plan(plan)

    def test_without_stage_items_only_non_negative_indexes_are_checked(self) -> None:
        plan = build_plan()
        plan["subjects"][0]["blocks"][0]["stage_item_index"] = len(STAGE_ITEMS)
        check_slider_plan(plan)
        with self.assertRaises(ContractError):
            check_slider_plan(plan, stage_items=STAGE_ITEMS)

    def test_block_count_must_equal_planned_days(self) -> None:
        self.rejected(lambda plan: plan["subjects"][0]["blocks"].pop(), path="subjects[0].blocks")

    def test_learning_day_count_must_match_the_recalculation(self) -> None:
        def mutate(plan):
            plan["learning_days"] += 1
            plan["review_days"] -= 1
        self.rejected(mutate, path="learning_days")

    def test_block_kind_must_follow_learning_days(self) -> None:
        self.rejected(lambda plan: plan["subjects"][1]["blocks"][0].update(kind="review"),
                      path="subjects[1].blocks[0].kind")

    def test_seq_must_be_continuous(self) -> None:
        self.rejected(lambda plan: plan["subjects"][0]["blocks"][2].update(seq=5),
                      path="blocks[2].seq")

    def test_relay_blocks_must_come_first(self) -> None:
        self.rejected(lambda plan: plan["subjects"][0]["blocks"][3].update(origin="relay"),
                      path="blocks[3].origin")

    def test_minutes_must_be_a_positive_integer(self) -> None:
        for bad in (0, 1.5, True):
            self.rejected(lambda plan: plan["subjects"][0]["blocks"][0].update(minutes=bad),
                          path="blocks[0].minutes")

    def test_block_minutes_may_not_exceed_the_projected_day(self) -> None:
        def mutate(plan):
            blocks = plan["subjects"][0]["blocks"]
            blocks[0]["minutes"] += 1
            blocks[1]["minutes"] -= 1   # section total stays within budget
        self.rejected(mutate, path="subjects[0].blocks[0].minutes")

    def test_section_totals_may_not_exceed_the_days_budget(self) -> None:
        learn = self.rejected(
            lambda plan: plan["subjects"][0]["blocks"][0].update(
                minutes=plan["subjects"][0]["blocks"][0]["minutes"] + 1))
        self.assertIn("learning blocks exceed", str(learn))
        last = self.rejected(
            lambda plan: plan["subjects"][0]["blocks"][-1].update(
                minutes=plan["subjects"][0]["blocks"][-1]["minutes"] + 1))
        self.assertIn("review blocks exceed", str(last))

    def test_review_block_may_not_point_at_a_learning_item(self) -> None:
        self.rejected(lambda plan: plan["subjects"][0]["blocks"][-1].update(stage_item_index=0),
                      path="stage_item_index")

    def test_learning_block_may_not_point_at_a_review_item(self) -> None:
        self.rejected(lambda plan: plan["subjects"][0]["blocks"][0].update(
            stage_item_index=REVIEW_ITEM_INDEXES[0]), path="blocks[0].stage_item_index")

    def test_item_must_belong_to_the_subject(self) -> None:
        self.rejected(lambda plan: plan["subjects"][0]["blocks"][0].update(
            stage_item_index=2), path="subjects[0].blocks[0].stage_item_index")

    def test_review_item_indexes_are_checked(self) -> None:
        self.rejected(lambda plan: plan.update(review_item_indexes=[3, 1]),
                      path="review_item_indexes")
        self.rejected(lambda plan: plan.update(review_item_indexes=[1, 1, 3]),
                      path="review_item_indexes")
        self.rejected(lambda plan: plan.update(review_item_indexes=[1, -3]),
                      path="review_item_indexes")
        self.rejected(lambda plan: plan.update(review_item_indexes=[1, len(STAGE_ITEMS)]),
                      path="review_item_indexes")

    def test_block_index_must_be_inside_the_stage_items(self) -> None:
        plan = build_plan()
        plan["subjects"][0]["blocks"][0]["stage_item_index"] = len(STAGE_ITEMS)
        check_slider_plan(plan)
        with self.assertRaises(ContractError) as caught:
            check_slider_plan(plan, stage_items=STAGE_ITEMS)
        self.assertIn("blocks[0].stage_item_index", caught.exception.path)

    def test_buffer_days_must_match_the_window(self) -> None:
        self.rejected(lambda plan: plan.update(buffer_days=plan["buffer_days"] + 1),
                      path="buffer_days")

    def test_succeeds_must_agree_with_the_window(self) -> None:
        plan = build_plan()
        planned_end = START + timedelta(days=plan["planned_days"])
        plan = build_plan(succeeds_window_end=planned_end + timedelta(days=3))
        check_slider_plan(plan, stage_items=STAGE_ITEMS)
        plan["succeeds"]["window_end_exclusive"] = (
            planned_end + timedelta(days=4)).isoformat()
        with self.assertRaises(ContractError) as caught:
            check_slider_plan(plan, stage_items=STAGE_ITEMS)
        self.assertEqual(caught.exception.path, "window_end_exclusive")

    def test_unknown_field_and_bad_dates_are_contract_errors(self) -> None:
        self.rejected(lambda plan: plan.update(extra=1), path="plan")
        self.rejected(lambda plan: plan.update(planned_end_exclusive="2027-01-15"),
                      path="planned_end_exclusive")

    def test_excluded_relay_needs_a_succeeded_stage_and_order(self) -> None:
        row = {"subject_id": "alpha", "source_date": "2026-11-28"}
        self.rejected(lambda plan: plan.update(excluded_relay=[row]), path="excluded_relay")
        planned_end = START + timedelta(days=build_plan()["planned_days"])
        plan = build_plan(succeeds_window_end=planned_end + timedelta(days=3))
        later = {"subject_id": "alpha", "source_date": "2026-11-29"}
        plan["excluded_relay"] = [row, later]
        check_slider_plan(plan, stage_items=STAGE_ITEMS)
        for bad in ([later, row], [row, row]):
            plan["excluded_relay"] = bad
            with self.assertRaises(ContractError):
                check_slider_plan(plan, stage_items=STAGE_ITEMS)

    def test_freeze_fallback_uses_the_median_and_is_recorded(self) -> None:
        alpha = [40, 44, 0, 36, 50, 0, 38, 42, 41, 39]
        plan = build_plan(budgets={"alpha": alpha, "beta": [30] * len(alpha)})
        nonzero = sorted(value for value in alpha if value)
        median = nonzero[len(nonzero) // 2 - 1]   # even count: the smaller middle value
        self.assertEqual(plan["minutes_substituted"], [
            {"date": (START + timedelta(days=offset)).isoformat(), "subject_id": "alpha",
             "from": 0, "to": median} for offset, value in enumerate(alpha) if not value])
        check_slider_plan(plan, stage_items=STAGE_ITEMS)
        plan["minutes_substituted"].pop()
        with self.assertRaises(ContractError) as caught:
            check_slider_plan(plan, stage_items=STAGE_ITEMS)
        self.assertEqual(caught.exception.path, "minutes_substituted")

    def test_zero_budget_day_block_is_capped_by_the_median(self) -> None:
        alpha = [40, 44, 0, 36, 50, 0, 38, 42, 41, 39]
        plan = build_plan(budgets={"alpha": alpha, "beta": [30] * len(alpha)})
        blocks = plan["subjects"][0]["blocks"]
        blocks[2]["minutes"] += 1
        blocks[3]["minutes"] -= 1
        with self.assertRaises(ContractError) as caught:
            check_slider_plan(plan, stage_items=STAGE_ITEMS)
        self.assertEqual(caught.exception.path, "subjects[0].blocks[2].minutes")

    def test_subject_with_no_budget_at_all_is_refused(self) -> None:
        plan = build_plan()
        for day in plan["daily_minutes"]:
            day["new_minutes_by_subject"]["alpha"] = 0
        with self.assertRaises(ContractError) as caught:
            check_slider_plan(plan, stage_items=STAGE_ITEMS)
        self.assertIn("alpha", caught.exception.path)


class StoreTests(unittest.TestCase):
    """细则 §11.3 第 4 条。"""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.workspace = workspace_at(self.root)
        self.path = self.root / "state" / "slider" / f"slider--{'a' * 32}--1--0.json"

    def test_round_trip_and_file_name(self) -> None:
        plan = build_plan()
        saved = save_slider_plan(self.workspace, plan, stage_items=STAGE_ITEMS)
        self.assertEqual(saved, plan)
        self.assertTrue(self.path.is_file())
        self.assertEqual(load_slider_plan(self.workspace, KEY), plan)
        self.assertEqual(sorted(path.name for path in self.path.parent.iterdir()),
                         [self.path.name])   # no temporary file left behind

    def test_same_content_is_reused_and_different_content_refused(self) -> None:
        plan = build_plan()
        save_slider_plan(self.workspace, plan, stage_items=STAGE_ITEMS)
        before = self.path.read_bytes()
        self.assertEqual(save_slider_plan(self.workspace, plan, stage_items=STAGE_ITEMS), plan)
        changed = copy.deepcopy(plan)
        changed["subjects"][0]["blocks"][0]["scope"] = "不同的范围"
        with self.assertRaises(ContractError):
            save_slider_plan(self.workspace, changed, stage_items=STAGE_ITEMS)
        self.assertEqual(self.path.read_bytes(), before)

    def test_link_target_that_appears_fails_atomically(self) -> None:
        plan = build_plan()
        other = copy.deepcopy(plan)
        other["subjects"][0]["blocks"][0]["scope"] = "别处写入的版本"
        other_bytes = (json.dumps(other, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        real_link = os.link

        def racing_link(source, target):
            Path(target).write_bytes(other_bytes)   # someone published first
            return real_link(source, target)        # raises FileExistsError

        with patch("ky.slider_stage.store.os.link", racing_link):
            with self.assertRaises(ContractError):
                save_slider_plan(self.workspace, plan, stage_items=STAGE_ITEMS)
        self.assertEqual(self.path.read_bytes(), other_bytes)
        self.assertEqual(sorted(path.name for path in self.path.parent.iterdir()),
                         [self.path.name])

    def test_save_requires_items_and_a_registered_directory(self) -> None:
        with self.assertRaises(ContractError):
            save_slider_plan(self.workspace, build_plan(), stage_items=None)
        unregistered = workspace_at(self.root, registered=False)
        with self.assertRaises(ContractError):
            save_slider_plan(unregistered, build_plan(), stage_items=STAGE_ITEMS)
        self.assertFalse(self.path.exists())

    def test_not_found_is_none_and_invalid_is_an_error(self) -> None:
        self.assertIsNone(load_slider_plan(self.workspace, KEY))
        self.assertIsNone(load_slider_plan(workspace_at(self.root, registered=False), KEY))
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{ not json", encoding="utf-8")
        with self.assertRaises(ContractError):
            load_slider_plan(self.workspace, KEY)
        plan = build_plan()
        plan["subjects"][0]["blocks"].pop()
        self.path.write_text(json.dumps(plan), encoding="utf-8")
        with self.assertRaises(ContractError):
            load_slider_plan(self.workspace, KEY)

    def test_file_for_another_stage_key_is_invalid(self) -> None:
        self.path.parent.mkdir(parents=True)
        plan = build_plan()
        plan["stage_key"] = OTHER_KEY
        self.path.write_text(json.dumps(plan), encoding="utf-8")
        with self.assertRaises(ContractError):
            load_slider_plan(self.workspace, KEY)

    def test_bad_arguments_are_contract_errors(self) -> None:
        with self.assertRaises(ContractError):
            load_slider_plan(self.workspace, "not-a-stage-key")
        with self.assertRaises(ContractError):
            load_slider_plan(object(), KEY)

    def test_block_of_reads_the_saved_plan(self) -> None:
        plan = build_plan()
        save_slider_plan(self.workspace, plan, stage_items=STAGE_ITEMS)
        self.assertEqual(block_of(self.workspace, KEY, "beta", 3),
                         plan["subjects"][1]["blocks"][3])
        past_end = plan["planned_days"]
        for args in ((OTHER_KEY, "beta", 3), (KEY, "gamma", 3), (KEY, "beta", past_end)):
            with self.assertRaises(ContractError):
                block_of(self.workspace, *args)


class CursorTests(unittest.TestCase):
    """细则 §11.3 第 5 条。"""

    def setUp(self) -> None:
        self.plan = build_plan()

    def cursor(self, **kwargs) -> int:
        return next_block(self.plan, "alpha", **kwargs)

    def test_first_lesson_and_previous_stage_start_at_zero(self) -> None:
        self.assertEqual(self.cursor(status="no_previous", previous_stage_key=None,
                                     previous_seq=None), 0)
        self.assertEqual(self.cursor(status="studied", previous_stage_key=OTHER_KEY,
                                     previous_seq=7), 0)

    def test_studied_moves_on_and_not_studied_repeats(self) -> None:
        self.assertEqual(self.cursor(status="studied", previous_stage_key=KEY,
                                     previous_seq=3), 4)
        self.assertEqual(self.cursor(status="not_studied", previous_stage_key=KEY,
                                     previous_seq=3), 3)

    def test_last_block_studied_means_done(self) -> None:
        count = len(self.plan["subjects"][0]["blocks"])
        self.assertEqual(self.cursor(status="studied", previous_stage_key=KEY,
                                     previous_seq=count - 1), count)

    def test_lesson_without_a_seq_is_an_error(self) -> None:
        for seq in (None, [None], []):
            with self.assertRaises(ContractError):
                self.cursor(status="studied", previous_stage_key=KEY, previous_seq=seq)

    def test_two_different_seqs_on_one_day_are_an_error(self) -> None:
        with self.assertRaises(ContractError):
            self.cursor(status="studied", previous_stage_key=KEY, previous_seq=[2, 3])
        self.assertEqual(self.cursor(status="studied", previous_stage_key=KEY,
                                     previous_seq=[2, None, 2]), 3)

    def test_inconsistent_arguments_are_contract_errors(self) -> None:
        bad = (dict(status="no_previous", previous_stage_key=KEY, previous_seq=2),
               dict(status="maybe", previous_stage_key=KEY, previous_seq=2),
               dict(status="studied", previous_stage_key=KEY, previous_seq=99),
               dict(status="studied", previous_stage_key=KEY, previous_seq=True),
               dict(status="studied", previous_stage_key=5, previous_seq=2))
        for kwargs in bad:
            with self.assertRaises(ContractError):
                self.cursor(**kwargs)
        with self.assertRaises(ContractError):
            next_block(self.plan, "gamma", status="studied", previous_stage_key=None,
                       previous_seq=None)


def merged_outline(plan: dict) -> dict:
    """The M42 merged view of an unrevised baseline."""
    outline = baseline_outline(plan, "合成阶段")
    outline["days"] = [{**row, "current_subjects": copy.deepcopy(row["subjects"]),
                        "revision": 0} for row in outline["days"]]
    return outline


class ProjectionTests(unittest.TestCase):
    """细则 §11.3 第 6、7 条。"""

    def setUp(self) -> None:
        self.plan = build_plan()
        self.outline = merged_outline(self.plan)
        self.day = START + timedelta(days=3)
        self.blocks = {entry["subject_id"]: entry["blocks"] for entry in self.plan["subjects"]}
        self.count = self.plan["planned_days"]

    def scopes(self, revisions: list[dict]) -> list[dict]:
        return [{entry["subject_id"]: entry["scope"] for entry in row["subjects"]}
                for row in revisions]

    def test_one_subject_sliding_only_moves_that_subject(self) -> None:
        revisions = slider_revisions(self.plan, self.outline, self.day, {"alpha": 2, "beta": 3})
        count = len(self.blocks["alpha"])
        self.assertEqual([row["date"] for row in revisions],
                         [(self.day + timedelta(days=i)).isoformat()
                          for i in range(count - 2)])
        for position, scopes in enumerate(self.scopes(revisions)):
            self.assertEqual(scopes["alpha"], self.blocks["alpha"][2 + position]["scope"])
            if 3 + position < count:
                self.assertEqual(scopes["beta"], self.blocks["beta"][3 + position]["scope"])
            else:
                self.assertNotIn("beta", scopes)

    def test_whole_day_not_studied_slides_every_subject(self) -> None:
        revisions = slider_revisions(self.plan, self.outline, self.day, {"alpha": 2, "beta": 2})
        count = len(self.blocks["alpha"])
        self.assertEqual(len(revisions), count - 2)
        for position, scopes in enumerate(self.scopes(revisions)):
            for subject in SUBJECTS:
                self.assertEqual(scopes[subject], self.blocks[subject][2 + position]["scope"])

    def test_skipped_subject_starts_the_next_day(self) -> None:
        revisions = slider_revisions(self.plan, self.outline, self.day,
                                     {"alpha": 3, "beta": 3}, skipped={"alpha"})
        scopes = self.scopes(revisions)
        self.assertEqual(list(scopes[0]), ["beta"])
        for position in range(1, len(scopes)):
            self.assertEqual(scopes[position]["alpha"],
                             self.blocks["alpha"][3 + position - 1]["scope"])

    def test_all_skipped_leaves_the_day_row_alone(self) -> None:
        revisions = slider_revisions(self.plan, self.outline, self.day,
                                     {"alpha": 3, "beta": 3}, skipped={"alpha", "beta"})
        self.assertEqual(revisions[0]["date"], (self.day + timedelta(days=1)).isoformat())
        self.assertNotIn(self.day.isoformat(), [row["date"] for row in revisions])
        everything_done = slider_revisions(
            self.plan, self.outline, self.day, {"alpha": self.count, "beta": self.count},
            skipped={"alpha", "beta"})
        self.assertEqual(everything_done, [])

    def test_projection_stops_at_the_window_end(self) -> None:
        window_end = date.fromisoformat(self.plan["window_end_exclusive"])
        day = window_end - timedelta(days=2)
        revisions = slider_revisions(self.plan, self.outline, day, {"alpha": 0, "beta": 0})
        self.assertEqual([row["date"] for row in revisions],
                         [day.isoformat(), (day + timedelta(days=1)).isoformat()])

    def test_finished_subject_is_removed_from_the_target_rows(self) -> None:
        revisions = slider_revisions(self.plan, self.outline, self.day,
                                     {"alpha": self.count, "beta": 3}, skipped={"alpha"})
        self.assertTrue(revisions)
        for scopes in self.scopes(revisions):
            self.assertEqual(list(scopes), ["beta"])
        unskipped = slider_revisions(self.plan, self.outline, self.day,
                                     {"alpha": self.count, "beta": 3})
        self.assertEqual(unskipped, revisions)

    def test_unprojected_subject_keeps_the_target_row_value(self) -> None:
        revisions = slider_revisions(self.plan, self.outline, self.day, {"alpha": 2})
        row_by_date = {row["date"]: row for row in self.outline["days"]}
        for revision in revisions:
            existing = row_by_date.get(revision["date"], {"current_subjects": []})
            kept = [entry for entry in existing["current_subjects"]
                    if entry["subject_id"] == "beta"]
            self.assertEqual([e for e in revision["subjects"] if e["subject_id"] == "beta"], kept)

    def test_row_order_follows_the_existing_row_then_the_outline_order(self) -> None:
        target = (self.day + timedelta(days=1)).isoformat()
        for row in self.outline["days"]:
            if row["date"] == target:
                row["current_subjects"] = [row["current_subjects"][1]]   # only beta
        revisions = slider_revisions(self.plan, self.outline, self.day, {"alpha": 3, "beta": 3})
        by_date = {row["date"]: row for row in revisions}
        self.assertEqual([entry["subject_id"] for entry in by_date[target]["subjects"]],
                         list(SUBJECTS))

    def test_bad_inputs_are_contract_errors(self) -> None:
        cases = (
            dict(day=self.day, cursors={"gamma": 0}),
            dict(day=self.day, cursors={"alpha": self.count + 1}),
            dict(day=self.day, cursors={"alpha": 1}, skipped={"beta"}),
            dict(day="2027-01-07", cursors={"alpha": 1}),
        )
        for kwargs in cases:
            with self.assertRaises(ContractError):
                slider_revisions(self.plan, self.outline, kwargs["day"], kwargs["cursors"],
                                 skipped=kwargs.get("skipped", ()))
        other = {**self.outline, "stage_key": OTHER_KEY}
        with self.assertRaises(ContractError):
            slider_revisions(self.plan, other, self.day, {"alpha": 1})

    def test_baseline_outline_covers_every_planned_day_for_every_subject(self) -> None:
        outline = baseline_outline(self.plan, "合成阶段")
        self.assertEqual(set(outline),
                         {"stage_key", "title", "start", "end_exclusive", "days"})
        self.assertEqual(outline["end_exclusive"], self.plan["planned_end_exclusive"])
        days = outline["days"]
        start = date.fromisoformat(outline["start"])
        self.assertEqual(len(days), (date.fromisoformat(outline["end_exclusive"]) - start).days)
        for offset, row in enumerate(days):
            self.assertEqual(row["date"], (start + timedelta(days=offset)).isoformat())
            self.assertEqual(row["subjects"], [
                {"subject_id": subject, "scope": self.blocks[subject][offset]["scope"]}
                for subject in SUBJECTS])
        with self.assertRaises(ContractError):
            baseline_outline(self.plan, " ")


class BacklogTests(unittest.TestCase):
    """细则 §11.3 第 8 条。"""

    def setUp(self) -> None:
        self.plan = build_plan()
        self.learning = self.plan["learning_days"]
        self.count = self.plan["planned_days"]

    def rows(self, **cursors: int) -> dict:
        return {row["subject_id"]: row for row in backlog(self.plan, cursors)["subjects"]}

    def test_only_learning_blocks_are_listed_with_planned_dates(self) -> None:
        row = self.rows(alpha=2, beta=0)["alpha"]
        blocks = self.plan["subjects"][0]["blocks"]
        self.assertEqual([entry["seq"] for entry in row["learn_blocks"]],
                         list(range(2, self.learning)))
        for entry in row["learn_blocks"]:
            self.assertEqual(entry["scope"], blocks[entry["seq"]]["scope"])
            self.assertEqual(entry["planned_date"],
                             (START + timedelta(days=entry["seq"])).isoformat())
            self.assertEqual(blocks[entry["seq"]]["kind"], "learn")
        self.assertEqual(row["next_seq"], 2)
        self.assertEqual(row["review_blocks_left"], self.count - self.learning)

    def test_review_blocks_are_counted_not_listed(self) -> None:
        inside = self.learning + 1
        row = self.rows(alpha=inside, beta=self.count)["alpha"]
        self.assertEqual(row["learn_blocks"], [])
        self.assertEqual(row["review_blocks_left"], self.count - inside)
        self.assertEqual(self.rows(alpha=0, beta=self.count)["beta"]["review_blocks_left"], 0)

    def test_result_names_the_stage_and_keeps_plan_order(self) -> None:
        result = backlog(self.plan, {"beta": 0, "alpha": 0})
        self.assertEqual(result["stage_key"], KEY)
        self.assertEqual([row["subject_id"] for row in result["subjects"]], list(SUBJECTS))

    def test_bad_cursors_are_contract_errors(self) -> None:
        for cursors in ({"alpha": 0}, {"alpha": 0, "beta": 0, "gamma": 0},
                        {"alpha": -1, "beta": 0}, {"alpha": self.count + 1, "beta": 0}):
            with self.assertRaises(ContractError):
                backlog(self.plan, cursors)


_V3_CARD = "subjv"
_V3_LESSON = "subja"
_V3_CYCLE = "subjb"
_V3_REVIEW = "subjc"
_REVIEW_ONLY = {"kind": "review_only"}


def _v3_subject(subject: str, pattern: dict | None, kinds: list[str], item_offset: int) -> dict:
    blocks = [
        {"seq": seq, "kind": kind, "scope": f"{subject} scope {seq}",
         "stage_item_index": item_offset + (kind == "review"), "minutes": 1, "origin": "plan"}
        for seq, kind in enumerate(kinds)
    ]
    entry = {"subject_id": subject, "blocks": blocks}
    if pattern is None:
        return entry
    review_only = pattern["kind"] == "review_only"
    return {**entry, "pattern": dict(pattern),
            "learn_scope": {"source": "none" if review_only else "tree_next"},
            "review_scope": {"source": "selected", "point_ids": ["fixture point"]}
            if review_only else {"source": "stage_studied"}}


def build_v3_plan(
    count: int, patterns: dict[str, dict | None], *, buffer_days: int | None = None,
    share: tuple[int, int] = REVIEW_SHARE, idle: tuple[str, ...] = (),
) -> tuple[dict, list[dict]]:
    """Full-budget fixture: ``None`` marks cards; idle subjects have no blocks or caps."""
    review = math.ceil(Fraction(*share) * count)
    learning = count - review
    uses_split = any(pattern and pattern["kind"] == "learn_then_review"
                     for pattern in patterns.values())
    subjects, items = [], []
    for subject, pattern in patterns.items():
        if pattern is None:
            kinds = ["learn"] * count
        elif pattern["kind"] == "cycle":
            period = ["learn"] * pattern["learn"] + ["review"] * pattern["review"]
            kinds = list(islice(cycle(period), count))
        elif pattern["kind"] == "review_only":
            kinds = ["review"] * count
        else:
            kinds = ["learn"] * learning + ["review"] * review
        subjects.append(_v3_subject(subject, pattern, kinds, len(items)))
        items.extend({"subject_id": subject, "activity": kind} for kind in ("learn", "review"))
    planned_end = START + timedelta(days=count)
    buffer = default_buffer_days(count) if buffer_days is None else buffer_days
    parameters = {**default_parameters(), "review_share": list(share)}
    if buffer_days is not None:
        parameters["buffer_rule"] = "hard_fit"
    budgets = {**dict.fromkeys(patterns, 10), **dict.fromkeys(idle, 0)}
    return {
        "schema_version": 3, "kind": "slider_plan", "stage_key": KEY,
        "start": START.isoformat(), "planned_days": count,
        "planned_end_exclusive": planned_end.isoformat(), "buffer_days": buffer,
        "window_end_exclusive": (planned_end + timedelta(days=buffer)).isoformat(),
        "succeeds": None, "excluded_relay": [], "parameters": parameters,
        "learning_days": learning if uses_split else None,
        "review_days": review if uses_split else None,
        "daily_minutes": [{**day, "date": (START + timedelta(days=offset)).isoformat(),
                           "new_minutes_by_subject": budgets.copy()}
                          for offset, day in enumerate(full_days(count))],
        "review_item_indexes": sorted({block["stage_item_index"] for entry in subjects
                                       for block in entry["blocks"] if block["kind"] == "review"}),
        "card_subjects": sorted(subject for subject, pattern in patterns.items()
                                if pattern is None),
        "minutes_substituted": [], "subjects": subjects,
    }, items


class V3PlanTests(unittest.TestCase):
    """Stage intent §§2–4.1, 6; only M54's checks and reads, not stage adoption."""

    def rejected(self, plan: dict, items: list[dict], path: str) -> None:
        with self.assertRaises(ContractError) as caught:
            check_slider_plan(plan, stage_items=items)
        self.assertEqual(caught.exception.path, path)

    def test_one_day_review_only_has_no_global_split(self) -> None:
        plan, items = build_v3_plan(1, {_V3_REVIEW: _REVIEW_ONLY})
        checked = check_slider_plan(plan, stage_items=items)
        self.assertEqual(subject_block_kinds(checked, _V3_REVIEW), ["review"])
        self.assertIsNone(checked["learning_days"])
        self.assertIsNone(checked["review_days"])

    def test_cycle_order_does_not_add_a_review_tail(self) -> None:
        pattern = {"kind": "cycle", "learn": 5, "review": 2}
        plan, items = build_v3_plan(37, {_V3_CYCLE: pattern})
        checked = check_slider_plan(plan, stage_items=items)
        kinds = subject_block_kinds(checked, _V3_CYCLE)
        blocks = plan["subjects"][0]["blocks"]
        self.assertEqual(kinds, [block["kind"] for block in blocks])
        self.assertEqual(kinds[5:7], ["review", "review"])
        self.assertEqual(kinds[35:], ["learn", "learn"])
        blocks[5]["kind"] = "learn"
        self.rejected(plan, items, "subjects[0].blocks[5].kind")

    def test_mixed_patterns_recompute_the_frozen_share_only_for_split(self) -> None:
        patterns = {_V3_LESSON: {"kind": "learn_then_review"},
                    _V3_CYCLE: {"kind": "cycle", "learn": 2, "review": 1},
                    _V3_REVIEW: _REVIEW_ONLY, _V3_CARD: None}
        share = (10, 30)
        plan, items = build_v3_plan(10, patterns, share=share, buffer_days=6)
        checked = check_slider_plan(plan, stage_items=items)
        count = len(plan["daily_minutes"])
        review = math.ceil(Fraction(*share) * count)
        self.assertEqual((checked["learning_days"], checked["review_days"]),
                         (count - review, review))
        for entry in checked["subjects"]:
            self.assertEqual(subject_block_kinds(checked, entry["subject_id"]),
                             [block["kind"] for block in entry["blocks"]])
        for field in ("learning_days", "review_days"):
            with self.subTest(field=field):
                self.rejected({**plan, field: plan[field] + 1}, items, field)
        del patterns[_V3_LESSON]
        no_split, items = build_v3_plan(count, patterns)
        no_split.update(learning_days=count - review, review_days=review)
        self.rejected(no_split, items, "learning_days")
        self.rejected({**no_split, "learning_days": None}, items, "review_days")

    def test_v3_window_rules_and_parameters(self) -> None:
        patterns = {_V3_REVIEW: _REVIEW_ONLY}
        hard, items = build_v3_plan(2, patterns, buffer_days=2)
        self.assertEqual(check_slider_plan(hard, stage_items=items), hard)
        too_few, items = build_v3_plan(1, patterns, buffer_days=3)
        self.assertEqual(too_few["window_end_exclusive"], hard["window_end_exclusive"])
        self.rejected(too_few, items, "planned_days")
        soft, items = build_v3_plan(hard["planned_days"], patterns)
        self.assertEqual(check_slider_plan(soft, stage_items=items), soft)
        parameters = soft["parameters"]
        self.rejected({**hard, "parameters": parameters}, items, "buffer_days")
        self.rejected({**soft, "succeeds": {"stage_key": OTHER_KEY,
                                           "window_end_exclusive": soft["window_end_exclusive"]}},
                      items, "succeeds")
        self.rejected({**soft, "excluded_relay": [{"subject_id": _V3_REVIEW,
                                                 "source_date": soft["start"]}]},
                      items, "excluded_relay")
        self.rejected({**soft, "parameters": {**parameters, "review_share": [9, 30]}},
                      items, "parameters.review_share")

    def test_participating_subjects_are_a_nonempty_budget_subset_with_lessons(self) -> None:
        plan, items = build_v3_plan(1, {_V3_REVIEW: _REVIEW_ONLY, _V3_CARD: None},
                                    idle=(_V3_LESSON,))
        self.assertEqual(check_slider_plan(plan, stage_items=items), plan)
        review, card = plan["subjects"]
        self.rejected({**plan, "subjects": [card]}, items, "subjects")
        self.rejected({**plan, "subjects": [{**review, "subject_id": "subjoutside"}, card]},
                      items, "subjects[0].subject_id")

    def test_review_item_must_be_a_mapping_when_cards_are_present(self) -> None:
        plan, valid_items = build_v3_plan(1, {_V3_REVIEW: _REVIEW_ONLY, _V3_CARD: None})
        items: list[object] = list(valid_items)
        index = plan["review_item_indexes"][0]
        items[index] = "not a content item mapping"
        with self.assertRaises(ContractError) as caught:
            check_slider_plan(plan, stage_items=items)
        self.assertEqual(caught.exception.path, f"stage_items[{index}]")

    def test_relay_prefix_ignores_review_but_not_planned_learning(self) -> None:
        patterns = {_V3_CYCLE: {"kind": "cycle", "learn": 2, "review": 1},
                    _V3_REVIEW: _REVIEW_ONLY, _V3_LESSON: {"kind": "learn_then_review"},
                    _V3_CARD: None}
        plan, items = build_v3_plan(7, patterns)
        cycle_entry, review, _, cards = plan["subjects"]
        blocks = cycle_entry["blocks"]
        learn_blocks = [block for block in blocks if block["kind"] == "learn"]
        for block in learn_blocks[:3]:
            block["origin"] = "relay"
        for block in cards["blocks"]:
            block["origin"] = "relay"
        checked = check_slider_plan(plan, stage_items=items)
        self.assertEqual(relay_window(checked, _V3_CYCLE), len(learn_blocks))
        self.assertEqual(relay_window(checked, _V3_REVIEW), 0)
        self.assertEqual(relay_window(checked, _V3_LESSON), checked["learning_days"])
        self.assertEqual(relay_window(checked, _V3_CARD), checked["planned_days"])
        learn_blocks[0]["origin"] = "plan"
        self.rejected(plan, items, f"subjects[0].blocks[{learn_blocks[1]['seq']}].origin")
        learn_blocks[0]["origin"] = "relay"
        review["blocks"][0]["origin"] = "relay"
        self.rejected(plan, items, "subjects[1].blocks[0].origin")
        review["blocks"][0]["origin"] = "plan"
        cycle_entry["learn_scope"] = {"source": "selected", "point_ids": ["fixture point"]}
        self.rejected(plan, items, "subjects[0].blocks[0].origin")
        for block in learn_blocks:
            block["origin"] = "plan"
        self.assertEqual(relay_window(check_slider_plan(plan, stage_items=items), _V3_CYCLE), 0)
        v2 = check_slider_plan(build_v2_cards_plan(), stage_items=STAGE_ITEMS)
        self.assertEqual(relay_window(v2, v2["card_subjects"][0]), v2["learning_days"])

    def test_backlog_filters_remaining_learning_blocks_by_kind(self) -> None:
        plan, items = build_v3_plan(7, {_V3_CYCLE: {"kind": "cycle", "learn": 2, "review": 1},
                                        _V3_REVIEW: _REVIEW_ONLY})
        checked = check_slider_plan(plan, stage_items=items)
        cursor = 1
        actual = backlog(checked, {_V3_CYCLE: cursor, _V3_REVIEW: cursor})["subjects"]
        for entry, row in zip(plan["subjects"], actual, strict=True):
            self.assertEqual(row["subject_id"], entry["subject_id"])
            remaining = entry["blocks"][cursor:]
            self.assertEqual(row["learn_blocks"], [
                {"seq": block["seq"], "scope": block["scope"],
                 "planned_date": plan["daily_minutes"][block["seq"]]["date"]}
                for block in remaining if block["kind"] == "learn"
            ])
            self.assertEqual(row["review_blocks_left"],
                             sum(block["kind"] == "review" for block in remaining))


def build_v2_cards_plan(*, parameters: dict | None = None) -> dict:
    plan = build_plan(parameters=parameters)
    card = plan["subjects"][0]
    plan.update(schema_version=2, card_subjects=[card["subject_id"]],
                review_item_indexes=REVIEW_ITEM_INDEXES[1:])
    item_index = card["blocks"][0]["stage_item_index"]
    for block in card["blocks"]:
        block.update(kind="learn", stage_item_index=item_index)
    return plan


def load_m54_baseline(case: unittest.TestCase):
    """Import M54 as committed at f0f6ff5, not at the moving HEAD (AGENTS.md 12a)."""
    revision = "f0f6ff5"
    source = "ky/slider_stage"
    listing = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", revision, source + "/"],
        cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    directory = Path(case.enterContext(tempfile.TemporaryDirectory()))
    for name in listing:
        if name.endswith(".py"):
            target = directory / Path(name).relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(subprocess.run(
                ["git", "show", f"{revision}:{name}"],
                cwd=ROOT, capture_output=True, check=True).stdout)
    alias = f"baseline_m54_{revision}"
    spec = importlib.util.spec_from_file_location(
        alias, directory / "__init__.py", submodule_search_locations=[str(directory)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    case.addCleanup(_forget_baseline_modules, alias)
    spec.loader.exec_module(module)
    case.assertFalse(hasattr(module, "relay_window"))
    return module


def _forget_baseline_modules(alias: str) -> None:
    for name in list(sys.modules):
        if name == alias or name.startswith(alias + "."):
            del sys.modules[name]


def _port_bytes(port, *args, **kwargs) -> bytes:
    """Compare the complete returns (including mapping order) or contract error text and path."""
    try:
        output = ("return", port(*args, **kwargs))
    except ContractError as exc:
        output = ("error", exc.message, exc.path, str(exc))
    return repr(output).encode("utf-8")


class LegacyBaselineTests(unittest.TestCase):
    """No new v1/v2 behavior, even for non-default shares accepted by the old validator."""

    def setUp(self) -> None:
        self.old = load_m54_baseline(self)

    def same_result(self, port: str, *args, **kwargs) -> None:
        with self.subTest(port=port):
            self.assertEqual(_port_bytes(getattr(slider_stage, port), *args, **kwargs),
                             _port_bytes(getattr(self.old, port), *args, **kwargs))

    def test_v1_and_v2_accepted_and_rejected_plans_match(self) -> None:
        alternate = {**default_parameters(), "review_share": [1, 5]}
        for fixture in (build_plan, build_v2_cards_plan):
            for parameters in (default_parameters(), alternate):
                plan = fixture(parameters=parameters)
                with self.subTest(version=plan["schema_version"], parameters=parameters):
                    self.assertEqual(self.old.check_slider_plan(plan, stage_items=STAGE_ITEMS),
                                     plan)
                    self.same_result("check_slider_plan", plan, stage_items=STAGE_ITEMS)
                    self.same_result("check_slider_plan", plan)
                    hard_fit = {**parameters, "buffer_rule": "hard_fit"}
                    self.same_result("check_slider_plan", {**plan, "parameters": hard_fit})
                    self.same_result("check_slider_plan", {**plan, "learning_days": None})
                    wrong_subject = list(reversed(STAGE_ITEMS))
                    self.same_result("check_slider_plan", plan, stage_items=wrong_subject)
                    self.same_result("split_learning_review", plan["daily_minutes"], parameters)
                    self.same_result("split_learning_review", plan["daily_minutes"],
                                     {**parameters, "review_rule": "unknown"})

    def test_v1_and_v2_reads_match(self) -> None:
        for plan in (build_plan(), build_v2_cards_plan()):
            with self.subTest(version=plan["schema_version"]):
                self._compare_reads(plan)

    def _compare_reads(self, plan: dict) -> None:
        card, lesson = (entry["subject_id"] for entry in plan["subjects"])
        profiles = {card: SimpleNamespace(study_mode="cards"),
                    lesson: SimpleNamespace(study_mode="lessons")}
        review_start = plan["learning_days"]
        cursors = {card: review_start, lesson: 1}
        self.same_result("backlog", plan, cursors)
        self.same_result("backlog", plan, {card: 0, lesson: 0})
        self.same_result("plan_card_subjects", plan, profiles)
        self.same_result("plan_card_subjects", plan, {})
        self.same_result("baseline_outline", plan, "合成阶段")
        self.same_result("slider_revisions", plan, merged_outline(plan), START, cursors,
                         skipped=(lesson,), card_subjects=(card,))
        self.same_result("effective_block", plan, card, review_start, cards=True)
        self.same_result("effective_block", plan, lesson, review_start, cards=False)
        self.same_result("next_block", plan, card, status="not_studied",
                         previous_stage_key=plan["stage_key"], previous_seq=review_start,
                         cards=True, previous_issued_batch=False)
        self.same_result("next_block", plan, lesson, status="studied",
                         previous_stage_key=plan["stage_key"], previous_seq=review_start)


class ImportDirectionTests(unittest.TestCase):
    """细则 §11.3 第 9 条：M54 是叶子，不导入任何业务模块。"""

    ALLOWED = ("ky.models", "ky.workspace", "ky.storage")

    def test_slider_stage_imports_no_business_module(self) -> None:
        found = []
        for path in sorted((ROOT / "ky" / "slider_stage").glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module or ""]
                elif isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                else:
                    continue
                found.extend((path.name, name) for name in names
                             if name == "ky" or name.startswith("ky."))
        self.assertTrue(found)
        for filename, name in found:
            self.assertTrue(any(name == allowed or name.startswith(allowed + ".")
                                for allowed in self.ALLOWED), f"{filename} imports {name}")


if __name__ == "__main__":
    unittest.main()
