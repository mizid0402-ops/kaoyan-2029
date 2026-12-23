"""M83 contract tests (contracts/training_selection.md) with synthetic inputs.

Public entry point: unittest discovery of TrainingSelectionTests and TrainingSelectionCliTests.
"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import FrozenInstanceError, asdict, replace
from datetime import date, datetime
from io import StringIO
from pathlib import Path

from ky.__main__ import main
from ky.models import ContractError
from ky.requirement_graph import Edge, Requirement, RequirementGraph, Solution, Target, TargetSource
from ky.step_evidence import AttemptEvidence, StepEvidenceLog
from ky.training_selection import (
    BatchSelection, DiagnosticProbe, PassGap, PracticeSpec, RequirementMeta, SelectedItem,
    load_metadata, practice_spec, select_batch, validate_metadata,
)
from ky.workspace import WORKSPACE_FILENAME


SUBJECT = "synthetic"
SECTION = f"{SUBJECT}.cache.chapter-01.section-01"
POINT = f"{SECTION}.item-01"
LINE = "r.cache.line-index"
BLOCK = "r.cache.block-number"
COUNT = "r.cache.line-count-resized"
TARGET = "t.one"


def _requirement(identifier: str, *edges: Edge, point: str = POINT) -> Requirement:
    return Requirement(identifier, point, f"compute {identifier}", "given parameters", "none",
                       f"show {identifier}", tuple(edges))


def _target(identifier: str, *solutions: Solution) -> Target:
    return Target(identifier, TargetSource("synthetic-question", 1), "compute", "unchecked",
                  tuple(solutions))


def _solution(identifier: str, *requirements: str) -> Solution:
    return Solution(identifier, tuple(Edge(req, f"needs {req}") for req in requirements))


def _cache_graph() -> RequirementGraph:
    requirements = (
        _requirement(LINE, Edge(BLOCK, "Modulo needs the block number"),
                     Edge(COUNT, "Resizing changes the number of lines")),
        _requirement(BLOCK), _requirement(COUNT),
    )
    return RequirementGraph(1, "requirement_graph", SUBJECT, "cache-synthetic", 1,
                            requirements, (_target(TARGET, _solution("main", LINE)),))


def _attempt(
    requirement: str, day: int, *, outcome: str = "correct", variant: str | None = None,
    context: bool = False,
) -> AttemptEvidence:
    variant = variant or f"v{day}"
    return AttemptEvidence(
        f"{requirement}-{day}-{variant}", requirement, date(2026, 1, day), "learner_attempt",
        outcome, False, variant, "structurally_distinct", context, TARGET if context else None,
    )


def _passes(requirement: str) -> tuple[AttemptEvidence, ...]:
    return (_attempt(requirement, 1), _attempt(requirement, 2, context=True))


def _log(graph: RequirementGraph, *attempts: AttemptEvidence) -> StepEvidenceLog:
    return StepEvidenceLog(1, "step_evidence", graph.subject_id, graph.graph_id, graph.revision,
                           tuple(attempts))


def _metadata(graph: RequirementGraph, requirements: dict | None = None) -> dict:
    return {"schema_version": 1, "kind": "training_metadata", "subject_id": graph.subject_id,
            "graph_id": graph.graph_id, "graph_revision": graph.revision,
            "requirements": {} if requirements is None else requirements}


def _selection_graph() -> RequirementGraph:
    identifiers = ("multi", "long", "short", "tie-a", "tie-b", "focused", "retest")
    requirements = tuple(_requirement(f"r.{name}", point=f"kp.{name}") for name in identifiers)
    requirements += (
        _requirement("r.shallow", point="kp.shared"),
        _requirement("r.deep", point="kp.shared"),
        _requirement("r.child", Edge("r.shallow", "verified base"), point="kp.child"),
    )
    main_solution = _solution("main", *(req.id for req in requirements))
    targets = (_target(TARGET, main_solution, _solution("alternate", "r.multi")),
               _target("t.two", _solution("main", "r.multi")))
    return RequirementGraph(1, "requirement_graph", SUBJECT, "selection-synthetic", 1,
                            requirements, targets)


def _selection_log(graph: RequirementGraph) -> StepEvidenceLog:
    return _log(graph, *_passes("r.shallow"), *_passes("r.retest"),
                _attempt("r.retest", 3, outcome="incorrect"),
                _attempt("r.retest", 4, outcome="stuck"),
                _attempt("r.focused", 1, outcome="stuck"),
                _attempt("r.focused", 2, outcome="incorrect"))


def _selection_metadata() -> dict[str, RequirementMeta]:
    return {"r.long": RequirementMeta(10, 50), "r.short": RequirementMeta(9, 5),
            "r.tie-a": RequirementMeta(9, 5), "r.tie-b": RequirementMeta(9, 5)}


class TrainingSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.graph = _cache_graph()

    def assert_path(self, path: str, call: Callable[[], object]) -> None:
        with self.assertRaises(ContractError) as caught:
            call()
        self.assertEqual(caught.exception.path, path)

    def test_cache_failure_splits_only_unverified_prerequisites(self) -> None:
        log = _log(self.graph, _attempt(LINE, 3, outcome="stuck"))
        result = practice_spec(self.graph, log, LINE, target_id=TARGET)
        self.assertEqual(result.mode, "diagnostic_split")
        self.assertEqual(result.focus_requirement_id, LINE)
        self.assertEqual(result.verified_prerequisites, ())
        self.assertEqual(tuple(probe.requirement_id for probe in result.probes), (BLOCK, COUNT))
        for probe, edge in zip(result.probes, self.graph.requirements[0].prerequisites):
            req = next(req for req in self.graph.requirements if req.id == edge.requirement)
            self.assertEqual(probe, DiagnosticProbe(req.id, req.knowledge_point_id, req.action,
                                                   req.condition, req.pass_anchor, "unknown",
                                                   edge.why))

    def test_cache_one_verified_focuses_remaining_single_point(self) -> None:
        log = _log(self.graph, *_passes(BLOCK), _attempt(COUNT, 3, outcome="incorrect"),
                   _attempt(LINE, 4, outcome="stuck"))
        result = practice_spec(self.graph, log, LINE)
        self.assertEqual(result.mode, "single_point")
        self.assertEqual(result.focus_requirement_id, COUNT)
        self.assertEqual(result.focus_state, "in_progress")
        self.assertEqual(result.verified_prerequisites, (BLOCK,))
        self.assertEqual(result.probes, ())
        self.assertEqual(result.pass_gap.avoid_variant_ids, ("v3",))
        self.assertEqual(result.pass_gap.remaining_passes, 2)

    def test_cache_all_verified_practices_combination(self) -> None:
        log = _log(self.graph, *_passes(BLOCK), *_passes(COUNT),
                   _attempt(LINE, 3, outcome="stuck"))
        result = practice_spec(self.graph, log, LINE)
        self.assertEqual(result.mode, "combination")
        self.assertEqual(result.focus_requirement_id, LINE)
        self.assertEqual(result.verified_prerequisites, (BLOCK, COUNT))
        self.assertEqual(result.probes, ())

    def test_advance_and_pass_gap_respect_cutoff_and_log_order(self) -> None:
        unknown = practice_spec(self.graph, _log(self.graph), BLOCK)
        self.assertEqual((unknown.mode, unknown.focus_state), ("advance", "unknown"))
        self.assertEqual(unknown.pass_gap.remaining_passes, 2)
        log = _log(self.graph, _attempt(BLOCK, 3, variant="future", context=True),
                   _attempt(BLOCK, 1, variant="used"),
                   _attempt(BLOCK, 1, variant="used-again"),
                   replace(_attempt(BLOCK, 2, variant="used"), hints_used=True))
        result = practice_spec(self.graph, log, BLOCK, as_of=date(2026, 1, 2))
        self.assertEqual((result.mode, result.focus_state), ("advance", "in_progress"))
        self.assertEqual(result.pass_gap, PassGap(1, True, False, "structurally_distinct",
                                                ("used", "used-again"), (date(2026, 1, 1),)))
        self.assertEqual(result.as_of, date(2026, 1, 2))

    def test_leaf_failure_retest_and_verified(self) -> None:
        cases = (
            ((_attempt(BLOCK, 1, outcome="incorrect"),), "single_point", "in_progress", 2),
            (_passes(BLOCK), "verified", "verified", 0),
            ((*_passes(BLOCK), _attempt(BLOCK, 3, outcome="stuck")),
             "retest", "needs_retest", 2),
        )
        for attempts, mode, state, remaining in cases:
            with self.subTest(mode=mode):
                result = practice_spec(self.graph, _log(self.graph, *attempts), BLOCK)
                self.assertEqual((result.mode, result.focus_state), (mode, state))
                self.assertEqual(result.pass_gap.remaining_passes, remaining)
                self.assertFalse(result.pass_gap.hints_allowed)
                if mode == "verified":
                    self.assertFalse(result.pass_gap.needs_target_context)

    def test_verified_mode_precedes_historical_failures_and_prerequisite_checks(self) -> None:
        log = _log(self.graph, _attempt(LINE, 1, outcome="stuck"),
                   _attempt(LINE, 2), _attempt(LINE, 3, context=True))
        result = practice_spec(self.graph, log, LINE)
        self.assertEqual(result.mode, "verified")
        self.assertEqual(result.probes, ())
        retest = _log(self.graph, *log.attempts, _attempt(LINE, 4, outcome="stuck"))
        self.assertEqual(practice_spec(self.graph, retest, LINE).mode, "diagnostic_split")

    def test_batch_sorting_categories_sources_and_ready_explanation(self) -> None:
        graph = _selection_graph()
        result = select_batch(graph, _selection_log(graph), metadata=_selection_metadata())
        self.assertEqual(tuple(item.requirement_id for item in result.items[:5]),
                         ("r.multi", "r.long", "r.short", "r.tie-a", "r.tie-b"))
        items = {item.requirement_id: item for item in result.items}
        self.assertEqual(items["r.retest"].kind, "retest")
        self.assertEqual(items["r.focused"].kind, "focused")
        self.assertEqual(items["r.deep"].kind, "deepen")
        self.assertEqual(items["r.multi"].kind, "new")
        self.assertNotIn("r.shallow", items)
        self.assertEqual(items["r.multi"].unlocked_targets, (TARGET, "t.two"))
        self.assertEqual(items["r.multi"].serving_solutions,
                         ((TARGET, "main"), (TARGET, "alternate"), ("t.two", "main")))
        self.assertEqual(items["r.child"].ready_prerequisites, ("r.shallow",))
        self.assertIn("r.shallow", items["r.child"].why_ready)
        self.assertIn("无前置", items["r.multi"].why_ready)
        for identifier, text in (("r.retest", "复测"), ("r.focused", "两个日期"),
                                 ("r.deep", "同知识点")):
            self.assertIn(text, items[identifier].why_ready)
        self.assertEqual(result.total_minutes, sum(item.estimated_minutes for item in result.items))
        metadata = _selection_metadata()
        metadata["r.tie-b"] = RequirementMeta(9, 4)
        shorter = select_batch(graph, _selection_log(graph), metadata=metadata)
        self.assertEqual(tuple(item.requirement_id for item in shorter.items[2:5]),
                         ("r.tie-b", "r.short", "r.tie-a"))
        earlier = select_batch(graph, _selection_log(graph), as_of=date(2026, 1, 1))
        earlier_items = {item.requirement_id: item for item in earlier.items}
        self.assertEqual(earlier_items["r.focused"].kind, "new")
        self.assertEqual(earlier_items["r.retest"].state, "in_progress")

    def test_budget_skips_long_items_and_count_limit_stops_scan(self) -> None:
        graph = _selection_graph()
        log = _selection_log(graph)
        metadata = _selection_metadata()
        full = select_batch(graph, log, metadata=metadata)
        budget = 25
        result = select_batch(graph, log, metadata=metadata, budget_minutes=budget)
        self.assertEqual(tuple(item.requirement_id for item in result.items),
                         ("r.multi", "r.short", "r.tie-a"))
        self.assertEqual(result.total_minutes, budget)
        self.assertEqual(result.skipped_over_budget,
                         tuple(item.requirement_id for item in full.items
                               if item not in result.items))
        limited = select_batch(graph, log, metadata=metadata, budget_minutes=budget, max_items=2)
        self.assertEqual(limited.items, result.items[:2])
        self.assertEqual(limited.skipped_over_budget, ("r.long",))
        self.assertEqual(select_batch(graph, log, budget_minutes=1).items, ())

    def test_targets_order_and_default_metadata(self) -> None:
        graph = _selection_graph()
        result = select_batch(graph, _log(graph), target_ids=["t.two", TARGET, "t.two"])
        self.assertEqual(result.selected_targets, ("t.two", TARGET))
        self.assertEqual(result.items[0].unlocked_targets, ("t.two", TARGET))
        self.assertTrue(all((item.frequency, item.estimated_minutes) == (0.0, 15)
                            for item in result.items))
        subset = select_batch(graph, _log(graph), target_ids=["t.two"])
        self.assertEqual(tuple(item.requirement_id for item in subset.items), ("r.multi",))

    def test_new_minutes_floor_applies_to_sorting_budget_and_returned_minutes(self) -> None:
        graph = _selection_graph()
        log = _log(graph)
        metadata = {req.id: RequirementMeta(0, 5) for req in graph.requirements}
        metadata["r.long"] = RequirementMeta(0, 10)
        metadata["r.short"] = RequirementMeta(0, 20)
        before = copy.deepcopy(metadata)
        batch = select_batch(graph, log, target_ids=[TARGET], metadata=metadata,
                             min_new_minutes=15)
        items = {item.requirement_id: item for item in batch.items}
        self.assertEqual(items["r.multi"].estimated_minutes, 15)
        self.assertEqual(items["r.long"].estimated_minutes, 15)
        self.assertEqual(items["r.short"].estimated_minutes, 20)
        self.assertEqual(batch.items[-1].requirement_id, "r.short")
        self.assertEqual(tuple(item.requirement_id for item in batch.items[:2]),
                         ("r.multi", "r.long"))
        limited = select_batch(graph, log, target_ids=[TARGET], metadata=metadata,
                               budget_minutes=72, min_new_minutes=15)
        self.assertEqual(len(limited.items), 72 // 15)
        self.assertTrue(all(item.kind == "new" and item.estimated_minutes == 15
                            for item in limited.items))
        self.assertEqual(limited.total_minutes, len(limited.items) * 15)
        self.assertTrue(limited.skipped_over_budget)
        self.assertEqual(metadata, before)
        original = select_batch(graph, log, metadata=metadata, min_new_minutes=None)
        self.assertTrue(all(
            item.estimated_minutes == metadata[item.requirement_id].estimated_minutes
            for item in original.items
        ))

    def test_new_minutes_floor_preserves_other_kinds(self) -> None:
        graph = _selection_graph()
        for minutes in (5, 10):
            with self.subTest(minutes=minutes):
                metadata = {req.id: RequirementMeta(0, minutes) for req in graph.requirements}
                batch = select_batch(graph, _selection_log(graph), metadata=metadata,
                                     min_new_minutes=15)
                items = {item.requirement_id: item for item in batch.items}
                for identifier, kind in (("r.deep", "deepen"), ("r.focused", "focused"),
                                         ("r.retest", "retest")):
                    self.assertEqual((items[identifier].kind, items[identifier].estimated_minutes),
                                     (kind, minutes))

    def test_same_day_failures_do_not_trigger_focused(self) -> None:
        log = _log(self.graph, _attempt(BLOCK, 1, outcome="stuck", variant="a"),
                   _attempt(BLOCK, 1, outcome="incorrect", variant="b"))
        item = next(item for item in select_batch(self.graph, log).items
                    if item.requirement_id == BLOCK)
        self.assertEqual(item.kind, "new")

    def test_deterministic_read_only_and_frozen_records(self) -> None:
        graph = _selection_graph()
        log = _selection_log(graph)
        metadata = _selection_metadata()
        before = copy.deepcopy((graph, log, metadata))
        batch = select_batch(graph, log, metadata=metadata, as_of=date(2026, 1, 3))
        spec = practice_spec(graph, log, "r.retest", as_of=date(2026, 1, 3))
        self.assertEqual(batch, select_batch(graph, log, metadata=metadata, as_of=batch.as_of))
        self.assertEqual(spec, practice_spec(graph, log, "r.retest", as_of=spec.as_of))
        self.assertEqual((graph, log, metadata), before)
        records = (RequirementMeta(), batch.items[0], batch, spec.pass_gap, spec,
                   DiagnosticProbe("r", "kp", "a", "c", "p", "unknown", "why"))
        self.assertEqual(tuple(type(record) for record in records),
                         (RequirementMeta, SelectedItem, BatchSelection, PassGap, PracticeSpec,
                          DiagnosticProbe))
        for record in records:
            key = next(iter(record.__dataclass_fields__))
            with self.assertRaises(FrozenInstanceError):
                setattr(record, key, getattr(record, key))

    def test_batch_invalid_limits_and_metadata_paths(self) -> None:
        log = _log(self.graph)
        for key in ("max_items", "budget_minutes", "min_new_minutes"):
            for value in (0, -1, True, 1.5, "2"):
                with self.subTest(key=key, value=value):
                    self.assert_path(key, lambda: select_batch(self.graph, log, **{key: value}))
        cases = (
            ([], "metadata"), ({"missing": RequirementMeta()}, "metadata.missing"),
            ({BLOCK: {}}, f"metadata.{BLOCK}"),
        )
        for value, path in cases:
            self.assert_path(path, lambda: select_batch(self.graph, log, metadata=value))
        for frequency in (-1, float("nan"), float("inf"), True, "1", 10 ** 400):
            self.assert_path(f"metadata.{BLOCK}.frequency", lambda: select_batch(
                self.graph, log, metadata={BLOCK: RequirementMeta(frequency, 15)}))
        for minutes in (0, -1, True, 1.5):
            self.assert_path(f"metadata.{BLOCK}.estimated_minutes", lambda: select_batch(
                self.graph, log, metadata={BLOCK: RequirementMeta(0, minutes)}))

    def test_port_argument_paths(self) -> None:
        log = _log(self.graph)
        for invalid in ("missing", [], None, 1):
            self.assert_path("requirement_id", lambda: practice_spec(self.graph, log, invalid))
        for invalid in ("missing", [], 1):
            self.assert_path("target_id", lambda: practice_spec(
                self.graph, log, BLOCK, target_id=invalid))
        for invalid in ("2026-01-01", datetime(2026, 1, 1), 1):
            self.assert_path("as_of", lambda: practice_spec(self.graph, log, BLOCK, as_of=invalid))
            self.assert_path("as_of", lambda: select_batch(self.graph, log, as_of=invalid))
        for targets in ([], ["missing"], TARGET, [1]):
            self.assert_path("target_ids", lambda: select_batch(
                self.graph, log, target_ids=targets))
        self.assert_path("graph", lambda: select_batch(None, log))
        self.assert_path("graph", lambda: practice_spec(None, log, BLOCK))
        self.assert_path("log", lambda: select_batch(self.graph, None))
        self.assert_path("log", lambda: practice_spec(self.graph, None, BLOCK))
        self.assert_path("graph_id", lambda: select_batch(
            self.graph, replace(log, graph_id="other")))

    def test_metadata_defaults_optional_fields_and_binding(self) -> None:
        raw = _metadata(self.graph, {BLOCK: {}, COUNT: {"frequency": 3},
                                     LINE: {"estimated_minutes": 7}})
        before = copy.deepcopy(raw)
        result = validate_metadata(raw, graph=self.graph)
        self.assertEqual(result, {BLOCK: RequirementMeta(), COUNT: RequirementMeta(3.0, 15),
                                  LINE: RequirementMeta(0.0, 7)})
        self.assertIs(type(result[COUNT].frequency), float)
        self.assertEqual(raw, before)
        self.assertEqual(validate_metadata(_metadata(self.graph), graph=self.graph), {})

    def test_metadata_rejects_unknown_missing_and_invalid_fields(self) -> None:
        self.assert_path("<metadata>", lambda: validate_metadata([], graph=self.graph))
        self.assert_path("graph", lambda: validate_metadata({}, graph=None))
        raw = _metadata(self.graph)
        for key in tuple(raw):
            missing = dict(raw)
            del missing[key]
            self.assert_path(key, lambda: validate_metadata(missing, graph=self.graph))
        for key, value in (("extra", 1), ("schema_version", True), ("schema_version", 2),
                           ("kind", "other"), ("subject_id", "other"), ("graph_id", "other"),
                           ("graph_revision", True), ("graph_revision", 2),
                           ("graph_revision", 1.0), ("requirements", [])):
            self.assert_path(key, lambda: validate_metadata({**raw, key: value}, graph=self.graph))
        for requirements, path in (
            ({"missing": {}}, "requirements.missing"),
            ({BLOCK: []}, f"requirements.{BLOCK}"),
            ({BLOCK: {"other": 1}}, f"requirements.{BLOCK}.other"),
        ):
            self.assert_path(path, lambda: validate_metadata(
                _metadata(self.graph, requirements), graph=self.graph))
        for field, values in (("frequency", (-1, True, float("nan"), float("inf"), "1")),
                              ("estimated_minutes", (0, -1, True, 1.5))):
            for value in values:
                self.assert_path(f"requirements.{BLOCK}.{field}", lambda: validate_metadata(
                    _metadata(self.graph, {BLOCK: {field: value}}), graph=self.graph))

    def test_metadata_file_utf8_yaml_and_source_errors(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "metadata.yaml"
            path.write_text(json.dumps(_metadata(self.graph, {BLOCK: {}})), encoding="utf-8")
            before = path.read_bytes()
            self.assertEqual(load_metadata(path, graph=self.graph), {BLOCK: RequirementMeta()})
            self.assertEqual(path.read_bytes(), before)
            for content in (b"schema_version: 1\nschema_version: 1\n", b"requirements: [",
                            b"date: 2026-02-30\n", b"\xff"):
                path.write_bytes(content)
                self.assert_path(path.as_posix(), lambda: load_metadata(path, graph=self.graph))
            path.write_text("schema_version: true\nkind: training_metadata\nsubject_id: synthetic\n"
                            "graph_id: cache-synthetic\ngraph_revision: 1\nrequirements: {}\n",
                            encoding="utf-8")
            self.assert_path("schema_version", lambda: load_metadata(path, graph=self.graph))
            self.assert_path((Path(temp) / "absent").as_posix(), lambda: load_metadata(
                Path(temp) / "absent", graph=self.graph))
        self.assert_path("path", lambda: load_metadata("metadata.yaml", graph=self.graph))


def _cli_files(root: Path) -> tuple[list[str], Path, RequirementGraph]:
    graph = _cache_graph()
    points = ((f"{SUBJECT}.tracker.subject", "subject"),
              (SECTION.rsplit(".", 1)[0], "chapter"), (SECTION, "section"), (POINT, "item"))
    tree = [{"knowledge_point_id": identifier, "title": identifier, "status": "raw",
             "source_kind": "manual", "scope": scope,
             "sources": [{"path": "fixture.txt", "sha256": "0" * 64, "locator": {"line": 1}}]}
            for identifier, scope in points]
    workspace = {
        "schema_version": 2,
        "subjects": {SUBJECT: {"name": "Synthetic", "tree_grammar": "numbered_chapters"}},
        "reference": {"knowledge_trees": {SUBJECT: "tree.yaml"}, "exam_indexes": {},
                      "topic_weights": "weights.json", "vocabulary_db": "cards.sqlite",
                      "ledger": "ledger.yaml"},
        "materials": {"raw_root": "raw"},
        "state": {"review_queue": "state/queue", "plans": "state/plans"},
        "staging": "staging", "projection": "projection.sqlite",
    }
    files = {"tree.yaml": tree, WORKSPACE_FILENAME: workspace, "graph.yaml": asdict(graph),
             "evidence.yaml": asdict(_log(graph)),
             "metadata.yaml": _metadata(graph, {BLOCK: {"estimated_minutes": 3}})}
    for name, content in files.items():
        (root / name).write_text(json.dumps(content), encoding="utf-8")
    common = ["--subject", SUBJECT, "--graph", str(root / "graph.yaml"),
              "--evidence", str(root / "evidence.yaml"),
              "--workspace", str(root / WORKSPACE_FILENAME)]
    return common, root / "metadata.yaml", graph


class TrainingSelectionCliTests(unittest.TestCase):
    def _run(self, command: str, common: list[str], *options: str) -> tuple[int, str, str]:
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = main(["train-select", command, *common, *options])
        return result, stdout.getvalue(), stderr.getvalue()

    def test_cli_batch_variants_are_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            common, meta, graph = _cli_files(root)
            before = {path.name: path.read_bytes() for path in root.iterdir()}
            cases = ((), ("--json",), ("--meta", str(meta)),
                     ("--max-items", "1"), ("--budget-minutes", "15"),
                     ("--meta", str(meta), "--max-items", "1", "--budget-minutes", "3",
                      "--target", TARGET, "--as-of", "2026-01-02", "--json"))
            for options in cases:
                with self.subTest(options=options):
                    code, stdout, stderr = self._run("batch", common, *options)
                    self.assertEqual((code, stderr), (0, ""))
                    self.assertIn("total_minutes", stdout)
                    if "--json" in options:
                        result = json.loads(stdout)
                        self.assertEqual(result["selected_targets"], [TARGET])
                        self.assertEqual(result["graph_id"], graph.graph_id)
                        if "--meta" in options:
                            self.assertEqual(result["total_minutes"], 3)
                            self.assertEqual(result["as_of"], "2026-01-02")
            self.assertEqual({path.name: path.read_bytes() for path in root.iterdir()}, before)

    def test_cli_spec_text_json_and_diagnostic(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            common, _, graph = _cli_files(root)
            log = _log(graph, _attempt(LINE, 3, outcome="stuck"))
            (root / "evidence.yaml").write_text(
                json.dumps(asdict(log), default=date.isoformat), encoding="utf-8")
            before = {path.name: path.read_bytes() for path in root.iterdir()}
            for options in ((), ("--json",)):
                code, stdout, stderr = self._run(
                    "spec", common, "--requirement", LINE, "--target", TARGET, *options)
                self.assertEqual((code, stderr), (0, ""))
                self.assertIn("diagnostic_split", stdout)
                self.assertIn(BLOCK, stdout)
                if options:
                    result = json.loads(stdout)
                    self.assertEqual(result["target_id"], TARGET)
                    self.assertEqual(result["pass_gap"]["avoid_variant_ids"], ["v3"])
                    self.assertEqual(tuple(probe["requirement_id"] for probe in result["probes"]),
                                     (BLOCK, COUNT))
            self.assertEqual({path.name: path.read_bytes() for path in root.iterdir()}, before)

    def test_cli_contract_errors_and_argparse_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            common, meta, _ = _cli_files(Path(temp))
            cases = (("batch", ("--max-items", "0"), "max_items"),
                     ("batch", ("--budget-minutes", "-1"), "budget_minutes"),
                     ("batch", ("--target", "missing"), "target_ids"),
                     ("batch", ("--as-of", "2026-1-01"), "as_of"),
                     ("spec", ("--requirement", "missing"), "requirement_id"),
                     ("spec", ("--requirement", BLOCK, "--target", "missing"), "target_id"))
            for command, options, path in cases:
                with self.subTest(options=options):
                    code, stdout, stderr = self._run(command, common, *options)
                    self.assertEqual((code, stdout), (2, ""))
                    self.assertTrue(stderr.startswith(f"{path}:"), stderr)
            meta.write_text("kind: training_metadata\nkind: training_metadata\n", encoding="utf-8")
            code, _, stderr = self._run("batch", common, "--meta", str(meta))
            self.assertEqual(code, 2)
            self.assertTrue(stderr.startswith(f"{meta.as_posix()}:"))
            for command, options in (("batch", ("--max-items", "wrong")),
                                     ("spec", ()), ("batch", ("--unknown",))):
                self.assertEqual(self._run(command, common, *options)[0], 3)
            self.assertEqual(self._run("batch", [], "--help")[0], 0)


if __name__ == "__main__":
    unittest.main()
