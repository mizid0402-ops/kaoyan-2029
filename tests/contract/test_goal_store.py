"""Contract tests for goal_store (contracts/goal_store.md), using synthetic records only."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from ky.goal_daily import DayPlan
from ky.goal_store import (
    StageDecisionEvent, load_day_plan_mapping, load_subject_state,
    prepare_day_plan, prepare_stage_decision, resume_goal_unit,
)
from ky.learner_profile import load_step_evidence, record_step_attempts
from ky.models import ContractError
from ky.requirement_graph import Edge, Requirement, RequirementGraph, Solution, Target, TargetSource
from ky.stage_ladder import RepresentativeQuestion, StageDefinition, StageLadder, StageStep
from ky.step_evidence import AttemptEvidence
from ky.unit_landing import UnitKey


TODAY = date(2026, 12, 10)
SUBJECT = "synthetic"


def _graph() -> RequirementGraph:
    requirement = Requirement("r.one", "point.one", "solve", "given", "none", "show work", ())
    target = Target("t.one", TargetSource("synthetic-question", 1), "solve", "checked",
                    (Solution("s.one", (Edge("r.one", "needed"),)),))
    return RequirementGraph(1, "requirement_graph", SUBJECT, "graph", 1, (requirement,), (target,))


def _ladder(graph: RequirementGraph) -> StageLadder:
    question = RepresentativeQuestion("t.one", "s.one")
    stages = (
        StageDefinition("stage-a", "A", "foundational", None, None,
                        (StageStep("r.one", (question,)),)),
        StageDefinition("stage-b", "B", "inferred", "synthetic", "stage-a",
                        (StageStep("r.one", (question,)),)),
    )
    return StageLadder(1, "stage_ladder", graph.subject_id, graph.graph_id, graph.revision,
                       "ladder", 1, stages)


def _decision(graph, ladder, decision_id, when, kind, source, destination, remediation=()):
    recommended = None if kind == "init" else "advance"
    recommended_stage = None if kind == "init" else destination
    return StageDecisionEvent(
        1, "stage_decision", decision_id, graph.subject_id, graph.graph_id, graph.revision,
        ladder.ladder_id, ladder.revision, when, kind, source, destination,
        recommended_stage, recommended, remediation, f"Reason for {decision_id}",
    )


def _plan(subject=SUBJECT, as_of=TODAY, plan_id="synthetic-plan"):
    return DayPlan(plan_id, subject, as_of, "graph", 1, "ladder", 1, "stage-a", 20, 0, 20,
                   (), (), (), (), (), ())


def _attempt(identifier: str, when: date, *, target_context: bool = False) -> AttemptEvidence:
    return AttemptEvidence(identifier, "r.one", when, "learner_attempt", "correct", False,
                           f"variant-{identifier}", "structurally_distinct", target_context,
                           "t.one" if target_context else None)


class GoalStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.graph = _graph()
        self.ladder = _ladder(self.graph)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def land(self, unit: UnitKey):
        return resume_goal_unit(self.root, unit)

    def test_decision_chain_and_derived_state(self) -> None:
        init = _decision(self.graph, self.ladder, "init", TODAY, "init", None, "stage-a")
        remediate = _decision(self.graph, self.ladder, "repair", TODAY, "remediate", "stage-a",
                              "stage-a", ("r.one",))
        advance = _decision(self.graph, self.ladder, "advance", TODAY + timedelta(days=1),
                            "advance", "stage-a", "stage-b")
        veto = _decision(self.graph, self.ladder, "veto", TODAY + timedelta(days=2), "veto",
                         "stage-b", "stage-b")
        for event in (init, remediate):
            unit = prepare_stage_decision(self.root, event, graph=self.graph, ladder=self.ladder)
            self.land(unit)
        interim = load_subject_state(self.root, subject_id=SUBJECT, graph=self.graph,
                                     ladder=self.ladder)
        self.assertEqual(interim.current_stage_id, "stage-a")
        self.assertEqual(interim.active_remediation_ids, ("r.one",))
        for event in (advance, veto):
            unit = prepare_stage_decision(self.root, event, graph=self.graph, ladder=self.ladder)
            self.land(unit)
        interim = load_subject_state(self.root, subject_id=SUBJECT, graph=self.graph,
                                     ladder=self.ladder)
        self.assertEqual(interim.current_stage_id, "stage-b")
        self.assertEqual(interim.active_remediation_ids, ())
        self.assertEqual(tuple(item.decision_id for item in interim.decisions),
                         ("init", "repair", "advance", "veto"))

    def test_discontinuous_or_reused_different_decision_is_rejected(self) -> None:
        init = _decision(self.graph, self.ladder, "init", TODAY, "init", None, "stage-a")
        self.land(prepare_stage_decision(self.root, init, graph=self.graph, ladder=self.ladder))
        bad_chain = _decision(self.graph, self.ladder, "bad", TODAY, "hold", "stage-b", "stage-a")
        with self.assertRaises(ContractError):
            prepare_stage_decision(self.root, bad_chain, graph=self.graph, ladder=self.ladder)
        next_event = _decision(self.graph, self.ladder, "next", TODAY, "hold", "stage-a", "stage-a")
        unit = prepare_stage_decision(self.root, next_event, graph=self.graph, ladder=self.ladder)
        self.land(unit)
        different = replace(next_event, reason="different")
        with self.assertRaises(ContractError):
            prepare_stage_decision(self.root, different, graph=self.graph, ladder=self.ladder)
        earlier_id = _decision(self.graph, self.ladder, "aaa", TODAY, "hold", "stage-a", "stage-a")
        with self.assertRaises(ContractError):
            prepare_stage_decision(self.root, earlier_id, graph=self.graph, ladder=self.ladder)

    def test_day_plan_is_frozen_idempotently_and_conflicts_on_change(self) -> None:
        plan = _plan()
        unit = prepare_day_plan(self.root, plan)
        self.assertTrue(self.land(unit).done)
        self.assertTrue(self.land(prepare_day_plan(self.root, plan)).done)
        stored = load_day_plan_mapping(self.root, subject_id=SUBJECT, day=TODAY)
        self.assertEqual(stored["plan_id"], plan.plan_id)
        with self.assertRaises(ContractError):
            prepare_day_plan(self.root, replace(plan, plan_id="other-plan"))

    def test_unfinished_decision_blocks_next_until_resumed(self) -> None:
        first = _decision(self.graph, self.ladder, "a", TODAY, "init", None, "stage-a")
        second = _decision(self.graph, self.ladder, "b", TODAY, "hold", "stage-a", "stage-a")
        unit = prepare_stage_decision(self.root, first, graph=self.graph, ladder=self.ladder)
        competing_init = replace(first, decision_id="other-init")
        for event in (competing_init, second):
            with self.subTest(decision_kind=event.decision_kind):
                with self.assertRaises(ContractError) as caught:
                    prepare_stage_decision(self.root, event, graph=self.graph, ladder=self.ladder)
                self.assertEqual(caught.exception.path, "landing_root")
                self.assertIn("resume unfinished decision unit first", str(caught.exception))
                self.assertIn(unit.as_text(), str(caught.exception))
        repeated = prepare_stage_decision(self.root, first, graph=self.graph, ladder=self.ladder)
        self.assertEqual(repeated, unit)
        self.assertTrue(self.land(unit).done)
        next_unit = prepare_stage_decision(self.root, second, graph=self.graph, ladder=self.ladder)
        self.assertTrue(self.land(next_unit).done)
        state = load_subject_state(self.root, subject_id=SUBJECT, graph=self.graph,
                                   ladder=self.ladder)
        self.assertEqual(state.decisions, (first, second))

    def test_same_day_inserted_decision_requires_continuous_sorted_chain(self) -> None:
        init = _decision(self.graph, self.ladder, "a", TODAY, "init", None, "stage-a")
        last = _decision(self.graph, self.ladder, "z", TODAY, "hold", "stage-a", "stage-a")
        inserted = _decision(self.graph, self.ladder, "b", TODAY, "hold", "stage-a", "stage-a")
        for event in (init, last, inserted):
            unit = prepare_stage_decision(self.root, event, graph=self.graph, ladder=self.ladder)
            self.assertTrue(self.land(unit).done)
        state = load_subject_state(self.root, subject_id=SUBJECT, graph=self.graph,
                                   ladder=self.ladder)
        self.assertEqual(state.decisions, (init, inserted, last))
        self.assertEqual(state.current_stage_id, "stage-a")
        broken = _decision(self.graph, self.ladder, "c", TODAY, "advance", "stage-a", "stage-b")
        with self.assertRaises(ContractError) as caught:
            prepare_stage_decision(self.root, broken, graph=self.graph, ladder=self.ladder)
        self.assertEqual(caught.exception.path, "decisions[3].from_stage_id")

    def test_state_reads_profile_evidence_without_store_copy(self) -> None:
        init = _decision(self.graph, self.ladder, "init", TODAY, "init", None, "stage-a")
        self.land(prepare_stage_decision(
            self.root, init, graph=self.graph, ladder=self.ladder,
        ))
        profile_root = self.root / "profile"
        record_step_attempts(profile_root, graph=self.graph,
                             attempts=(_attempt("profile-attempt", TODAY),))

        state = load_subject_state(
            self.root, subject_id=SUBJECT, graph=self.graph, ladder=self.ladder,
            profile_root=profile_root,
        )
        self.assertEqual(state.evidence_log, load_step_evidence(profile_root, graph=self.graph))
        self.assertFalse((self.root / "subjects" / SUBJECT / "evidence.yaml").exists())
        default_state = load_subject_state(
            self.root, subject_id=SUBJECT, graph=self.graph, ladder=self.ladder,
        )
        self.assertEqual(default_state.evidence_log.attempts, ())
        record_step_attempts(self.root, graph=self.graph, attempts=(_attempt("default", TODAY),))
        default_state = load_subject_state(
            self.root, subject_id=SUBJECT, graph=self.graph, ladder=self.ladder,
        )
        self.assertEqual(default_state.evidence_log,
                         load_step_evidence(self.root, graph=self.graph))
        with self.assertRaises(ContractError) as caught:
            load_subject_state(self.root, subject_id=SUBJECT, graph=self.graph,
                               ladder=self.ladder, profile_root="bad")
        self.assertEqual(caught.exception.path, "profile_root")

    def test_invalid_ids_and_contract_fields_include_paths(self) -> None:
        for subject in ("..", "bad/name"):
            with self.assertRaises(ContractError) as caught:
                prepare_day_plan(self.root, _plan(subject=subject))
            self.assertTrue(caught.exception.path)
        invalid = replace(_decision(self.graph, self.ladder, "bad", TODAY, "init", None, "stage-a"),
                          schema_version=True)
        with self.assertRaises(ContractError) as caught:
            prepare_stage_decision(self.root, invalid, graph=self.graph, ladder=self.ladder)
        self.assertEqual(caught.exception.path, "event.schema_version")
        invalid_date = replace(
            _decision(self.graph, self.ladder, "date", TODAY, "init", None, "stage-a"),
            effective_on=datetime.combine(TODAY, datetime.min.time()),
        )
        with self.assertRaises(ContractError) as caught:
            prepare_stage_decision(self.root, invalid_date, graph=self.graph, ladder=self.ladder)
        self.assertEqual(caught.exception.path, "event.effective_on")
    def test_backdated_decision_rejected(self) -> None:
        self.land(prepare_stage_decision(
            self.root, _decision(self.graph, self.ladder, "d1", TODAY, "init", None, "stage-a"),
            graph=self.graph, ladder=self.ladder,
        ))
        self.land(prepare_stage_decision(
            self.root, _decision(self.graph, self.ladder, "d2", date(2026, 12, 12), "hold",
                                 "stage-a", "stage-a"),
            graph=self.graph, ladder=self.ladder,
        ))
        backdated = _decision(
            self.graph, self.ladder, "d3", date(2026, 12, 11), "remediate",
            "stage-a", "stage-a", ("r.one",),
        )
        with self.assertRaises(ContractError) as caught:
            prepare_stage_decision(self.root, backdated, graph=self.graph, ladder=self.ladder)
        self.assertEqual(caught.exception.path, "event.effective_on")


if __name__ == "__main__":
    unittest.main()
