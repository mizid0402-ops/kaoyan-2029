from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import yaml

from ky.diagnostics import (
    DEFAULT_INITIAL_QUESTION_COUNT,
    DEFAULT_MONTHLY_QUESTION_COUNT,
    active_stage_plan,
    build_diagnostic_input,
    create_session,
    diagnostic_context,
    record_answers,
    submit_paper,
    submit_result,
    submit_stage_plan,
)
from ky.diagnostics.result import _validate_findings
from ky.diagnostics.common import get_session
from ky.diagnostics.input import diagnostic_input_data
from ky.diagnostics.stage_plan import _response
from ky.learning_context import planning_learning_context
from ky.models import ContractError
from ky.workspace import load_workspace
from tests.contract.test_question_bank_port import PARENT, POINT, _workspace


BASELINE_COMMIT = "f15d6973235996f1ba964d461a043c926c708e17"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _baseline_input():
    revision = f"{BASELINE_COMMIT}:ky/diagnostics/input.py"
    with tempfile.TemporaryFile() as output:
        subprocess.run(["git", "show", revision], cwd=REPO_ROOT, stdout=output, check=True)
        output.seek(0)
        source = output.read()
    if b"subject_question_sources" in source or b"def diagnostic_input_data(" not in source:
        raise AssertionError(f"{revision} is not the pre-question-source M35 input module")
    module = ModuleType("diagnostic_input_baseline")
    module.__file__ = revision
    exec(compile(source, revision, "exec"), vars(module))
    return module


class DiagnosticsPortTests(unittest.TestCase):
    def _registered_workspace(self, root: Path):
        registry = _workspace(root, register_bank=False)
        value = yaml.safe_load(registry.read_text(encoding="utf-8"))
        value["state"]["diagnostics"] = "state/diagnostics"
        registry.write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False),
                            encoding="utf-8")
        return registry, load_workspace(registry)

    def _question_source_workspace(self, root: Path, question_source: str, *,
                                   other_active: bool):
        """math1 gets ``question_source``; one other subject stays active when asked."""
        registry, workspace = self._registered_workspace(root)
        profiles = yaml.safe_load(registry.read_text(encoding="utf-8"))
        profiles["subjects"]["math1"]["question_source"] = question_source
        registry.write_text(yaml.safe_dump(profiles, allow_unicode=True), encoding="utf-8")
        config_path = workspace.require("settings.exam_config")
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        other = next(item["subject_id"] for item in config["subjects"]
                     if item["subject_id"] != "math1")
        active = {"math1", other} if other_active else {"math1"}
        for subject in config["subjects"]:
            subject["active"] = subject["subject_id"] in active
            subject["weight"] = 1.0 / len(active) if subject["active"] else 0.0
            if not subject["active"]:
                subject["min_daily_minutes"] = 0
        config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
        return load_workspace(registry), other

    def _session_arguments(self) -> dict:
        today = date.today()
        return dict(
            kind="initial", exam_task="synthetic", target_date=today + timedelta(days=400),
            phase_start=today, phase_end=today + timedelta(days=31), available_minutes=100,
            self_study_text="", created_on=today,
        )

    def test_diagnostic_selection_rejects_textbook_only_choice_and_empty_default(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            workspace, _ = self._question_source_workspace(
                Path(temporary), "textbook_only", other_active=False,
            )
            with self.assertRaises(ContractError) as explicit:
                create_session(workspace, subjects=["math1"], **self._session_arguments())
            self.assertEqual(explicit.exception.path, "subjects.math1")
            with self.assertRaises(ContractError) as empty:
                create_session(workspace, **self._session_arguments())
            self.assertEqual(empty.exception.path, "subjects")

    def test_diagnostic_default_selection_excludes_textbook_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            workspace, other = self._question_source_workspace(
                Path(temporary), "textbook_only", other_active=True,
            )
            session = create_session(workspace, **self._session_arguments())
            self.assertEqual(session.subjects, (other,))

    def test_session_defaults_use_active_exam_subjects_and_total_question_count(self) -> None:
        self.assertEqual(DEFAULT_INITIAL_QUESTION_COUNT, 20)
        self.assertEqual(DEFAULT_MONTHLY_QUESTION_COUNT, 10)
        with tempfile.TemporaryDirectory() as temporary:
            registry, workspace = self._registered_workspace(Path(temporary))
            today = date.today()
            target = today + timedelta(days=400)
            session = create_session(
                workspace, kind="initial", exam_task="考研", target_date=target,
                phase_start=today, phase_end=today + timedelta(days=31), available_minutes=3000,
                self_study_text="刚开始复习", created_on=today,
            )
            self.assertEqual(session.question_count, 20)
            self.assertNotIn("politics", session.subjects)
            self.assertEqual(len(session.subjects), len(set(session.subjects)))
            monthly = create_session(
                workspace, kind="monthly", exam_task="考研", target_date=target,
                phase_start=today, phase_end=today + timedelta(days=31), available_minutes=1000,
                self_study_text="", created_on=today,
            )
            self.assertEqual(monthly.question_count, 10)
            with self.assertRaises(ContractError):
                create_session(
                    workspace, kind="monthly", exam_task="考研", target_date=target,
                    phase_start=today, phase_end=today + timedelta(days=31), available_minutes=1000,
                    self_study_text="", created_on=today, subjects=["politics"],
                )

    def test_invalid_subject_sequence_fails_as_contract_error_before_storage(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            _, workspace = self._registered_workspace(Path(temporary))
            today = date.today()
            target = today + timedelta(days=400)
            with self.assertRaises(ContractError):
                create_session(
                    workspace, kind="initial", exam_task="task", target_date=target,
                    phase_start=today, phase_end=today + timedelta(days=31), available_minutes=100,
                    self_study_text="", created_on=today, subjects=[["bad"]],
                )

    def test_findings_need_graded_evidence_for_positive_or_negative_inference(self) -> None:
        questions = {
            "q1": {"knowledge_point_ids": ["math1.point"]},
            "q2": {"knowledge_point_ids": ["math1.point"]},
        }
        finding = {
            "knowledge_point_id": "math1.point", "assessment": "needs_foundation",
            "evidence_question_ids": ["q2"], "rationale": "依据答题过程。",
        }
        with self.assertRaises(ContractError):
            _validate_findings([finding], questions, {"q1": "excluded", "q2": "unanswered"})
        valid = {**finding, "assessment": "insufficient_evidence"}
        self.assertEqual(
            _validate_findings([valid], questions, {"q1": "excluded", "q2": "unanswered"}),
            [valid],
        )

    def test_empty_self_study_can_have_null_diagnostic_response(self) -> None:
        self.assertIsNone(_response(None, {"session_id": "dgn-test", "self_study_text": " \n"}))

    def test_active_plan_is_returned_only_when_a_confirmed_phase_covers_day(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, workspace = self._registered_workspace(root)
            today = date.today()
            start = today.isoformat()
            end = (today + timedelta(days=21)).isoformat()
            diagnostics = workspace.write_target("state.diagnostics")
            plans = diagnostics / "stage_plans"
            plans.mkdir(parents=True)
            plan_path = plans / "stage-plan--r1.yaml"
            plan_path.write_text(yaml.safe_dump({
                "schema_version": 1, "kind": "diagnostic_stage_plan", "session_id": "dgn-demo",
                "stage_plan_revision": 1, "phases": [{"index": 0, "start": start,
                "end_exclusive": end, "content": [], "review_minutes": {}}],
            }), encoding="utf-8")
            (diagnostics / "active_stage_plans.yaml").write_text(yaml.safe_dump({
                "schema_version": 1, "history": [{"revision": 1,
                "path": plan_path.relative_to(diagnostics).as_posix(),
                "effective_from": start, "session_id": "dgn-demo"}],
            }), encoding="utf-8")
            self.assertEqual(active_stage_plan(workspace, as_of=today)["current_phase"]["index"], 0)
            self.assertIsNone(active_stage_plan(workspace, as_of=end))

    def test_source_grounded_diagnostic_and_confirmed_plan_use_staging_ports(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            today = date.today()
            phase_end = today + timedelta(days=31)
            workspace, session, staging, input_path, digest = self._prepared_session(
                Path(temporary), today,
            )
            self._submit_paper(workspace, session, staging, today, digest)
            self._submit_result_versions(workspace, session, staging, today)
            confirmed = self._submit_plan(workspace, session, staging, today, phase_end)
            self.assertEqual(confirmed["phases"][0]["content"][0]["quantity"], 2)
            self.assertEqual(active_stage_plan(workspace, as_of=today)["current_phase"]["index"], 0)
            context = diagnostic_context(workspace, as_of=today)
            self.assertEqual(context["self_study_text"], "我自学到一半，积分很弱")
            self.assertEqual(context["diagnostic_response"]["decision"], "adjust")
            planning = planning_learning_context(workspace, today)
            self.assertEqual(
                planning["diagnostics"]["active_stage_plan"]["current_phase"][
                    "content"][0]["quantity"],
                2,
            )
            self.assertTrue(input_path.is_file())

    def _prepared_session(self, root: Path, today: date,
                          question_source: str = "full_exam"):
        entry = {"question_id": "synthetic-exam-q1", "subject_id": "math1",
                 "exam_year": 2025, "number": 1, "knowledge_point_weights": {PARENT: 1.0},
                 "locator": {"page": 1}, "question_type": "short_answer", "marks": 5,
                 "answer": "source answer", "answer_kind": "text"}
        registry = _workspace(root, entries=[entry], register_bank=False)
        document = yaml.safe_load(registry.read_text(encoding="utf-8"))
        document["subjects"]["math1"]["question_source"] = question_source
        document["state"]["diagnostics"] = "state/diagnostics"
        registry.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
        workspace = load_workspace(registry)
        session = create_session(
            workspace, kind="initial", exam_task="synthetic",
            target_date=today + timedelta(days=400),
            phase_start=today, phase_end=today + timedelta(days=31), available_minutes=1000,
            self_study_text="我自学到一半，积分很弱", created_on=today,
            subjects=["math1"], question_count=2,
        )
        input_path, digest = build_diagnostic_input(workspace, session.session_id, as_of=today)
        package = json.loads(input_path.read_text(encoding="utf-8"))
        self.assertIn("math1", package["subject_features"])
        if question_source != "full_exam":
            self.assertEqual(package["subject_question_sources"], {"math1": question_source})
        staging = workspace.write_target("staging") / "diagnostics" / session.session_id
        staging.mkdir(parents=True)
        return workspace, session, staging, input_path, digest

    def test_partial_recall_source_is_in_diagnostic_input(self) -> None:
        today = date.today()
        with tempfile.TemporaryDirectory() as temporary:
            _, _, _, input_path, _ = self._prepared_session(
                Path(temporary), today, question_source="partial_recall",
            )
            package = json.loads(input_path.read_text(encoding="utf-8"))
        self.assertEqual(package["subject_question_sources"], {"math1": "partial_recall"})

    def test_full_exam_input_omits_question_source_metadata(self) -> None:
        today = date.today()
        with tempfile.TemporaryDirectory() as temporary:
            _, _, _, input_path, _ = self._prepared_session(Path(temporary), today)
            package = json.loads(input_path.read_text(encoding="utf-8"))
        self.assertNotIn("subject_question_sources", package)

    def test_full_exam_input_matches_fixed_baseline_package_and_hash(self) -> None:
        today = date.today()
        baseline = _baseline_input()
        with tempfile.TemporaryDirectory() as temporary:
            workspace, session, _, _, _ = self._prepared_session(Path(temporary), today)
            session_data = get_session(workspace, session.session_id)[1]
            current = diagnostic_input_data(workspace, session_data, today)
            previous = baseline.diagnostic_input_data(workspace, session_data, today)
        self.assertEqual(current[0], previous[0])
        self.assertEqual(current[1], previous[1])

    def _submit_paper(self, workspace, session, staging: Path, today: date,
                      digest: str) -> None:
        questions = [self._paper_question(f"diagnostic-q{i}") for i in (1, 2)]
        paper = {"schema_version": 1, "kind": "diagnostic_paper",
                 "session_id": session.session_id, "input_hash": digest,
                 "questions": questions[:1]}
        path = staging / "paper.yaml"
        path.write_text(yaml.safe_dump(paper, allow_unicode=True), encoding="utf-8")
        with self.assertRaises(ContractError):
            submit_paper(workspace, session.session_id, path)
        paper["questions"] = questions
        paper["questions"][0]["source_question_id"] = "unknown-source"
        path.write_text(yaml.safe_dump(paper, allow_unicode=True), encoding="utf-8")
        with self.assertRaises(ContractError):
            submit_paper(workspace, session.session_id, path)
        paper["questions"][0]["source_question_id"] = "synthetic-exam-q1"
        path.write_text(yaml.safe_dump(paper, allow_unicode=True), encoding="utf-8")
        submit_paper(workspace, session.session_id, path)
        record_answers(workspace, session.session_id, {"diagnostic-q1": "  原文答案\n"},
                       recorded_on=today)
        stored_answers = yaml.safe_load(
            (workspace.write_target("state.diagnostics") / session.session_id
             / "answers.yaml").read_text(encoding="utf-8"),
        )
        self.assertEqual(stored_answers["answers"]["diagnostic-q1"], "  原文答案\n")

    def _paper_question(self, question_id: str) -> dict:
        return {"question_id": question_id, "subject_id": "math1",
                "knowledge_point_ids": [POINT], "source_question_id": "synthetic-exam-q1",
                "source_location": {"exam_year": 2025, "page": 1, "locator": {"page": 1}},
                "stem": "改编题干", "answer": "答案", "explanation": "依据原题改编",
                "rubric": "关键步骤正确", "difficulty": "basic"}

    def _result_value(self, session, today: date, revision: int) -> dict:
        return {"schema_version": 1, "kind": "diagnostic_result",
                "session_id": session.session_id, "result_revision": revision,
                "paper_ref": f"{session.session_id}/paper.yaml", "graded_on": today.isoformat(),
                "items": [{"question_id": "diagnostic-q1", "status": "graded", "score": 4,
                           "max_score": 5, "rationale": "步骤基本完整"},
                          {"question_id": "diagnostic-q2", "status": "excluded", "score": None,
                           "max_score": None, "excluded_reason": "题干缺少条件",
                           "exclusion_evidence": "原来源无法确认条件"}],
                "knowledge_findings": [{"knowledge_point_id": POINT,
                    "assessment": "demonstrated", "evidence_question_ids": ["diagnostic-q1"],
                    "rationale": "评分题显示关键步骤正确"}]}

    def _submit_result_versions(self, workspace, session, staging: Path, today: date) -> None:
        path = staging / "result.yaml"
        value = self._result_value(session, today, 1)
        value["knowledge_findings"][0]["assessment"] = "needs_foundation"
        value["knowledge_findings"][0]["evidence_question_ids"] = ["diagnostic-q2"]
        path.write_text(yaml.safe_dump(value, allow_unicode=True), encoding="utf-8")
        with self.assertRaises(ContractError):
            submit_result(workspace, session.session_id, path, revision=1)
        value = self._result_value(session, today, 1)
        path.write_text(yaml.safe_dump(value, allow_unicode=True), encoding="utf-8")
        submit_result(workspace, session.session_id, path, revision=1)
        submit_result(workspace, session.session_id, path, revision=1)
        value = self._result_value(session, today, 2)
        value["items"][0]["rationale"] = "复核后修正评分"
        path.write_text(yaml.safe_dump(value, allow_unicode=True), encoding="utf-8")
        submit_result(workspace, session.session_id, path, revision=2)
        root = workspace.write_target("state.diagnostics")
        self.assertTrue((root / session.session_id / "results" / "result--r1.yaml").is_file())
        self.assertTrue((root / session.session_id / "results" / "result--r2.yaml").is_file())

    def _submit_plan(self, workspace, session, staging: Path, today: date,
                     phase_end: date) -> dict:
        path = staging / "plan.yaml"
        value = {"schema_version": 1, "kind": "diagnostic_stage_plan",
                 "session_id": session.session_id, "result_revision": 2,
                 "effective_from": today.isoformat(),
                 "next_diagnostic_on": (today + timedelta(days=30)).isoformat(),
                 "available_minutes": 1000,
                 "diagnostic_response": {"session_id": session.session_id, "decision": "adjust",
                     "reason": "安排积分专项练习", "evidence_quote": "积分很弱"},
                 "overall_route": "先补概念，再做变式练习",
                 "phases": [{"index": 0, "start": today.isoformat(),
                     "end_exclusive": phase_end.isoformat(), "content": [{
                         "subject_id": "math1", "knowledge_point_ids": [POINT],
                         "activity": "复习积分基础并完成练习", "quantity": 2,
                         "unit": "sets", "estimated_minutes": 100,
                     }], "review_minutes": {"math1": 5}}]}
        value["phases"][0]["content"][0]["unit"] = "new_words"
        path.write_text(yaml.safe_dump(value, allow_unicode=True), encoding="utf-8")
        with self.assertRaises(ContractError):
            submit_stage_plan(workspace, session.session_id, path, confirmed=True)
        value["phases"][0]["content"][0]["unit"] = "sets"
        value["phases"][0]["content"][0]["estimated_minutes"] = 900
        path.write_text(yaml.safe_dump(value, allow_unicode=True), encoding="utf-8")
        with self.assertRaises(ContractError):
            submit_stage_plan(workspace, session.session_id, path, confirmed=True)
        value["phases"][0]["content"][0]["estimated_minutes"] = 100
        path.write_text(yaml.safe_dump(value, allow_unicode=True), encoding="utf-8")
        with patch("ky.diagnostics.storage.replace_bytes", side_effect=OSError("disk")):
            with self.assertRaises(ContractError):
                submit_stage_plan(workspace, session.session_id, path, confirmed=True)
        result = submit_stage_plan(workspace, session.session_id, path, confirmed=True)
        self.assertTrue(result["path"].endswith("stage-plan--r1.yaml"))
        return result


if __name__ == "__main__":
    unittest.main()
