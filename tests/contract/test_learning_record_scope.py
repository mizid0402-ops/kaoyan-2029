"""M40 learning-record display-scope contracts."""

from __future__ import annotations

import copy
import tempfile
import unittest
from datetime import date
from pathlib import Path

import yaml

from ky.learning_notes import append_note, learning_context, load_notes
from ky.learning_record_scope import (
    classify_note,
    load_note_scopes,
    visible_learning_notes,
)
from ky.models import ContractError
from ky.workspace import WORKSPACE_FILENAME, load_workspace

ROOT = Path(__file__).resolve().parents[2]
DAY = date(2026, 10, 12)


def _node(point_id: str, title: str, scope: str) -> dict:
    return {
        "schema_version": 1,
        "knowledge_point_id": point_id,
        "title": title,
        "scope": scope,
        "status": "raw",
        "source_kind": "manual",
        "sources": [{
            "path": "synthetic.pdf",
            "sha256": "0" * 64,
            "locator": {"page": 1},
        }],
    }


def _workspace(root: Path, *, registered: bool = True) -> Path:
    document = copy.deepcopy(yaml.safe_load(
        (ROOT / WORKSPACE_FILENAME).read_text(encoding="utf-8")
    ))
    document["subjects"] = {"demo": {"name": "示例科目", "tree_grammar": "flat"}}
    document["reference"]["knowledge_trees"] = {"demo": "trees/tree.yaml"}
    document["reference"]["syllabus_versions"] = {}
    document["reference"]["exam_indexes"] = {"demo": ["indexes/questions.json"]}
    document["reference"]["topic_weights"] = "weights/topic_weights.json"
    document["reference"]["paper_shapes"] = {}
    document["supplementary"] = {}
    document["settings"] = {"exam_config": "config.yaml"}
    document["state"] = {
        "review_queue": "state/review_queue",
        "plans": "state/plans",
        "question_bank": "state/question_bank",
    }
    if registered:
        document["state"]["learning_notes"] = "state/learning_notes"
    document["staging"] = "staging"
    config = yaml.safe_load(
        (ROOT / "tests/fixtures/config/config-minimal.yaml").read_text(encoding="utf-8")
    )
    config["subjects"] = [{
        "subject_id": "demo",
        "display_name": "示例科目",
        "weight": 1.0,
        "active": True,
        "min_daily_minutes": 0,
    }]
    (root / "trees").mkdir()
    (root / "trees/tree.yaml").write_text(yaml.safe_dump([
        _node("demo.sample.chapter", "示例章节", "chapter"),
        _node("demo.sample.limit", "示例知识点", "item"),
    ], allow_unicode=True), encoding="utf-8")
    (root / "indexes").mkdir()
    (root / "indexes/questions.json").write_text('{"entries": []}', encoding="utf-8")
    (root / "weights").mkdir()
    (root / "weights/topic_weights.json").write_text(
        '{"per_question": {}}', encoding="utf-8",
    )
    (root / "config.yaml").write_text(
        yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8",
    )
    registry = root / WORKSPACE_FILENAME
    registry.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8",
    )
    return registry


class LearningRecordScopeTests(unittest.TestCase):
    def test_context_note_is_hidden_without_changing_original_or_feedback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = load_workspace(_workspace(root))
            context_text = "希望词卡先显示单词，再按乱序揭义。"
            feedback_text = "今天独立完成了极限练习。"
            context = append_note(workspace, context_text, recorded_on=DAY)
            feedback = append_note(workspace, feedback_text, recorded_on=DAY)
            original_path = (
                root / "state/learning_notes/notes" / DAY.isoformat()
                / f"{context['note_id']}.json"
            )
            original_bytes = original_path.read_bytes()

            self.assertEqual(
                classify_note(workspace, context["note_id"], "planning_context"),
                {"note_id": context["note_id"], "scope": "planning_context"},
            )
            all_notes = list(load_notes(workspace))
            visible = visible_learning_notes(workspace, all_notes)
            planning = learning_context(workspace, as_of=DAY)
            self.assertEqual({note["note_id"] for note in all_notes}, {
                context["note_id"], feedback["note_id"],
            })
            self.assertEqual([note["note_id"] for note in visible], [feedback["note_id"]])
            self.assertEqual(
                {note["note_id"] for note in planning["notes"]},
                {context["note_id"], feedback["note_id"]},
            )
            self.assertEqual(original_path.read_bytes(), original_bytes)

            scopes_path = root / "state/learning_notes/visibility/scopes.json"
            scopes_path.write_text("{broken", encoding="utf-8")
            with self.assertRaises(ContractError):
                visible_learning_notes(workspace, all_notes)

    def test_unregistered_read_defaults_and_invalid_classification_contract(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = load_workspace(_workspace(root, registered=False))
            notes = [{"note_id": "synthetic-note", "original_text": "feedback"}]
            self.assertEqual(load_note_scopes(workspace), {})
            self.assertEqual(visible_learning_notes(workspace, notes), notes)
            with self.assertRaises(ContractError):
                classify_note(workspace, "synthetic-note", "invalid")
            with self.assertRaises(ContractError):
                classify_note(workspace, "synthetic-note", "study_record")


if __name__ == "__main__":
    unittest.main()
