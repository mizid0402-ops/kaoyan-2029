"""M81 contract tests (contracts/requirement_graph.md) using synthetic fixtures only."""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict
from io import StringIO
from pathlib import Path

from ky.__main__ import main
from ky.knowledge import KnowledgePoint, learnable_tree
from ky.models import ContractError
from ky.requirement_graph import (
    CoverageGaps, RequirementGraph, SolutionTrace, coverage_gaps, trace, validate_graph,
)
from ky.workspace import WORKSPACE_FILENAME

SUBJECT = "subja"
UNREGISTERED = "subjb"
GRAMMAR = "numbered_chapters"
TARGET = "t.cache-conflict.s3"
LINE = "r.cache.line-index"
OFFSET = "r.cache.offset"
BLOCK = "r.cache.block-number"
TAG = "r.cache.tag"
TRACKER = f"{SUBJECT}.tracker.subject"
SECTION = f"{SUBJECT}.cache.chapter-01.section-01"


def _point(point_id: str, scope: str) -> KnowledgePoint:
    return KnowledgePoint(point_id, point_id, "raw", "manual", (), None, (), (), None, 1, scope)


def _points() -> tuple[KnowledgePoint, ...]:
    return (
        _point(TRACKER, "subject"),
        _point(SECTION.rsplit(".", 1)[0], "chapter"),
        _point(SECTION, "section"),
        _point(f"{SECTION}.item-01", "item"),
        _point(f"{SECTION}.item-02", "item"),
        _point(f"{SECTION}.item-03", "item"),
    )


def _edge(requirement: str, why: str) -> dict:
    return {"requirement": requirement, "why": why}


def _requirement(
    req_id: str, point: str, action: str, anchor: str, *prerequisites: dict,
) -> dict:
    return {
        "id": req_id, "knowledge_point_id": point, "action": action,
        "condition": "Address and cache parameters are given", "hints": "none",
        "pass_anchor": anchor, "prerequisites": list(prerequisites),
    }


def _graph() -> dict:
    return {
        "schema_version": 1, "kind": "requirement_graph", "subject_id": SUBJECT,
        "graph_id": "cache-demo", "revision": 1,
        "requirements": [
            _requirement(LINE, SECTION, "Compute the line index", "Show the correct index",
                         _edge(BLOCK, "Modulo uses the block number"),
                         _edge(OFFSET, "Identify the offset to ignore")),
            _requirement(OFFSET, f"{SECTION}.item-03", "Find the offset width", "Show bit count"),
            _requirement(BLOCK, f"{SECTION}.item-01", "Find the block number", "Show division"),
            _requirement(TAG, f"{SECTION}.item-02", "Split the address into fields",
                         "Mark the index bits", _edge(OFFSET, "Place the offset boundary")),
        ],
        "targets": [{
            "id": TARGET, "source": {"question_ref": "exam:fixture-cache", "step": 3},
            "task": "Determine whether the addresses still conflict after resizing blocks",
            "verification": "unchecked",
            "solutions": [
                {"id": "main", "requires": [_edge(LINE, "Compare line indexes")]},
                {"id": "bits", "requires": [_edge(TAG, "Compare index bits")]},
            ],
        }],
    }


def _workspace(root: Path, points: tuple[KnowledgePoint, ...]) -> Path:
    tree = root / "tree.yaml"
    tree.write_text(json.dumps([
        {"knowledge_point_id": point.knowledge_point_id, "title": point.title,
         "status": point.status, "source_kind": point.source_kind, "scope": point.scope,
         "sources": [{"path": "fixture.txt", "sha256": "0" * 64, "locator": {"line": 1}}]}
        for point in points
    ]), encoding="utf-8")
    path = root / WORKSPACE_FILENAME
    path.write_text(json.dumps({
        "schema_version": 2,
        "subjects": {SUBJECT: {"name": "A", "tree_grammar": GRAMMAR},
                     UNREGISTERED: {"name": "B"}},
        "reference": {
            "knowledge_trees": {SUBJECT: tree.name}, "exam_indexes": {},
            "topic_weights": "reference/weights.json", "vocabulary_db": "reference/cards.sqlite",
            "ledger": "reference/ledger.yaml",
        },
        "materials": {"raw_root": "raw"},
        "state": {"review_queue": "state/queue", "plans": "state/plans"},
        "staging": "staging", "projection": "projection.sqlite",
    }), encoding="utf-8")
    return path


class RequirementGraphTests(unittest.TestCase):
    def setUp(self) -> None:
        self.points = _points()
        self.tree = learnable_tree(self.points, GRAMMAR)
        self.raw = _graph()

    def _validate(self) -> RequirementGraph:
        return validate_graph(self.raw, subject_id=SUBJECT, tree=self.tree)

    def _rejected(self, path: str) -> ContractError:
        with self.assertRaises(ContractError) as caught:
            self._validate()
        self.assertEqual(caught.exception.path, path)
        return caught.exception

    def test_keeps_fields_and_file_order(self) -> None:
        self.assertEqual(json.loads(json.dumps(asdict(self._validate()))), self.raw)

    def test_traces_each_solution_in_layer_order(self) -> None:
        graph = self._validate()
        self.assertEqual(trace(graph, TARGET), (
            SolutionTrace("main", (OFFSET, BLOCK, LINE), (OFFSET, BLOCK)),
            SolutionTrace("bits", (OFFSET, TAG), (OFFSET,)),
        ))
        self.assertEqual(trace(graph, TARGET, verified={OFFSET, BLOCK}), (
            SolutionTrace("main", (LINE,), (LINE,)),
            SolutionTrace("bits", (TAG,), (TAG,)),
        ))
        # Verifying a requirement prunes its prerequisites only on that path.
        self.assertEqual(trace(graph, TARGET, verified={LINE}), (
            SolutionTrace("main", (), ()), SolutionTrace("bits", (OFFSET, TAG), (OFFSET,)),
        ))
        self.assertEqual(trace(graph, TARGET, verified={row.id for row in graph.requirements}), (
            SolutionTrace("main", (), ()), SolutionTrace("bits", (), ()),
        ))

    def test_rejects_cycle_with_edge_path_and_cycle_ids(self) -> None:
        self.raw["requirements"][2]["prerequisites"] = [_edge(LINE, "Cycle")]
        with self.assertRaises(ContractError) as caught:
            self._validate()
        exc = caught.exception
        self.assertIn(exc.path, {
            "requirements[0].prerequisites[0].requirement",
            "requirements[2].prerequisites[0].requirement",
        })
        self.assertIn(LINE, exc.message)
        self.assertIn(BLOCK, exc.message)

    def test_rejects_dangling_refs_and_repeated_edges(self) -> None:
        prereqs = self.raw["requirements"][0]["prerequisites"]
        prereqs.append(prereqs[0])
        self._rejected("requirements[0].prerequisites[2].requirement")
        prereqs.pop()
        solutions = self.raw["targets"][0]["solutions"]
        solutions[1]["requires"].append(_edge(TARGET, "Not a requirement"))
        self._rejected("targets[0].solutions[1].requires[1].requirement")

    def test_rejects_duplicate_ids(self) -> None:
        self.raw["requirements"][1]["id"] = LINE
        self._rejected("requirements[1].id")
        self.raw["requirements"][1]["id"] = OFFSET
        self.raw["targets"][0]["id"] = LINE
        self._rejected("targets[0].id")
        self.raw["targets"][0]["id"] = TARGET
        self.raw["targets"][0]["solutions"][1]["id"] = "main"
        self._rejected("targets[0].solutions[1].id")

    def test_rejects_unknown_and_missing_fields(self) -> None:
        source = self.raw["targets"][0]["source"]
        source["page"] = 1
        self._rejected("targets[0].source.page")
        del source["page"]
        del source["step"]
        self._rejected("targets[0].source.step")

    def test_rejects_unknown_and_tracker_points(self) -> None:
        for point_id in ("missing", TRACKER):
            with self.subTest(point_id=point_id):
                self.raw["requirements"][0]["knowledge_point_id"] = point_id
                self._rejected("requirements[0].knowledge_point_id")

    def test_rejects_subject_mismatch_boolean_revision_and_empty_requires(self) -> None:
        self.raw["subject_id"] = UNREGISTERED
        self._rejected("subject_id")
        self.raw["subject_id"] = SUBJECT
        self.raw["revision"] = True
        self._rejected("revision")
        self.raw["revision"] = 1
        self.raw["targets"][0]["solutions"][1]["requires"] = []
        self._rejected("targets[0].solutions[1].requires")

    def test_trace_rejects_unknown_target_and_verified_ids(self) -> None:
        graph = self._validate()
        with self.assertRaises(ContractError) as target:
            trace(graph, "missing")
        self.assertEqual(target.exception.path, "target_id")
        with self.assertRaises(ContractError) as verified:
            trace(graph, TARGET, verified={TARGET})
        self.assertEqual(verified.exception.path, "verified")

    def _cli(self, command: str, *options: str, subject: str = SUBJECT) -> tuple[int, str, str]:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = _workspace(root, self.points)
            graph = root / "graph.yaml"
            graph.write_text(json.dumps(self.raw), encoding="utf-8")
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = main(["req-graph", command, "--subject", subject, "--graph", str(graph),
                               "--workspace", str(workspace), *options])
            return status, stdout.getvalue(), stderr.getvalue()

    def test_cli_check(self) -> None:
        status, out, err = self._cli("check")
        counts = len(self.raw["requirements"]), len(self.raw["targets"])
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(out, f"要求数: {counts[0]}，目标数: {counts[1]}\n")

    def test_cli_check_missing_tree(self) -> None:
        status, out, err = self._cli("check", subject=UNREGISTERED)
        self.assertEqual((status, out), (2, ""))
        self.assertTrue(err.startswith(f"reference.knowledge_trees.{UNREGISTERED}: "), err)

    def test_cli_trace_json(self) -> None:
        status, out, err = self._cli("trace", "--target", TARGET, "--verified", BLOCK, OFFSET,
                                     "--json")
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(json.loads(out), {"target": TARGET, "solutions": [
            {"solution_id": "main", "to_learn": [LINE], "entries": [LINE]},
            {"solution_id": "bits", "to_learn": [TAG], "entries": [TAG]},
        ]})

    def test_coverage_gaps_port_and_validation(self) -> None:
        graph = self._validate()
        result = coverage_gaps(graph, tree=self.tree)
        self.assertIsInstance(result, CoverageGaps)
        self.assertEqual(result.total_leaves, len(self.tree.leaves))
        self.assertEqual(set(result.covered_leaves) | set(result.uncovered_leaves),
                         set(self.tree.leaves))
        self.assertEqual(result.uncovered_leaves, ())
        with self.assertRaises(ContractError) as bad_graph:
            coverage_gaps("not-a-graph", tree=self.tree)  # type: ignore[arg-type]
        self.assertEqual(bad_graph.exception.path, "graph")
        with self.assertRaises(ContractError) as bad_tree:
            coverage_gaps(graph, tree="not-a-tree")  # type: ignore[arg-type]
        self.assertEqual(bad_tree.exception.path, "tree")

    def test_cli_gaps_text_and_json(self) -> None:
        extra_leaf = f"{SECTION}.item-99"
        self.points = (*self.points, _point(extra_leaf, "item"))
        status, out, err = self._cli("gaps", "--json")
        self.assertEqual((status, err), (0, ""))
        payload = json.loads(out)
        self.assertEqual(payload["subject_id"], SUBJECT)
        self.assertEqual(payload["total_leaves"], len(self.tree.leaves) + 1)
        self.assertEqual(payload["covered_count"], len(self.tree.leaves))
        self.assertEqual(payload["uncovered_count"], 1)
        self.assertEqual(payload["uncovered_leaves"], [
            {"knowledge_point_id": extra_leaf, "title": extra_leaf},
        ])
        status_txt, out_txt, err_txt = self._cli("gaps")
        self.assertEqual((status_txt, err_txt), (0, ""))
        self.assertIn(f"- {extra_leaf}: {extra_leaf}", out_txt)
