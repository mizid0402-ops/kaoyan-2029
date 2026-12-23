"""M85 contract tests using synthetic graphs and evidence."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import date
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from ky.models import ContractError
from ky.requirement_graph import (Edge, Requirement, RequirementGraph, Solution, Target,
                                  TargetSource)
from ky.stage_ladder import (MonthlyReport, OrderedStepCandidate, ScoreTarget,
                             SubjectRevisionInput, VetoRequest, build_monthly_report,
                             infer_step_prefix, load_ladder, load_month_manifest, revise_stage,
                             revise_subjects, validate_ladder, validate_month_manifest)
from ky.stage_ladder.cli import stage_ladder_main
from ky.step_evidence import StepEvidenceLog, validate_log
from ky.workspace import WORKSPACE_FILENAME, load_workspace


def _graph() -> RequirementGraph:
    requirements = (
        Requirement("r.base", "kp.base", "base", "given", "none", "base", ()),
        Requirement("r.next", "kp.next", "next", "given", "none", "next",
                    (Edge("r.base", "needed"),)),
    )
    target = Target("t.example", TargetSource("fixture", 1), "task", "unchecked",
                    (Solution("main", (Edge("r.next", "needed"),)),))
    return RequirementGraph(1, "requirement_graph", "subj_a", "graph_a", 1,
                           requirements, (target,))


def _raw() -> dict:
    return {
        "schema_version": 1, "kind": "stage_ladder", "subject_id": "subj_a",
        "graph_id": "graph_a", "graph_revision": 1, "ladder_id": "ladder_a",
        "revision": 1,
        "stages": [
            {"id": "stage-a", "label": "First", "basis": "foundational",
             "inference_note": None, "previous_stage_id": None,
             "required_steps": [{"requirement_id": "r.base",
                                 "representative_questions": [
                                     {"target_id": "t.example", "solution_id": "main"}]}]},
            {"id": "stage-b", "label": "Second", "basis": "inferred",
             "inference_note": "synthetic inference", "previous_stage_id": "stage-a",
             "required_steps": [
                 {"requirement_id": "r.base", "representative_questions": [
                     {"target_id": "t.example", "solution_id": "main"}]},
                 {"requirement_id": "r.next", "representative_questions": [
                     {"target_id": "t.example", "solution_id": "main"}]},
             ]},
        ],
    }


def _log(events: tuple[tuple[str, str, str, str], ...] = ()) -> StepEvidenceLog:
    attempts = []
    for index, (requirement, day, variant, outcome) in enumerate(events):
        attempts.append({
            "id": f"attempt-{index}", "requirement_id": requirement, "date": day,
            "evidence_source": "learner_attempt", "outcome": outcome, "hints_used": False,
            "variant_id": variant, "variant_relation": "structurally_distinct",
            "in_target_context": variant == "b",
            "target_id": "t.example" if variant == "b" else None,
        })
    return validate_log({"schema_version": 1, "kind": "step_evidence", "subject_id": "subj_a",
                         "graph_id": "graph_a", "graph_revision": 1,
                         "attempts": attempts}, graph=_graph())


def _write_yaml(path: Path, raw: object) -> None:
    path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _files(root: Path) -> tuple[Path, tuple[SubjectRevisionInput, ...], dict]:
    # Synthetic IDs satisfy M0's namespace rules and never use a real registry.
    subjects = ("alpha", "beta")
    trees = {}
    inputs = []
    manifest_subjects = []
    for subject in subjects:
        tree = root / f"{subject}-tree.yaml"
        _write_yaml(tree, [{
            "knowledge_point_id": f"{subject}.{name}", "title": name,
            "status": "raw", "source_kind": "manual", "scope": "item",
            "sources": [{"path": "fixture.txt", "sha256": "0" * 64,
                         "locator": {"line": 1}}],
        } for name in ("base", "next")])
        trees[subject] = tree.name
        graph = _graph()
        graph_raw = {
            "schema_version": graph.schema_version, "kind": graph.kind,
            "subject_id": subject, "graph_id": graph.graph_id, "revision": graph.revision,
            "requirements": [
                {**asdict(item), "knowledge_point_id": f"{subject}.{item.action}"}
                for item in graph.requirements],
            "targets": [{"id": target.id, "source": asdict(target.source),
                         "task": target.task, "verification": target.verification,
                         "solutions": [{"id": solution.id,
                                        "requires": [asdict(edge) for edge in solution.requires]}
                                       for solution in target.solutions]}
                        for target in graph.targets],
        }
        graph_path = root / f"{subject}-graph.yaml"
        ladder_path = root / f"{subject}-ladder.yaml"
        evidence_path = root / f"{subject}-evidence.yaml"
        _write_yaml(graph_path, graph_raw)
        _write_yaml(ladder_path, {**_raw(), "subject_id": subject})
        log_raw = asdict(_log())
        _write_yaml(evidence_path, {**log_raw, "subject_id": subject, "attempts": []})
        inputs.append(SubjectRevisionInput(subject, ladder_path, graph_path, evidence_path,
                                           _raw()["stages"][0]["id"]))
        manifest_subjects.append({
            "subject_id": subject, "graph": graph_path.name, "ladder": ladder_path.name,
            "evidence": evidence_path.name, "current_stage_id": inputs[-1].current_stage_id,
            "veto_reason": None,
        })
    workspace_path = root / WORKSPACE_FILENAME
    _write_yaml(workspace_path, {
        "schema_version": 2,
        "subjects": {subject: {"name": subject, "tree_grammar": "flat"}
                     for subject in subjects},
        "reference": {"knowledge_trees": trees, "exam_indexes": {},
                      "topic_weights": "weights.json", "vocabulary_db": "cards.sqlite",
                      "ledger": "ledger.yaml"},
        "materials": {"raw_root": "raw"},
        "state": {"review_queue": "queue", "plans": "plans"},
        "staging": "staging", "projection": "projection.sqlite",
    })
    manifest = {"schema_version": 1, "kind": "stage_month",
                "as_of": date(2026, 12, 2).isoformat(), "subjects": manifest_subjects}
    return workspace_path, tuple(inputs), manifest


def _cli(args: list[str]) -> tuple[int, str, str]:
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = stage_ladder_main(args)
    return code, out.getvalue(), err.getvalue()


class StageLadderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.graph = _graph()
        self.ladder = validate_ladder(_raw(), graph=self.graph)

    def test_validate_accumulated_ladder_and_graph_reachability(self) -> None:
        self.assertEqual(
            tuple(step.requirement_id for step in self.ladder.stages[1].required_steps),
            ("r.base", "r.next"),
        )
        raw = _raw()
        raw["stages"][1]["required_steps"].pop(0)
        with self.assertRaises(ContractError) as caught:
            validate_ladder(raw, graph=self.graph)
        self.assertEqual(caught.exception.path, "stages[1].required_steps")
        raw = _raw()
        raw["stages"][0]["required_steps"][0]["representative_questions"][0]["target_id"] = "absent"
        with self.assertRaises(ContractError) as caught:
            validate_ladder(raw, graph=self.graph)
        self.assertEqual(caught.exception.path,
                         "stages[0].required_steps[0].representative_questions[0].target_id")

    def test_infer_prefix_stops_at_score_and_marks_inferred(self) -> None:
        result = infer_step_prefix((OrderedStepCandidate("r.base", 2),
                                    OrderedStepCandidate("r.next", 5)),
                                   ScoreTarget("example", 3, 10))
        self.assertEqual(result.selected_requirement_ids, ("r.base", "r.next"))
        self.assertTrue(result.target_reached)
        self.assertEqual(result.basis, "inferred")
        short = infer_step_prefix((OrderedStepCandidate("r.base", 1),), ScoreTarget("example", 3))
        self.assertFalse(short.target_reached)
        self.assertEqual(short.accumulated, 1)

    def test_infer_prefix_validates_candidates_after_target_is_reached(self) -> None:
        cases = (
            ((OrderedStepCandidate("r.base", 2), OrderedStepCandidate("r.base", 1)),
             "candidates[1].requirement_id"),
            ((OrderedStepCandidate("r.base", 2), OrderedStepCandidate("r.next", True)),
             "candidates[1].contribution"),
        )
        for candidates, expected_path in cases:
            with self.subTest(path=expected_path):
                with self.assertRaises(ContractError) as caught:
                    infer_step_prefix(candidates, ScoreTarget("example", 2))
                self.assertEqual(caught.exception.path, expected_path)

    def test_revision_advance_hold_remediate_veto_and_top(self) -> None:
        complete = _log((
            ("r.base", "2026-12-01", "a", "correct"),
            ("r.base", "2026-12-02", "b", "correct"),
        ))
        advanced = revise_stage(self.ladder, self.graph, complete, "stage-a",
                                as_of=date(2026, 12, 2))
        self.assertEqual((advanced.recommended_decision, advanced.recommended_stage_id),
                         ("advance", "stage-b"))
        held = revise_stage(self.ladder, self.graph, _log(), "stage-a", as_of=date(2026, 12, 2))
        self.assertEqual(held.recommended_decision, "hold")
        failures = _log((
            ("r.base", "2026-12-01", "a", "incorrect"),
            ("r.base", "2026-12-02", "b", "stuck"),
        ))
        remediated = revise_stage(self.ladder, self.graph, failures, "stage-a",
                                  as_of=date(2026, 12, 2))
        self.assertEqual(remediated.recommended_decision, "remediate")
        vetoed = revise_stage(self.ladder, self.graph, complete, "stage-a",
                              as_of=date(2026, 12, 2), veto=VetoRequest("review later"))
        self.assertEqual((vetoed.recommended_decision, vetoed.final_decision,
                          vetoed.final_stage_id), ("advance", "veto", "stage-a"))
        top = revise_stage(self.ladder, self.graph, _log((
            ("r.base", "2026-12-01", "a", "correct"),
            ("r.base", "2026-12-02", "b", "correct"),
            ("r.next", "2026-12-01", "a", "correct"),
            ("r.next", "2026-12-02", "b", "correct"),
        )), "stage-b", as_of=date(2026, 12, 2))
        self.assertTrue(top.at_top)
        self.assertEqual(top.recommended_stage_id, "stage-b")

    def test_strict_integer_and_step_candidate_validation(self) -> None:
        raw = _raw()
        raw["graph_revision"] = True
        with self.assertRaises(ContractError):
            validate_ladder(raw, graph=self.graph)
        with self.assertRaises(ContractError):
            infer_step_prefix((OrderedStepCandidate("r.base", True),), ScoreTarget("x", 2))

    def test_yaml_loaders_reject_duplicate_missing_unknown_and_invalid_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, _, month = _files(root)
            cases = (("ladder", _raw(), lambda path: load_ladder(path, graph=self.graph)),
                     ("month", month, load_month_manifest))
            for name, raw, loader in cases:
                path = root / f"{name}.yaml"
                with self.subTest(loader=name):
                    _write_yaml(path, raw)
                    self.assertIsNotNone(loader(path))
                    text = path.read_text(encoding="utf-8")
                    path.write_text(text + "schema_version: 1\n", encoding="utf-8")
                    with self.assertRaises(ContractError) as caught:
                        loader(path)
                    self.assertEqual(caught.exception.path, path.as_posix())
                    for field, mutation in (("kind", "missing"), ("extra", "unknown")):
                        invalid = deepcopy(raw)
                        if mutation == "missing":
                            del invalid[field]
                        else:
                            invalid[field] = True
                        _write_yaml(path, invalid)
                        with self.assertRaises(ContractError) as caught:
                            loader(path)
                        self.assertEqual(caught.exception.path, field)
                    for payload in (b"[invalid", b"\xff"):
                        path.write_bytes(payload)
                        with self.assertRaises(ContractError) as caught:
                            loader(path)
                        self.assertEqual(caught.exception.path, path.as_posix())
                    with patch("ky.stage_ladder.model.load_yaml_text",
                               side_effect=ValueError("invalid scalar")):
                        path.write_text("{}", encoding="utf-8")
                        with self.assertRaises(ContractError) as caught:
                            loader(path)
                        self.assertEqual(caught.exception.path, path.as_posix())
                    with self.assertRaises(ContractError):
                        loader(root / "absent.yaml")

    def test_validator_argument_paths_and_manifest_relative_paths(self) -> None:
        for loader in (lambda path: load_ladder(path, graph=self.graph), load_month_manifest):
            with self.assertRaises(ContractError) as caught:
                loader("fixture.yaml")
            self.assertEqual(caught.exception.path, "path")
        with self.assertRaises(ContractError) as caught:
            load_ladder(Path("absent.yaml"), graph=None)
        self.assertEqual(caught.exception.path, "graph")
        for validator in (lambda raw, **kw: validate_ladder(raw, graph=self.graph, **kw),
                          validate_month_manifest):
            with self.assertRaises(ContractError) as caught:
                validator([], source="fixture.yaml")
            self.assertEqual(caught.exception.path, "fixture.yaml")
            for source in (None, "", " "):
                with self.subTest(source=source), self.assertRaises(ContractError) as caught:
                    validator({}, source=source)
                self.assertEqual(caught.exception.path, "source")
        with self.assertRaises(ContractError) as caught:
            validate_month_manifest({}, base_dir="folder")
        self.assertEqual(caught.exception.path, "base_dir")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, expected, month = _files(root)
            month["subjects"][0]["veto_reason"] = "review later"
            month["subjects"][0]["graph"] = expected[0].graph_path.as_posix()
            path = root / "month.yaml"
            _write_yaml(path, month)
            loaded = load_month_manifest(path)
            self.assertEqual(loaded.subjects,
                             (replace(expected[0], veto=VetoRequest("review later")),
                              *expected[1:]))
            relative = validate_month_manifest(month)
            self.assertEqual(relative.subjects[0].ladder_path, Path(expected[0].ladder_path.name))

    def test_subject_input_fields_are_checked_before_workspace_loading(self) -> None:
        valid = SubjectRevisionInput("synthetic", Path("l"), Path("g"), Path("e"), "s")
        invalid_fields = {
            "subject_id": ("", [], None), "current_stage_id": (" ", None),
            "ladder_path": ("l", None), "graph_path": ("g", None),
            "evidence_path": ("e", None),
            "veto": ("reason", VetoRequest(" "), VetoRequest(None)),
        }
        with patch("ky.workspace.load_workspace") as loader:
            for field, values in invalid_fields.items():
                for value in values:
                    with self.subTest(field=field, value=value):
                        with self.assertRaises(ContractError) as caught:
                            revise_subjects((replace(valid, **{field: value}),),
                                            as_of=date(2026, 12, 2))
                        self.assertEqual(caught.exception.path, f"subjects[0].{field}")
            with self.assertRaises(ContractError) as caught:
                revise_subjects((valid, valid), as_of=date(2026, 12, 2))
            self.assertEqual(caught.exception.path, "subjects[1].subject_id")
            loader.assert_not_called()

    def test_multi_subject_file_and_registration_errors_are_isolated(self) -> None:
        for failure in ("missing", "broken", "unregistered", "profile", "grammar"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                path, subjects, _ = _files(root)
                workspace = load_workspace(path)
                successful = revise_subjects(subjects, as_of=date(2026, 12, 2), workspace=path)
                self.assertEqual(tuple(row.status for row in successful.subjects),
                                 tuple("ok" for _ in subjects))
                broken, healthy = subjects
                if failure == "missing":
                    broken = replace(broken, evidence_path=root / "missing.yaml")
                elif failure == "broken":
                    broken.ladder_path.write_text("[invalid", encoding="utf-8")
                elif failure == "unregistered":
                    broken = replace(broken, subject_id="unregistered")
                else:
                    profiles = dict(workspace.subject_profiles)
                    if failure == "profile":
                        del profiles[broken.subject_id]
                    else:
                        profiles[broken.subject_id] = replace(
                            profiles[broken.subject_id], tree_grammar=None)
                    workspace = replace(workspace, subject_profiles=profiles)
                result = revise_subjects((broken, healthy), as_of=date(2026, 12, 2),
                                         workspace=workspace)
                self.assertEqual(tuple(row.status for row in result.subjects), ("error", "ok"))
                self.assertTrue(result.subjects[0].error_path)
                self.assertEqual(result.subjects[1].report.subject_id, healthy.subject_id)
                self.assertIsNone(result.subjects[1].error_message)

    def test_as_of_failure_and_recovery(self) -> None:
        events = (("r.base", "2026-12-01", "a", "correct"),
                  ("r.base", "2026-12-02", "b", "correct"),
                  ("r.base", "2026-12-03", "c", "incorrect"),
                  ("r.base", "2026-12-04", "d", "stuck"),
                  ("r.base", "2026-12-05", "a", "correct"),
                  ("r.base", "2026-12-06", "b", "correct"))
        log = _log(events)
        expected = ((1, "hold", "in_progress"), (2, "advance", "verified"),
                    (3, "hold", "needs_retest"), (4, "remediate", "needs_retest"),
                    (6, "advance", "verified"))
        for day, decision, state in expected:
            with self.subTest(day=day):
                revision = revise_stage(self.ladder, self.graph, log, "stage-a",
                                        as_of=date(2026, 12, day))
                self.assertEqual(revision.recommended_decision, decision)
                self.assertEqual(revision.assessments[0].state, state)

    def test_implicit_prerequisites_do_not_inflate_explicit_counts(self) -> None:
        raw = _raw()
        raw["stages"] = [raw["stages"][1]]
        raw["stages"][0]["previous_stage_id"] = None
        raw["stages"][0]["required_steps"] = [raw["stages"][0]["required_steps"][1]]
        ladder = validate_ladder(raw, graph=self.graph)
        log = _log((("r.next", "2026-12-01", "a", "correct"),
                    ("r.next", "2026-12-02", "b", "correct")))
        report = build_monthly_report(revise_stage(
            ladder, self.graph, log, ladder.stages[0].id, as_of=date(2026, 12, 2)))
        required = len(ladder.stages[0].required_steps)
        self.assertEqual((report.capable_count, report.required_count), (required, required))
        self.assertEqual(report.blocking_prerequisite_ids, ("r.base",))
        self.assertEqual(report.unmeasured_requirement_ids, ("r.base",))
        self.assertEqual(report.recommended_decision, "hold")
        text = "\n".join(report.rationale)
        for fragment in (f"{required}/{required}", "r.base", "synthetic inference"):
            self.assertIn(fragment, text)

    def test_rationale_covers_remediation_top_inference_and_veto(self) -> None:
        held = build_monthly_report(revise_stage(
            self.ladder, self.graph, _log(), "stage-a", as_of=date(2026, 12, 2)))
        self.assertIn("缺失项：r.base", held.rationale)
        self.assertIn("未测范围：r.base", held.rationale)
        failed = _log((("r.base", "2026-12-01", "a", "incorrect"),
                       ("r.base", "2026-12-02", "b", "stuck")))
        report = build_monthly_report(revise_stage(
            self.ladder, self.graph, failed, "stage-a", as_of=date(2026, 12, 2)))
        self.assertIn("补枝要求：r.base", report.rationale)
        complete = _log(tuple((req.id, day, variant, "correct")
                              for req in self.graph.requirements
                              for day, variant in (("2026-12-01", "a"),
                                                   ("2026-12-02", "b"))))
        report = build_monthly_report(revise_stage(
            self.ladder, self.graph, complete, "stage-b", as_of=date(2026, 12, 2),
            veto=VetoRequest("review later")))
        for fragment in ("已到当前台阶顶端", "推断依据：synthetic inference",
                         "用户否决理由：review later"):
            self.assertIn(fragment, report.rationale)

    def test_pure_calculations_are_deterministic_and_preserve_inputs(self) -> None:
        raw = _raw()
        candidates = (OrderedStepCandidate("r.base", 2), OrderedStepCandidate("r.next", 5))
        target = ScoreTarget("synthetic", 3, 10)
        log = _log()
        before = deepcopy((raw, self.ladder, self.graph, log, candidates, target))
        revision = revise_stage(self.ladder, self.graph, log, "stage-a", as_of=date(2026, 12, 2))
        self.assertEqual(revision, revise_stage(self.ladder, self.graph, log, "stage-a",
                                               as_of=date(2026, 12, 2)))
        self.assertEqual(build_monthly_report(revision), build_monthly_report(revision))
        self.assertEqual(infer_step_prefix(candidates, target),
                         infer_step_prefix(candidates, target))
        validate_ladder(raw, graph=self.graph)
        self.assertEqual((raw, self.ladder, self.graph, log, candidates, target), before)

    def test_cli_check_revise_month_text_json_and_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace, subjects, manifest = _files(root)
            item = subjects[0]
            common = ["--workspace", str(workspace)]
            check = ["check", "--subject", item.subject_id, "--graph", str(item.graph_path),
                     "--ladder", str(item.ladder_path), *common]
            revise = ["revise", *check[1:], "--evidence", str(item.evidence_path),
                      "--current-stage", item.current_stage_id, "--as-of", manifest["as_of"]]
            manifest_path = root / "month.yaml"
            _write_yaml(manifest_path, manifest)
            month = ["month", "--manifest", str(manifest_path), *common]
            before = {path: path.read_bytes() for path in root.iterdir() if path.is_file()}
            code, out, err = _cli(check)
            self.assertEqual((code, err), (0, ""))
            self.assertIn(f"stages: {len(self.ladder.stages)}", out)
            for args in (revise, month):
                code, out, err = _cli(args)
                self.assertEqual((code, err), (0, ""))
                self.assertIn("rationale: ", out)
                required = len(self.ladder.stages[0].required_steps)
                self.assertIn(f"capable: 0/{required}", out)
            code, out, err = _cli([*revise, "--json"])
            self.assertEqual((code, err), (0, ""))
            report = json.loads(out)
            self.assertEqual(set(report), set(MonthlyReport.__dataclass_fields__))
            self.assertEqual(report["as_of"], manifest["as_of"])
            code, out, err = _cli([*month, "--json"])
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out)["subjects"][0]["report"], report)
            self.assertEqual({path: path.read_bytes() for path in root.iterdir()
                              if path.is_file()}, before)

    def test_cli_contract_and_usage_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace, subjects, manifest = _files(root)
            item = subjects[0]
            common = ["--workspace", str(workspace)]
            check = ["check", "--subject", item.subject_id, "--graph", str(item.graph_path),
                     "--ladder", str(item.ladder_path), *common]
            revise = ["revise", *check[1:], "--evidence", str(item.evidence_path),
                      "--current-stage", item.current_stage_id, "--as-of", manifest["as_of"]]
            manifest_path = root / "month.yaml"
            month = ["month", "--manifest", str(manifest_path), *common]
            for args in (check, revise):
                invalid = list(args)
                invalid[invalid.index("--ladder") + 1] = str(root / "missing.yaml")
                code, out, err = _cli(invalid)
                self.assertEqual(code, 2)
                self.assertIn("missing.yaml", err)
            manifest["subjects"][0]["evidence"] = "missing.yaml"
            _write_yaml(manifest_path, manifest)
            for extra in ([], ["--json"]):
                code, out, err = _cli([*month, *extra])
                self.assertEqual((code, err), (2, ""))
                if extra:
                    self.assertEqual([row["status"] for row in json.loads(out)["subjects"]],
                                     ["error", "ok"])
                else:
                    self.assertIn("error: ", out)
                    self.assertIn(f"subject: {subjects[1].subject_id}", out)
            for command in ("check", "revise", "month"):
                self.assertEqual(_cli([command])[0], 3)
            self.assertEqual(_cli(["--help"])[0], 0)


if __name__ == "__main__":
    unittest.main()
