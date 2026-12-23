"""learner_profile contracts (contracts/learner_profile.md).

Tests public facts, read-only views, CLI output and import isolation with synthetic data.
"""

from __future__ import annotations

import ast
import hashlib
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from types import ModuleType
from uuid import uuid4

import yaml

from ky.__main__ import main
from ky.knowledge import KnowledgePoint
from ky.diagnostics import create_session
from ky.learning_notes import append_note
from ky.learning_record_scope import classify_note
from ky.models import ContractError, ReviewItem, ReviewSchedule
from ky.requirement_graph import Edge, Requirement, RequirementGraph, Solution, Target, TargetSource
from ky.step_evidence import AttemptEvidence, assess_attempt, load_log
from ky.learner_profile import (
    ProfileContextFact, ProfileSourceView, ProfileView, SubjectFacts, append_profile_context,
    load_profile_facts, load_profile_view, record_step_attempts,
)
from ky.storage import write_review_queue
from ky.vocabulary_review import confirm_batch, record_word_event
from ky.workspace import WORKSPACE_FILENAME, load_workspace
from tests._baseline_harness import fixed_source, output_tree


SUBJECT = "math"
GRAPH_ID = "graph-a"
REQUIREMENT = "r.one"
TARGET = "t.one"
REPO_ROOT = Path(__file__).resolve().parents[2]
WP1_COMMIT = "7dbaaa93bdd4e3a4496deb25255f76d475d35034"


def _graph() -> RequirementGraph:
    requirement = Requirement(REQUIREMENT, "kp.one", "compute", "given", "none", "correct", ())
    target = Target(TARGET, TargetSource("fixture", 1), "task", "unchecked",
                    (Solution("main", (Edge(REQUIREMENT, "needed"),)),))
    return RequirementGraph(1, "requirement_graph", SUBJECT, GRAPH_ID, 1,
                            (requirement,), (target,))


def _attempt(identifier: str, *, day: date = date(2026, 12, 1),
             source: str = "learner_attempt", outcome: str = "correct") -> AttemptEvidence:
    return AttemptEvidence(identifier, REQUIREMENT, day, source, outcome, False, "variant-a",
                           "structurally_distinct", False, None)


def _fact(fact_id: str, *, day: date = date(2026, 12, 1), text: str = "context",
          kind: str = "background") -> ProfileContextFact:
    return ProfileContextFact(1, "profile_context", fact_id, SUBJECT, kind, day,
                              "learner_explicit", text)


def _workspace(root: Path) -> Path:
    tree = root / "tree.json"
    point = KnowledgePoint("kp.one", "Point", "raw", "manual", (), None, (), (), None, 1, "item")
    tree.write_text(json.dumps([{
        "knowledge_point_id": point.knowledge_point_id,
        "title": point.title,
        "status": point.status,
        "source_kind": point.source_kind,
        "scope": point.scope,
        "sources": [{"path": "fixture.txt", "sha256": "0" * 64,
                     "locator": {"line": 1}}],
    }]), encoding="utf-8")
    registry = root / WORKSPACE_FILENAME
    registry.write_text(json.dumps({
        "schema_version": 2,
        "subjects": {SUBJECT: {"name": "Math", "tree_grammar": "flat"}},
        "reference": {"knowledge_trees": {SUBJECT: tree.name}, "exam_indexes": {},
                      "topic_weights": "weights.json", "vocabulary_db": "cards.sqlite",
                      "ledger": "ledger.yaml"},
        "materials": {"raw_root": "raw"},
        "state": {"review_queue": "state/queue", "plans": "state/plans",
                   "learner_profile": "state/profile"},
        "staging": "staging", "projection": "projection.sqlite",
    }), encoding="utf-8")
    return registry


def _graph_document() -> dict:
    return {
        "schema_version": 1, "kind": "requirement_graph", "subject_id": SUBJECT,
        "graph_id": GRAPH_ID, "revision": 1,
        "requirements": [{
            "id": REQUIREMENT, "knowledge_point_id": "kp.one", "action": "compute",
            "condition": "given", "hints": "none", "pass_anchor": "correct",
            "prerequisites": [],
        }],
        "targets": [{
            "id": TARGET, "source": {"question_ref": "fixture", "step": 1}, "task": "task",
            "verification": "unchecked", "solutions": [{"id": "main", "requires": [
                {"requirement": REQUIREMENT, "why": "needed"},
            ]}],
        }],
    }


def _source_workspace(root: Path):
    registry = _workspace(root)
    document = json.loads(registry.read_text(encoding="utf-8"))
    document["subjects"][SUBJECT]["features"] = ["vocabulary"]
    other = "other"
    document["subjects"][other] = {"name": "Other"}
    document["state"].update({
        "learning_notes": "state/notes", "diagnostics": "state/diagnostics",
        "vocabulary_review": "state/vocabulary",
    })
    document["settings"] = {"exam_config": "config.yaml"}
    config = yaml.safe_load(
        (REPO_ROOT / "tests/fixtures/config/config-minimal.yaml").read_text(encoding="utf-8")
    )
    config["subjects"] = [
        {"subject_id": subject, "display_name": profile["name"],
         "weight": 1 / len(document["subjects"]), "active": True, "min_daily_minutes": 0}
        for subject, profile in document["subjects"].items()
    ]
    (root / "config.yaml").write_text(json.dumps(config), encoding="utf-8")
    registry.write_text(json.dumps(document), encoding="utf-8")
    return load_workspace(registry), other


def _session(workspace, subject: str, day: date):
    return create_session(
        workspace, kind="initial", exam_task="synthetic", subjects=[subject],
        target_date=day + timedelta(days=90), phase_start=day,
        phase_end=day + timedelta(days=30), available_minutes=60, self_study_text="",
        created_on=day,
    )


def _invoke_cli(entry, *args: str) -> tuple[int, bytes, bytes]:
    output, errors = StringIO(), StringIO()
    with redirect_stdout(output), redirect_stderr(errors):
        code = entry(list(args))
    return code, output.getvalue().encode("utf-8"), errors.getvalue().encode("utf-8")


def _queue_and_profile(workspace, day: date):
    items = [ReviewItem(
        "review-one", 1, SUBJECT, "kp.one", "Point", "concept", "queued", 5,
        day, day, None, ReviewSchedule("sm2_lite", 5, 40, 2.5, 2, 0), 0, None,
    )]
    write_review_queue(workspace.review_queue, items)
    profile = workspace.root / "explicit-profile"
    fact = _fact("source-context", day=day)
    append_profile_context(profile, fact)
    record_step_attempts(profile, graph=_graph(), attempts=[_attempt("source-attempt")])
    return profile, fact, items


class LearnerProfileTests(unittest.TestCase):
    def test_module_is_independent_of_goal_modules(self) -> None:
        package = Path(__file__).resolve().parents[2] / "ky" / "learner_profile"
        paths = tuple(package.glob("*.py"))
        self.assertIn(package / "view.py", paths)
        for path in paths:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                    if node.module == "ky":
                        names.extend(f"ky.{alias.name}" for alias in node.names)
                else:
                    continue
                self.assertFalse(any(name == "ky.goal" or name.startswith("ky.goal_")
                                     for name in names), path.name)

    def test_workspace_registers_profile_directory_and_rejects_escape(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            registry = _workspace(root)
            workspace = load_workspace(registry)
            self.assertEqual(workspace.write_target("state.learner_profile"),
                             root / "state/profile")
            document = json.loads(registry.read_text(encoding="utf-8"))
            document["state"]["learner_profile"] = "../outside"
            registry.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaises(ContractError) as caught:
                load_workspace(registry)
            self.assertEqual(caught.exception.path, "state.learner_profile")

    def test_record_attempts_lands_replays_idempotently_and_honors_dry_run(self) -> None:
        graph = _graph()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "profile"
            first = record_step_attempts(root, graph=graph, attempts=[_attempt("a")])
            target = root / "subjects/math/evidence/graph-a@r1.yaml"
            self.assertEqual(first.added_ids, ("a",))
            self.assertTrue(first.done)
            self.assertEqual(load_log(target, graph=graph), first.evidence_log)
            before_retry = target.read_bytes()
            retry = record_step_attempts(root, graph=graph, attempts=[_attempt("a")])
            self.assertEqual(retry.added_ids, ())
            self.assertEqual(retry.existing_ids, ("a",))
            self.assertEqual(target.read_bytes(), before_retry)
            with self.assertRaises(ContractError) as caught:
                record_step_attempts(root, graph=graph,
                                     attempts=[_attempt("a", outcome="incorrect")])
            self.assertIn("a", caught.exception.path)
            self_report = _attempt("self", source="self_report")
            record_step_attempts(root, graph=graph, attempts=[self_report])
            replayed = load_log(target, graph=graph)
            prior = replace(replayed, attempts=replayed.attempts[:-1])
            replayed_report = replayed.attempts[-1]
            self.assertEqual(replayed_report.evidence_source, "self_report")
            _, assessment, _ = assess_attempt(prior, replayed_report, graph=graph)
            self.assertFalse(assessment.counts_for_pass)
            dry_path = root / "subjects/math/evidence/graph-a@r1.yaml"
            before = dry_path.read_bytes()
            dry = record_step_attempts(root, graph=graph, attempts=[_attempt("dry")], dry_run=True)
            self.assertFalse(dry.done)
            self.assertEqual(dry_path.read_bytes(), before)

    def test_m82_ids_use_a_hashed_batch_segment_and_retry_idempotently(self) -> None:
        graph = _graph()
        attempts = [_attempt("练习:2"), _attempt("练习:3")]
        identifiers = tuple(row.id for row in attempts)
        batch = json.dumps(
            identifiers, ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")
        digest = hashlib.sha256(batch).hexdigest()[:16]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "profile"
            first = record_step_attempts(root, graph=graph, attempts=attempts)
            self.assertTrue(first.done)
            self.assertEqual(first.added_ids, identifiers)
            self.assertEqual(first.unit.parts,
                             (SUBJECT, "evidence", f"{GRAPH_ID}.r1", f"b-{digest}"))
            target = root / f"subjects/{SUBJECT}/evidence/{GRAPH_ID}@r1.yaml"
            self.assertEqual(load_log(target, graph=graph).attempts, tuple(attempts))
            before_retry = target.read_bytes()
            retry = record_step_attempts(root, graph=graph, attempts=attempts)
            self.assertTrue(retry.done)
            self.assertEqual(retry.added_ids, ())
            self.assertEqual(retry.existing_ids, identifiers)
            self.assertEqual(retry.unit, first.unit)
            self.assertEqual(target.read_bytes(), before_retry)

    def test_preview_does_not_reserve_a_persistent_attempt_unit(self) -> None:
        graph = _graph()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "profile"
            preview = record_step_attempts(root, graph=graph, attempts=[_attempt("A")],
                                           dry_run=True)
            self.assertFalse(preview.done)
            self.assertFalse(root.exists())
            second = record_step_attempts(root, graph=graph, attempts=[_attempt("B")])
            self.assertTrue(second.done)
            first = record_step_attempts(root, graph=graph, attempts=[_attempt("A")])
            self.assertTrue(first.done)
            target = root / f"subjects/{SUBJECT}/evidence/{GRAPH_ID}@r1.yaml"
            self.assertEqual([row.id for row in load_log(target, graph=graph).attempts],
                             ["B", "A"])

    def test_relative_profile_root_supports_evidence_and_context_writes(self) -> None:
        graph = _graph()
        with tempfile.TemporaryDirectory() as temp, chdir(temp):
            root = Path("profile")
            first = record_step_attempts(root, graph=graph, attempts=[_attempt("a")])
            self.assertTrue(first.done)
            second = record_step_attempts(root, graph=graph, attempts=[_attempt("b")])
            self.assertTrue(second.done)
            target = root / f"subjects/{SUBJECT}/evidence/{GRAPH_ID}@r1.yaml"
            self.assertEqual([row.id for row in load_log(target, graph=graph).attempts],
                             ["a", "b"])
            fact = _fact("relative")
            self.assertTrue(append_profile_context(root, fact).done)
            facts = load_profile_facts(root, subject_id=SUBJECT, as_of=date.max, graph=graph)
            self.assertEqual(facts.contexts, (fact,))

    def test_context_is_append_once_and_invalid_kind_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "profile"
            fact = _fact("f-one")
            landing_root = Path(temp) / "landings"
            preview = append_profile_context(root, _fact("f-one", text="preview"),
                                             landing_root=landing_root, dry_run=True)
            self.assertFalse(preview.done)
            self.assertFalse(root.exists())
            self.assertFalse(landing_root.exists())
            first = append_profile_context(root, fact, landing_root=landing_root)
            self.assertTrue(first.done)
            self.assertTrue(append_profile_context(root, fact).done)
            with self.assertRaises(ContractError):
                append_profile_context(root, _fact("f-one", text="changed"))
            with self.assertRaises(ContractError) as caught:
                append_profile_context(root, _fact("f-two", kind="invalid"))
            self.assertEqual(caught.exception.path, "fact.context_kind")

    def test_profile_facts_filter_by_date_and_sort_stably(self) -> None:
        graph = _graph()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "profile"
            append_profile_context(root, _fact("later", day=date(2026, 12, 3)))
            append_profile_context(root, _fact("earlier-b", day=date(2026, 12, 1)))
            append_profile_context(root, _fact("earlier-a", day=date(2026, 12, 1)))
            record_step_attempts(root, graph=graph, attempts=[
                _attempt("old", day=date(2026, 12, 1)),
                _attempt("new", day=date(2026, 12, 3)),
            ])
            facts = load_profile_facts(root, subject_id=SUBJECT, as_of=date(2026, 12, 1),
                                       graph=graph)
            self.assertEqual([fact.fact_id for fact in facts.contexts], ["earlier-a", "earlier-b"])
            self.assertEqual([row.id for row in facts.evidence_logs[0].attempts], ["old"])
            second_graph = replace(graph, graph_id="graph-b")
            record_step_attempts(root, graph=second_graph, attempts=[_attempt("second")])
            all_logs = load_profile_facts(root, subject_id=SUBJECT,
                                          as_of=date(2026, 12, 3))
            self.assertEqual([log.graph_id for log in all_logs.evidence_logs],
                             ["graph-a", "graph-b"])

    def test_cli_validate_show_and_context_add(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            registry = _workspace(root)
            graph = root / "graph.json"
            graph.write_text(json.dumps(_graph_document()), encoding="utf-8")

            def invoke(*args: str) -> tuple[int, str, str]:
                output, errors = StringIO(), StringIO()
                with redirect_stdout(output), redirect_stderr(errors):
                    code = main(["learner-profile", *args])
                return code, output.getvalue(), errors.getvalue()

            base = ("--workspace", str(registry))
            self.assertEqual(invoke("validate", "--subject", SUBJECT, "--graph", str(graph),
                                    *base)[0], 0)
            shown = invoke("show", "--subject", SUBJECT, "--json", *base)
            self.assertEqual(shown[0], 0)
            self.assertEqual(json.loads(shown[1])["subject_id"], SUBJECT)
            text = invoke("show", "--subject", SUBJECT, *base)
            self.assertEqual(text[0], 0)
            self.assertIn("evidence logs:", text[1])
            added = invoke("context", "add", "--subject", SUBJECT, "--fact-id", "f-cli",
                           "--kind", "preference", "--recorded-on", "2026-12-01",
                           "--source", "learner_explicit", "--text", "text", "--dry-run",
                           "--profile-root", str(root / "direct-profile"))
            self.assertEqual(added[0], 0, added[2])
            self.assertFalse((root / "direct-profile/subjects/math/context/f-cli.yaml").exists())

    def test_profile_view_unregistered_and_empty_sources_are_read_only(self) -> None:
        day = date(2026, 12, 1)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = load_workspace(_workspace(root))
            workspace = replace(workspace, learner_profile=None, review_queue=None)
            before = output_tree(root)
            view = load_profile_view(workspace, subject_id=SUBJECT, as_of=day, graph=_graph())
            self.assertIsInstance(view, ProfileView)
            self.assertEqual(view.facts, SubjectFacts(SUBJECT, day, (), ()))
            self.assertEqual([source.source_id for source in view.sources], [
                "learning_notes", "diagnostics", "vocabulary_review", "mastery_snapshot",
            ])
            for source in view.sources:
                self.assertIsInstance(source, ProfileSourceView)
                self.assertEqual(source.status, "unavailable")
                self.assertEqual(source.summary, {})
            self.assertEqual(output_tree(root), before)
            registered, _ = _source_workspace(root)
            before = output_tree(root)
            view = load_profile_view(registered, subject_id=SUBJECT, as_of=day)
            sources = {source.source_id: source for source in view.sources}
            self.assertEqual(sources["learning_notes"].summary, {
                "visible_count": 0, "latest_recorded_on": None, "recent_notes": [],
            })
            self.assertEqual(sources["diagnostics"].summary, {
                "session_count": 0, "latest_session_id": None, "latest_status": None,
                "latest_created_on": None,
            })
            self.assertEqual(sources["vocabulary_review"].summary, {
                "confirmed_batch_count": 0, "event_count": 0, "latest_event_on": None,
            })
            self.assertTrue(all(source.status == "available" for source in view.sources[:-1]))
            self.assertEqual(sources["mastery_snapshot"].status, "unavailable")
            self.assertEqual(output_tree(root), before)

    def test_profile_view_aggregates_public_sources_without_writes(self) -> None:
        day = date(2026, 12, 10)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace, other = _source_workspace(root)
            notes = [append_note(workspace, f"study {offset}",
                                 recorded_on=day - timedelta(days=offset))
                     for offset in range(7)]
            hidden = append_note(workspace, "planning", recorded_on=day)
            classify_note(workspace, hidden["note_id"], "planning_context")
            append_note(workspace, "future study", recorded_on=day + timedelta(days=1))
            sessions = [_session(workspace, SUBJECT, day - timedelta(days=1)),
                        _session(workspace, SUBJECT, day)]
            _session(workspace, other, day)
            _session(workspace, SUBJECT, day + timedelta(days=1))
            card = {"word": "sample", "meaning": "example", "pronunciation": "/sample/"}
            batches = ["first", "second"]
            for batch in batches:
                confirm_batch(workspace, SUBJECT, day, batch, [card], evidence="confirmed")
            confirm_batch(workspace, SUBJECT, day + timedelta(days=1), "future", [card],
                          evidence="confirmed")
            event_days = [day - timedelta(days=1), day]
            for event_day in [*event_days, day + timedelta(days=1)]:
                record_word_event(workspace, SUBJECT, event_day, batches[0], card,
                                  event_id=str(uuid4()), action="remembered", mode="review")
            profile, fact, items = _queue_and_profile(workspace, day)
            before = output_tree(root)
            view = load_profile_view(workspace, subject_id=SUBJECT, as_of=day,
                                     profile_root=profile, graph=_graph())
            sources = {source.source_id: source for source in view.sources}
            self.assertEqual(view.facts.contexts, (fact,))
            self.assertTrue(all(source.status == "available" for source in view.sources))
            self.assertEqual([source.kind for source in view.sources],
                             ["fact", "fact", "fact", "derived"])
            self.assertEqual(sources["learning_notes"].summary, {
                "visible_count": len(notes), "latest_recorded_on": day.isoformat(),
                "recent_notes": [{key: note[key] for key in
                                  ("note_id", "recorded_on", "original_text")}
                                 for note in notes[:5]],
            })
            self.assertEqual(sources["diagnostics"].summary, {
                "session_count": len(sessions), "latest_session_id": sessions[-1].session_id,
                "latest_status": sessions[-1].status, "latest_created_on": day.isoformat(),
            })
            self.assertEqual(sources["vocabulary_review"].summary, {
                "confirmed_batch_count": len(batches), "event_count": len(event_days),
                "latest_event_on": max(event_days).isoformat(),
            })
            mastery = sources["mastery_snapshot"].summary
            self.assertEqual(mastery["item_count"], len(items))
            self.assertEqual(mastery["level_counts"]["progressing"], len(items))
            self.assertEqual(mastery["derived_notice"], "derived_from_review_queue_not_m82_pass")
            json.dumps({source.source_id: source.summary for source in view.sources})
            self.assertEqual(output_tree(root), before)

    def test_cli_show_with_sources_text_and_json(self) -> None:
        day = date(2026, 12, 1)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace, _ = _source_workspace(root)
            append_note(workspace, "study", recorded_on=day)
            args = ("learner-profile", "show", "--subject", SUBJECT, "--as-of", day.isoformat(),
                    "--workspace", str(workspace.source), "--with-sources")
            before = output_tree(root)
            code, output, errors = _invoke_cli(main, *args)
            self.assertEqual((code, errors), (0, b""))
            self.assertIn(b"evidence logs:", output)
            self.assertIn(b"learning_notes [fact] available visible_count=1", output)
            self.assertIn(b"diagnostics [fact] available session_count=0", output)
            self.assertIn(b"vocabulary_review [fact] available confirmed_batch_count=0", output)
            self.assertIn(b"mastery_snapshot [derived] unavailable", output)
            code, output, errors = _invoke_cli(main, *args, "--json",
                                               "--profile-root", str(root / "direct-profile"))
            self.assertEqual((code, errors), (0, b""))
            document = json.loads(output)
            self.assertEqual(document["subject_id"], SUBJECT)
            self.assertEqual(document["as_of"], day.isoformat())
            self.assertEqual(document["facts"]["contexts"], [])
            self.assertEqual(document["sources"][0]["summary"]["latest_recorded_on"],
                             day.isoformat())
            registry = json.loads(workspace.source.read_text(encoding="utf-8"))
            del registry["state"]["learner_profile"]
            workspace.source.write_text(json.dumps(registry), encoding="utf-8")
            code, output, errors = _invoke_cli(main, *args, "--json")
            self.assertEqual((code, errors), (0, b""))
            self.assertEqual(json.loads(output)["facts"], {
                "subject_id": SUBJECT, "as_of": day.isoformat(),
                "evidence_logs": [], "contexts": [],
            })
            after = output_tree(root)
            before[workspace.source.relative_to(root).as_posix()] = workspace.source.read_bytes()
            self.assertEqual(after, before)

    def test_cli_without_sources_matches_fixed_wp1_bytes(self) -> None:
        source = fixed_source(
            REPO_ROOT, WP1_COMMIT, "ky/learner_profile/cli.py",
            lambda raw: b"def learner_profile_main(" in raw and b"with-sources" not in raw,
        )
        baseline = ModuleType("ky.learner_profile._wp1_cli")
        baseline.__package__ = "ky.learner_profile"
        exec(compile(source, f"{WP1_COMMIT}:ky/learner_profile/cli.py", "exec"),
             baseline.__dict__)
        from ky.learner_profile.cli import learner_profile_main

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = load_workspace(_workspace(root))
            append_profile_context(workspace.learner_profile, _fact("legacy"))
            record_step_attempts(workspace.learner_profile, graph=_graph(),
                                 attempts=[_attempt("legacy")])
            before = output_tree(root)
            for mode in ((), ("--json",)):
                args = ("show", "--subject", SUBJECT, "--as-of", "2026-12-01",
                        "--workspace", str(workspace.source), *mode)
                self.assertEqual(_invoke_cli(learner_profile_main, *args),
                                 _invoke_cli(baseline.learner_profile_main, *args))
            self.assertEqual(output_tree(root), before)
