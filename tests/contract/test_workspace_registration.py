"""M0 tests for the candidate and write ports in ``contracts/workspace.md`` §6.6."""

from __future__ import annotations

import shutil
import json
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from ky.models import ContractError
from ky.workspace import WORKSPACE_FILENAME, load_workspace
from ky.workspace_registration import apply_registration, candidate_workspace, prepare_registration
from ky.workspace_registration_cli import subject_main


ROOT = Path(__file__).resolve().parents[2]
REGISTRY = b"""schema_version: 2
subjects:
  alpha: {name: Alpha}
reference:
  knowledge_trees: {}
  ledger: data/ledger.yaml
  paper_shapes:
    alpha: data/shape.yaml
  exam_indexes:
    alpha:
      - data/old.json  # keep the comment with the old entry
materials:
  raw_root: data/raw
products: {}
settings: {}
state:
  review_queue: data/queue
  plans: data/plans
staging: staging
projection: data/projection.sqlite
"""


def _touch(root: Path, relative: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


class WorkspaceRegistrationContractTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / WORKSPACE_FILENAME

    def test_candidate_replaces_shape_and_appends_indexes_in_memory(self) -> None:
        self.source.write_bytes(REGISTRY)
        workspace = load_workspace(self.source)
        shape_key = "reference.paper_shapes.alpha"
        index_key = "reference.exam_indexes.alpha"
        old_shape = _touch(self.root, "data/shape.yaml")
        old_index = _touch(self.root, "data/old.json")
        new_shape = _touch(self.root, "data/draft-shape.yaml")
        new_index = _touch(self.root, "data/draft-index.json")

        view = candidate_workspace(
            workspace,
            replace_paths={shape_key: new_shape},
            append_exam_indexes={"alpha": [new_index]},
        )

        self.assertEqual(view.require(shape_key), new_shape)
        self.assertEqual(view.require_all(index_key), (old_index, new_index))
        self.assertEqual(
            (view.root, view.source, view.sha256),
            (workspace.root, workspace.source, workspace.sha256),
        )
        self.assertEqual(workspace.require(shape_key), old_shape)
        self.assertEqual(workspace.require_all(index_key), (old_index,))
        self.assertEqual(self.source.read_bytes(), REGISTRY)

        with self.assertRaises(ContractError) as caught:
            candidate_workspace(workspace, replace_paths={"reference.ledger": new_shape})
        self.assertEqual(caught.exception.path, "reference.ledger")

    def test_flow_append_to_real_registry_only_inserts_bytes(self) -> None:
        shutil.copyfile(ROOT / WORKSPACE_FILENAME, self.source)
        workspace = load_workspace(self.source)
        subject, indexes = next(iter(workspace.exam_indexes.items()))
        key = f"reference.exam_indexes.{subject}"
        for path in indexes:
            _touch(self.root, path.relative_to(self.root).as_posix())
        relative = "data/exam_questions/draft-intake.json"
        new_index = _touch(self.root, relative)
        old = self.source.read_bytes()

        change = prepare_registration(workspace, append_exam_indexes={subject: [relative]})

        self.assertEqual(change.path, self.source)
        self.assertEqual(change.old_bytes, old)
        self.assertEqual(change.changed_keys, (key,))
        self.assertEqual(self.source.read_bytes(), old)
        first = indexes[0].relative_to(self.root).as_posix().encode()
        last = indexes[-1].relative_to(self.root).as_posix().encode()
        first_offset = old.index(first)
        column = first_offset - old.rfind(b"\n", 0, first_offset) - 1
        offset = old.index(last + b"]") + len(last)
        newline = b"\r\n" if b"\r\n" in old else b"\n"
        insertion = b"," + newline + b" " * column + relative.encode()
        self.assertEqual(change.new_bytes, old[:offset] + insertion + old[offset:])

        self.source.write_bytes(change.new_bytes)
        self.assertEqual(load_workspace(self.source).require_all(key), (*indexes, new_index))

    def test_block_append_and_new_weight_batches_preserve_existing_lines(self) -> None:
        old = REGISTRY.replace(b"\n", b"\r\n")
        self.source.write_bytes(old)
        workspace = load_workspace(self.source)
        change = prepare_registration(
            workspace,
            append_exam_indexes={"alpha": ["data/new.json"]},
            add_paths={"reference.weight_batches": "data/batches.yaml"},
        )

        before, after = old.split(b"\r\nmaterials:", 1)
        inserted = b"\r\n      - data/new.json\r\n  weight_batches: data/batches.yaml"
        self.assertEqual(change.new_bytes, before + inserted + b"\r\nmaterials:" + after)
        self.source.write_bytes(change.new_bytes)
        updated = load_workspace(self.source)
        self.assertEqual(updated.exam_indexes["alpha"][-1], self.root / "data/new.json")
        self.assertEqual(updated.weight_batches, self.root / "data/batches.yaml")

    def test_prepare_rejects_duplicate_index_and_already_registered_key(self) -> None:
        self.source.write_bytes(REGISTRY)
        workspace = load_workspace(self.source)
        with self.assertRaisesRegex(ContractError, "registered more than once"):
            prepare_registration(workspace, append_exam_indexes={"alpha": ["data/old.json"]})
        shape_key = "reference.paper_shapes.alpha"
        with self.assertRaises(ContractError) as caught:
            prepare_registration(workspace, add_paths={shape_key: "data/other.yaml"})
        self.assertEqual(caught.exception.path, shape_key)

    def test_apply_writes_once_and_rejects_conflicting_bytes(self) -> None:
        self.source.write_bytes(REGISTRY)
        workspace = load_workspace(self.source)
        change = prepare_registration(workspace, add_paths={
            "reference.weight_batches": "data/batches.yaml",
        })
        self.assertEqual(apply_registration(change), "written")
        self.assertEqual(self.source.read_bytes(), change.new_bytes)
        self.assertEqual(apply_registration(change), "already")

        conflict = change.old_bytes + b"# edited after prepare\n"
        self.source.write_bytes(conflict)
        with self.assertRaisesRegex(ContractError, "prepare again"):
            apply_registration(change)
        self.assertEqual(self.source.read_bytes(), conflict)

    def test_add_subject_quotes_names_and_rejects_existing_id(self) -> None:
        self.source.write_bytes(REGISTRY)
        workspace = load_workspace(self.source)
        change = prepare_registration(workspace, add_subjects={"beta": {
            "name": "经济学: 综合, 一", "question_source": "textbook_only",
            "tree_grammar": "flat",
        }})
        self.assertEqual(change.changed_keys, ("subjects.beta",))
        self.assertEqual(change.new_bytes.count(b"beta:"), 1)
        self.source.write_bytes(change.new_bytes)
        profile = load_workspace(self.source).subject_profiles["beta"]
        self.assertEqual((profile.name, profile.question_source, profile.tree_grammar),
                         ("经济学: 综合, 一", "textbook_only", "flat"))
        with self.assertRaisesRegex(ContractError, "already declared"):
            prepare_registration(load_workspace(self.source), add_subjects={
                "beta": {"name": "Beta", "question_source": "full_exam"},
            })

    def test_add_knowledge_tree_and_tree_grammar(self) -> None:
        self.source.write_bytes(REGISTRY)
        workspace = load_workspace(self.source)
        change = prepare_registration(workspace, add_paths={
            "reference.knowledge_trees.alpha": "data/alpha-tree.yaml",
        }, add_tree_grammar={"alpha": "flat"})
        self.source.write_bytes(change.new_bytes)
        updated = load_workspace(self.source)
        self.assertEqual(updated.knowledge_trees["alpha"], self.root / "data/alpha-tree.yaml")
        self.assertEqual(updated.subject_profiles["alpha"].tree_grammar, "flat")
        with self.assertRaises(ContractError):
            prepare_registration(updated, add_paths={
                "reference.knowledge_trees.alpha": "data/other.yaml",
            })
        with self.assertRaises(ContractError):
            prepare_registration(workspace, add_paths={
                "reference.knowledge_trees.unknown": "data/tree.yaml",
            })
        block_registry = REGISTRY.replace(
            b"  alpha: {name: Alpha}\n",
            b"  alpha: {name: Alpha, tree_grammar: flat}\n"
            b"  beta: {name: Beta, tree_grammar: flat}\n",
        ).replace(
            b"knowledge_trees: {}", b"knowledge_trees:\n    alpha: data/tree.yaml",
        )
        self.source.write_bytes(block_registry)
        block_workspace = load_workspace(self.source)
        block_change = prepare_registration(block_workspace, add_paths={
            "reference.knowledge_trees.beta": "data/beta-tree.yaml",
        })
        self.source.write_bytes(block_change.new_bytes)
        self.assertIn("beta", load_workspace(self.source).knowledge_trees)
        with self.assertRaises(ContractError):
            prepare_registration(load_workspace(self.source), add_tree_grammar={
                "alpha": "flat",
            })

    def test_add_textbook_view_and_mapping(self) -> None:
        self.source.write_bytes(REGISTRY)
        workspace = load_workspace(self.source)
        view = {
            "kind": "textbook_tree", "subject": "alpha", "description": "book tree",
            "files": {"tree": "data/book-tree.yaml"},
        }
        change = prepare_registration(workspace, add_views={"alpha_book": view})
        self.source.write_bytes(change.new_bytes)
        updated = load_workspace(self.source)
        mapping = prepare_registration(updated, add_paths={
            "supplementary.alpha_book.files.mapping": "data/mapping.yaml",
        })
        self.source.write_bytes(mapping.new_bytes)
        self.assertEqual(load_workspace(self.source).supplementary["alpha_book"].files["mapping"],
                         self.root / "data/mapping.yaml")
        with self.assertRaises(ContractError):
            prepare_registration(load_workspace(self.source), add_views={"wrong_kind": {
                "kind": "cross_year_tree", "subject": "alpha", "description": "x",
                "files": {"tree": "tree.yaml", "agreement": "agreement.yaml"},
            }})
        self.source.write_bytes(REGISTRY.replace(b"\n", b"\r\n"))
        workspace = load_workspace(self.source)
        batch = prepare_registration(workspace, add_views={
            "alpha_book": view,
            "alpha_notes": {**view, "files": {"tree": "data/notes-tree.yaml"}},
        })
        self.assertNotIn(b"\n", batch.new_bytes.replace(b"\r\n", b""))
        self.assertEqual(batch.new_bytes.count(b"\r\nsupplementary:"), 1)
        self.source.write_bytes(batch.new_bytes)
        self.assertEqual(
            tuple(load_workspace(self.source).supplementary), ("alpha_book", "alpha_notes"),
        )

    def test_candidate_adds_knowledge_tree_without_mutation(self) -> None:
        self.source.write_bytes(REGISTRY)
        workspace = load_workspace(self.source)
        path = self.root / "data/draft-tree.yaml"
        candidate = candidate_workspace(workspace, replace_paths={
            "reference.knowledge_trees.alpha": path,
        })
        self.assertEqual(candidate.knowledge_trees["alpha"], path)
        self.assertNotIn("alpha", workspace.knowledge_trees)

    def test_subject_cli_write_duplicate_and_usage_errors(self) -> None:
        self.source.write_bytes(REGISTRY)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = subject_main(["add", "--id", "beta", "--name", "Beta",
                                 "--question-source", "textbook_only",
                                 "--workspace", str(self.source)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["result"], "written")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(subject_main(["add", "--id", "beta", "--name", "Beta",
                                           "--question-source", "textbook_only",
                                           "--workspace", str(self.source)]), 2)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(subject_main(["add", "--id", "gamma", "--name", "Gamma"]), 3)
