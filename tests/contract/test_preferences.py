from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import time
from pathlib import Path

import yaml

from ky.__main__ import main
from ky.models import ContractError
from ky.preferences import check_config, load_preferences, parse_preferences
from ky.workspace import WORKSPACE_FILENAME, Workspace, load_workspace


def _public_preferences() -> dict:
    return {
        "schema_version": 1,
        "evidence_rule": "mentioned_only",
        "timezone": "UTC",
        "run": {"mode": "manual"},
        "sync": "local",
    }


def _scheduled(start: str = "07:00", end: str = "23:15") -> dict:
    return {"mode": "scheduled", "window": {"start": start, "end": end}}


class PreferencesContractTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / WORKSPACE_FILENAME
        self.file = self.source.with_name("preferences.yaml")
        self.registry = {
            "schema_version": 2,
            "subjects": {
                "alpha": {"name": "Alpha", "tree_grammar": "flat"},
                "beta": {"name": "Beta", "tree_grammar": "flat",
                         "question_source": "textbook_only"},
                "cardsa": {"name": "Cards A", "study_mode": "cards", "cards": "vocabulary",
                           "features": ["vocabulary"]},
                "cardsb": {"name": "Cards B", "study_mode": "cards", "cards": "vocabulary",
                           "features": ["vocabulary"]},
            },
            "reference": {
                "knowledge_trees": {},
                "exam_indexes": {},
                "vocabulary_db": "words.sqlite",
                "ledger": "ledger.yaml",
            },
            "materials": {"raw_root": "raw"},
            "state": {"review_queue": "queue", "plans": "plans"},
            "staging": "staging",
            "projection": "projection.sqlite",
        }

    def _write_registry(self) -> None:
        self.source.write_text(yaml.safe_dump(self.registry, sort_keys=False), encoding="utf-8")

    def _workspace(self) -> Workspace:
        self._write_registry()
        return load_workspace(self.source)

    def _register_preferences(self, text: str) -> None:
        self.registry["settings"] = {"preferences": self.file.name}
        self.file.write_text(text, encoding="utf-8")

    def _complete_registrations(self) -> None:
        self.registry["reference"]["knowledge_trees"] = {"alpha": "a.yaml", "beta": "b.yaml"}
        self.registry["reference"]["exam_indexes"] = {"alpha": ["a.json"]}
        self._register_preferences(yaml.safe_dump(_public_preferences()))

    def test_author_and_public_preferences(self) -> None:
        workspace = self._workspace()
        public = parse_preferences(_public_preferences(), workspace)
        self.assertEqual(public.evidence_rule, "mentioned_only")
        self.assertEqual(public.timezone, "UTC")
        self.assertEqual(public.run_mode, "manual")
        self.assertIsNone(public.run_window)
        self.assertEqual(public.sync, "local")
        self.assertEqual(public.gap_new_cards, {"cardsa": False, "cardsb": False})
        self.assertEqual(public.card_batch_size, {"cardsa": 15, "cardsb": 15})

        author = parse_preferences(_public_preferences() | {
            "evidence_rule": "studied_unless_denied",
            "timezone": "Europe/Paris",
            "run": _scheduled(),
            "sync": "site",
            "gap_new_cards": {"cardsa": True},
            "card_batch_size": {"cardsa": 7},
        }, workspace)
        self.assertEqual(author.evidence_rule, "studied_unless_denied")
        self.assertEqual(author.timezone, "Europe/Paris")
        self.assertEqual(author.run_mode, "scheduled")
        self.assertEqual(author.run_window, (time(7), time(23, 15)))
        self.assertEqual(author.sync, "site")
        self.assertEqual(author.gap_new_cards, {"cardsa": True, "cardsb": False})
        self.assertEqual(author.card_batch_size, {"cardsa": 7, "cardsb": 15})
        with self.assertRaises(TypeError):
            author.card_batch_size["cardsb"] = 6
        with self.assertRaises(TypeError):
            author.gap_new_cards["cardsb"] = True

    def test_ai_draft_preferences(self) -> None:
        workspace = self._workspace()
        old = _public_preferences()
        self.assertEqual(parse_preferences(old, workspace).ai_draft, {})
        tasks = {"synthetic.points": {"executor": "not-checked-here", "local_only": True},
                 "synthetic.other": {}}
        raw = old | {"ai_draft": {"tasks": tasks}}
        choices = parse_preferences(raw, workspace).ai_draft
        self.assertEqual(choices["synthetic.points"].executor, "not-checked-here")
        self.assertTrue(choices["synthetic.points"].local_only)
        self.assertEqual(choices["synthetic.other"].executor, "default")
        self.assertFalse(choices["synthetic.other"].local_only)
        tasks["synthetic.points"]["local_only"] = "true"
        with self.assertRaises(ContractError) as caught:
            parse_preferences(raw, workspace)
        self.assertEqual(caught.exception.path, "ai_draft.tasks.synthetic.points.local_only")

    def test_run_enabled_and_step_switch_shapes(self) -> None:
        workspace = self._workspace()
        base = _public_preferences()
        defaults = parse_preferences(base, workspace)
        self.assertFalse(defaults.run_enabled)
        self.assertEqual(defaults.step_switches, {})
        sid = "synthetic.extension.v2"
        run = {"mode": "manual", "enabled": True, "steps": {sid: {"enabled": False}}}
        prefs = parse_preferences(base | {"run": run}, workspace)
        self.assertTrue(prefs.run_enabled)
        self.assertEqual(prefs.step_switches, {sid: False})
        cases = (
            ({"enabled": 1}, "run.enabled"), ({"steps": []}, "run.steps"),
            ({"steps": {"synthetic": {"enabled": True}}}, "run.steps.synthetic"),
            ({"steps": {sid: {}}}, f"run.steps.{sid}.enabled"),
            ({"steps": {sid: {"enabled": "true"}}}, f"run.steps.{sid}.enabled"),
            ({"steps": {sid: {"enabled": False, "other": 1}}}, f"run.steps.{sid}.other"),
        )
        for changes, expected in cases:
            with self.subTest(path=expected), self.assertRaises(ContractError) as caught:
                parse_preferences(base | {"run": run | changes}, workspace)
            self.assertEqual(caught.exception.path, expected)

    def test_invalid_preferences_field_paths(self) -> None:
        workspace = self._workspace()
        missing = _public_preferences()
        del missing["sync"]
        with self.assertRaisesRegex(ContractError, "required field is missing") as caught:
            parse_preferences(missing, workspace)
        self.assertEqual(caught.exception.path, "sync")

        cases = (
            ({"extra": True}, "extra", "unknown field"),
            ({"schema_version": True}, "schema_version", "expected integer 1"),
            ({"evidence_rule": "always"}, "evidence_rule", "expected"),
            ({"run": {"mode": "automatic"}}, "run.mode", "expected"),
            ({"sync": "remote"}, "sync", "expected"),
            ({"timezone": "Missing/Zone"}, "timezone", "unknown timezone"),
            ({"run": {"mode": "scheduled"}}, "run.window", "required field is missing"),
            ({"run": _scheduled() | {"mode": "manual"}}, "run.window", "not allowed"),
            ({"run": _scheduled(end="07:00")}, "run.window", "must be earlier"),
            ({"run": _scheduled(start="7:00")}, "run.window.start", "expected HH:MM"),
            ({"gap_new_cards": {"ghost": True}}, "gap_new_cards.ghost", "unknown subject"),
            ({"gap_new_cards": {"alpha": True}}, "gap_new_cards.alpha", "not a cards subject"),
            ({"gap_new_cards": {"cardsa": 1}}, "gap_new_cards.cardsa", "expected a boolean"),
        )
        for changes, field, message in cases:
            with self.subTest(changes=changes):
                raw = _public_preferences() | changes
                with self.assertRaisesRegex(ContractError, message) as caught:
                    parse_preferences(raw, workspace)
                self.assertEqual(caught.exception.path, field)

    def test_invalid_card_batch_size_paths(self) -> None:
        workspace = self._workspace()
        for subject, size, message in (
            ("ghost", 1, "unknown subject"), ("alpha", 1, "not a cards subject"),
            *(("cardsa", value, "expected a positive integer") for value in (0, -1, True, "2")),
        ):
            with self.subTest(subject=subject, size=size):
                raw = _public_preferences() | {"card_batch_size": {subject: size}}
                with self.assertRaisesRegex(ContractError, message) as caught:
                    parse_preferences(raw, workspace)
                self.assertEqual(caught.exception.path, f"card_batch_size.{subject}")

    def test_duplicate_key_is_a_file_level_error(self) -> None:
        raw = _public_preferences() | {"run": _scheduled()}
        text = yaml.safe_dump(raw).replace('    start: ', '    start: "06:00"\n    start: ')
        self._register_preferences(text)
        with self.assertRaisesRegex(ContractError, "duplicate field 'start'") as caught:
            load_preferences(self._workspace())
        self.assertEqual(caught.exception.path, "settings.preferences")

    def test_loading_requires_registration(self) -> None:
        with self.assertRaisesRegex(ContractError, "not registered") as caught:
            load_preferences(self._workspace())
        self.assertEqual(caught.exception.path, "settings.preferences")

    def test_public_template(self) -> None:
        example = Path(__file__).resolve().parents[2] / "examples" / "preferences.yaml"
        self._register_preferences(example.read_text(encoding="utf-8"))
        preferences = load_preferences(self._workspace())
        self.assertEqual(preferences.evidence_rule, "mentioned_only")
        self.assertEqual(preferences.run_mode, "manual")
        self.assertEqual(preferences.sync, "local")
        self.assertFalse(preferences.gap_new_cards["cardsa"])

    def test_config_check_collects_missing_registrations_in_order(self) -> None:
        reference_fields = (
            "reference.knowledge_trees.alpha",
            "reference.knowledge_trees.beta",
            "reference.exam_indexes.alpha",
        )
        findings = check_config(self._workspace())
        self.assertEqual(tuple(f.field for f in findings),
                         ("settings.preferences", *reference_fields))

        self._register_preferences(yaml.safe_dump(_public_preferences() | {"timezone": "bad"}))
        findings = check_config(self._workspace())
        self.assertEqual(tuple(f.field for f in findings), ("timezone", *reference_fields))
        self.assertIn("unknown timezone", findings[0].problem)

        self._complete_registrations()
        self.assertEqual(check_config(self._workspace()), ())

    def _cli(self, *options: str) -> tuple[int, str, str]:
        self._write_registry()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = main(["preferences", "check", "--workspace", str(self.source), *options])
        return status, out.getvalue(), err.getvalue()

    def test_cli_passes_complete_configuration(self) -> None:
        self._complete_registrations()
        self.assertEqual(self._cli(), (0, "配置体检通过\n", ""))

    def test_cli_reports_findings_as_json(self) -> None:
        status, out, err = self._cli("--json")
        self.assertEqual((status, err), (1, ""))
        payload = json.loads(out)
        self.assertEqual(set(payload), {"findings"})
        expected = [
            {"field": finding.field, "problem": finding.problem}
            for finding in check_config(self._workspace())
        ]
        self.assertEqual(payload["findings"], expected)

    def test_cli_reports_workspace_contract_error(self) -> None:
        del self.registry["schema_version"]
        status, out, err = self._cli()
        self.assertEqual((status, out), (2, ""))
        self.assertIn("schema_version: required field is missing", err)
