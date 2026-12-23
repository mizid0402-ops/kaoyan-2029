"""Byte-for-byte migration lock for M13 storage; see contracts/day_plan_store.md."""

from __future__ import annotations

import sys
import tempfile
import unittest
from dataclasses import fields, replace
from datetime import timedelta
from importlib import import_module
from pathlib import Path
from types import ModuleType
from unittest.mock import patch
from uuid import uuid4

from ky.freeze.event_store import FreezeEventStore
from ky.learning_state.plan_sources import read_plan_state_sources
from ky.models import ContractError, load_review_items
from ky.plan_store.day import DayPlanStore
from ky.plan_store.route import RoutePlanStore
from ky.schedule.completion import CompletionEvent, ReviewCompletion, VocabProgress
from ky.schedule.completion_store import CompletionStore
from ky.schedule.longitudinal import DayPlan
from ky.schedule.monthly_close import close_month
from ky.schedule.monthly_close_store import MonthCloseStore
from ky.schedule.planning import Phase, RoutePlan
from ky.schedule.queue_advance import advance_review_queue
from ky.storage.review_shards import ReviewShardStore
from tests._baseline_harness import fixed_source, output_tree

ROOT = Path(__file__).resolve().parents[2]
BASELINE = "b597f09a406935197feae31b8642f0b294c21085"
LEGACY_SOURCES = {
    "day_plan_store": (b"class DayPlanStore:", b"def write_month_close("),
    "route_store": (b"class RoutePlanStore:",),
    "review_shards": (b"class ReviewShardStore:",),
    "atomic": (b"def replace_bytes(",),
    "canonical_json": (b"def canonical_json_bytes(",),
}


class StorageSplitBaselineTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.legacy = self._load_legacy_package()
        self.item = load_review_items(ROOT / "tests/fixtures/reviews/reviews-normal.yaml")[0]
        day = self.item.due_date
        self.weights = {self.item.subject_id: 1.0}
        self.plan = DayPlan(
            day=day, available_minutes=30, knowledge_minutes=15, vocab_minutes=15,
            subject_minutes={self.item.subject_id: 15}, notes="first",
        )
        target = day + timedelta(days=60)
        self.route = RoutePlan(
            route_id="baseline", revision=1, start_date=day, target_exam_date=target,
            policy_version="p1", stage1_input_hash="a" * 64,
            phases=(Phase(0, day, target, "phase", {self.item.subject_id: 15}),),
        )
        self.event = CompletionEvent(
            day,
            (ReviewCompletion(
                self.item.review_id, day, check="past_question", outcome="correct",
            ),),
            vocab=VocabProgress(delivered_words=("baseline",), practiced_words=("baseline",)),
            study_minutes=15,
        )

    def _load_legacy_package(self) -> dict[str, ModuleType]:
        package = f"_storage_baseline_{uuid4().hex}"
        destination = self.root / package
        destination.mkdir()
        (destination / "__init__.py").write_bytes(b"")
        for name, markers in LEGACY_SOURCES.items():
            raw = fixed_source(ROOT, BASELINE, f"ky/storage/{name}.py",
                               lambda source: all(marker in source for marker in markers))
            raw = raw.replace(b"from ky.storage.", f"from {package}.".encode("ascii"))
            (destination / f"{name}.py").write_bytes(raw)
        self.addCleanup(self._unload_legacy_package, package)
        with patch.object(sys, "path", [str(self.root), *sys.path]):
            return {name: import_module(f"{package}.{name}") for name in LEGACY_SOURCES}

    @staticmethod
    def _unload_legacy_package(package: str) -> None:
        for name in (*LEGACY_SOURCES, ""):
            sys.modules.pop(f"{package}.{name}" if name else package, None)

    def _populate(self, root: Path, *, legacy: bool) -> None:
        old = self.legacy["day_plan_store"]
        plans_root = root / "plans"
        if legacy:
            plans = old.DayPlanStore(plans_root, subject_weights=self.weights)
            completion = freeze = close = plans
            route = self.legacy["route_store"].RoutePlanStore(root / "routes")
            queue = self.legacy["review_shards"].ReviewShardStore(root / "queue")
            advance = old.advance_review_queue
        else:
            plans = DayPlanStore(plans_root, subject_weights=self.weights)
            completion = CompletionStore(plans_root)
            freeze = FreezeEventStore(plans_root)
            close = MonthCloseStore(plans_root)
            route = RoutePlanStore(root / "routes")
            queue = ReviewShardStore(root / "queue")
            advance = advance_review_queue

        day = self.plan.day
        current = replace(self.plan, notes="second")
        plans.write_day_plan(self.plan, actor="human")
        plans.write_day_plan(current, actor="ai:baseline", input_hash="b" * 64)
        route.write_route_plan(self.route, actor="human")
        route.write_route_plan(
            replace(self.route, revision=2), actor="ai:baseline", input_hash="b" * 64,
        )
        completion.write_completion_event(self.event)
        freeze.write_freeze_record(day, {"latched": True})
        freeze.write_resume_record(day + timedelta(days=1), {"items": [
            {"review_id": self.item.review_id, "reset_for_relearning": True},
        ]})
        close.write_month_close(close_month(
            day.year, day.month, (current,), subject_weights=self.weights,
            completions=(self.event,),
        ))
        queue.write((self.item,))
        self.assertEqual(advance(queue, self.event).advanced_review_ids, (self.item.review_id,))

    def test_written_files_and_read_results_match_pinned_storage(self) -> None:
        old_root, new_root = self.root / "old", self.root / "new"
        self._populate(old_root, legacy=True)
        self._populate(new_root, legacy=False)
        self.assertEqual(output_tree(old_root), output_tree(new_root))

        legacy_store = self.legacy["day_plan_store"].DayPlanStore(old_root / "plans")
        new_plans = new_root / "plans"
        old, new = legacy_store.read_state_sources(), read_plan_state_sources(new_plans)
        self.assertEqual(tuple(field.name for field in fields(old)),
                         tuple(field.name for field in fields(new)))
        # The legacy dataclasses are isolated types, so compare plan records field by field.
        self.assertEqual(tuple(vars(record) for record in old.plans),
                         tuple(vars(record) for record in new.plans))
        self.assertEqual(old.completions, new.completions)
        self.assertEqual(old.freeze_events, new.freeze_events)
        self.assertEqual(old.sources, new.sources)
        completion = CompletionStore(new_plans)
        self.assertEqual(legacy_store.delivered_words(), completion.delivered_words())
        freeze = FreezeEventStore(new_plans)
        self.assertEqual(legacy_store.freeze_events(), freeze.freeze_events())
        self.assertEqual(legacy_store.resume_resets(), freeze.resume_resets())

    def _error(self, call) -> tuple[str, str, str, str]:
        with self.assertRaises(ContractError) as raised:
            call()
        error = raised.exception
        return type(error).__name__, error.message, error.path, str(error)

    def test_duplicate_completion_and_misplaced_manifest_errors_are_identical(self) -> None:
        # Use the same paths for both readers/writers to compare the absolute error bytes.
        root = self.root / "plans"
        old = self.legacy["day_plan_store"].DayPlanStore(root)
        new = CompletionStore(root)
        old.write_completion_event(self.event)
        self.assertEqual(self._error(lambda: old.write_completion_event(self.event)),
                         self._error(lambda: new.write_completion_event(self.event)))
        (root / "day_plans_manifest.yaml").write_bytes(b"{}\n")
        self.assertEqual(self._error(old.read_state_sources),
                         self._error(lambda: read_plan_state_sources(root)))
