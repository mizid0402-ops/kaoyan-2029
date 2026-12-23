"""M82 evidence contracts using synthetic requirement graphs and events."""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime
from io import StringIO
from pathlib import Path

from ky.__main__ import main
from ky.knowledge import KnowledgePoint
from ky.models import ContractError
from ky.requirement_graph import Edge, Requirement, RequirementGraph, Solution, Target, TargetSource
from ky.step_evidence import (
    AttemptEvidence, StepEvidenceLog, assess_attempt, load_log, locate_frontier, validate_log,
)
from ky.workspace import WORKSPACE_FILENAME


SUBJECT = "subja"
TARGET = "t.cache-conflict.s3"
GRAMMAR = "numbered_chapters"
SECTION = f"{SUBJECT}.cache.chapter-01.section-01"


def _points() -> tuple[KnowledgePoint, ...]:
    return tuple(KnowledgePoint(
        identifier, identifier, "raw", "manual", (), None, (), (), None, 1, scope,
    ) for identifier, scope in (
        (f"{SUBJECT}.tracker.subject", "subject"),
        (f"{SUBJECT}.cache.chapter-01", "chapter"),
        (SECTION, "section"),
        (f"{SECTION}.item-01", "item"),
    ))


def _workspace(root: Path, points: tuple[KnowledgePoint, ...]) -> Path:
    tree = root / "tree.yaml"
    tree.write_text(json.dumps([{
        "knowledge_point_id": point.knowledge_point_id, "title": point.title,
        "status": point.status, "source_kind": point.source_kind, "scope": point.scope,
        "sources": [{"path": "fixture.txt", "sha256": "0" * 64,
                    "locator": {"line": 1}}],
    } for point in points]), encoding="utf-8")
    path = root / WORKSPACE_FILENAME
    path.write_text(json.dumps({
        "schema_version": 2,
        "subjects": {SUBJECT: {"name": "A", "tree_grammar": GRAMMAR}},
        "reference": {"knowledge_trees": {SUBJECT: tree.name}, "exam_indexes": {},
                      "topic_weights": "reference/weights.json",
                      "vocabulary_db": "reference/cards.sqlite",
                      "ledger": "reference/ledger.yaml"},
        "materials": {"raw_root": "raw"},
        "state": {"review_queue": "state/queue", "plans": "state/plans"},
        "staging": "staging", "projection": "projection.sqlite",
    }), encoding="utf-8")
    return path


def _graph_file() -> dict:
    return {
        "schema_version": 1, "kind": "requirement_graph", "subject_id": SUBJECT,
        "graph_id": "graph-cli", "revision": 1,
        "requirements": [{
            "id": "r.cli", "knowledge_point_id": f"{SECTION}.item-01", "action": "compute",
            "condition": "given", "hints": "none", "pass_anchor": "correct",
            "prerequisites": [],
        }],
        "targets": [{
            "id": TARGET, "source": {"question_ref": "fixture", "step": 1},
            "task": "task", "verification": "unchecked",
            "solutions": [{"id": "main", "requires": [
                {"requirement": "r.cli", "why": "needed"},
            ]}],
        }],
    }


def _graph() -> RequirementGraph:
    requirements = (
        Requirement("r.base", "kp.base", "base", "given", "none", "base", ()),
        Requirement("r.left", "kp.left", "left", "given", "none", "left",
                    (Edge("r.base", "needed"),)),
        Requirement("r.right", "kp.right", "right", "given", "none", "right",
                    (Edge("r.base", "needed"),)),
        Requirement("r.final", "kp.final", "final", "given", "none", "final",
                    (Edge("r.left", "needed"), Edge("r.right", "needed"))),
    )
    target = Target("t.one", TargetSource("fixture", 1), "task", "unchecked", (
        Solution("main", (Edge("r.final", "finish"),)),
    ))
    return RequirementGraph(1, "requirement_graph", "subj", "graph", 1, requirements,
                           (target,))


def _raw(attempts: list[dict] | None = None) -> dict:
    return {"schema_version": 1, "kind": "step_evidence", "subject_id": "subj",
            "graph_id": "graph", "graph_revision": 1, "attempts": attempts or []}


def _attempt(
    identifier: str, requirement: str = "r.base", day: str = "2026-12-01", *,
    outcome: str = "correct", source: str = "learner_attempt", hints: bool = False,
    variant: str = "a", relation: str = "structurally_distinct", context: bool = False,
    target: str | None = None,
) -> dict:
    return {"id": identifier, "requirement_id": requirement, "date": day,
            "evidence_source": source, "outcome": outcome, "hints_used": hints,
            "variant_id": variant, "variant_relation": relation,
            "in_target_context": context, "target_id": target}


def _log(attempts: list[dict] | None = None) -> StepEvidenceLog:
    return validate_log(_raw(attempts), graph=_graph())


class StepEvidenceTests(unittest.TestCase):
    def test_frontier_moves_only_verified_branch_and_keeps_full_states(self) -> None:
        log = _log([
            _attempt("a", "r.left", "2026-12-01", variant="a"),
            _attempt("b", "r.left", "2026-12-02", variant="b", context=True,
                     target="t.one"),
        ])
        solution = locate_frontier(_graph(), log).targets[0].solutions[0]
        self.assertEqual(solution.to_learn, ("r.base", "r.right", "r.final"))
        self.assertEqual(solution.entries, ("r.base",))
        self.assertEqual(solution.requirement_states, (
            ("r.base", "unknown"), ("r.left", "verified"),
            ("r.right", "unknown"), ("r.final", "unknown"),
        ))

    def test_nonlearner_sources_never_qualify(self) -> None:
        rows = [_attempt(str(i), source=source) for i, source in enumerate(
            ("published", "assumed", "self_report", "target_final_only"))]
        statuses = []
        for row in rows:
            _, assessment, status = assess_attempt(_log(),
                AttemptEvidence(row["id"], row["requirement_id"], date.fromisoformat(row["date"]),
                    row["evidence_source"], row["outcome"], row["hints_used"], row["variant_id"],
                    row["variant_relation"], row["in_target_context"], row["target_id"]),
                graph=_graph())
            self.assertFalse(assessment.counts_for_pass)
            statuses.append(status.state)
        self.assertEqual(statuses, ["unknown"] * len(rows))

    def test_target_final_does_not_verify_prerequisites(self) -> None:
        events = [
            _attempt("a", "r.final", "2026-12-01", source="target_final_only",
                     context=True, target="t.one"),
            _attempt("b", "r.final", "2026-12-02", source="target_final_only", variant="b",
                     context=True, target="t.one"),
        ]
        report = locate_frontier(_graph(), _log(events))
        self.assertNotIn("r.base", report.verified)
        self.assertIn(("r.base", "unknown"), report.targets[0].solutions[0].requirement_states)
        self.assertEqual(report.targets[0].solutions[0].to_learn,
                         ("r.base", "r.left", "r.right", "r.final"))
        self.assertEqual(report.targets[0].solutions[0].entries, ("r.base",))

    def test_qualifying_pair_and_as_of(self) -> None:
        events = [_attempt("a", day="2026-12-01", variant="a"),
                  _attempt("b", day="2026-12-02", variant="b", context=True,
                           target="t.one")]
        self.assertEqual(locate_frontier(_graph(), _log(events)).statuses[0].state, "verified")
        self.assertEqual(locate_frontier(_graph(), _log(events), as_of=date(2026, 12, 1))
                         .statuses[0].state, "in_progress")

    def test_invalid_pairs_remain_in_progress(self) -> None:
        cases = (
            [_attempt("a", "r.base", "2026-12-01", variant="a"),
             _attempt("b", "r.base", "2026-12-01", variant="b", context=True,
                      target="t.one")],
            [_attempt("a", variant="a"),
             _attempt("b", "r.base", "2026-12-02", variant="a", context=True,
                      target="t.one")],
            [_attempt("a", relation="numeric_only"),
             _attempt("b", "r.base", "2026-12-02", variant="b", context=True,
                      target="t.one")],
            [_attempt("a", hints=True),
             _attempt("b", "r.base", "2026-12-02", variant="b", context=True,
                      target="t.one")],
            [_attempt("a", variant="a"),
             _attempt("b", "r.base", "2026-12-02", variant="b")],
        )
        for rows in cases:
            self.assertEqual(locate_frontier(_graph(), _log(rows)).statuses[0].state,
                             "in_progress")

    def test_failure_requires_new_evidence_and_retains_counts(self) -> None:
        events = [_attempt("a", day="2026-12-01", variant="a"),
                  _attempt("b", day="2026-12-02", variant="b", context=True,
                           target="t.one"),
                  _attempt("c", day="2026-12-03", outcome="incorrect"),
                  _attempt("d", day="2026-12-04", variant="c"),
                  _attempt("e", day="2026-12-05", variant="d", context=True,
                           target="t.one")]
        interrupted = locate_frontier(_graph(), _log(events[:3]))
        self.assertEqual(interrupted.statuses[0].state, "needs_retest")
        self.assertEqual(interrupted.statuses[0].total_attempts, 3)
        self.assertIn("r.base", interrupted.targets[0].solutions[0].to_learn)
        report = locate_frontier(_graph(), _log(events))
        status = report.statuses[0]
        self.assertEqual(status.state, "verified")
        self.assertEqual(status.total_attempts, len(events))
        self.assertEqual(status.failure_dates, (date(2026, 12, 3),))
        self.assertEqual(status.verified_on, date(2026, 12, 5))

    def test_date_order_and_same_day_failure(self) -> None:
        events = [_attempt("a", day="2026-12-02", variant="a"),
                  _attempt("b", day="2026-12-02", outcome="stuck", variant="b",
                           context=True, target="t.one"),
                  _attempt("c", day="2026-12-03", variant="c", context=True,
                           target="t.one")]
        first = locate_frontier(_graph(), _log(events))
        second = locate_frontier(_graph(), _log(list(reversed(events))))
        self.assertEqual(first, second)
        self.assertEqual(first.statuses[0].state, "in_progress")

    def test_validation_paths(self) -> None:
        invalid = _raw([_attempt("a", context=False, target="t.one")])
        with self.assertRaises(ContractError) as caught:
            validate_log(invalid, graph=_graph())
        self.assertEqual(caught.exception.path, "attempts[0].target_id")
        invalid = _raw([_attempt("a"), _attempt("a")])
        with self.assertRaises(ContractError) as caught:
            validate_log(invalid, graph=_graph())
        self.assertEqual(caught.exception.path, "attempts[1].id")
        invalid = _raw([_attempt("a", day="2026-2-01")])
        with self.assertRaises(ContractError) as caught:
            validate_log(invalid, graph=_graph())
        self.assertEqual(caught.exception.path, "attempts[0].date")
        invalid = _raw([_attempt("a")])
        invalid["attempts"][0]["hints_used"] = 1
        with self.assertRaises(ContractError) as caught:
            validate_log(invalid, graph=_graph())
        self.assertEqual(caught.exception.path, "attempts[0].hints_used")

    def test_load_log_wraps_invalid_yaml_date_with_source_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "evidence.yaml"
            path.write_text(
                "schema_version: 1\nkind: step_evidence\nsubject_id: subj\n"
                "graph_id: graph\ngraph_revision: 1\nattempts:\n"
                "  - id: a\n    requirement_id: r.base\n    date: 2026-02-30\n"
                "    evidence_source: learner_attempt\n    outcome: correct\n"
                "    hints_used: false\n    variant_id: a\n"
                "    variant_relation: structurally_distinct\n"
                "    in_target_context: false\n    target_id: null\n",
                encoding="utf-8",
            )
            with self.assertRaises(ContractError) as caught:
                load_log(path, graph=_graph())
        self.assertEqual(caught.exception.path, path.as_posix())
        self.assertIn("invalid evidence YAML:", caught.exception.message)

    def test_binding_references_and_target_selection(self) -> None:
        cases = (("subject_id", "other"), ("graph_id", "other"), ("graph_revision", 2))
        for field, value in cases:
            raw = _raw()
            raw[field] = value
            with self.subTest(field=field), self.assertRaises(ContractError) as caught:
                validate_log(raw, graph=_graph())
            self.assertEqual(caught.exception.path, field)
        for field, value in (("requirement_id", "missing"), ("target_id", "missing")):
            row = _attempt("a", context=field == "target_id", target="t.one")
            if field == "requirement_id":
                row["in_target_context"], row["target_id"] = False, None
            row[field] = value
            with self.subTest(field=field), self.assertRaises(ContractError) as caught:
                _log([row])
            self.assertEqual(caught.exception.path, f"attempts[0].{field}")
        for options, path in (({"target_ids": ["missing"]}, "target_ids"),
                              ({"target_ids": []}, "target_ids"),
                              ({"as_of": datetime(2026, 12, 1)}, "as_of")):
            with self.assertRaises(ContractError) as caught:
                locate_frontier(_graph(), _log(), **options)
            self.assertEqual(caught.exception.path, path)

    def test_assess_attempt_returns_new_log(self) -> None:
        original = _log()
        attempt = AttemptEvidence("new", "r.base", date(2026, 12, 1), "learner_attempt",
            "correct", False, "a", "structurally_distinct", False, None)
        updated, assessment, _ = assess_attempt(original, attempt, graph=_graph())
        self.assertEqual(original.attempts, ())
        self.assertEqual(len(updated.attempts), 1)
        self.assertTrue(assessment.counts_for_pass)

    def test_cli_check_and_frontier(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = _workspace(root, _points())
            graph = root / "graph.yaml"
            graph_data = _graph_file()
            graph.write_text(json.dumps(graph_data), encoding="utf-8")
            evidence = root / "evidence.yaml"
            evidence.write_text(json.dumps({
                "schema_version": 1, "kind": "step_evidence", "subject_id": SUBJECT,
                "graph_id": "graph-cli", "graph_revision": 1, "attempts": [],
            }), encoding="utf-8")
            common = ["--subject", SUBJECT, "--graph", str(graph), "--evidence", str(evidence),
                      "--workspace", str(workspace)]
            for command, options in (("check", []), ("frontier", ["--json"])):
                stdout, stderr = StringIO(), StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    result = main(["step-evidence", command, *common, *options])
                self.assertEqual((result, stderr.getvalue()), (0, ""))
                if command == "frontier":
                    self.assertEqual(json.loads(stdout.getvalue())["targets"][0]["target_id"],
                                     TARGET)
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = main(["step-evidence", "frontier", *common, "--target", "missing",
                               "--json"])
            self.assertEqual(result, 2)
            self.assertTrue(stderr.getvalue().startswith("target_ids:"))
            evidence.write_text("schema_version: 1\nschema_version: 1\n", encoding="utf-8")
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = main(["step-evidence", "check", *common])
            self.assertEqual(result, 2)


if __name__ == "__main__":
    unittest.main()
