from __future__ import annotations

import copy
import contextlib
import io
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import yaml

from ky.models import ContractError
from ky.question_bank import (
    DIFFICULTIES,
    adapted_question_group_all_retired,
    append_question,
    adapted_question_input_data,
    create_adapted_question_input,
    load_question_bank,
    question_ref,
    retire_question,
    select_adapted_question,
    submit_staged_question,
    validate_question,
)
from ky.__main__ import planner_input_main, question_bank_main, review_questions_main
from ky.schedule.completion import CompletionEvent, ReviewCompletion
from ky.schedule.completion_store import CompletionStore
from ky.storage.review_shards import ReviewShardStore
from ky.models import validate_review_item
from ky.workspace import WORKSPACE_FILENAME, load_workspace

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / WORKSPACE_FILENAME
PARENT = "math1.demo.chapter"
POINT = f"{PARENT}.item"
_LEVELS = DIFFICULTIES
# Last commit before M50-A1: select_adapted_question has no difficulty / exclude_ids yet.
QUESTION_BANK_BASELINE = "3ec1b7b88d51c28e6bb239872a977dc69052a2ff"


def _question(sequence: int, **updates: object) -> dict:
    raw = {
        "schema_version": 1, "id": f"qb-{POINT}-{sequence:02d}",
        "knowledge_point_id": POINT, "difficulty": "basic", "basis": "syllabus",
        "based_on": [], "stem": f"题目 {sequence}", "answer": "答案",
        "validation": "guided", "created_by": "ai:test-model", "created_on": "2026-10-01",
    }
    raw.update(updates)
    return raw


def _node(point_id: str, title: str, scope: str = "item") -> dict:
    return {
        "schema_version": 1, "knowledge_point_id": point_id, "title": title,
        "scope": scope, "status": "raw", "source_kind": "manual",
        "sources": [{"path": "synthetic.pdf", "sha256": "0" * 64,
                     "locator": {"page": 1}}],
    }


def _workspace(
    root: Path, *, entries: list[dict] | None = None, register_bank: bool = True,
) -> Path:
    document = copy.deepcopy(yaml.safe_load(REGISTRY.read_text(encoding="utf-8")))
    document["subjects"] = {"math1": {"name": "Math", "tree_grammar": "flat"}}
    document["reference"]["knowledge_trees"] = {"math1": "trees/tree.yaml"}
    document["reference"]["syllabus_versions"] = {}
    document["reference"]["exam_indexes"] = {"math1": ["indexes/questions.json"]}
    document["reference"]["topic_weights"] = "weights/topic_weights.json"
    document["reference"]["paper_shapes"] = {}
    document["supplementary"] = {}
    document["settings"] = {"exam_config": "config.yaml"}
    document["state"] = {
        "review_queue": "state/review_queue", "plans": "state/plans",
    }
    if register_bank:
        document["state"]["question_bank"] = "data/personal/question_bank"
    document["staging"] = "staging"
    (root / "config.yaml").write_bytes(
        (ROOT / "tests/fixtures/config/config-minimal.yaml").read_bytes()
    )
    tree = root / "trees/tree.yaml"
    tree.parent.mkdir(parents=True)
    tree.write_text(yaml.safe_dump([
        _node(PARENT, "章", "chapter"), _node(POINT, "条目"),
        _node("math1.demo.tracker", "跟踪点", "subject"),
    ], allow_unicode=True, sort_keys=False), encoding="utf-8")
    index = root / "indexes/questions.json"
    index.parent.mkdir()
    index.write_text(json.dumps({"entries": entries or []}, ensure_ascii=False), encoding="utf-8")
    weights = root / "weights/topic_weights.json"
    weights.parent.mkdir()
    weights.write_text(json.dumps({"per_question": {}}), encoding="utf-8")
    path = root / WORKSPACE_FILENAME
    path.write_text(yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


class QuestionBankPortTests(unittest.TestCase):
    def test_shape_and_basis_contract(self) -> None:
        self.assertEqual(validate_question(_question(1))["id"], f"qb-{POINT}-01")
        cases = []
        unknown = _question(1)
        unknown["extra"] = True
        cases.append(unknown)
        cases.append(_question(1, basis="past_questions", based_on=[]))
        cases.append(_question(1, basis="syllabus", based_on=["q1"]))
        cases.append(_question(1, id="qb-wrong.point-01"))
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ContractError):
                    validate_question(raw)

    def test_question_bank_skips_own_temporary_and_rejects_other_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            append_question(root, _question(1))
            folder = root / POINT
            own_temp = folder / f".qb-{POINT}-02.yaml.ab12cd34.tmp"
            own_temp.write_bytes(b"interrupted writer output")
            # tempfile's random alphabet contains "_" as well (lead delta, sol 282 M4).
            retire_temp = folder / f".qb-{POINT}-01.retired.yaml.p_1q2r3s.tmp"
            retire_temp.write_bytes(b"interrupted retire output")

            self.assertEqual([item["id"] for item in load_question_bank(root)],
                             [f"qb-{POINT}-01"])
            (folder / "manual-notes.txt").write_text("keep rejecting", encoding="utf-8")
            with self.assertRaisesRegex(ContractError, "unexpected file in question bank"):
                load_question_bank(root)

    def test_append_reads_existing_bank_yaml_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            append_question(root, _question(1))
            original_open = Path.open
            bank_yaml_reads = []

            def counted_open(path: Path, *args: object, **kwargs: object):
                if path.suffix == ".yaml" and path.parent == root / POINT:
                    bank_yaml_reads.append(path)
                return original_open(path, *args, **kwargs)

            with patch.object(Path, "open", counted_open):
                append_question(root, _question(2))

            self.assertEqual(bank_yaml_reads, [root / POINT / f"qb-{POINT}-01.yaml"])

    def test_submission_dry_run_and_commit_share_bank_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            workspace = load_workspace(registry)
            bank = workspace.write_target("state.question_bank")
            append_question(bank, _question(1))
            _, digest = create_adapted_question_input(POINT, workspace_path=registry)
            staged = workspace.write_target("staging") / "question_bank/proposal.yaml"
            staged.parent.mkdir(parents=True)
            # Rule F accepts identical content; a changed question with the same ID still
            # reaches the shared strict-sequence preflight in both modes.
            proposal = {**_question(1, answer="改写答案"), "input_hash": digest}
            staged.write_text(yaml.safe_dump(proposal), encoding="utf-8")

            errors = []
            for dry_run in (True, False):
                with self.assertRaises(ContractError) as caught:
                    submit_staged_question(
                        staged, dry_run=dry_run, workspace_path=registry,
                    )
                errors.append(str(caught.exception))

            self.assertEqual(errors[0], errors[1])
            self.assertIn("expected next question id", errors[0])
            self.assertFalse((bank / POINT / f"qb-{POINT}-02.yaml").exists())

    def test_duplicate_yaml_keys_and_filename_mismatch_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / POINT
            folder.mkdir()
            bad = folder / "qb-wrong-01.yaml"
            bad.write_text("schema_version: 1\nschema_version: 1\n", encoding="utf-8")
            with self.assertRaises(ContractError):
                load_question_bank(root)
            bad.unlink()
            bad.write_text(yaml.safe_dump(_question(1), allow_unicode=True), encoding="utf-8")
            with self.assertRaises(ContractError):
                load_question_bank(root)

    def test_append_is_write_once_and_uses_next_sequence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = append_question(root, _question(1))
            original = first.read_bytes()
            with self.assertRaises(ContractError):
                append_question(root, _question(1, stem="改写"))
            second = append_question(root, _question(2))
            self.assertEqual(first.read_bytes(), original)
            self.assertTrue(second.exists())
            self.assertEqual(len(load_question_bank(root)), 2)

    def test_retirement_is_write_once_skipped_and_allows_tenth_sequence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            # M50-A1: at most three active questions per level, so nine fill all three levels.
            for sequence in range(1, 10):
                append_question(root, _question(
                    sequence, difficulty=_LEVELS[(sequence - 1) % len(_LEVELS)],
                ))
            first_retirement = retire_question(
                root, f"qb-{POINT}-01", "答案有误", "2026-10-01",
            )
            original = first_retirement.read_bytes()
            with self.assertRaises(ContractError):
                retire_question(root, f"qb-{POINT}-01", "再次停用", "2026-10-02")
            with self.assertRaises(ContractError):
                retire_question(root, f"qb-{POINT}-99", "不存在", "2026-10-02")
            self.assertEqual(first_retirement.read_bytes(), original)
            bank = load_question_bank(root)
            self.assertTrue(bank[0]["retired"])
            self.assertEqual(select_adapted_question(bank, POINT, (), {})["id"],
                             f"qb-{POINT}-02")
            for sequence in range(2, 10):
                retire_question(root, f"qb-{POINT}-{sequence:02d}", "停用", "2026-10-01")
            tenth = append_question(root, _question(10))
            self.assertEqual(tenth.name, f"qb-{POINT}-10.yaml")
            self.assertEqual(
                sum(not item.get("retired", False) for item in load_question_bank(root)), 1,
            )

    def test_retirement_dry_run_does_not_write(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            append_question(root, _question(1))
            before = sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
            target = retire_question(
                root, f"qb-{POINT}-01", "答案有误", "2026-10-01", dry_run=True,
            )
            after = sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
            self.assertFalse(target.exists())
            self.assertEqual(after, before)

    def test_retired_ancestor_questions_are_skipped_and_group_status_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            append_question(root, _question(1, knowledge_point_id=PARENT,
                                            id=f"qb-{PARENT}-01"))
            retire_question(root, f"qb-{PARENT}-01", "错误", "2026-10-01")
            bank = load_question_bank(root)
            self.assertIsNone(select_adapted_question(bank, POINT, (PARENT,), {}))
            self.assertTrue(adapted_question_group_all_retired(bank, POINT, (PARENT,)))

    def test_all_retired_own_group_does_not_fall_through_to_ancestor(self) -> None:
        # sol 272 F1: the nearest populated group decides; an all-retired own group asks
        # for new questions instead of serving the parent's question.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            append_question(root, _question(1))
            append_question(root, _question(1, knowledge_point_id=PARENT,
                                            id=f"qb-{PARENT}-01"))
            retire_question(root, f"qb-{POINT}-01", "答案错", "2026-10-01")
            bank = load_question_bank(root)
            self.assertIsNone(select_adapted_question(bank, POINT, (PARENT,), {}))
            self.assertTrue(adapted_question_group_all_retired(bank, POINT, (PARENT,)))

    def test_retire_cli_dry_run_success_and_contract_failures(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            workspace = load_workspace(registry)
            bank = workspace.write_target("state.question_bank")
            append_question(bank, _question(1))
            retirement = bank / POINT / f"qb-{POINT}-01.retired.yaml"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = question_bank_main([
                    "retire", "--question", f"qb-{POINT}-01", "--reason", "答案有误",
                    "--date", "2026-10-01", "--dry-run", "--workspace", str(registry),
                ])
            self.assertEqual(code, 0)
            self.assertFalse(retirement.exists())
            with contextlib.redirect_stdout(io.StringIO()):
                code = question_bank_main([
                    "retire", "--question", f"qb-{POINT}-01", "--reason", "答案有误",
                    "--date", "2026-10-01", "--workspace", str(registry),
                ])
            self.assertEqual(code, 0)
            for question_id in (f"qb-{POINT}-01", f"qb-{POINT}-99"):
                with contextlib.redirect_stderr(io.StringIO()):
                    code = question_bank_main([
                        "retire", "--question", question_id, "--reason", "再次停用",
                        "--date", "2026-10-02", "--workspace", str(registry),
                    ])
                self.assertEqual(code, 2)

    def test_selection_uses_nearest_bank_and_cycles_unseen_then_oldest(self) -> None:
        questions = [_question(index) for index in (1, 2, 3)]
        selected = select_adapted_question(questions, POINT, (PARENT,), {})
        self.assertEqual(selected["id"], f"qb-{POINT}-01")
        selected = select_adapted_question(
            questions, POINT, (PARENT,), {f"qb-{POINT}-01": date(2026, 9, 1)}
        )
        self.assertEqual(selected["id"], f"qb-{POINT}-02")
        selected = select_adapted_question(
            questions, POINT, (PARENT,), {
                f"qb-{POINT}-01": date(2026, 9, 1),
                f"qb-{POINT}-02": date(2026, 9, 2),
            }
        )
        self.assertEqual(selected["id"], f"qb-{POINT}-03")
        selected = select_adapted_question(
            questions, POINT, (PARENT,), {
                f"qb-{POINT}-01": date(2026, 9, 1),
                f"qb-{POINT}-02": date(2026, 9, 2),
                f"qb-{POINT}-03": date(2026, 9, 3),
            }
        )
        self.assertEqual(selected["id"], f"qb-{POINT}-01")
        self.assertEqual(
            select_adapted_question([_question(1, knowledge_point_id=PARENT,
                                                id=f"qb-{PARENT}-01")],
                                    POINT, (PARENT,), {})["knowledge_point_id"], PARENT,
        )

    def test_difficulty_accepts_the_three_levels_only(self) -> None:
        for level in _LEVELS:
            with self.subTest(level=level):
                self.assertEqual(validate_question(_question(1, difficulty=level))["difficulty"],
                                 level)
        for bad in ("Basic", "hard", "", None, 1, ["basic"]):
            with self.subTest(bad=bad), self.assertRaises(ContractError) as caught:
                validate_question(_question(1, difficulty=bad))
            self.assertTrue(caught.exception.path.endswith(".difficulty"))

    def test_capacity_needs_both_total_and_per_level_room(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for sequence in (1, 2, 3):
                append_question(root, _question(sequence))
            with self.assertRaisesRegex(ContractError, "three questions at this difficulty") as e:
                append_question(root, _question(4))
            self.assertEqual(e.exception.path, (root / POINT).as_posix())
            # Another level still has room, and the sequence is the next one across levels.
            append_question(root, _question(4, difficulty="intermediate"))
            with self.assertRaisesRegex(ContractError, "expected next question id"):
                append_question(root, _question(9, difficulty="advanced"))
            for sequence, level in ((5, "intermediate"), (6, "intermediate"),
                                    (7, "advanced"), (8, "advanced"), (9, "advanced")):
                append_question(root, _question(sequence, difficulty=level))
            for level in _LEVELS:
                with self.subTest(level=level), self.assertRaisesRegex(
                    ContractError, "already has nine questions",
                ):
                    append_question(root, _question(10, difficulty=level))

    def test_retired_questions_do_not_count_toward_the_level_limit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for sequence in (1, 2, 3):
                append_question(root, _question(sequence))
            retire_question(root, f"qb-{POINT}-02", "停用", "2026-10-01")
            fourth = append_question(root, _question(4))
            self.assertEqual(fourth.name, f"qb-{POINT}-04.yaml")
            with self.assertRaisesRegex(ContractError, "three questions at this difficulty"):
                append_question(root, _question(5))

    def test_selection_by_difficulty_stays_in_the_nearest_group_and_skips_excluded(self) -> None:
        group = [_question(1), _question(2, difficulty="intermediate"),
                 _question(3, difficulty="intermediate"), _question(4, difficulty="advanced")]
        ids = {number: f"qb-{POINT}-{number:02d}" for number in range(1, 5)}
        picked = select_adapted_question(group, POINT, (PARENT,), {}, difficulty="intermediate")
        self.assertEqual(picked["id"], ids[2])
        picked = select_adapted_question(group, POINT, (PARENT,), {}, difficulty="intermediate",
                                         exclude_ids={ids[2]})
        self.assertEqual(picked["id"], ids[3])
        # No least-recently-used fallback: everything of the level excluded means none.
        self.assertIsNone(select_adapted_question(
            group, POINT, (PARENT,), {}, difficulty="advanced", exclude_ids=[ids[4]],
        ))
        # The level is looked up in the nearest populated group only (own, then ancestors).
        parent_question = _question(1, knowledge_point_id=PARENT, id=f"qb-{PARENT}-01",
                                    difficulty="advanced")
        self.assertIsNone(select_adapted_question(
            [*group[:3], parent_question], POINT, (PARENT,), {}, difficulty="advanced",
        ))
        self.assertEqual(select_adapted_question(
            [parent_question], POINT, (PARENT,), {}, difficulty="advanced",
        )["knowledge_point_id"], PARENT)

    def test_selection_by_difficulty_ignores_retired_and_reports_all_retired_as_none(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            append_question(root, _question(1))
            append_question(root, _question(2, difficulty="intermediate"))
            retire_question(root, f"qb-{POINT}-01", "停用", "2026-10-01")
            bank = load_question_bank(root)
            self.assertIsNone(select_adapted_question(bank, POINT, (), {}, difficulty="basic"))
            self.assertEqual(select_adapted_question(
                bank, POINT, (), {}, difficulty="intermediate")["id"], f"qb-{POINT}-02")
            retire_question(root, f"qb-{POINT}-02", "停用", "2026-10-01")
            bank = load_question_bank(root)
            self.assertIsNone(select_adapted_question(
                bank, POINT, (PARENT,), {}, difficulty="intermediate"))

    def test_selection_new_arguments_are_checked_before_use(self) -> None:
        bank = [_question(1)]
        cases = (
            ({"difficulty": "hard"}, "difficulty"),
            ({"difficulty": 1}, "difficulty"),
            ({"exclude_ids": "qb-x"}, "exclude_ids"),
            ({"exclude_ids": 3}, "exclude_ids"),
            ({"exclude_ids": [1]}, "exclude_ids"),
            ({"exclude_ids": iter(["a"])}, "exclude_ids"),
        )
        for kwargs, path in cases:
            with self.subTest(kwargs=kwargs), self.assertRaises(ContractError) as caught:
                select_adapted_question(bank, POINT, (), {}, **kwargs)
            self.assertEqual(caught.exception.path, path)

    def test_plain_selection_equals_the_fixed_baseline(self) -> None:
        from tests._baseline_harness import fixed_source, legacy_storage_imports, load_isolated

        source = fixed_source(
            ROOT, QUESTION_BANK_BASELINE, "ky/question_bank/port.py",
            lambda data: b"exclude_ids" not in data and b"def select_adapted_question" in data,
        )
        with legacy_storage_imports(ROOT, "atomic"):
            old = load_isolated(source, "question_bank_port")
        questions = [_question(index, difficulty=_LEVELS[index % len(_LEVELS)])
                     for index in range(1, 8)]
        questions[1]["retired"] = True
        parent = _question(1, knowledge_point_id=PARENT, id=f"qb-{PARENT}-01")
        uses_cases = (
            {}, {questions[0]["id"]: date(2026, 9, 1)},
            {question["id"]: date(2026, 9, 1 + index) for index, question in enumerate(questions)},
        )
        for uses in uses_cases:
            for bank in (questions, [*questions, parent], [parent], []):
                for ancestors in ((), (PARENT,)):
                    with self.subTest(uses=len(uses), bank=len(bank), ancestors=ancestors):
                        self.assertEqual(
                            old.select_adapted_question(bank, POINT, ancestors, uses),
                            select_adapted_question(bank, POINT, ancestors, uses),
                        )

    def test_syllabus_input_and_non_leaf_submission_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            workspace = load_workspace(registry)
            self.assertEqual(workspace.write_target("state.question_bank"),
                             root / "data/personal/question_bank")
            input_path, digest = create_adapted_question_input(PARENT, workspace_path=registry)
            package = json.loads(input_path.read_text(encoding="utf-8"))
            self.assertEqual(package["basis"], "syllabus")
            staged = workspace.write_target("staging") / "question_bank/proposal.yaml"
            staged.parent.mkdir(parents=True)
            proposal = {**_question(1, knowledge_point_id=PARENT, id=f"qb-{PARENT}-01"),
                        "input_hash": digest}
            staged.write_text(yaml.safe_dump(proposal, allow_unicode=True), encoding="utf-8")
            before = sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
            target, _ = submit_staged_question(staged, dry_run=True, workspace_path=registry)
            after = sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
            self.assertIsNone(target)
            self.assertEqual(before, after)
            target, question = submit_staged_question(staged, workspace_path=registry)
            self.assertTrue(target.is_file())
            original = target.read_bytes()
            self.assertEqual(submit_staged_question(staged, workspace_path=registry),
                             (target, question))
            self.assertEqual(submit_staged_question(staged, dry_run=True, workspace_path=registry),
                             (None, question))
            self.assertEqual(target.read_bytes(), original)
            changed = {**proposal, "answer": "不同答案"}
            staged.write_text(yaml.safe_dump(changed, allow_unicode=True), encoding="utf-8")
            for dry_run in (False, True):
                with self.assertRaises(ContractError):
                    submit_staged_question(staged, dry_run=dry_run, workspace_path=registry)
            self.assertEqual(target.read_bytes(), original)
            staged.write_text(yaml.safe_dump(proposal, allow_unicode=True), encoding="utf-8")
            retire_question(workspace.write_target("state.question_bank"), question["id"],
                            reason="测试停用", retired_on=date(2026, 10, 2))
            for dry_run in (False, True):
                with self.assertRaises(ContractError):
                    submit_staged_question(staged, dry_run=dry_run, workspace_path=registry)

    def test_submission_rejects_stale_hash_and_non_candidate_basis(self) -> None:
        entry = {
            "question_id": "math1-2025-01", "subject_id": "math1", "exam_year": 2025,
            "number": 1, "knowledge_point_weights": {PARENT: 1.0},
            "locator": {"page": 1}, "question_type": "single_choice", "marks": 2,
            "answer": "A", "answer_kind": "letter",
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root, entries=[entry])
            workspace = load_workspace(registry)
            _, digest = create_adapted_question_input(POINT, workspace_path=registry)
            package, _ = adapted_question_input_data(workspace, POINT)
            self.assertEqual(package["candidates"][0]["question_type"], "single_choice")
            staged = workspace.write_target("staging") / "question_bank/proposal.yaml"
            staged.parent.mkdir(parents=True)
            proposal = _question(1, basis="past_questions", based_on=["not-a-candidate"])
            staged.write_text(yaml.safe_dump({**proposal, "input_hash": digest},
                                             allow_unicode=True), encoding="utf-8")
            with self.assertRaises(ContractError):
                submit_staged_question(staged, workspace_path=registry)
            staged.write_text(yaml.safe_dump({**proposal, "based_on": ["math1-2025-01"],
                                              "input_hash": digest},
                                             allow_unicode=True), encoding="utf-8")
            entry["locator"] = {"page": 9}
            index_path = root / "indexes/questions.json"
            index_path.write_text(json.dumps({"entries": [entry]}), encoding="utf-8")
            with self.assertRaises(ContractError):
                submit_staged_question(staged, workspace_path=registry)

    def test_tracking_node_is_not_a_learnable_target(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            with self.assertRaises(ContractError):
                adapted_question_input_data(load_workspace(registry), "math1.demo.tracker")

    def test_review_questions_reads_qb_references_from_history(self) -> None:
        # sol 268 F1: completions record "qb:<id>"; 01 and 02 used, so 03 is next.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            workspace = load_workspace(registry)
            item = validate_review_item({
                "review_id": "review-low", "revision": 1, "subject_id": "math1",
                "knowledge_point_id": POINT, "title": "演示条目", "granularity": "concept",
                "state": "queued", "estimated_minutes": 10, "introduced_on": "2026-09-01",
                "due_date": "2026-10-01", "last_reviewed_on": None,
                "schedule": {"mode": "fixed_bootstrap", "phase": 1, "interval_days": 3,
                              "ease_factor": 2.5, "repetitions": 1, "lapses": 0},
                "defer_count": 0, "last_quality": None, "self_rating": None,
            })
            ReviewShardStore(workspace.write_target("state.review_queue")).write([item])
            bank = workspace.write_target("state.question_bank")
            for sequence in (1, 2, 3):
                append_question(bank, _question(sequence))
            store = CompletionStore(workspace.write_target("state.plans"))
            for day, sequence in ((date(2026, 9, 28), 1), (date(2026, 9, 29), 2)):
                store.write_completion_event(CompletionEvent(day, (ReviewCompletion(
                    "review-low", day, check="exercise", outcome="correct",
                    question_ref=question_ref(f"qb-{POINT}-{sequence:02d}"),
                ),)))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = review_questions_main([
                    "--date", "2026-10-01", "--workspace", str(registry), "--json",
                ])
            self.assertEqual(code, 0)
            review = json.loads(output.getvalue())["reviews"][0]
            self.assertEqual(review["question_ref"], f"qb:qb-{POINT}-03")

    def test_unquoted_yaml_date_is_accepted_and_stored_as_iso_string(self) -> None:
        # sol 268 F2: the spec / prompt example writes created_on as a YAML date.
        raw = yaml.safe_load(yaml.safe_dump(_question(1)).replace(
            "created_on: '2026-10-01'", "created_on: 2026-10-01"))
        self.assertIsInstance(raw["created_on"], date)
        self.assertEqual(validate_question(raw)["created_on"], "2026-10-01")

    def test_review_questions_uses_tier_and_excludes_completed_question(self) -> None:
        entries = [
            {"question_id": f"math1-2025-0{number}", "subject_id": "math1",
             "exam_year": 2025, "number": number,
             "knowledge_point_weights": {POINT: 1.0}, "locator": {"page": number}}
            for number in (1, 2)
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root, entries=entries)
            workspace = load_workspace(registry)
            item = validate_review_item({
                "review_id": "review-one", "revision": 1, "subject_id": "math1",
                "knowledge_point_id": POINT, "title": "演示条目", "granularity": "concept",
                "state": "queued", "estimated_minutes": 10, "introduced_on": "2026-09-01",
                "due_date": "2026-10-01", "last_reviewed_on": None,
                "schedule": {"mode": "sm2_lite", "phase": 5, "interval_days": 7,
                              "ease_factor": 2.5, "repetitions": 2, "lapses": 0},
                "defer_count": 0, "last_quality": None, "self_rating": None,
            })
            ReviewShardStore(workspace.write_target("state.review_queue")).write([item])
            CompletionStore(workspace.write_target("state.plans")).write_completion_event(
                CompletionEvent(date(2026, 9, 30), (ReviewCompletion(
                    "review-one", date(2026, 9, 30), check="past_question", outcome="incorrect",
                    question_ref="math1-2025-01",
                ),))
            )
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = review_questions_main([
                    "--date", "2026-10-01", "--workspace", str(registry), "--json",
                ])
            payload = json.loads(output.getvalue())
            self.assertEqual(code, 0)
            review = payload["reviews"][0]
            self.assertEqual(review["level"], "progressing")
            self.assertEqual(review["question_ref"], "math1-2025-02")
            self.assertEqual(review["check"], "past_question")

    def test_cli_generates_input_and_submits_adapted_question(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = planner_input_main([
                    "--kind", "adapted-questions", "--knowledge-point", PARENT,
                    "--workspace", str(registry),
                ])
            self.assertEqual(code, 0)
            lines = output.getvalue().splitlines()
            input_path = Path(lines[0].removeprefix("input: "))
            digest = lines[1].removeprefix("input_hash: ")
            proposal = {
                **_question(1, knowledge_point_id=PARENT, id=f"qb-{PARENT}-01"),
                "input_hash": digest,
            }
            staged = root / "staging/question_bank/proposal.yaml"
            staged.parent.mkdir(parents=True)
            staged.write_text(yaml.safe_dump(proposal, allow_unicode=True), encoding="utf-8")
            before = root / "data/personal/question_bank"
            self.assertFalse(before.exists())
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = question_bank_main([
                    "submit", "--from-staging", str(staged), "--dry-run",
                    "--workspace", str(registry),
                ])
            self.assertEqual(code, 0)
            self.assertFalse(before.exists())
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = question_bank_main([
                    "submit", "--from-staging", str(staged), "--workspace", str(registry),
                ])
            self.assertEqual(code, 0)
            self.assertTrue((before / PARENT / f"qb-{PARENT}-01.yaml").is_file())
            self.assertTrue(input_path.is_file())

    def test_submit_without_question_bank_registration_exits_two(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root, register_bank=False)
            _, digest = create_adapted_question_input(PARENT, workspace_path=registry)
            staged = root / "staging/question_bank/proposal.yaml"
            staged.parent.mkdir(parents=True)
            proposal = {
                **_question(1, knowledge_point_id=PARENT, id=f"qb-{PARENT}-01"),
                "input_hash": digest,
            }
            staged.write_text(yaml.safe_dump(proposal, allow_unicode=True), encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = question_bank_main([
                    "submit", "--from-staging", str(staged), "--workspace", str(registry),
                ])
            self.assertEqual(code, 2)
            self.assertIn("state.question_bank", stderr.getvalue())

    def test_review_questions_learned_uses_adapted_question_and_missing_bank_message(self) -> None:
        for registered in (True, False):
            with self.subTest(registered=registered), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                registry = _workspace(root, register_bank=registered)
                workspace = load_workspace(registry)
                item = validate_review_item({
                    "review_id": "review-learned", "revision": 1, "subject_id": "math1",
                    "knowledge_point_id": POINT, "title": "演示条目", "granularity": "concept",
                    "state": "queued", "estimated_minutes": 10, "introduced_on": "2026-09-01",
                    "due_date": "2026-10-01", "last_reviewed_on": None,
                    "schedule": {"mode": "fixed_bootstrap", "phase": 1, "interval_days": 3,
                                  "ease_factor": 2.5, "repetitions": 1, "lapses": 0},
                    "defer_count": 0, "last_quality": None, "self_rating": None,
                })
                ReviewShardStore(workspace.write_target("state.review_queue")).write([item])
                if registered:
                    append_question(workspace.write_target("state.question_bank"), _question(1))
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = review_questions_main([
                        "--date", "2026-10-01", "--workspace", str(registry), "--json",
                    ])
                self.assertEqual(code, 0)
                review = json.loads(output.getvalue())["reviews"][0]
                if registered:
                    self.assertEqual(review["question_level"], "adapted")
                    self.assertEqual(review["check"], "exercise")
                    self.assertEqual(review["question_ref"], f"qb:qb-{POINT}-01")
                else:
                    self.assertEqual(review["status"], "未登记题库")

    def test_review_questions_reports_missing_question_when_bank_and_candidates_are_empty(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            workspace = load_workspace(registry)
            item = validate_review_item({
                "review_id": "review-empty", "revision": 1, "subject_id": "math1",
                "knowledge_point_id": POINT, "title": "演示条目", "granularity": "concept",
                "state": "queued", "estimated_minutes": 10, "introduced_on": "2026-09-01",
                "due_date": "2026-10-01", "last_reviewed_on": None,
                "schedule": {"mode": "sm2_lite", "phase": 5, "interval_days": 7,
                              "ease_factor": 2.5, "repetitions": 2, "lapses": 0},
                "defer_count": 0, "last_quality": None, "self_rating": None,
            })
            ReviewShardStore(workspace.write_target("state.review_queue")).write([item])
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = review_questions_main([
                    "--date", "2026-10-01", "--workspace", str(registry), "--json",
                ])
            self.assertEqual(code, 0)
            review = json.loads(output.getvalue())["reviews"][0]
            self.assertEqual(review["status"], "缺题")

    def test_retired_question_review_message_and_text_hint(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            workspace = load_workspace(registry)
            item = validate_review_item({
                "review_id": "review-retired", "revision": 1, "subject_id": "math1",
                "knowledge_point_id": POINT, "title": "演示条目", "granularity": "concept",
                "state": "queued", "estimated_minutes": 10, "introduced_on": "2026-09-01",
                "due_date": "2026-10-01", "last_reviewed_on": None,
                "schedule": {"mode": "fixed_bootstrap", "phase": 1, "interval_days": 3,
                              "ease_factor": 2.5, "repetitions": 1, "lapses": 0},
                "defer_count": 0, "last_quality": None, "self_rating": None,
            })
            ReviewShardStore(workspace.write_target("state.review_queue")).write([item])
            bank = workspace.write_target("state.question_bank")
            append_question(bank, _question(1))
            retire_question(bank, f"qb-{POINT}-01", "错误", "2026-10-01")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = review_questions_main([
                    "--date", "2026-10-01", "--workspace", str(registry), "--json",
                ])
            self.assertEqual(code, 0)
            payload = json.loads(output.getvalue())
            review = payload["reviews"][0]
            self.assertIn("缺改编题：先生成", review["status"])
            self.assertIn("该点改编题已全部停用", review["status"])
            self.assertEqual(set(payload), {"date", "reviews"})
            self.assertEqual(set(review), {
                "review_id", "knowledge_point_id", "title", "level", "status",
                "generation_command",
            })

            # An active adapted question gets the retire instruction only in text output.
            append_question(bank, _question(2))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = review_questions_main([
                    "--date", "2026-10-01", "--workspace", str(registry),
                ])
            self.assertEqual(code, 0)
            self.assertIn(
                "有问题可停用：py -3.12 -m ky question-bank retire --question "
                f'qb-{POINT}-02 --reason "替换为原因" --date 2026-10-01',
                output.getvalue(),
            )


# Last commit before M50-A2: the input package has no ``levels`` / ``next_sequence`` yet.
LEVELS_INPUT_BASELINE = "6aabf3a74693d2bb3018a19c33c2c66fc22c40bf"
_PAST_ENTRY = {
    "question_id": "math1-2025-01", "subject_id": "math1", "exam_year": 2025, "number": 1,
    "knowledge_point_weights": {PARENT: 1.0}, "locator": {"page": 1},
    "question_type": "single_choice", "marks": 2, "answer": "A", "answer_kind": "letter",
}


def _stage(workspace, name: str, proposal: dict) -> Path:
    path = workspace.write_target("staging") / "question_bank" / f"{name}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(proposal, allow_unicode=True), encoding="utf-8")
    return path


class TaughtLessonsInputTests(unittest.TestCase):
    def test_input_includes_only_one_point_and_its_descendants(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            workspace = load_workspace(_workspace(Path(temporary)))
            lessons = [
                {"date": "2026-11-01", "title": "child", "knowledge_point_ids": [POINT],
                 "goals": "能解释一个基础概念。"},
                {"date": "2026-11-02", "title": "other",
                 "knowledge_point_ids": ["math1.demo.tracker"], "goals": None},
                {"date": "2026-11-03", "title": "parent", "knowledge_point_ids": [PARENT],
                 "goals": None},
            ]
            package, _ = adapted_question_input_data(workspace, PARENT, taught_lessons=lessons)
            self.assertEqual(package["taught_lessons"], [
                {"date": "2026-11-01", "title": "child", "goals": "能解释一个基础概念。"},
                {"date": "2026-11-03", "title": "parent", "goals": None},
            ])
            package, _ = adapted_question_input_data(workspace, POINT, taught_lessons=lessons[1:])
            self.assertEqual(package["taught_lessons"], [])

    def test_taught_lessons_is_validated_before_reads(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = load_workspace(_workspace(root))
            with patch("ky.question_bank.port.load_knowledge_points") as read_tree:
                with self.assertRaises(ContractError) as caught:
                    adapted_question_input_data(workspace, POINT, taught_lessons=())
                self.assertEqual(caught.exception.path, "taught_lessons")
                read_tree.assert_not_called()
            with self.assertRaises(ContractError) as caught:
                create_adapted_question_input(
                    POINT, workspace_path=root / "missing.yaml", taught_lessons=(),
                )
            self.assertEqual(caught.exception.path, "taught_lessons")

    def test_new_lesson_does_not_make_existing_input_stale(self) -> None:
        from ky.daily_learning_content import lesson_titles
        from tests.contract.test_daily_learning_content import (
            LESSON_GOALS, lesson_task, write_content,
        )

        first = date(2026, 11, 1)
        second = first + timedelta(days=1)
        before = second + timedelta(days=1)
        for levels in (None, ("basic",)):
            with self.subTest(levels=levels), tempfile.TemporaryDirectory() as temporary:
                registry = _workspace(Path(temporary), register_bank=False)
                document = yaml.safe_load(registry.read_text(encoding="utf-8"))
                document["state"].update(question_bank="state/questions",
                                         daily_learning_content="state/content")
                registry.write_text(yaml.safe_dump(document), encoding="utf-8")
                workspace = load_workspace(registry)
                task = {**lesson_task(), "knowledge_point_ids": [POINT]}
                write_content(workspace, first, stage_key="stage", task=task)
                path, digest = create_adapted_question_input(
                    POINT, levels=levels, workspace_path=registry,
                    taught_lessons=lesson_titles(workspace, before),
                )
                package = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(package["taught_lessons"], [
                    {"date": first.isoformat(), "title": task["title"], "goals": LESSON_GOALS},
                ])
                staged = _stage(workspace, "first", {**_question(1), "input_hash": digest})
                write_content(workspace, second, stage_key="stage", task=task)
                stored, _ = submit_staged_question(staged, workspace_path=registry)
                self.assertEqual(stored, workspace.question_bank / POINT / f"qb-{POINT}-01.yaml")


class LevelsInputTests(unittest.TestCase):
    """M50-A2: one input package for several levels (contracts/question_bank.md §4.1)."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name)
        self.registry = _workspace(self.root)
        self.workspace = load_workspace(self.registry)
        self.bank = self.workspace.write_target("state.question_bank")

    def _proposals(self, digest: str, levels, first: int) -> dict[str, dict]:
        return {level: {**_question(first + index, difficulty=level), "input_hash": digest}
                for index, level in enumerate(levels)}

    def test_levels_are_validated_first_with_the_levels_path(self) -> None:
        bad = ((), [], "basic", ("hard",), ("basic", "basic"), (1,), ["basic"], ("Basic",))
        for levels in bad:
            for point in (POINT, "math1.demo.tracker"):
                with self.subTest(levels=levels, point=point), self.assertRaises(
                    ContractError,
                ) as caught:
                    adapted_question_input_data(self.workspace, point, levels)
                self.assertEqual(caught.exception.path, "levels")
        with self.assertRaises(ContractError) as caught:
            create_adapted_question_input(POINT, levels=("hard",),
                                          workspace_path=self.root / "missing.yaml")
        self.assertEqual(caught.exception.path, "levels")

    def test_levels_are_ordered_shallow_to_deep_and_next_sequence_is_added(self) -> None:
        package, digest = adapted_question_input_data(
            self.workspace, POINT, ("advanced", "basic"))
        self.assertEqual(package["levels"], ["basic", "advanced"])
        self.assertEqual(package["next_sequence"], 1)
        same, same_digest = adapted_question_input_data(
            self.workspace, POINT, ("basic", "advanced"))
        self.assertEqual((package, digest), (same, same_digest))

    def test_next_sequence_counts_retired_questions(self) -> None:
        for sequence in (1, 2, 3):
            append_question(self.bank, _question(sequence))
        retire_question(self.bank, f"qb-{POINT}-03", "停用", "2026-10-01")
        package, _ = adapted_question_input_data(self.workspace, POINT, _LEVELS)
        self.assertEqual(package["next_sequence"], 4)

    def test_levels_need_a_registered_bank_and_free_sequence_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            other = load_workspace(_workspace(Path(temporary), register_bank=False))
            with self.assertRaises(ContractError) as caught:
                adapted_question_input_data(other, POINT, _LEVELS)
            self.assertEqual(caught.exception.path, "state.question_bank")
            # Without levels the old behaviour needs no bank.
            adapted_question_input_data(other, POINT)
        with patch("ky.question_bank.port._next_sequence", return_value=98):
            with self.assertRaises(ContractError) as caught:
                adapted_question_input_data(self.workspace, POINT, _LEVELS)
        self.assertEqual(caught.exception.path, "knowledge_point_id")

    def test_input_without_levels_equals_the_fixed_baseline(self) -> None:
        from tests._baseline_harness import fixed_source, legacy_storage_imports, load_isolated

        source = fixed_source(
            ROOT, LEVELS_INPUT_BASELINE, "ky/question_bank/port.py",
            lambda data: b"next_sequence" not in data and b"_checked_levels" not in data,
        )
        with legacy_storage_imports(ROOT, "atomic"):
            old = load_isolated(source, "question_bank_port")
        for entries in ([], [_PAST_ENTRY]):
            with tempfile.TemporaryDirectory() as temporary:
                workspace = load_workspace(_workspace(Path(temporary), entries=entries))
                for point in (POINT, PARENT):
                    with self.subTest(entries=len(entries), point=point):
                        self.assertEqual(old.adapted_question_input_data(workspace, point),
                                         adapted_question_input_data(workspace, point))
                        self.assertEqual(
                            old.adapted_question_input_data(workspace, point),
                            adapted_question_input_data(workspace, point, None))

    def test_cli_without_levels_equals_the_fixed_baseline(self) -> None:
        from tests._baseline_harness import fixed_source, legacy_storage_imports, load_isolated

        port_source = fixed_source(
            ROOT, LEVELS_INPUT_BASELINE, "ky/question_bank/port.py",
            lambda data: b"next_sequence" not in data,
        )
        main_source = fixed_source(
            ROOT, LEVELS_INPUT_BASELINE, "ky/__main__.py",
            lambda data: b"--levels" not in data and b"def planner_input_main" in data,
        )
        # AGENTS.md 12a: the archived CLI imports ky.workspace_catalog (moved to
        # ky.daily_learning_content.module_catalog) and legacy CLIs removed in 1982b88.
        import types
        import ky.daily_learning_content.module_catalog as module_catalog

        def _removed_cli(*_args, **_kwargs):
            raise RuntimeError("legacy CLI package was removed in 1982b88")

        stubs = {"ky.workspace_catalog": module_catalog}
        for pkg_name, entry_name in (
            ("ky.charts", "chart_main"),
            ("ky.daily_routine", "daily_routine_main"),
            ("ky.daily_run", "daily_run_main"),
            ("ky.gap_fill", "gap_fill_main"),
            ("ky.stage_quiz", "stage_quiz_main"),
            ("ky.web", "web_main"),
        ):
            pkg = types.ModuleType(pkg_name)
            cli = types.ModuleType(f"{pkg_name}.cli")
            setattr(cli, entry_name, _removed_cli)
            pkg.cli = cli
            stubs[pkg_name] = pkg
            stubs[f"{pkg_name}.cli"] = cli
        with patch.dict("sys.modules", stubs):
            with legacy_storage_imports(ROOT, "route_store"):
                old_main = load_isolated(main_source, "main")
                old_port = load_isolated(port_source, "question_bank_port")
        old_main.create_adapted_question_input = old_port.create_adapted_question_input
        arguments = ["--kind", "adapted-questions", "--knowledge-point", POINT,
                     "--workspace", str(self.registry)]
        results = []
        for main in (old_main.planner_input_main, planner_input_main):
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main(list(arguments))
            written = sorted(path.relative_to(self.root).as_posix()
                             for path in (self.root / "staging" / "inputs").iterdir())
            contents = [path.read_bytes() for path in
                        sorted((self.root / "staging" / "inputs").iterdir())]
            results.append((code, stdout.getvalue(), stderr.getvalue(), written, contents))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0][0], 0)

    def test_three_levels_submit_in_order_from_one_package(self) -> None:
        path, digest = create_adapted_question_input(
            POINT, levels=_LEVELS, workspace_path=self.registry)
        package = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((package["levels"], package["next_sequence"]), (list(_LEVELS), 1))
        proposals = self._proposals(digest, _LEVELS, package["next_sequence"])
        staged = {level: _stage(self.workspace, level, raw) for level, raw in proposals.items()}
        for index, level in enumerate(_LEVELS, 1):
            stored, question = submit_staged_question(
                staged[level], workspace_path=self.registry)
            self.assertEqual(stored, self.bank / POINT / f"qb-{POINT}-{index:02d}.yaml")
            self.assertEqual(question["difficulty"], level)
        self.assertEqual([item["difficulty"] for item in load_question_bank(self.bank)],
                         list(_LEVELS))

    def test_out_of_order_submission_is_refused_by_the_sequence_rule(self) -> None:
        _, digest = create_adapted_question_input(
            POINT, levels=_LEVELS, workspace_path=self.registry)
        proposals = self._proposals(digest, _LEVELS, 1)
        staged = _stage(self.workspace, "second", proposals[_LEVELS[1]])
        with self.assertRaisesRegex(ContractError, "expected next question id"):
            submit_staged_question(staged, workspace_path=self.registry)
        self.assertEqual(load_question_bank(self.bank), ())

    def test_difficulty_must_be_one_of_the_package_levels(self) -> None:
        wanted = (_LEVELS[0], _LEVELS[2])
        _, digest = create_adapted_question_input(
            POINT, levels=wanted, workspace_path=self.registry)
        staged = _stage(self.workspace, "wrong", {
            **_question(1, difficulty=_LEVELS[1]), "input_hash": digest})
        with self.assertRaises(ContractError) as caught:
            submit_staged_question(staged, workspace_path=self.registry)
        self.assertEqual(caught.exception.path, "difficulty")

    def test_a_changed_input_makes_every_proposal_stale(self) -> None:
        _, digest = create_adapted_question_input(
            POINT, levels=_LEVELS, workspace_path=self.registry)
        staged = _stage(self.workspace, "first", {
            **_question(1), "input_hash": digest})
        index = self.root / "indexes" / "questions.json"
        index.write_text(json.dumps({"entries": [_PAST_ENTRY]}), encoding="utf-8")
        with self.assertRaises(ContractError) as caught:
            submit_staged_question(staged, workspace_path=self.registry)
        self.assertEqual(caught.exception.path, "input_hash")
        self.assertEqual(load_question_bank(self.bank), ())

    def test_cli_levels_option(self) -> None:
        base = ["--kind", "adapted-questions", "--knowledge-point", POINT,
                "--workspace", str(self.registry)]
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = planner_input_main([*base, "--levels", "advanced,basic"])
        self.assertEqual(code, 0)
        written = Path(stdout.getvalue().splitlines()[0].removeprefix("input: "))
        self.assertEqual(json.loads(written.read_text(encoding="utf-8"))["levels"],
                         ["basic", "advanced"])
        self.assertTrue(written.name.startswith(f"adapted--{POINT}--"))
        for levels in ("hard", "basic,basic", ""):
            stderr = io.StringIO()
            with self.subTest(levels=levels), contextlib.redirect_stderr(stderr):
                self.assertEqual(planner_input_main([*base, "--levels", levels]), 2)
            self.assertIn("levels", stderr.getvalue())
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = planner_input_main(["--kind", "day", "--date", "2026-11-10",
                                       "--levels", "basic", "--workspace", str(self.registry)])
        self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
