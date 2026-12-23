"""goal_daily contract tests (contracts/goal_daily.md).

Public entry points: GoalDailyTests and GoalDailyCliTests, using synthetic inputs only.
"""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import FrozenInstanceError, asdict, replace
from datetime import date, datetime, timedelta
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from ky.__main__ import main
from ky.goal_daily import (
    ChannelBudget, ChannelItem, DayPlan, DeadlinePacing, PlannedTrainingItem,
    build_day_plan, day_plan_to_mapping,
)
from ky.models import ContractError
from ky.requirement_graph import Edge, Requirement, RequirementGraph, Solution, Target, TargetSource
from ky.stage_ladder import RepresentativeQuestion, StageDefinition, StageLadder, StageStep
from ky.step_evidence import AttemptEvidence, StepEvidenceLog
from ky.training_selection import RequirementMeta
from ky.workspace import WORKSPACE_FILENAME


AS_OF = date(2026, 12, 1)
SUBJECT = "synthetic"


def _graph() -> RequirementGraph:
    requirements = tuple(
        Requirement(f"r.{name}", f"{SUBJECT}.{name}", name, "given", "none", "show work", ())
        for name in ("repair", "main", "unchecked", "outside")
    )
    targets = tuple(
        Target(f"t.{name}", TargetSource("synthetic-question", index + 1), "solve", verification,
               (Solution("main", tuple(Edge(req, "needed") for req in ids)),))
        for index, (name, verification, ids) in enumerate((
            ("checked", "checked", ("r.repair", "r.main")),
            ("unchecked", "unchecked", ("r.unchecked",)),
            ("outside", "checked", ("r.outside",)),
        ))
    )
    return RequirementGraph(1, "requirement_graph", SUBJECT, "graph", 1, requirements, targets)


def _ladder(graph: RequirementGraph) -> StageLadder:
    steps = (
        StageStep("r.repair", (RepresentativeQuestion("t.checked", "main"),)),
        StageStep("r.main", (RepresentativeQuestion("t.checked", "main"),)),
        StageStep("r.unchecked", (RepresentativeQuestion("t.unchecked", "main"),)),
    )
    stage = StageDefinition("current", "Synthetic stage", "foundational", None, None, steps)
    return StageLadder(1, "stage_ladder", graph.subject_id, graph.graph_id, graph.revision,
                       "ladder", 1, (stage,))


def _log(graph: RequirementGraph, *attempts: AttemptEvidence) -> StepEvidenceLog:
    return StepEvidenceLog(1, "step_evidence", graph.subject_id, graph.graph_id,
                           graph.revision, tuple(attempts))


def _passes(requirement_id: str) -> tuple[AttemptEvidence, ...]:
    return tuple(AttemptEvidence(
        f"pass-{index}", requirement_id, AS_OF - timedelta(days=2 - index),
        "learner_attempt", "correct", False, f"variant-{index}", "structurally_distinct",
        index == 1, "t.checked" if index == 1 else None,
    ) for index in range(2))


class GoalDailyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.graph = _graph()
        self.ladder = _ladder(self.graph)
        self.log = _log(self.graph)

    def plan(self, **kwargs) -> DayPlan:
        arguments = dict(as_of=AS_OF, available_minutes=35)
        arguments.update(kwargs)
        return build_day_plan(self.graph, self.ladder, self.log, "current", **arguments)

    def test_checked_gate_and_stage_order(self) -> None:
        plan = self.plan()
        self.assertEqual(plan.checked_target_ids, ("t.checked",))
        self.assertEqual(plan.excluded_unchecked_targets, ("t.unchecked",))
        self.assertEqual(tuple(item.requirement_id for item in plan.training_items),
                         ("r.repair", "r.main"))
        self.assertTrue(all(item.practice_spec.target_id == "t.checked"
                            for item in plan.training_items))
        self.assertEqual(self.graph.targets[1].verification, "unchecked")

    def test_default_new_minutes_floor_and_none_restore_estimates(self) -> None:
        extra = tuple(replace(self.graph.requirements[1], id=f"r.extra-{index}",
                              knowledge_point_id=f"{SUBJECT}.extra-{index}")
                      for index in range(4))
        target = self.graph.targets[0]
        solution = replace(target.solutions[0], requires=(
            *target.solutions[0].requires, *(Edge(req.id, "needed") for req in extra),
        ))
        self.graph = replace(self.graph, requirements=(*self.graph.requirements, *extra),
                             targets=(replace(target, solutions=(solution,)),
                                      *self.graph.targets[1:]))
        metadata = {req.id: RequirementMeta(0, 5) for req in self.graph.requirements}
        metadata["r.main"] = RequirementMeta(0, 10)
        plan = self.plan(available_minutes=72, metadata=metadata)
        self.assertEqual(len(plan.training_items), 72 // 15)
        self.assertTrue(all(item.kind == "new" and item.estimated_minutes == 15
                            for item in plan.training_items))
        self.assertEqual(plan.total_allocated_minutes, len(plan.training_items) * 15)
        self.assertEqual(plan.unused_minutes, 72 % 15)
        original = self.plan(available_minutes=72, metadata=metadata, min_new_minutes=None)
        expected_ids = {edge.requirement for edge in solution.requires}
        self.assertEqual({item.requirement_id for item in original.training_items}, expected_ids)
        self.assertTrue(all(
            item.estimated_minutes == metadata[item.requirement_id].estimated_minutes
            for item in original.training_items
        ))
        raised = self.plan(available_minutes=72, metadata=metadata, min_new_minutes=20)
        self.assertTrue(all(item.estimated_minutes == 20 for item in raised.training_items))
        self.assertEqual(len(raised.training_items), 72 // 20)

    def test_new_minutes_floor_preserves_remediation_review_and_cards(self) -> None:
        for minutes in (5, 10):
            with self.subTest(minutes=minutes):
                plan = self.plan(
                    available_minutes=minutes * 3,
                    metadata={"r.repair": RequirementMeta(0, minutes)},
                    remediation_requirement_ids=("r.repair",),
                    review_items=(ChannelItem("due", "fixture", minutes),),
                    card_items=(ChannelItem("card", "fixture", minutes),),
                    min_new_minutes=60,
                )
                self.assertEqual(plan.channels[0].allocated_minutes, minutes)
                self.assertEqual(plan.channels[1].allocated_minutes, minutes)
                self.assertEqual(plan.channels[2].allocated_minutes, 0)
                self.assertEqual(plan.channels[3].allocated_minutes, minutes)
                self.assertEqual(tuple((item.kind, item.estimated_minutes)
                                       for item in plan.training_items),
                                 (("remediation", minutes),))

    def test_no_checked_targets_skips_mainline(self) -> None:
        self.graph = replace(self.graph, targets=tuple(
            replace(target, verification="unchecked") for target in self.graph.targets
        ))
        plan = self.plan(card_items=(ChannelItem("card", "fixture", 5),))
        self.assertEqual(plan.checked_target_ids, ())
        self.assertEqual(plan.excluded_unchecked_targets, ("t.checked", "t.unchecked"))
        self.assertEqual(plan.training_items, ())
        self.assertEqual(plan.channels[2], ChannelBudget("mainline", 0, (), ()))
        self.assertEqual(plan.channels[3].selected_ids, ("card",))

    def test_remediation_precedes_high_frequency_and_skips_verified(self) -> None:
        metadata = {"r.repair": RequirementMeta(0, 20), "r.main": RequirementMeta(100, 30)}
        plan = self.plan(metadata=metadata, remediation_requirement_ids=("r.repair",))
        self.assertEqual(plan.channels[1].selected_ids, ("r.repair",))
        self.assertEqual(plan.channels[2].deferred_ids, ("r.main",))
        self.assertEqual(tuple(item.kind for item in plan.training_items), ("remediation",))
        self.log = _log(self.graph, *_passes("r.repair"))
        recovered = self.plan(metadata=metadata, remediation_requirement_ids=("r.repair",))
        self.assertEqual(recovered.channels[1], ChannelBudget("remediation", 0, (), ()))
        self.assertEqual(recovered.channels[2].selected_ids, ("r.main",))

    def test_four_channel_priority_deferred_and_accounting(self) -> None:
        plan = self.plan(
            available_minutes=40,
            metadata={"r.repair": RequirementMeta(0, 10), "r.main": RequirementMeta(100, 15),
                      "r.outside": RequirementMeta(0, 50)},
            remediation_requirement_ids=("r.repair", "r.outside"),
            review_items=(ChannelItem("too-long", "fsrs", 41), ChannelItem("due", "fsrs", 10)),
            card_items=(ChannelItem("large", "cards", 6), ChannelItem("small", "cards", 5)),
        )
        self.assertEqual(plan.channels, (
            ChannelBudget("review", 10, ("due",), ("too-long",)),
            ChannelBudget("remediation", 10, ("r.repair",), ("r.outside",)),
            ChannelBudget("mainline", 15, ("r.main",), ()),
            ChannelBudget("cards", 5, ("small",), ("large",)),
        ))
        self.assertEqual(plan.review_selected, (ChannelItem("due", "fsrs", 10),))
        self.assertEqual(plan.card_selected, (ChannelItem("small", "cards", 5),))
        self.assertEqual(plan.total_allocated_minutes + plan.unused_minutes,
                         plan.available_minutes)
        self.assertEqual(plan.total_allocated_minutes,
                         sum(channel.allocated_minutes for channel in plan.channels))
        ids = tuple(item.requirement_id for item in plan.training_items)
        self.assertEqual(len(ids), len(set(ids)))

    def test_duplicate_mainline_is_filtered_and_freed_budget_reaches_cards(self) -> None:
        plan = self.plan(
            available_minutes=45, remediation_requirement_ids=("r.repair",),
            card_items=(ChannelItem("card", "cards", 15),),
        )
        self.assertEqual(plan.channels[1].selected_ids, ("r.repair",))
        self.assertEqual(plan.channels[2].selected_ids, ("r.main",))
        self.assertEqual(plan.channels[3].selected_ids, ("card",))
        self.assertEqual(plan.unused_minutes, 0)

    def test_review_can_exhaust_budget_and_remediation_has_optional_context(self) -> None:
        plan = self.plan(
            available_minutes=5, remediation_requirement_ids=("r.repair",),
            review_items=(ChannelItem("due", "fsrs", 5),),
            card_items=(ChannelItem("card", "cards", 1),),
        )
        self.assertEqual(plan.channels[1].deferred_ids, ("r.repair",))
        self.assertEqual(plan.channels[2], ChannelBudget("mainline", 0, (), ()))
        self.assertEqual(plan.channels[3].deferred_ids, ("card",))
        outside = self.plan(remediation_requirement_ids=("r.outside",))
        item = outside.training_items[0]
        self.assertEqual(item.requirement_id, "r.outside")
        self.assertIsNone(item.practice_spec.target_id)
        self.assertIsNone(day_plan_to_mapping(outside)["training_items"][0]
                          ["practice_spec"]["target_id"])

    def test_deterministic_pure_and_frozen(self) -> None:
        self.log = _log(self.graph, _passes("r.repair")[0])
        metadata = {"r.repair": RequirementMeta()}
        reviews = [ChannelItem("due", "fsrs", 5)]
        cards = [ChannelItem("card", "cards", 5)]
        identifiers = ["r.repair"]
        inputs = (self.graph, self.ladder, self.log, metadata, reviews, cards, identifiers)
        before = deepcopy(inputs)
        kwargs = dict(metadata=metadata, review_items=reviews, card_items=cards,
                      remediation_requirement_ids=identifiers)
        with patch.object(Path, "read_text", side_effect=AssertionError("file read")), \
                patch.object(Path, "write_text", side_effect=AssertionError("file write")):
            plan = self.plan(**kwargs)
            self.assertEqual(plan, self.plan(**kwargs))
            mapping = day_plan_to_mapping(plan)
        self.assertEqual(inputs, before)
        expected_id = (f"{self.graph.subject_id}:{AS_OF.isoformat()}:"
                       f"{self.graph.graph_id}@r{self.graph.revision}:"
                       f"{self.ladder.ladder_id}@r{self.ladder.revision}:current")
        self.assertEqual(plan.plan_id, expected_id)
        self.assertEqual(json.loads(json.dumps(mapping)), mapping)
        self.assertEqual(mapping["as_of"], AS_OF.isoformat())
        self.assertIsNone(plan.deadline_pacing)
        self.assertNotIn("deadline_pacing", mapping)
        self.assertEqual(mapping["training_items"][0]["practice_spec"]["pass_gap"]["avoid_dates"],
                         [self.log.attempts[0].date.isoformat()])
        self.assertIsInstance(mapping["training_items"], list)
        for record in (plan, plan.channels[0], reviews[0], plan.training_items[0]):
            with self.subTest(record=type(record).__name__), self.assertRaises(FrozenInstanceError):
                setattr(record, next(iter(record.__dataclass_fields__)), "changed")
        self.assertIsInstance(plan.training_items[0], PlannedTrainingItem)
        for field in ("channels", "checked_target_ids", "excluded_unchecked_targets",
                      "training_items", "review_selected", "card_selected"):
            self.assertIsInstance(getattr(plan, field), tuple)
        mapping["training_items"].clear()
        self.assertTrue(plan.training_items)

    def test_deadline_windows(self) -> None:
        for mode, days, plan_days, buffer_days in (
            ("hard", 6, 4, 2), ("hard", 1, 1, 0), ("soft", 6, 6, 3),
        ):
            with self.subTest(mode=mode, days=days):
                deadline = AS_OF + timedelta(days=days - 1)
                plan = self.plan(deadline=deadline, deadline_mode=mode)
                pacing = plan.deadline_pacing
                self.assertIsInstance(pacing, DeadlinePacing)
                self.assertEqual((pacing.deadline, pacing.mode), (deadline, mode))
                self.assertEqual(
                    (pacing.remaining_total_days, pacing.remaining_plan_days, pacing.buffer_days),
                    (days, plan_days, buffer_days),
                )

    def test_deadline_auto_budget_alignment_and_new_minutes_floor(self) -> None:
        metadata = {"r.repair": RequirementMeta(0, 5), "r.main": RequirementMeta(0, 16)}
        for days, recommended, minimum in ((1, 35, 35), (6, 10, 10)):
            with self.subTest(days=days):
                plan = build_day_plan(
                    self.graph, self.ladder, self.log, "current", as_of=AS_OF,
                    deadline=AS_OF + timedelta(days=days - 1), metadata=metadata,
                    review_items=(ChannelItem("due", "fixture", 2),),
                    card_items=(ChannelItem("card", "fixture", 1),),
                )
                pacing = plan.deadline_pacing
                expected_count = len(self.graph.targets[0].solutions[0].requires)
                self.assertEqual(pacing.remaining_requirement_count, expected_count)
                self.assertEqual(pacing.remaining_requirement_minutes, 15 + 16)
                self.assertEqual(pacing.recommended_daily_minutes, recommended + 3)
                self.assertEqual(pacing.min_daily_minutes, minimum + 3)
                self.assertEqual(plan.available_minutes, recommended + 3)
                self.assertEqual(pacing.budget_source, "deadline_auto")
                self.assertEqual((pacing.pace_status, pacing.gap_minutes), ("on_track", 0))

    def test_deadline_remaining_minutes_floor_only_applies_to_untested(self) -> None:
        self.log = _log(self.graph, _passes("r.repair")[0])
        metadata = {req.id: RequirementMeta(0, 5) for req in self.graph.requirements}
        for floor, requirement_minutes, budget in ((15, 5 + 15 + 15, 35), (None, 5 * 3, 15)):
            with self.subTest(min_new_minutes=floor):
                plan = build_day_plan(
                    self.graph, self.ladder, self.log, "current", as_of=AS_OF,
                    deadline=AS_OF, metadata=metadata, min_new_minutes=floor,
                    remediation_requirement_ids=("r.repair", "r.outside"),
                )
                candidate_ids = {edge.requirement
                                 for edge in self.graph.targets[0].solutions[0].requires}
                candidate_ids.add("r.outside")
                pacing = plan.deadline_pacing
                self.assertEqual(pacing.remaining_requirement_count, len(candidate_ids))
                self.assertEqual(pacing.remaining_requirement_minutes, requirement_minutes)
                self.assertEqual(plan.available_minutes, budget)

    def test_deadline_auto_budget_is_one_when_all_requirements_are_verified(self) -> None:
        candidate_ids = {edge.requirement
                         for edge in self.graph.targets[0].solutions[0].requires}
        self.log = _log(self.graph, *(replace(attempt, id=f"{identifier}-{attempt.id}")
                                     for identifier in sorted(candidate_ids)
                                     for attempt in _passes(identifier)))
        plan = build_day_plan(
            self.graph, self.ladder, self.log, "current", as_of=AS_OF, deadline=AS_OF,
        )
        pacing = plan.deadline_pacing
        self.assertEqual(plan.available_minutes, 1)
        self.assertEqual((pacing.remaining_requirement_count,
                          pacing.remaining_requirement_minutes), (0, 0))
        self.assertEqual((pacing.recommended_daily_minutes, pacing.min_daily_minutes), (0, 0))
        self.assertEqual(pacing.budget_source, "deadline_auto")
        self.assertEqual((pacing.pace_status, pacing.gap_minutes), ("on_track", 1))

    def test_deadline_explicit_budget_status_and_gap(self) -> None:
        metadata = {"r.repair": RequirementMeta(0, 20), "r.main": RequirementMeta(0, 25)}
        for budget, status, gap in (
            (23, "on_track", 5), (18, "on_track", 0), (13, "tight", -5),
            (12, "over_budget", -6),
        ):
            with self.subTest(budget=budget):
                plan = self.plan(
                    deadline=AS_OF + timedelta(days=5), available_minutes=budget,
                    metadata=metadata, review_items=(ChannelItem("due", "fixture", 2),),
                    card_items=(ChannelItem("card", "fixture", 1),),
                )
                pacing = plan.deadline_pacing
                self.assertEqual(plan.available_minutes, budget)
                self.assertEqual(pacing.budget_source, "explicit")
                self.assertEqual(pacing.remaining_requirement_minutes, 20 + 25)
                self.assertEqual((pacing.recommended_daily_minutes, pacing.min_daily_minutes),
                                 (18, 13))
                self.assertEqual((pacing.pace_status, pacing.gap_minutes), (status, gap))

    def test_pacing_start_deducts_skipped_days_and_supports_override(self) -> None:
        start = date(2026, 12, 15)
        deadline = date(2026, 12, 20)
        log_day1 = replace(
            self.log,
            attempts=(AttemptEvidence(
                "a1", "r.repair", start, "learner_attempt", "correct", False, "v1",
                "structurally_distinct", True, "t.checked",
            ),),
        )
        # Skip 12-16 -> on 12-17: 4 total days, 1 skipped -> buffer 2-1=1, plan 3
        p17 = build_day_plan(
            self.graph, self.ladder, log_day1, "current", as_of=date(2026, 12, 17),
            deadline=deadline, pacing_start=start,
        ).deadline_pacing
        self.assertEqual((p17.remaining_total_days, p17.remaining_plan_days, p17.buffer_days),
                         (4, 3, 1))
        # Skip 12-16 & 12-17 -> on 12-18: 3 total days, 2 skipped -> buffer 0, plan 3
        p18 = build_day_plan(
            self.graph, self.ladder, log_day1, "current", as_of=date(2026, 12, 18),
            deadline=deadline, pacing_start=start,
        ).deadline_pacing
        self.assertEqual((p18.remaining_total_days, p18.remaining_plan_days, p18.buffer_days),
                         (3, 3, 0))
        # Skip 3 days (12-16..12-18) -> on 12-19: buffer stays 0, plan_days == total_days == 2
        p19 = build_day_plan(
            self.graph, self.ladder, log_day1, "current", as_of=date(2026, 12, 19),
            deadline=deadline, pacing_start=start,
        ).deadline_pacing
        self.assertEqual((p19.remaining_total_days, p19.remaining_plan_days, p19.buffer_days),
                         (2, 2, 0))
        # Explicit override=0 and clamped override>=total_days
        p_zero = build_day_plan(
            self.graph, self.ladder, log_day1, "current", as_of=date(2026, 12, 17),
            deadline=deadline, buffer_days_override=0,
        ).deadline_pacing
        self.assertEqual((p_zero.remaining_plan_days, p_zero.buffer_days), (4, 0))
        p_clamp = build_day_plan(
            self.graph, self.ladder, log_day1, "current", as_of=date(2026, 12, 17),
            deadline=deadline, buffer_days_override=10,
        ).deadline_pacing
        self.assertEqual((p_clamp.remaining_plan_days, p_clamp.buffer_days), (1, 3))

    def test_invalid_deadline_and_missing_budget_have_field_paths(self) -> None:
        cases = (
            ({"deadline": AS_OF - timedelta(days=1)}, "deadline"),
            ({"deadline": datetime.combine(AS_OF, datetime.min.time())}, "deadline"),
            ({"deadline": AS_OF, "deadline_mode": "invalid"}, "deadline_mode"),
            ({"deadline_mode": "invalid"}, "deadline_mode"),
            ({"deadline": AS_OF, "pacing_start": AS_OF + timedelta(days=1)}, "pacing_start"),
            ({"deadline": AS_OF, "pacing_start": datetime.combine(AS_OF, datetime.min.time())},
             "pacing_start"),
            ({"deadline": AS_OF, "buffer_days_override": -1}, "buffer_days_override"),
            ({"deadline": AS_OF, "buffer_days_override": True}, "buffer_days_override"),
            ({}, "available_minutes"),
        )
        for kwargs, path in cases:
            with self.subTest(kwargs=kwargs), self.assertRaises(ContractError) as caught:
                build_day_plan(self.graph, self.ladder, self.log, "current", as_of=AS_OF,
                               **kwargs)
            self.assertEqual(caught.exception.path, path)

    def test_invalid_inputs_have_field_paths(self) -> None:
        cases = (
            ({"as_of": "2026-12-01"}, "as_of"),
            ({"as_of": datetime(2026, 12, 1)}, "as_of"),
            ({"available_minutes": True}, "available_minutes"),
            ({"available_minutes": 0}, "available_minutes"),
            ({"available_minutes": 1.5}, "available_minutes"),
            ({"min_new_minutes": 0}, "min_new_minutes"),
            ({"min_new_minutes": -1}, "min_new_minutes"),
            ({"min_new_minutes": True}, "min_new_minutes"),
            ({"min_new_minutes": False}, "min_new_minutes"),
            ({"min_new_minutes": 1.5}, "min_new_minutes"),
            ({"min_new_minutes": "15"}, "min_new_minutes"),
            ({"metadata": []}, "metadata"),
            ({"metadata": {"unknown": RequirementMeta()}}, "metadata.unknown"),
            ({"metadata": {"r.repair": {}}}, "metadata.r.repair"),
            ({"metadata": {"r.repair": RequirementMeta(0, True)}},
             "metadata.r.repair.estimated_minutes"),
            ({"metadata": {"r.repair": RequirementMeta(float("nan"))}},
             "metadata.r.repair.frequency"),
            ({"remediation_requirement_ids": "r.repair"}, "remediation_requirement_ids"),
            ({"remediation_requirement_ids": {"r.repair"}}, "remediation_requirement_ids"),
            ({"remediation_requirement_ids": ("unknown",)}, "remediation_requirement_ids[0]"),
            ({"remediation_requirement_ids": (" ",)}, "remediation_requirement_ids[0]"),
            ({"remediation_requirement_ids": (False,)}, "remediation_requirement_ids[0]"),
            ({"remediation_requirement_ids": ("r.repair", "r.repair")},
             "remediation_requirement_ids[1]"),
        )
        for kwargs, path in cases:
            with self.subTest(kwargs=kwargs), self.assertRaises(ContractError) as caught:
                self.plan(**kwargs)
            self.assertEqual(caught.exception.path, path)
        for field in ("review_items", "card_items"):
            bad_items = (
                ("text", field),
                ((object(),), f"{field}[0]"),
                ((ChannelItem(" ", "source", 1),), f"{field}[0].item_id"),
                ((ChannelItem("item", " ", 1),), f"{field}[0].source_module"),
                ((ChannelItem("item", "source", True),), f"{field}[0].estimated_minutes"),
                ((ChannelItem("item", "source", 0),), f"{field}[0].estimated_minutes"),
                ((ChannelItem("item", "source", 1), ChannelItem("item", "other", 1)),
                 f"{field}[1].item_id"),
            )
            for value, path in bad_items:
                with self.subTest(path=path), self.assertRaises(ContractError) as caught:
                    self.plan(**{field: value})
                self.assertEqual(caught.exception.path, path)

    def test_graph_ladder_log_and_stage_validation(self) -> None:
        cases = (
            ((None, self.ladder, self.log, "current"), "graph"),
            ((self.graph, None, self.log, "current"), "ladder"),
            ((self.graph, self.ladder, None, "current"), "log"),
            ((self.graph, replace(self.ladder, graph_revision=2), self.log, "current"),
             "graph_revision"),
            ((self.graph, self.ladder, replace(self.log, graph_revision=2), "current"),
             "graph_revision"),
        )
        for arguments, path in cases:
            with self.subTest(path=path), self.assertRaises(ContractError) as caught:
                build_day_plan(*arguments, as_of=AS_OF, available_minutes=35)
            self.assertEqual(caught.exception.path, path)
        for stage in ("unknown", " ", None, []):
            with self.subTest(stage=stage), self.assertRaises(ContractError) as caught:
                build_day_plan(self.graph, self.ladder, self.log, stage,
                               as_of=AS_OF, available_minutes=35)
            self.assertEqual(caught.exception.path, "current_stage_id")


def _write_yaml(path: Path, value: object) -> None:
    path.write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _cli_files(root: Path) -> list[str]:
    graph = _graph()
    _write_yaml(root / "tree.yaml", [{
        "knowledge_point_id": req.knowledge_point_id, "title": req.action,
        "status": "raw", "source_kind": "manual", "scope": "item",
        "sources": [{"path": "fixture.txt", "sha256": "0" * 64, "locator": {"line": 1}}],
    } for req in graph.requirements])
    _write_yaml(root / "graph.yaml", asdict(graph))
    _write_yaml(root / "ladder.yaml", asdict(_ladder(graph)))
    _write_yaml(root / "evidence.yaml", asdict(_log(graph)))
    _write_yaml(root / "meta.yaml", {
        "schema_version": 1, "kind": "training_metadata", "subject_id": graph.subject_id,
        "graph_id": graph.graph_id, "graph_revision": graph.revision,
        "requirements": {"r.repair": {"estimated_minutes": 20}},
    })
    workspace = root / WORKSPACE_FILENAME
    _write_yaml(workspace, {
        "schema_version": 2, "subjects": {graph.subject_id: {"name": "Synthetic",
                                                               "tree_grammar": "flat"}},
        "reference": {"knowledge_trees": {graph.subject_id: "tree.yaml"}, "exam_indexes": {},
                      "topic_weights": "weights.json", "vocabulary_db": "cards.sqlite",
                      "ledger": "ledger.yaml"},
        "materials": {"raw_root": "raw"},
        "state": {"review_queue": "queue", "plans": "plans"},
        "staging": "staging", "projection": "projection.sqlite",
    })
    return ["goal-daily", "plan", "--subject", graph.subject_id,
            "--graph", str(root / "graph.yaml"), "--ladder", str(root / "ladder.yaml"),
            "--evidence", str(root / "evidence.yaml"), "--workspace", str(workspace),
            "--current-stage", "current", "--as-of", AS_OF.isoformat(),
            "--available-minutes", "35", "--meta", str(root / "meta.yaml"),
            "--remediate", "r.repair"]


def _cli(arguments: list[str]) -> tuple[int, str, str]:
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(arguments)
    return code, out.getvalue(), err.getvalue()


class GoalDailyCliTests(unittest.TestCase):
    def test_deadline_without_available_minutes_in_json_and_text(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            args = _cli_files(Path(temporary))
            index = args.index("--available-minutes")
            del args[index:index + 2]
            deadline = AS_OF + timedelta(days=5)
            for mode, plan_days, buffer_days in (("hard", 4, 2), ("soft", 6, 3)):
                with self.subTest(mode=mode):
                    deadline_args = args + ["--deadline", deadline.isoformat(),
                                            "--deadline-mode", mode]
                    code, out, err = _cli(deadline_args + ["--json"])
                    self.assertEqual((code, err), (0, ""))
                    payload = json.loads(out)
                    pacing = payload["deadline_pacing"]
                    self.assertEqual(pacing["deadline"], deadline.isoformat())
                    self.assertEqual(pacing["mode"], mode)
                    self.assertEqual(pacing["remaining_plan_days"], plan_days)
                    self.assertEqual(pacing["buffer_days"], buffer_days)
                    self.assertEqual(pacing["budget_source"], "deadline_auto")
                    self.assertEqual(payload["available_minutes"],
                                     pacing["recommended_daily_minutes"])
                    self.assertEqual(pacing["pace_status"], "on_track")
                    code, out, err = _cli(deadline_args)
                    self.assertEqual((code, err), (0, ""))
                    for text in (
                        f"截止日 {deadline.isoformat()}（{mode}）",
                        f"推进 {plan_days} 天，缓冲 {buffer_days} 天",
                        f"建议 {pacing['recommended_daily_minutes']}",
                        f"底线 {pacing['min_daily_minutes']} 分钟", "进度 on_track",
                    ):
                        self.assertIn(text, out)

    def test_text_json_read_only_and_sources_read_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = _cli_files(root)
            before = {path.relative_to(root): path.read_bytes() for path in root.rglob("*")
                      if path.is_file()}
            read_paths = []
            original_open = Path.open

            def open_file(path, *args, **kwargs):
                read_paths.append(path.resolve())
                return original_open(path, *args, **kwargs)

            with patch.object(Path, "open", open_file):
                code, out, err = _cli(args + ["--json"])
            self.assertEqual((code, err), (0, ""))
            mapping = json.loads(out)
            self.assertEqual(mapping["as_of"], AS_OF.isoformat())
            self.assertEqual(mapping["excluded_unchecked_targets"], ["t.unchecked"])
            self.assertEqual(mapping["training_items"][0]["kind"], "remediation")
            for name in ("tree.yaml", "graph.yaml", "ladder.yaml", "evidence.yaml", "meta.yaml"):
                self.assertEqual(read_paths.count((root / name).resolve()), 1, name)
            code, out, err = _cli(args)
            self.assertEqual((code, err), (0, ""))
            for label in ("计划 ID", "总预算", "已分配", "未用", "排除的未核实目标",
                          "review", "remediation", "mainline", "cards", "延期", "训练项列表"):
                self.assertIn(label, out)
            after = {path.relative_to(root): path.read_bytes() for path in root.rglob("*")
                     if path.is_file()}
            self.assertEqual(before, after)
            self.assertEqual(sorted(before), sorted(path.relative_to(root)
                                                    for path in root.rglob("*")))

    def test_contract_usage_and_help_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            args = _cli_files(Path(temporary))
            for flag, value, path in (("--as-of", "invalid", "as_of"),
                                      ("--available-minutes", "0", "available_minutes"),
                                      ("--current-stage", "unknown", "current_stage_id"),
                                      ("--remediate", "unknown", "remediation_requirement_ids[0]")):
                changed = list(args)
                changed[changed.index(flag) + 1] = value
                code, out, err = _cli(changed)
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith(f"{path}: "), err)
            changed = list(args)
            changed[changed.index("--available-minutes") + 1] = "many"
            self.assertEqual(_cli(changed)[0], 3)
            missing = list(args)
            index = missing.index("--subject")
            del missing[index:index + 2]
            self.assertEqual(_cli(missing)[0], 3)
            self.assertEqual(_cli(args + ["--remediate", "r.repair"])[0], 2)
        self.assertEqual(_cli(["goal-daily", "plan"])[0], 3)
        for args in (["goal-daily", "--help"], ["goal-daily", "plan", "--help"]):
            code, out, err = _cli(args)
            self.assertEqual((code, err), (0, ""))
            self.assertIn("usage", out)


if __name__ == "__main__":
    unittest.main()
