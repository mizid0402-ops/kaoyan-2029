"""M36 one-day preview acceptance; see contracts/daily_learning_content.md."""

import json
import tempfile
import unittest
from pathlib import Path

from ky.daily_learning_content import (
    build_daily_preview_input, load_daily_content, load_daily_preview,
    load_learning_view, save_daily_preview,
)
from ky.models import ContractError
from ky.workspace import load_workspace
from tests.contract.test_daily_learning_content import (
    BODY, DAY, POINT, daily_workspace,
)


def remove_confirmed_stage(workspace):
    path = workspace.diagnostics / "active_stage_plans.yaml"
    path.unlink()
    return load_workspace(workspace.source)


def stage_preview(workspace, package, *, title="试学基础概念"):
    proposal = {
        "schema_version": 1,
        "kind": "daily_learning_preview_proposal",
        "input_id": package["input_id"],
        "date": package["date"],
        "tasks": [{
            "title": title,
            "subject_id": "lesson",
            "knowledge_point_ids": [POINT],
            "minutes": 20,
            "body": BODY,
            "citations": [{
                "resource_id": "lesson-notes",
                "locator": {"type": "quote", "quote": "合成教学资料用于测试模块。"},
            }],
        }],
    }
    path = workspace.staging / "daily_learning_content" / "preview-proposal.json"
    path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
    return path


class DailyPreviewTests(unittest.TestCase):
    def test_preview_without_stage_is_pending_replaceable_and_not_formal(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = remove_confirmed_stage(daily_workspace(Path(temporary)))
            package = build_daily_preview_input(workspace, DAY)
            self.assertFalse(package["context"]["stage_confirmed"])
            self.assertEqual(package["context"]["blockers"], [])
            proposal = stage_preview(workspace, package)
            saved = save_daily_preview(workspace, proposal)
            self.assertEqual(saved["status"], "pending_confirmation")
            self.assertEqual(saved["kind"], "daily_learning_preview")
            self.assertEqual(saved["tasks"][0]["knowledge_point_names"], ["合成基础概念"])
            self.assertEqual(saved["tasks"][0]["citations"][0]["source_title"], "合成教学资料")
            self.assertEqual(load_daily_preview(workspace, DAY), saved)
            self.assertIsNone(load_daily_content(workspace, DAY))
            self.assertIsNone(load_learning_view(workspace, DAY).get("daily_content"))

            replacement = build_daily_preview_input(workspace, DAY)
            proposal = stage_preview(workspace, replacement, title="替换试学草稿")
            revised = save_daily_preview(workspace, proposal)
            self.assertEqual(revised["tasks"][0]["title"], "替换试学草稿")
            self.assertIsNone(load_daily_content(workspace, DAY))

    def test_preview_rejects_budget_and_unknown_points_without_publishing(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = remove_confirmed_stage(daily_workspace(Path(temporary)))
            package = build_daily_preview_input(workspace, DAY)
            proposal = stage_preview(workspace, package)
            raw = json.loads(proposal.read_text(encoding="utf-8"))
            raw["tasks"][0]["minutes"] = package["context"]["budget"]["lesson"] + 1
            proposal.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ContractError):
                save_daily_preview(workspace, proposal)
            self.assertIsNone(load_daily_preview(workspace, DAY))

            raw["tasks"][0]["minutes"] = 20
            raw["tasks"][0]["knowledge_point_ids"] = ["unknown.point"]
            proposal.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ContractError):
                save_daily_preview(workspace, proposal)
            self.assertIsNone(load_daily_preview(workspace, DAY))
