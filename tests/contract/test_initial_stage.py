"""M37 self-report stage contract; see contracts/initial_stage.md."""

import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import yaml

from ky.daily_learning_content import (build_daily_input, daily_input_data,
                                      submit_daily_content)
from ky.initial_stage import (active_learning_stage, build_initial_stage_input,
                              load_initial_stage, submit_initial_stage)
from ky.learning_notes import append_note
from ky.models import ContractError
from ky.workspace import load_workspace
from tests.contract.test_daily_learning_content import (
    DAY, POINT, daily_workspace, staged_lesson,
)


class InitialStageContractTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        daily_workspace(self.root)
        registry = self.root / "kaoyan.workspace.yaml"
        document = yaml.safe_load(registry.read_text(encoding="utf-8"))
        document["state"].pop("diagnostics", None)
        document["state"]["learning_notes"] = "state/notes"
        document["state"]["initial_stage"] = "state/initial-stage"
        registry.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
        self.workspace = load_workspace(registry)
        self.note = append_note(self.workspace, "学习起点是0,", recorded_on=DAY)

    def tearDown(self):
        self.temporary.cleanup()

    def _proposal(self, package):
        minutes = package["context"]["available_minutes"]["lesson"]
        material = package["context"]["materials"][0]
        return {
            "schema_version": 1, "kind": "initial_stage_proposal",
            "input_id": package["input_id"], "plan_id": package["plan_id"],
            "note_id": package["note"]["note_id"], "source_kind": "self_report",
            "start": package["start"], "end_exclusive": package["end_exclusive"],
            "available_minutes": package["context"]["available_minutes"],
            "overall_route": "从已登记课程起点逐步学习，并依据反馈调整。",
            "phases": [{"index": 0, "start": package["start"],
                        "end_exclusive": package["end_exclusive"], "content": [{
                "subject_id": "lesson", "knowledge_point_ids": [POINT],
                "activity": "读一小段并用自己的话解释。", "quantity": 2,
                "unit": "learning_units", "estimated_minutes": max(1, minutes),
                "citations": [{"resource_id": material["resource_id"], "locator": {
                    "type": "quote", "quote": "合成教学资料用于测试模块。",
                }}],
            }]}],
        }

    def test_source_and_confirmed_stage_enable_daily_content_without_diagnostic(self):
        package = build_initial_stage_input(
            self.workspace, self.note["note_id"], start=DAY,
            end_exclusive=DAY + timedelta(days=1),
        )
        self.assertEqual(package["note"]["note_id"], self.note["note_id"])
        self.assertIn("合成教学资料用于测试模块。", package["context"]["materials"][0]["excerpt"])
        proposal = self._proposal(package)
        target = self.workspace.staging / "initial_stage" / f"proposal--{package['input_id']}.json"
        target.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ContractError):
            submit_initial_stage(self.workspace, target, confirmed=False)
        saved = submit_initial_stage(self.workspace, target, confirmed=True)
        self.assertEqual(saved["source_kind"], "self_report")
        self.assertIsNone(saved.get("session_id"))
        active = active_learning_stage(self.workspace, as_of=DAY)
        self.assertEqual(active["source_kind"], "self_report")
        daily_package = build_daily_input(self.workspace, DAY)
        self.assertEqual(daily_package["context"]["stage_items"][0][
            "remaining_quantity"], 2)
        task_path, _task = staged_lesson(self.workspace, daily_package)
        submit_daily_content(self.workspace, task_path)
        self.assertEqual(daily_input_data(self.workspace, DAY)["stage_items"][0][
            "remaining_quantity"], 1)
        self.assertIsNone(daily_input_data(self.workspace, DAY)["learning_context"][
            "diagnostics"])
        self.assertEqual(load_initial_stage(self.workspace, as_of=DAY)["revision"], 1)

    def test_retry_repairs_active_index_after_published_revision(self):
        package = build_initial_stage_input(
            self.workspace, self.note["note_id"], start=DAY,
            end_exclusive=DAY + timedelta(days=1),
        )
        target = self.workspace.staging / "initial_stage" / f"proposal--{package['input_id']}.json"
        target.write_text(json.dumps(self._proposal(package), ensure_ascii=False), encoding="utf-8")
        with patch("ky.initial_stage.storage.replace_bytes", side_effect=OSError("disk full")):
            with self.assertRaises(ContractError):
                submit_initial_stage(self.workspace, target, confirmed=True)
        second = submit_initial_stage(self.workspace, target, confirmed=True)
        self.assertEqual(second["revision"], 1)
        self.assertIsNotNone(load_initial_stage(self.workspace, as_of=DAY))

    def test_new_input_reuses_plan_and_latest_confirmation_beats_old_revision(self):
        first_input = build_initial_stage_input(
            self.workspace, self.note["note_id"], start=DAY,
            end_exclusive=DAY + timedelta(days=1),
        )
        first_path = self._write_proposal(first_input, self._proposal(first_input))
        first = submit_initial_stage(self.workspace, first_path, confirmed=True)
        revised_input = build_initial_stage_input(
            self.workspace, self.note["note_id"], start=DAY,
            end_exclusive=DAY + timedelta(days=1),
        )
        self.assertEqual(revised_input["plan_id"], first["plan_id"])
        revised_proposal = self._proposal(revised_input)
        revised_proposal["overall_route"] = "按可读取来源继续，之后依据反馈调整。"
        revised_path = self._write_proposal(revised_input, revised_proposal)
        revised = submit_initial_stage(self.workspace, revised_path, confirmed=True)
        self.assertEqual(revised["revision"], 2)
        second_note = append_note(self.workspace, "另一条课程起点自述", recorded_on=DAY)
        second_input = build_initial_stage_input(
            self.workspace, second_note["note_id"], start=DAY,
            end_exclusive=DAY + timedelta(days=1),
        )
        second_path = self._write_proposal(second_input, self._proposal(second_input))
        second = submit_initial_stage(self.workspace, second_path, confirmed=True)
        self.assertEqual(second["revision"], 1)
        self.assertNotEqual(second["plan_id"], revised["plan_id"])
        self.assertEqual(load_initial_stage(self.workspace, as_of=DAY)["note_id"],
                         second_note["note_id"])

    def _write_proposal(self, package, proposal):
        path = self.workspace.staging / "initial_stage" / f"proposal--{package['input_id']}.json"
        path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
        return path

    def test_m35_stage_remains_higher_priority(self):
        diagnostic_root = self.root / "diagnostic"
        diagnostic_root.mkdir()
        workspace = daily_workspace(diagnostic_root)
        stage = active_learning_stage(workspace, as_of=DAY)
        self.assertEqual(stage["source_kind"], "diagnostic")
        self.assertEqual(stage["session_id"], "dgn-synthetic")
        self.assertEqual(stage["stage_key"], "dgn-synthetic/1/0/2026-10-12")

    def test_bad_budget_knowledge_point_and_material_are_rejected(self):
        package = build_initial_stage_input(
            self.workspace, self.note["note_id"], start=DAY,
            end_exclusive=DAY + timedelta(days=1),
        )
        proposal = self._proposal(package)
        mutations = (
            lambda item: item.update(estimated_minutes=item["estimated_minutes"] + 1),
            lambda item: item.update(knowledge_point_ids=["missing.point"]),
            lambda item: item["citations"][0].update(resource_id="missing-source"),
        )
        for mutate in mutations:
            candidate = json.loads(json.dumps(proposal))
            mutate(candidate["phases"][0]["content"][0])
            with self.assertRaises(ContractError):
                submit_initial_stage(
                    self.workspace, self._write_proposal(package, candidate), confirmed=True,
                )

    def test_changed_source_makes_input_stale(self):
        package = build_initial_stage_input(
            self.workspace, self.note["note_id"], start=DAY,
            end_exclusive=DAY + timedelta(days=1),
        )
        proposal = self._proposal(package)
        self._write_proposal(package, proposal)
        (self.root / "lesson.md").write_text(
            "合成教学资料用于测试模块。变化", encoding="utf-8",
        )
        with self.assertRaises(ContractError):
            submit_initial_stage(
                self.workspace,
                self.workspace.staging / "initial_stage" /
                f"proposal--{package['input_id']}.json",
                confirmed=True,
            )

    def test_unknown_note_and_bad_window_are_contract_errors(self):
        with self.assertRaises(ContractError):
            build_initial_stage_input(self.workspace, "missing", start=DAY,
                                      end_exclusive=DAY + timedelta(days=1))
        with self.assertRaises(ContractError):
            build_initial_stage_input(self.workspace, self.note["note_id"], start=DAY,
                                      end_exclusive=DAY)


if __name__ == "__main__":
    unittest.main()
