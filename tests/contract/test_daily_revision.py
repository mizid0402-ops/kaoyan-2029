"""M36 append-only daily content revisions; see contracts/daily_learning_content.md."""

import copy
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import yaml

from ky.daily_learning_content import (
    build_daily_input, build_daily_revision_input, daily_input_data, load_daily_content,
    submit_daily_content, submit_daily_revision,
)
from ky.daily_learning_content.storage import write_once
from ky.models import ContractError
from ky.workspace import WORKSPACE_FILENAME, load_workspace
from tests.contract.test_daily_learning_content import (
    DAY, block_lesson_task, daily_workspace, freeze_lesson_selection, staged_lesson,
)


class DailyRevisionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.workspace = daily_workspace(self.root)
        package = build_daily_input(self.workspace, DAY)
        base_path, self.base_proposal = staged_lesson(self.workspace, package)
        self.saved = submit_daily_content(self.workspace, base_path)
        self.base_path = self.workspace.daily_learning_content / f"{DAY.isoformat()}.json"
        self.base_bytes = self.base_path.read_bytes()

    def tearDown(self):
        self.temporary.cleanup()

    def _revision_proposal(self, *, quantity=1):
        package = build_daily_revision_input(self.workspace, DAY)
        tasks = copy.deepcopy(self.base_proposal["tasks"])
        tasks[0]["title"] = "修订后的基础概念讲解"
        tasks[0]["quantity"] = quantity
        proposal = {
            "schema_version": 1, "kind": "daily_learning_revision_proposal",
            "input_id": package["input_id"], "date": package["date"],
            "base_revision": package["base_revision"], "tasks": tasks,
        }
        path = self.workspace.staging / "daily_learning_content" \
            / f"revision-proposal--{package['input_id']}.json"
        path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
        return package, path, proposal

    def test_revision_submits_blocks_from_the_days_frozen_layout(self):
        self.workspace, snapshot = freeze_lesson_selection(self.workspace, ["practice"])
        package, path, proposal = self._revision_proposal()
        self.assertEqual(package["context"]["lesson_layouts"], snapshot["subjects"])
        task = block_lesson_task(["practice"])
        proposal["tasks"] = [task]
        path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
        result = submit_daily_revision(self.workspace, path, confirmed=True)
        self.assertEqual(submit_daily_revision(self.workspace, path, confirmed=True), result)
        self.assertEqual(load_daily_content(self.workspace, DAY), result)
        (entry,) = result["tasks"][0]["lesson_blocks"]["entries"]
        self.assertEqual(entry["checks"], snapshot["subjects"][task["subject_id"]][0]["checks"])
        self.assertEqual(entry["payload"], task["lesson_blocks"]["entries"][0]["payload"])
        self.assertEqual(self.base_path.read_bytes(), self.base_bytes)

    def test_revision_appends_and_current_read_preserves_base_bytes(self):
        package, path, _proposal = self._revision_proposal(quantity=2)
        self.assertEqual(package["base_revision"], 0)
        self.assertEqual(package["context"]["stage_items"][0]["remaining_quantity"], 2)
        with self.assertRaises(ContractError):
            submit_daily_revision(self.workspace, path, confirmed=False)
        result = submit_daily_revision(self.workspace, path, confirmed=True)
        self.assertEqual(submit_daily_revision(self.workspace, path, confirmed=True), result)
        self.assertEqual(result["revision"], 1)
        self.assertEqual(result["tasks"][0]["quantity"], 2)
        self.assertEqual(self.base_path.read_bytes(), self.base_bytes)
        self.assertEqual(load_daily_content(self.workspace, DAY), result)
        self.assertTrue((self.workspace.daily_learning_content / "revisions"
                         / f"revision--{DAY.isoformat()}--r1.json").is_file())

    def test_revision_excludes_today_but_keeps_other_day_quantity(self):
        earlier = copy.deepcopy(self.saved)
        earlier["date"] = (DAY - timedelta(days=1)).isoformat()
        earlier["input_id"] = "a" * 32
        write_once(self.workspace.daily_learning_content
                   / f"{earlier['date']}.json", earlier)
        package, path, _proposal = self._revision_proposal(quantity=2)
        self.assertEqual(package["context"]["stage_items"][0]["remaining_quantity"], 1)
        with self.assertRaises(ContractError):
            submit_daily_revision(self.workspace, path, confirmed=True)

    def test_stale_revision_rejected_and_failed_activation_can_retry(self):
        _first_package, first_path, _ = self._revision_proposal()
        _stale_package, stale_path, _ = self._revision_proposal()
        from ky.file_io.atomic import replace_bytes

        attempts = 0

        def fail_once(path, payload):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("disk write failed")
            replace_bytes(path, payload)

        with patch("ky.daily_learning_content.storage.replace_bytes",
                   side_effect=fail_once):
            with self.assertRaises(ContractError):
                submit_daily_revision(self.workspace, first_path, confirmed=True)
            recovered = submit_daily_revision(self.workspace, first_path, confirmed=True)
        self.assertEqual(recovered["revision"], 1)
        pointer_path = (self.workspace.daily_learning_content / "revisions"
                        / f"active--{DAY.isoformat()}.json")
        self.assertTrue(pointer_path.is_file())
        self.assertEqual(load_daily_content(self.workspace, DAY), recovered)
        with self.assertRaises(ContractError):
            submit_daily_revision(self.workspace, stale_path, confirmed=True)
        self.assertEqual(load_daily_content(self.workspace, DAY), recovered)
        self.assertEqual(self.base_path.read_bytes(), self.base_bytes)

    def test_vocabulary_words_require_feature_and_roundtrip(self):
        initial_root = self.root / "initial-cards"
        initial_root.mkdir()
        initial_workspace = daily_workspace(initial_root)
        initial_registry = initial_root / WORKSPACE_FILENAME
        initial_document = yaml.safe_load(
            initial_registry.read_text(encoding="utf-8"),
        )
        initial_document["subjects"]["lesson"]["features"] = ["vocabulary"]
        initial_registry.write_text(
            yaml.safe_dump(initial_document, allow_unicode=True), encoding="utf-8",
        )
        initial_workspace = load_workspace(initial_registry)
        initial_package = build_daily_input(initial_workspace, DAY)
        initial_path, initial_proposal = staged_lesson(initial_workspace, initial_package)
        initial_proposal["tasks"][0]["vocabulary_words"] = ["research", "student"]
        initial_proposal["tasks"][0]["vocabulary_cards"] = [
            {"word": "research", "meaning": "研究", "pronunciation": "/rɪˈsɜːtʃ/"},
            {"word": "student", "meaning": "在校学习的人", "pronunciation": "/ˈstjuːdənt/"},
        ]
        initial_path.write_text(
            json.dumps(initial_proposal, ensure_ascii=False), encoding="utf-8",
        )
        initial_saved = submit_daily_content(initial_workspace, initial_path)
        self.assertEqual(initial_saved["tasks"][0]["vocabulary_cards"],
                         initial_proposal["tasks"][0]["vocabulary_cards"])
        self.assertEqual(load_daily_content(initial_workspace, DAY), initial_saved)

        _package, path, proposal = self._revision_proposal()
        proposal["tasks"][0]["vocabulary_words"] = ["research", "student"]
        proposal["tasks"][0]["vocabulary_cards"] = [
            {"word": "research", "meaning": "研究", "pronunciation": "/rɪˈsɜːtʃ/"},
            {"word": "student", "meaning": "在校学习的人", "pronunciation": "/ˈstjuːdənt/"},
        ]
        path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ContractError):
            submit_daily_revision(self.workspace, path, confirmed=True)

        registry = self.root / WORKSPACE_FILENAME
        document = yaml.safe_load(registry.read_text(encoding="utf-8"))
        document["subjects"]["lesson"]["features"] = ["vocabulary"]
        registry.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
        self.workspace = load_workspace(registry)

        package, path, proposal = self._revision_proposal()
        self.assertIn("vocabulary", package["context"]["subject_features"]["lesson"])
        proposal["tasks"][0]["vocabulary_words"] = ["research", "student"]
        proposal["tasks"][0]["vocabulary_cards"] = [
            {"word": "research", "meaning": "研究", "pronunciation": "/rɪˈsɜːtʃ/"},
            {"word": "student", "meaning": "在校学习的人", "pronunciation": "/ˈstjuːdənt/"},
        ]
        path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
        result = submit_daily_revision(self.workspace, path, confirmed=True)
        self.assertEqual(result["tasks"][0]["vocabulary_words"], ["research", "student"])
        self.assertEqual(result["tasks"][0]["vocabulary_cards"],
                         proposal["tasks"][0]["vocabulary_cards"])
        self.assertNotIn("vocabulary_cards", self.saved["tasks"][0])
        self.assertEqual(len(load_daily_content(self.workspace, DAY)["tasks"][0]
                             ["vocabulary_words"]), 2)
        next_input = build_daily_revision_input(self.workspace, DAY)
        self.assertEqual(next_input["current_content"]["tasks"][0]["vocabulary_words"],
                         ["research", "student"])
        self.assertEqual(next_input["current_content"]["tasks"][0]["vocabulary_cards"],
                         proposal["tasks"][0]["vocabulary_cards"])
        next_day = daily_input_data(self.workspace, DAY + timedelta(days=1))
        self.assertEqual(next_day["previous_contents"][-1]["tasks"][0]["vocabulary_words"],
                         ["research", "student"])
        self.assertEqual(next_day["previous_contents"][-1]["tasks"][0]["vocabulary_cards"],
                         proposal["tasks"][0]["vocabulary_cards"])

        _package, mismatch_path, mismatch = self._revision_proposal()
        mismatch["tasks"][0]["vocabulary_words"] = ["research", "student"]
        mismatch["tasks"][0]["vocabulary_cards"] = [
            {"word": "student", "meaning": "在校学习的人", "pronunciation": "/ˈstjuːdənt/"},
            {"word": "research", "meaning": "研究", "pronunciation": "/rɪˈsɜːtʃ/"},
        ]
        mismatch_path.write_text(json.dumps(mismatch, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ContractError):
            submit_daily_revision(self.workspace, mismatch_path, confirmed=True)

        _package, invalid_path, invalid = self._revision_proposal()
        invalid["tasks"][0]["vocabulary_words"] = ["research", "research"]
        invalid_path.write_text(json.dumps(invalid, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ContractError):
            submit_daily_revision(self.workspace, invalid_path, confirmed=True)


if __name__ == "__main__":
    unittest.main()
