"""M24 check-question selection port contract."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

import yaml

from ky.models import ContractError
from ky.review.check_questions import candidate_check_questions, load_check_question_sources
from ky.workspace import load_workspace


REPO_ROOT = Path(__file__).resolve().parents[2]
REGISTRY = REPO_ROOT / "kaoyan.workspace.yaml"
BASELINE_COMMIT = "f15d6973235996f1ba964d461a043c926c708e17"
SYNTHETIC_SUBJECT = "alpha"
SYNTHETIC_POINT = f"{SYNTHETIC_SUBJECT}.demo.item"


def _baseline_port():
    revision = f"{BASELINE_COMMIT}:ky/review/check_questions.py"
    with tempfile.TemporaryFile() as output:
        subprocess.run(["git", "show", revision], cwd=REPO_ROOT, stdout=output, check=True)
        output.seek(0)
        source = output.read()
    if b"textbook_only" in source or b"def candidate_check_questions(" not in source:
        raise AssertionError(f"{revision} is not the pre-question-source M24 module")
    module = ModuleType("check_questions_baseline")
    exec(compile(source, revision, "exec"), vars(module))
    return module


def _temporary_workspace(
    directory: Path,
    entries: list[dict],
    *,
    missing: bool = False,
    topic_weights: dict | None = None,
    question_source: str = "full_exam",
    register_weights: bool = True,
    subject: str = "math1",
) -> Path:
    source = yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))
    root = directory / "workspace"
    root.mkdir()
    source["subjects"] = {
        subject: {"name": subject, "tree_grammar": "named_chapters",
                  "question_source": question_source}
    }
    source["reference"]["exam_indexes"] = {} if missing else {subject: ["indexes/questions.json"]}
    source["reference"].pop("paper_shapes", None)
    source["reference"].pop("syllabus_versions", None)
    tree_path = root / "trees/knowledge.yaml"
    tree_path.parent.mkdir()
    points = [
        (f"{subject}.demo.chapter", "chapter"),
        (f"{subject}.demo.content", "content"),
        (f"{subject}.demo.requirements", "requirements"),
        (f"{subject}.demo.requirements.item-01", "item"),
    ]
    tree_path.write_text(yaml.safe_dump([
        {"schema_version": 1, "knowledge_point_id": point_id, "title": title,
         "scope": "chapter" if title == "chapter" else "item", "status": "raw",
         "source_kind": "manual", "sources": [{"path": "synthetic.pdf", "sha256": "0" * 64,
                                                   "locator": {"page": 1}}]}
        for point_id, title in points
    ], allow_unicode=True), encoding="utf-8")
    source["supplementary"] = {}
    if not missing:
        index_path = root / "indexes/questions.json"
        index_path.parent.mkdir()
        index_path.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    if register_weights:
        source["reference"]["topic_weights"] = "weights/topic_weights.json"
        weights_path = root / source["reference"]["topic_weights"]
        weights_path.parent.mkdir()
        topic_document = {"topic_weight": {subject: {}}}
        if topic_weights is not None:
            topic_document["per_question"] = topic_weights
        weights_path.write_text(json.dumps(topic_document), encoding="utf-8")
    else:
        source["reference"].pop("topic_weights", None)
    registry = root / "kaoyan.workspace.yaml"
    source["reference"]["knowledge_trees"] = {subject: "trees/knowledge.yaml"}
    registry.write_text(yaml.safe_dump(source, allow_unicode=True), encoding="utf-8")
    return registry


def _entry(question_id: str, year: int, number: int, weight: float, *, subject="math1") -> dict:
    return {
        "question_id": question_id,
        "subject_id": subject,
        "exam_year": year,
        "number": number,
        "knowledge_point_weights": {f"{subject}.demo.item": weight},
        "locator": {"page": year - 2000, "line": number},
    }


class CheckQuestionsPortContractTest(unittest.TestCase):
    def test_textbook_only_does_not_read_registered_index(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(
                Path(temporary), [], question_source="textbook_only", subject=SYNTHETIC_SUBJECT,
            )
            (registry.parent / "indexes/questions.json").write_text("{", encoding="utf-8")
            workspace = load_workspace(registry)
            self.assertEqual(
                load_check_question_sources(workspace, [SYNTHETIC_SUBJECT])["indexes"],
                {SYNTHETIC_SUBJECT: []},
            )
            self.assertEqual(
                candidate_check_questions(workspace, SYNTHETIC_POINT),
                {"candidates": [], "fallback": "ai_generated_allowed"},
            )

    def test_partial_recall_uses_registered_index_or_allows_fallback(self) -> None:
        entries = [_entry("recall", 2025, 1, 0.8, subject=SYNTHETIC_SUBJECT)]
        cases = (("full_exam", False), ("partial_recall", False), ("partial_recall", True))
        results = []
        for question_source, missing in cases:
            with tempfile.TemporaryDirectory() as temporary:
                registry = _temporary_workspace(
                    Path(temporary), entries, question_source=question_source, missing=missing,
                    subject=SYNTHETIC_SUBJECT,
                )
                results.append(candidate_check_questions(load_workspace(registry), SYNTHETIC_POINT))
        full_exam, registered_recall, missing_recall = results
        self.assertEqual(registered_recall, full_exam)
        self.assertEqual(registered_recall["candidates"][0]["source"], "past_question")
        self.assertEqual(missing_recall, {"candidates": [], "fallback": "ai_generated_allowed"})

    def test_unregistered_topic_weights_keep_direct_and_index_weights(self) -> None:
        direct = _entry("direct", 2025, 1, 0.0, subject=SYNTHETIC_SUBJECT)
        direct.pop("knowledge_point_weights")
        direct["knowledge_point_id"] = SYNTHETIC_POINT
        weighted = _entry("weighted", 2025, 2, 0.8, subject=SYNTHETIC_SUBJECT)
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(
                Path(temporary), [direct, weighted], register_weights=False,
                subject=SYNTHETIC_SUBJECT,
            )
            result = candidate_check_questions(load_workspace(registry), SYNTHETIC_POINT)
        self.assertEqual(
            [(item["question_id"], item["weight"]) for item in result["candidates"]],
            [("direct", 1.0), ("weighted", 0.8)],
        )

    def test_full_exam_matches_fixed_baseline(self) -> None:
        baseline = _baseline_port()
        direct = _entry("direct", 2025, 1, 0.0, subject=SYNTHETIC_SUBJECT)
        direct.pop("knowledge_point_weights")
        direct.update(knowledge_point_id=SYNTHETIC_POINT, question_type="short_answer")
        entries = [direct, _entry("heavy", 2024, 2, 0.9, subject=SYNTHETIC_SUBJECT),
                   _entry("light", 2025, 3, 0.2, subject=SYNTHETIC_SUBJECT)]
        chapter = _entry("chapter", 2025, 4, 0.0, subject=SYNTHETIC_SUBJECT)
        chapter["knowledge_point_weights"] = {f"{SYNTHETIC_SUBJECT}.demo.chapter": 0.5}
        cases = (
            (SYNTHETIC_POINT, {}),
            (SYNTHETIC_POINT, {"exclude": {"direct"}, "limit": 1}),
            (f"{SYNTHETIC_SUBJECT}.demo.requirements.item-01", {"ancestor_fallback": True}),
            (SYNTHETIC_POINT, {"include_details": True}),
        )
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(
                Path(temporary), [*entries, chapter], subject=SYNTHETIC_SUBJECT,
            )
            workspace = load_workspace(registry)
            for point, options in cases:
                with self.subTest(point=point, options=options):
                    self.assertEqual(
                        candidate_check_questions(workspace, point, **options),
                        baseline.candidate_check_questions(workspace, point, **options),
                    )

    def test_duplicate_question_id_in_one_index_is_rejected_at_second_entry(self) -> None:
        entry = _entry("q1", 2024, 1, 0.8)
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(Path(temporary), [entry, entry])
            with self.assertRaises(ContractError) as ctx:
                candidate_check_questions(load_workspace(registry), "math1.demo.item")
        self.assertEqual(
            ctx.exception.path,
            "reference.exam_indexes.math1.entries[1].question_id",
        )

    def test_missing_locator_is_rejected(self) -> None:
        entry = _entry("q1", 2024, 1, 0.8)
        entry.pop("locator")
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(Path(temporary), [entry])
            with self.assertRaises(ContractError) as ctx:
                candidate_check_questions(load_workspace(registry), "math1.demo.item")
        self.assertEqual(ctx.exception.path, "reference.exam_indexes.math1.entries[0].locator")

    def test_subject_must_match_registered_index(self) -> None:
        entry = _entry("q1", 2024, 1, 0.8)
        entry["subject_id"] = "eng1"
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(Path(temporary), [entry])
            with self.assertRaises(ContractError) as ctx:
                candidate_check_questions(load_workspace(registry), "math1.demo.item")
        self.assertEqual(
            ctx.exception.path,
            "reference.exam_indexes.math1.entries[0].subject_id",
        )

    def test_sort_exclude_and_limit(self) -> None:
        entries = [
            _entry("older-heavy", 2023, 8, 0.8),
            _entry("newer-light", 2025, 2, 0.4),
            _entry("same-weight-later", 2025, 4, 0.8),
            _entry("same-weight-earlier-number", 2025, 1, 0.8),
        ]
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(Path(temporary), entries)
            workspace = load_workspace(registry)
            result = candidate_check_questions(
                workspace,
                "math1.demo.item",
                exclude={"same-weight-earlier-number"},
                limit=2,
            )
            explicit_default = candidate_check_questions(
                workspace, "math1.demo.item", exclude={"same-weight-earlier-number"},
                limit=2, ancestor_fallback=False,
            )
        self.assertEqual(
            [item["question_id"] for item in result["candidates"]],
            ["same-weight-later", "older-heavy"],
        )
        self.assertIsNone(result["fallback"])
        self.assertEqual(result["candidates"][0]["source"], "past_question")
        self.assertEqual(
            json.dumps(result, ensure_ascii=False, separators=(",", ":")),
            json.dumps(explicit_default, ensure_ascii=False, separators=(",", ":")),
        )

    def test_direct_knowledge_point_id_uses_unit_weight(self) -> None:
        entry = _entry("direct", 2024, 1, 0.3)
        entry["knowledge_point_id"] = "math1.demo.item"
        entry["knowledge_point_weights"] = {}
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(Path(temporary), [entry])
            result = candidate_check_questions(load_workspace(registry), "math1.demo.item")
        self.assertEqual(result["candidates"][0]["weight"], 1.0)

    def test_direct_mapping_uses_registered_per_question_weight(self) -> None:
        entry = _entry("direct", 2024, 1, 0.3)
        entry["knowledge_point_id"] = "math1.demo.item"
        entry["knowledge_point_weights"] = {}
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(
                Path(temporary),
                [entry],
                topic_weights={
                    "math1-2024-1": {
                        "distribution": {"math1.demo.item": 0.65}
                    }
                },
            )
            result = candidate_check_questions(load_workspace(registry), "math1.demo.item")
        self.assertEqual(result["candidates"][0]["weight"], 0.65)

    def test_no_linked_past_question_allows_ai_fallback(self) -> None:
        unrelated = _entry("other", 2024, 1, 1.0)
        unrelated["knowledge_point_weights"] = {"math1.other.item": 1.0}
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(Path(temporary), [unrelated])
            result = candidate_check_questions(load_workspace(registry), "math1.demo.item")
        self.assertEqual(result, {"candidates": [], "fallback": "ai_generated_allowed"})

    def test_ancestor_fallback_aggregates_descendant_weights_and_marks_node(self) -> None:
        target = "math1.demo.requirements.item-01"
        entry = _entry("chapter-content", 2025, 3, 0)
        entry["knowledge_point_weights"] = {
            "math1.demo.chapter": 0.25,
            "math1.demo.content": 0.35,
        }
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(Path(temporary), [entry])
            workspace = load_workspace(registry)
            default = candidate_check_questions(workspace, target)
            recovered = candidate_check_questions(workspace, target, ancestor_fallback=True)
        self.assertEqual(default, {"candidates": [], "fallback": "ai_generated_allowed"})
        self.assertEqual(recovered["matched_ancestor"], "math1.demo.chapter")
        self.assertEqual(recovered["candidates"][0]["weight"], 0.6)

    def test_ancestor_fallback_reaches_root_then_keeps_original_fallback(self) -> None:
        unrelated = _entry("unrelated", 2024, 1, 1.0)
        unrelated["knowledge_point_weights"] = {"math1.other.item": 1.0}
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(Path(temporary), [unrelated])
            result = candidate_check_questions(
                load_workspace(registry), "math1.demo.requirements.item-01",
                ancestor_fallback=True,
            )
        self.assertEqual(result, {"candidates": [], "fallback": "ai_generated_allowed"})

    def test_all_linked_questions_excluded_does_not_claim_no_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(Path(temporary), [_entry("done", 2024, 1, 1.0)])
            result = candidate_check_questions(
                load_workspace(registry), "math1.demo.item", exclude={"done"}
            )
        self.assertEqual(result, {"candidates": [], "fallback": None})

    def test_missing_registered_index_raises_contract_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            registry = _temporary_workspace(Path(temporary), [], missing=True)
            with self.assertRaises(ContractError):
                candidate_check_questions(load_workspace(registry), "math1.demo.item")

    def test_repository_registry_returns_sorted_linked_question(self) -> None:
        workspace = load_workspace(REGISTRY)
        point_id = None
        subject = None
        for candidate_subject in sorted(workspace.exam_indexes):
            for path in workspace.require_all(f"reference.exam_indexes.{candidate_subject}"):
                document = json.loads(path.read_text(encoding="utf-8"))
                for entry in document["entries"]:
                    mapped = entry.get("knowledge_point_weights", {}) or {}
                    direct = entry.get("knowledge_point_id")
                    if mapped:
                        point_id = next(iter(mapped))
                    elif direct:
                        point_id = direct
                    if point_id:
                        subject = candidate_subject
                        break
                if point_id:
                    break
            if point_id:
                break
        self.assertIsNotNone(point_id)
        result = candidate_check_questions(workspace, point_id)
        self.assertTrue(result["candidates"])
        order = [
            (-item["weight"], -item["exam_year"], item["number"], item["question_id"])
            for item in result["candidates"]
        ]
        self.assertEqual(order, sorted(order))
        self.assertTrue(all(item["subject_id"] == subject for item in result["candidates"]))


if __name__ == "__main__":
    unittest.main()
