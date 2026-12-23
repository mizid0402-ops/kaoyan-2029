"""M19/M31/M36 integration checks for M34/M35 public learning context ports."""

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import yaml

from ky.daily_learning_content import load_learning_view
from ky.models import ContractError
from ky.planner.learning import validate_diagnostic_response, validate_learning_response
from ky.planner.port import (
    apply_staged_proposal, create_planner_input, planner_input_data, route_planner_input_data,
)
from ky.question_bank import adapted_question_input_data
from ky.plan_store.day import DayPlanStore
from ky.storage.review_shards import ReviewShardStore
from ky.workspace import load_workspace
from tests.contract.test_question_bank_port import POINT, _workspace

DAY = date(2026, 10, 11)


class LearningWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.registry = _workspace(self.root)
        raw = yaml.safe_load(self.registry.read_text(encoding="utf-8"))
        raw["state"]["learning_notes"] = "state/notes"
        raw["state"]["diagnostics"] = "state/diagnostics"
        self.registry.write_text(yaml.safe_dump(raw), encoding="utf-8")
        config_path = self.root / "config.yaml"
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        config["subjects"] = [row for row in config["subjects"]
                              if row["subject_id"] in raw["subjects"]]
        for subject in config["subjects"]:
            subject["weight"] = 1 / len(config["subjects"])
        config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
        self.workspace = load_workspace(self.registry)
        ReviewShardStore(self.workspace.review_queue).write([])

    def _note(self):
        from ky.learning_notes import append_note

        return append_note(self.workspace, "换元的时候上下限老写错，今天有点累。", recorded_on=DAY)

    def test_notes_reach_day_route_questions_and_today_without_mastery_writes(self):
        note = self._note()
        day, _ = planner_input_data(DAY, config_path=None, workspace=self.workspace)
        route, _ = route_planner_input_data(DAY, config_path=None, workspace=self.workspace)
        questions, _ = adapted_question_input_data(self.workspace, POINT)
        today = load_learning_view(self.workspace, DAY)
        for package in (day, route, questions, today):
            with self.subTest(kind=package.get("kind", "today")):
                self.assertEqual(
                    package["learning_context"]["notes"][0]["original_text"], note["original_text"],
                )
        self.assertEqual(ReviewShardStore(self.workspace.review_queue).read_state_sources().items, ())
        self.assertIsNone(day["learning_context"]["diagnostics"])

    def test_day_submission_handles_notes_and_rejects_changed_input(self):
        note = self._note()
        _, digest = create_planner_input(DAY, workspace_path=self.registry)
        package, _ = planner_input_data(DAY, config_path=None, workspace=self.workspace)
        plan = {
            "schema_version": 1, "day": DAY.isoformat(), "available_minutes": 0,
            "knowledge_minutes": 0, "vocab_minutes": 0, "vocab_new_items": 0,
            "phrase_minutes": 0, "backlog_minutes": 0,
            "subject_minutes": {row["subject_id"]: 0 for row in package["config"]["subjects"]},
            "notes": "",
        }
        proposal = {
            "schema_version": 1, "kind": "day_plan_proposal", "actor": "ai:test",
            "input_hash": digest, "plan": plan,
        }
        target = self.workspace.staging / "day_plans" / "example.yaml"
        target.parent.mkdir(parents=True)
        target.write_text(yaml.safe_dump(proposal), encoding="utf-8")
        store = DayPlanStore(self.workspace.plans, subject_weights={
            row["subject_id"]: row["weight"] for row in package["config"]["subjects"]
        })
        with self.assertRaises(ContractError):
            apply_staged_proposal(target, store=store, workspace_path=self.registry)
        proposal["learning_response"] = [{
            "note_id": note["note_id"], "decision": "adjust",
            "reason": "针对上下限补练并减少新学数量", "evidence_quote": "上下限老写错",
        }]
        target.write_text(yaml.safe_dump(proposal), encoding="utf-8")
        apply_staged_proposal(target, store=store, workspace_path=self.registry)
        self._note()
        with self.assertRaisesRegex(ContractError, "输入已变化"):
            apply_staged_proposal(target, store=store, workspace_path=self.registry)

    def test_responses_keep_separate_self_study_evidence(self):
        note = self._note()
        context = {"notes": [note], "diagnostics": {
            "session_id": "diagnostic-example", "self_study_text": "我自学完了这一章，计算题还不熟。",
        }}
        with self.assertRaises(ContractError):
            validate_learning_response([], context)
        with self.assertRaises(ContractError):
            validate_diagnostic_response(None, context)
        response = {
            "session_id": "diagnostic-example", "decision": "adjust",
            "reason": "先诊断计算而不是重学整个章节", "evidence_quote": "计算题还不熟",
        }
        validate_diagnostic_response(response, context)
        response["evidence_quote"] = "我已经全部掌握"
        with self.assertRaises(ContractError):
            validate_diagnostic_response(response, context)

    def test_pacing_and_today_expose_confirmed_stage_units(self):
        from ky.learning_context import planning_learning_context
        from ky.models import load_config
        from ky.pacing.input import pacing_input_from_snapshot
        from ky.pacing.port import load_settings
        from tests.contract.test_pacing_port import settings_doc

        self._note()
        diagnostic = {"session_id": "synthetic", "self_study_text": "刚开始背词",
                      "active_stage_plan": {"tasks": [{"quantity": 20, "unit": "new_words"}]}}
        with patch("ky.diagnostics.diagnostic_context", return_value=diagnostic):
            context = planning_learning_context(self.workspace, DAY)
            today = load_learning_view(self.workspace, DAY)
            end, as_of = date(2026, 10, 15), date(2026, 10, 16)
            with patch("ky.pacing.input.read_report", return_value={
                "cycle": {"end": end.isoformat()},
            }):
                pacing, _ = pacing_input_from_snapshot(
                    end, as_of, workspace=self.workspace, settings=load_settings(settings_doc()),
                    config=load_config(self.root / "config.yaml"), availability=None,
                    timetable=None, route=None,
                )
        self.assertEqual(context["diagnostics"]["active_stage_plan"]["tasks"][0]["unit"],
                         "new_words")
        self.assertEqual(today["learning_context"]["diagnostics"], diagnostic)
        self.assertEqual(pacing["learning_context"]["diagnostics"], diagnostic)


if __name__ == "__main__":
    unittest.main()
