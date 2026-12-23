from __future__ import annotations

import copy
import hashlib
import os
import subprocess
import sys
import tempfile
import types
import unittest
from dataclasses import fields
from pathlib import Path
from unittest.mock import patch

import yaml

from tests._resources import require_path
from tests._fixtures import set_nested_value

from ky.models import ContractError
from ky.workspace import (
    WORKSPACE_ENV,
    WORKSPACE_FILENAME,
    find_workspace,
    load_workspace,
)

ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_FILE = ROOT / WORKSPACE_FILENAME
# Last commit before M47 added the three script keys (AGENTS.md 12a: a pinned hash, not HEAD).
BASELINE_COMMIT = "54a971b"
DAILY_SCRIPT_KEYS = ("daily_ai_command", "site_pull_script", "site_release_script",
                     "question_ai_command", "notify_script")
# Last commit before M50-A2 added settings.question_ai_command (AGENTS.md 12a).
QUESTION_AI_BASELINE = "6aabf3a74693d2bb3018a19c33c2c66fc22c40bf"
# Last commit before M52 added settings.notify_script (AGENTS.md 12a).
NOTIFY_BASELINE = "991a6c3"
# study_mode 加入前的注册表。
REGISTRY_SEED_COMMIT = "81f4fed"

# Replacement implementations can register here and will run through the same
# language-independent acceptance contract.
LOADERS = [load_workspace]

BASE_DOCUMENT = {
    "schema_version": 2,
    "subjects": {
        "alpha": {"name": "Alpha", "tree_grammar": "named_chapters"},
        "beta": {"name": "Beta"},
    },
    "reference": {
        "knowledge_trees": {"alpha": "data/tree.yaml"},
        "exam_indexes": {"alpha": ["data/index.json"]},
        "paper_shapes": {},
        "topic_weights": "data/weights.json",
        "weight_batches": "data/batches.yaml",
        "vocabulary_db": "data/vocabulary.sqlite",
        "ledger": "data/materials.yaml",
    },
    "supplementary": {
        "alpha_supplement": {
            "kind": "cross_year_tree",
            "subject": "alpha",
            "description": "supplementary tree",
            "files": {"tree": "data/tree-all.yaml", "agreement": "data/agreement.yaml"},
        }
    },
    "materials": {"raw_root": "data/raw"},
    "products": {"lecture": "review/lecture"},
    "settings": {},
    "state": {"review_queue": "data/queue", "plans": "data/plans"},
    "staging": "staging",
    "projection": "data/projection.sqlite",
}


def _write_doc(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _write_local_doc(root: Path, doc: dict) -> Path:
    path = root / "kaoyan.workspace.local.yaml"
    _write_doc(path, doc)
    return path


def _path_snapshot(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


def _registry_variants(seed: dict) -> list[tuple[str, dict, bool]]:
    """Generate the former registry matrix as current workspace inputs."""
    variants: list[tuple[str, dict, bool]] = []

    def add(name: str, path: tuple[str, ...], value: object) -> None:
        document = copy.deepcopy(seed)
        set_nested_value(document, path, value)
        variants.append((name, document, False))

    for key in seed:
        document = copy.deepcopy(seed)
        del document[key]
        variants.append((f"missing-top-level-{key}", document,
                         key in {"supplementary", "products", "settings"}))
    add("schema-version-type", ("schema_version",), "2")
    add("subjects-type", ("subjects",), [])
    add("reference-type", ("reference",), [])
    unknown = copy.deepcopy(seed)
    unknown["unexpected"] = "value"
    variants.append(("unknown-root-key", unknown, False))
    subjects = seed["subjects"]
    subject = next(iter(subjects))
    profile = copy.deepcopy(subjects[subject])
    invalid_subjects = copy.deepcopy(subjects)
    del invalid_subjects[subject]
    invalid_subjects[f"{subject}-bad"] = profile
    add("invalid-subject-id", ("subjects",), invalid_subjects)
    add("subject-profile-type", ("subjects", subject), "profile")

    for name, value in (
        ("path-parent-segment", "../outside.yaml"),
        ("path-backslash", r"data\outside.yaml"),
        ("path-absolute", "/outside/workspace.yaml"),
    ):
        add(name, ("reference", "topic_weights"), value)

    reference = seed["reference"]
    add("syllabus-versions-type", ("reference", "syllabus_versions"), [])
    syllabus_subject = next(iter(reference.get("syllabus_versions", subjects)))
    for name, path, value in (
        ("syllabus-unknown-subject", ("reference", "syllabus_versions", "unknownsubject"),
         {"versions": {"2026": "data/tree.yaml"}, "mappings": []}),
        ("syllabus-record-type", ("reference", "syllabus_versions", syllabus_subject), "record"),
        ("syllabus-versions-empty", ("reference", "syllabus_versions", syllabus_subject,
                                      "versions"), {}),
        ("syllabus-invalid-label", ("reference", "syllabus_versions", syllabus_subject,
                                     "versions"), {"bad": "data/tree.yaml"}),
        ("syllabus-mappings-type", ("reference", "syllabus_versions", syllabus_subject,
                                    "mappings"), "mapping.yaml"),
        ("syllabus-effective-tree-mismatch", ("reference", "syllabus_versions",
                                                syllabus_subject, "versions"),
         {"2099": "data/another-tree.yaml"}),
    ):
        add(name, path, value)
    existing_path = next(iter(reference["syllabus_versions"][syllabus_subject]["versions"].values()))
    add("syllabus-duplicate-path", ("reference", "syllabus_versions", syllabus_subject,
                                     "versions"), {"2026": existing_path, "2027": existing_path})
    add("paper-shapes-type", ("reference", "paper_shapes"), [])
    add("paper-shapes-unknown-subject", ("reference", "paper_shapes"),
        {"unknownsubject": "data/paper.yaml"})
    add("paper-shapes-invalid-path", ("reference", "paper_shapes"),
        {subject: "../paper.yaml"})
    add("weight-batches-invalid-path", ("reference", "weight_batches"), "../batches.yaml")
    add("weight-batches-type", ("reference", "weight_batches"), [])
    add("exam-index-unknown-subject-before-value-type", ("reference", "exam_indexes"),
        {"unknownsubject": "not-a-list"})

    for key in seed:
        document = copy.deepcopy(seed)
        del document[key]
        if key == "schema_version":
            document["subjects"] = []
        else:
            document["schema_version"] = "2"
        variants.append((f"double-error-schema-before-{key}", document, False))

    def paired(
        name: str,
        first: tuple[str, ...],
        first_value: object,
        second: tuple[str, ...],
        second_value: object,
    ) -> None:
        document = copy.deepcopy(seed)
        set_nested_value(document, first, first_value)
        set_nested_value(document, second, second_value)
        variants.append((name, document, False))

    paired("subject-before-reference", ("subjects", subject), "profile",
           ("reference", "topic_weights"), "../bad")
    paired("knowledge-before-syllabus", ("reference", "knowledge_trees"), [],
           ("reference", "syllabus_versions"), [])
    paired("syllabus-before-exam-indexes", ("reference", "syllabus_versions"), [],
           ("reference", "exam_indexes"), [])
    paired("exam-indexes-before-paper-shapes", ("reference", "exam_indexes"), [],
           ("reference", "paper_shapes"), [])
    paired("paper-shapes-before-weight-path", ("reference", "paper_shapes"), [],
           ("reference", "topic_weights"), "../bad")
    paired("reference-before-supplementary", ("reference", "topic_weights"), "../bad",
           ("supplementary",), [])
    paired("supplementary-before-materials", ("supplementary",), [], ("materials",), [])
    paired("materials-before-products", ("materials",), [], ("products",), [])
    paired("products-before-settings", ("products",), [], ("settings",), [])
    paired("settings-before-state", ("settings",), [], ("state",), [])
    paired("state-before-staging", ("state",), [], ("staging",), "../bad")
    paired("staging-before-projection", ("staging",), "../bad",
           ("projection",), "../bad")
    return variants


class WorkspaceContractTests(unittest.TestCase):
    def test_textbook_tree_view_roles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / WORKSPACE_FILENAME
            document = copy.deepcopy(BASE_DOCUMENT)
            view = document["supplementary"]["alpha_supplement"]
            view["kind"] = "textbook_tree"
            view["files"] = {"tree": "data/book.yaml"}
            _write_doc(path, document)
            self.assertIn("alpha_supplement", load_workspace(path).supplementary)
            view["files"]["mapping"] = "data/mapping.yaml"
            _write_doc(path, document)
            self.assertIn("mapping", load_workspace(path).supplementary[
                "alpha_supplement"].files)
            view["files"] = {"mapping": "data/mapping.yaml"}
            _write_doc(path, document)
            with self.assertRaisesRegex(ContractError, "required role is missing"):
                load_workspace(path)
            view["files"] = {"tree": "data/book.yaml", "unknown": "data/x.yaml"}
            _write_doc(path, document)
            with self.assertRaisesRegex(ContractError, "unknown field"):
                load_workspace(path)

    def test_concept_source_requires_only_a_registered_subject_and_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / WORKSPACE_FILENAME
            document = copy.deepcopy(BASE_DOCUMENT)
            subject = next(iter(document["subjects"]))
            document["subjects"][subject].pop("features", None)
            source = {"path": "deck.yaml"}
            document["reference"]["card_sources"] = {subject: {"concept_v1": source}}
            (root / "deck.yaml").touch()
            _write_doc(path, document)
            workspace = load_workspace(path)
            field = f"reference.card_sources.{subject}.concept_v1"
            self.assertEqual(workspace.require(f"{field}.path"), root / "deck.yaml")
            source["resource_prefix"] = "not-allowed"
            _write_doc(path, document)
            with self.assertRaises(ContractError) as caught:
                load_workspace(path)
            self.assertEqual(caught.exception.path, f"{field}.resource_prefix")

    def test_card_sources_by_subject_and_format(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / WORKSPACE_FILENAME
            document = copy.deepcopy(BASE_DOCUMENT)
            first, second = document["subjects"]
            sources = {}
            for subject in (first, second):
                document["subjects"][subject]["features"] = ["vocabulary"]
                sources[subject] = {"vocabulary_v1": {
                    "path": f"{subject}.sqlite", "resource_prefix": f"{subject}-batch",
                    "source_tier": "checked_by_ledger",
                }}
            document["reference"]["card_sources"] = sources
            sources[first]["vocabulary_v1"]["legacy_delivery"] = True
            _write_doc(path, document)
            workspace = load_workspace(path)
            bank = workspace.card_sources[first]["vocabulary_v1"]
            self.assertEqual(bank.path, root / f"{first}.sqlite")
            self.assertEqual(bank.resource_prefix, f"{first}-batch")
            self.assertEqual(bank.source_tier, "checked_by_ledger")
            self.assertTrue(bank.legacy_delivery)
            self.assertFalse(workspace.card_sources[second]["vocabulary_v1"].legacy_delivery)
            bank.path.touch()
            field = f"reference.card_sources.{first}.vocabulary_v1.path"
            self.assertEqual(workspace.require(field), bank.path)

            field = f"reference.card_sources.{second}"
            cases = (
                ({}, field, "registered vocabulary subject"),
                ({"spellings": {}}, f"{field}.spellings", "unsupported card source format"),
                ({"resource_prefix": bank.resource_prefix},
                 f"{field}.vocabulary_v1.resource_prefix", "duplicate resource prefix"),
                ({"legacy_delivery": True}, f"{field}.vocabulary_v1.legacy_delivery",
                 "legacy delivery already assigned"),
                ({"unexpected": False}, f"{field}.vocabulary_v1.unexpected", "unknown"),
            )
            for changes, error_path, message in cases:
                with self.subTest(changes=changes):
                    invalid = copy.deepcopy(document)
                    other = invalid["reference"]["card_sources"][second]
                    if not changes:
                        del invalid["subjects"][second]["features"]
                    elif any(isinstance(value, dict) for value in changes.values()):
                        other.update(changes)
                    else:
                        other["vocabulary_v1"].update(changes)
                    _write_doc(path, invalid)
                    with self.assertRaisesRegex(ContractError, message) as caught:
                        load_workspace(path)
                    self.assertTrue(caught.exception.path.endswith(error_path), caught.exception)

    def test_current_registry_loads_vocabulary_cards_for_eng1(self) -> None:
        # Copy only the main registry so this test does not read a local overlay.
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            source.write_bytes(WORKSPACE_FILE.read_bytes())
            profile = load_workspace(source).subject_profiles["eng1"]
        self.assertEqual(profile.study_mode, "cards")
        self.assertEqual(profile.cards, "vocabulary")

    def test_subject_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            document = copy.deepcopy(BASE_DOCUMENT)
            subject = next(iter(document["subjects"]))
            profile = document["subjects"][subject]
            _write_doc(source, document)
            self.assertEqual(load_workspace(source).subject_profiles[subject].aliases, ())
            profile["aliases"] = ["Alpha study", "Another name"]
            _write_doc(source, document)
            self.assertEqual(load_workspace(source).subject_profiles[subject].aliases,
                             tuple(profile["aliases"]))
            for value, suffix in (("Alpha", ""), ([" "], "[0]"), ([3], "[0]")):
                with self.subTest(value=value):
                    profile["aliases"] = value
                    _write_doc(source, document)
                    with self.assertRaises(ContractError) as caught:
                        load_workspace(source)
                    self.assertEqual(caught.exception.path, f"subjects.{subject}.aliases{suffix}")

    def test_subject_study_modes(self) -> None:
        cases = (
            ({"features": ["vocabulary"]}, ("lesson", None), None),
            ({"study_mode": "lesson"}, ("lesson", None), None),
            ({"features": ["vocabulary"], "study_mode": "cards", "cards": "vocabulary"},
             ("cards", "vocabulary"), None),
            ({"study_mode": "cards"}, None, ("cards", "required field is missing")),
            ({"cards": "vocabulary"}, None, ("cards", "cards require study_mode: cards")),
            ({"study_mode": "lesson", "cards": "vocabulary"}, None,
             ("cards", "cards require study_mode: cards")),
            ({"study_mode": "cards", "cards": "concept"}, None,
             ("cards", "card kind not implemented yet")),
            ({"study_mode": "cards", "cards": "vocabulary"}, None,
             ("cards", "vocabulary cards require vocabulary feature")),
            ({"study_mode": "unknown"}, None, ("study_mode", "unknown study mode")),
            ({"study_mode": "cards", "cards": "unknown"}, None,
             ("cards", "unknown card kind")),
        )
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            for options, expected, error in cases:
                with self.subTest(options=options):
                    document = copy.deepcopy(BASE_DOCUMENT)
                    document["subjects"]["alpha"].update(options)
                    _write_doc(source, document)
                    if error is None:
                        profile = load_workspace(source).subject_profiles["alpha"]
                        self.assertEqual((profile.study_mode, profile.cards), expected)
                    else:
                        key, message = error
                        with self.assertRaisesRegex(ContractError, message) as caught:
                            load_workspace(source)
                        self.assertEqual(caught.exception.path, f"subjects.alpha.{key}")

    def test_weighted_mastery_is_a_registered_subject_feature(self) -> None:
        document = copy.deepcopy(BASE_DOCUMENT)
        document["subjects"]["alpha"]["features"] = ["weighted_mastery"]
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            _write_doc(source, document)
            workspace = load_workspace(source)
            self.assertEqual(workspace.subject_profiles["alpha"].features,
                             ("weighted_mastery",))

            document["subjects"]["alpha"]["features"] = ["unrecognized"]
            _write_doc(source, document)
            with self.assertRaises(ContractError) as caught:
                load_workspace(source)
        self.assertEqual(caught.exception.path, "subjects.alpha.features[0]")

    def test_single_error_variant_table(self) -> None:
        seed = yaml.safe_load(WORKSPACE_FILE.read_text(encoding="utf-8"))
        variants = _registry_variants(seed)
        retired = {
            "double-error-schema-before-schema_version",
            "double-error-schema-before-subjects",
            "double-error-schema-before-reference",
            "double-error-schema-before-materials",
            "double-error-schema-before-state",
            "double-error-schema-before-staging",
            "double-error-schema-before-projection",
            "subject-before-reference", "knowledge-before-syllabus",
            "syllabus-before-exam-indexes", "exam-indexes-before-paper-shapes",
            "paper-shapes-before-weight-path", "reference-before-supplementary",
            "supplementary-before-materials", "materials-before-products",
            "products-before-settings", "settings-before-state", "state-before-staging",
            "staging-before-projection",
        }
        cases = [row for row in variants if row[0] not in retired]
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            for name, document, expected_success in cases:
                with self.subTest(variant=name):
                    _write_doc(source, document)
                    if expected_success:
                        load_workspace(source)
                    else:
                        with self.assertRaises(ContractError):
                            load_workspace(source)

    def test_syllabus_versions_effective_pointer_and_labels(self) -> None:
        document = copy.deepcopy(BASE_DOCUMENT)
        document["reference"]["syllabus_versions"] = {
            "alpha": {"versions": {"2026": "data/tree.yaml"}, "mappings": []}
        }
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            _write_doc(source, document)
            workspace = load_workspace(source)
            self.assertEqual(
                workspace.syllabus_versions["alpha"].versions["2026"],
                source.parent / "data/tree.yaml",
            )
            self.assertEqual(workspace.effective_version("alpha"), "2026")
            self.assertIsNone(workspace.effective_version("beta"))
            self.assertEqual(
                workspace.require_all("reference.syllabus_versions.alpha.mappings"), ()
            )

            altered = copy.deepcopy(document)
            altered["reference"]["syllabus_versions"]["alpha"]["versions"] = {
                "2026": "data/other-tree.yaml"
            }
            _write_doc(source, altered)
            with self.assertRaisesRegex(ContractError, "reference.knowledge_trees.alpha"):
                load_workspace(source)

            altered["reference"]["syllabus_versions"]["alpha"]["versions"] = {
                2026: "data/tree.yaml"
            }
            _write_doc(source, altered)
            with self.assertRaisesRegex(ContractError, "four-digit string"):
                load_workspace(source)

            altered["reference"]["syllabus_versions"]["alpha"]["versions"] = {
                "2026": "data/tree.yaml"
            }
            altered["reference"]["syllabus_versions"]["ghost"] = {
                "versions": {"2026": "data/tree.yaml"}, "mappings": []
            }
            _write_doc(source, altered)
            with self.assertRaisesRegex(ContractError, "subject is not declared"):
                load_workspace(source)

    def test_syllabus_versions_reject_duplicate_tree_path(self) -> None:
        document = copy.deepcopy(BASE_DOCUMENT)
        document["reference"]["syllabus_versions"] = {
            "alpha": {
                "versions": {
                    "2026": "data/tree.yaml",
                    "2027": "data/tree.yaml",
                },
                "mappings": [],
            }
        }
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            _write_doc(source, document)
            with self.assertRaises(ContractError) as context:
                load_workspace(source)
            self.assertEqual(
                context.exception.path,
                "reference.syllabus_versions.alpha.versions.2027",
            )
            self.assertIn("already registered", str(context.exception))

    def test_effective_version_is_independent_of_version_mapping_order(self) -> None:
        document = copy.deepcopy(BASE_DOCUMENT)
        document["reference"]["syllabus_versions"] = {
            "alpha": {
                "versions": {
                    "2026": "data/tree.yaml",
                    "2027": "data/other-tree.yaml",
                },
                "mappings": [],
            }
        }
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            _write_doc(source, document)
            self.assertEqual(load_workspace(source).effective_version("alpha"), "2026")

            document["reference"]["syllabus_versions"]["alpha"]["versions"] = {
                "2027": "data/other-tree.yaml",
                "2026": "data/tree.yaml",
            }
            _write_doc(source, document)
            self.assertEqual(load_workspace(source).effective_version("alpha"), "2026")

    def test_require_mapping_list_error_depends_on_registration(self) -> None:
        document = copy.deepcopy(BASE_DOCUMENT)
        document["reference"]["syllabus_versions"] = {
            "alpha": {"versions": {"2026": "data/tree.yaml"}, "mappings": []}
        }
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            _write_doc(source, document)
            workspace = load_workspace(source)
            with self.assertRaises(ContractError) as registered:
                workspace.require("reference.syllabus_versions.alpha.mappings")
            self.assertEqual(
                registered.exception.path,
                "reference.syllabus_versions.alpha.mappings",
            )
            self.assertIn("use require_all", str(registered.exception))

            with self.assertRaises(ContractError) as missing:
                workspace.require("reference.syllabus_versions.ghost.mappings")
            self.assertEqual(
                missing.exception.path,
                "reference.syllabus_versions.ghost.mappings",
            )
            self.assertIn("not registered", str(missing.exception))

    def test_1_repository_registry(self) -> None:
        repo = Path(__file__).resolve().parents[2]
        expected_indexes = {path.relative_to(repo).as_posix() for path in (repo / "data/exam_questions").glob("*.json")}

        for loader in LOADERS:
            with self.subTest(loader=loader.__name__):
                workspace = loader(repo / WORKSPACE_FILENAME)
                self.assertEqual(workspace.subjects, tuple(workspace.subject_profiles))
                actual_indexes = {path.relative_to(repo).as_posix() for paths in workspace.exam_indexes.values() for path in paths}
                self.assertEqual(actual_indexes, expected_indexes)
                self.assertEqual(
                    sum(map(len, workspace.exam_indexes.values())),
                    len(expected_indexes),
                )
                single_keys = [
                    "reference.topic_weights",
                    "reference.vocabulary_db",
                    "reference.ledger",
                    "materials.raw_root",
                ]
                if workspace.weight_batches is not None:
                    single_keys.append("reference.weight_batches")
                single_keys.extend(f"reference.knowledge_trees.{key}" for key in workspace.knowledge_trees)
                single_keys.extend(
                    f"reference.paper_shapes.{key}" for key in workspace.paper_shapes
                )
                single_keys.extend(
                    f"reference.timetable_schools.{key}"
                    for key in workspace.timetable_schools
                )
                single_keys.extend(
                    f"supplementary.{name}.files.{role}"
                    for name, view in workspace.supplementary.items()
                    for role in view.files
                )
                single_keys.extend(f"products.{key}" for key in workspace.products)
                if workspace.exam_config is not None:
                    single_keys.append("settings.exam_config")
                # Raw materials and product workspaces are gitignored; a clean clone lacks them
                # (C1, WP-G1). Every tracked registration is still required to exist.
                ignored = {
                    "materials.raw_root": (workspace.raw_root, "按 data/materials.yaml 重取原始资料"),
                }
                ignored.update(
                    (f"products.{key}", (path, "本机产品工作区，由对应生产线工具生成或从备份恢复"))
                    for key, path in workspace.products.items()
                )
                for key in single_keys:
                    if key in ignored and not ignored[key][0].exists():
                        with self.subTest(missing_resource=key):
                            require_path(self, *ignored[key])
                        continue
                    workspace.require(key)
                for subject in workspace.exam_indexes:
                    workspace.require_all(f"reference.exam_indexes.{subject}")

    def test_2_paths_are_relative_to_registry_even_from_child_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source = base / "copied" / WORKSPACE_FILENAME
            _write_doc(source, BASE_DOCUMENT)
            child = source.parent / "deep" / "inside"
            child.mkdir(parents=True)
            for loader in LOADERS:
                with self.subTest(loader=loader.__name__):
                    loaded = loader(source)
                    self.assertEqual(loaded.root, source.parent.absolute())
                    self.assertEqual(loaded.topic_weights, source.parent / "data/weights.json")
                    self.assertEqual(
                        loaded.weight_batches, source.parent / "data/batches.yaml"
                    )
                    with patch("pathlib.Path.cwd", return_value=child):
                        found = find_workspace()
                    self.assertEqual(found, source.absolute())

    def test_3_structure_rejections_report_contract_paths(self) -> None:
        cases: list[tuple[str, str]] = []

        def altered(label: str, path: str, value: object = None, *, remove: bool = False, expected: str | None = None) -> None:
            doc = copy.deepcopy(BASE_DOCUMENT)
            node = doc
            bits = path.split(".")
            for part in bits[:-1]:
                node = node[part]
            if remove:
                del node[bits[-1]]
            else:
                node[bits[-1]] = value
            cases.append((label, expected if expected is not None else path, yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)))

        cases.append(("top-level list", "", "- one\n"))
        altered("unknown top-level", "mystery", "x")
        altered("unknown reference", "reference.mystery", "x")
        altered("paper shape undeclared subject", "reference.paper_shapes.gamma", "data/gamma.yaml")
        altered("unknown view", "supplementary.alpha_supplement.mystery", "x")
        altered("schema version 1", "schema_version", 1)
        altered("boolean version", "schema_version", True)
        altered("missing version", "schema_version", remove=True)
        altered("empty subjects", "subjects", {})
        altered("subjects list", "subjects", ["alpha"])
        altered(
            "invalid subject id",
            "subjects",
            {"CS408": {"name": "Alpha"}},
            expected="subjects.CS408",
        )
        altered(
            "missing profile name",
            "subjects.alpha",
            {"tree_grammar": "named_chapters"},
            expected="subjects.alpha.name",
        )
        altered(
            "unknown profile field",
            "subjects.alpha.extra",
            "x",
            expected="subjects.alpha.extra",
        )
        altered(
            "unknown tree grammar",
            "subjects.alpha.tree_grammar",
            "nested",
            expected="subjects.alpha.tree_grammar",
        )
        altered(
            "wrong feature type",
            "subjects.alpha.features",
            "vocabulary",
            expected="subjects.alpha.features",
        )
        altered(
            "unknown feature",
            "subjects.alpha.features",
            ["unknown"],
            expected="subjects.alpha.features[0]",
        )
        altered(
            "tree without grammar",
            "subjects.alpha.tree_grammar",
            remove=True,
            expected="subjects.alpha.tree_grammar",
        )
        altered(
            "unknown tree subject",
            "reference.knowledge_trees",
            {"unknown": "tree.yaml"},
            expected="reference.knowledge_trees.unknown",
        )
        altered(
            "unknown index subject",
            "reference.exam_indexes",
            {"unknown": ["index.json"]},
            expected="reference.exam_indexes.unknown",
        )
        altered("empty index list", "reference.exam_indexes.alpha", [])
        altered(
            "duplicate index path",
            "reference.exam_indexes",
            {"alpha": ["same.json"], "beta": ["same.json"]},
            expected="reference.exam_indexes.beta[0]",
        )
        altered("unknown kind", "supplementary.alpha_supplement.kind", "unknown")
        altered("unknown view subject", "supplementary.alpha_supplement.subject", "unknown")
        altered(
            "missing agreement role",
            "supplementary.alpha_supplement.files",
            {"tree": "tree.yaml"},
            expected="supplementary.alpha_supplement.files.agreement",
        )
        altered(
            "extra view role",
            "supplementary.alpha_supplement.files",
            {"tree": "tree.yaml", "agreement": "agreement.yaml", "other": "other.yaml"},
            expected="supplementary.alpha_supplement.files.other",
        )
        altered("numeric path", "reference.topic_weights", 42)
        raw_duplicates = [
            ("top duplicate", "schema_version", "schema_version: 2\nschema_version: 2\n"),
            ("nested duplicate", "reference.topic_weights", yaml.safe_dump(BASE_DOCUMENT, allow_unicode=True, sort_keys=False).replace("reference:\n", "reference:\n  topic_weights: data/other.json\n", 1)),
            # Round-45 review M1: a quoted parent key and a flow mapping must still report the
            # real duplicated field, not a neighbour left over from text re-parsing.
            ("quoted parent duplicate", "reference.topic_weights", yaml.safe_dump(BASE_DOCUMENT, allow_unicode=True, sort_keys=False).replace("reference:\n", '"reference":\n  topic_weights: data/other.json\n', 1)),
            ("flow mapping duplicate", "materials.raw_root", yaml.safe_dump(BASE_DOCUMENT, allow_unicode=True, sort_keys=False).replace("materials:\n  raw_root: data/raw\n", "materials: {raw_root: data/raw, raw_root: data/other}\n", 1)),
        ]

        for loader in LOADERS:
            for label, expected_field, content in cases:
                with self.subTest(loader=loader.__name__, case=label), tempfile.TemporaryDirectory() as temporary:
                    source = Path(temporary) / WORKSPACE_FILENAME
                    source.write_text(content, encoding="utf-8")
                    with self.assertRaises(ContractError) as caught:
                        loader(source)
                    self.assertEqual(caught.exception.path, expected_field, msg=label)
            for label, expected_field, content in raw_duplicates:
                with self.subTest(loader=loader.__name__, case=label), tempfile.TemporaryDirectory() as temporary:
                    source = Path(temporary) / WORKSPACE_FILENAME
                    source.write_text(content, encoding="utf-8")
                    with self.assertRaises(ContractError) as caught:
                        loader(source)
                    self.assertEqual(caught.exception.path, expected_field, msg=label)

    def test_3b_cyclic_alias_is_a_contract_violation_not_a_crash(self) -> None:
        # Round-45 re-review M4: a self-referencing alias must be rejected, not recurse forever.
        content = (
            "schema_version: 2\n"
            "subjects: {alpha: {name: Alpha, tree_grammar: named_chapters}}\n"
            "reference: &x\n  self: *x\n"
        )
        for loader in LOADERS:
            with self.subTest(loader=loader.__name__), tempfile.TemporaryDirectory() as temporary:
                source = Path(temporary) / WORKSPACE_FILENAME
                source.write_text(content, encoding="utf-8")
                with self.assertRaises(ContractError) as caught:
                    loader(source)
                self.assertEqual(caught.exception.path, "reference.self")

    def test_4_registered_path_syntax_is_rejected(self) -> None:
        bad_paths = ["/abs", "C:/x", "C:x", "\\\\server\\share", "a\\b", "a/../b", "./a", "a//b", "a/", ""]
        for loader in LOADERS:
            for value in bad_paths:
                with self.subTest(loader=loader.__name__, path=value), tempfile.TemporaryDirectory() as temporary:
                    doc = copy.deepcopy(BASE_DOCUMENT)
                    doc["reference"]["topic_weights"] = value
                    source = Path(temporary) / WORKSPACE_FILENAME
                    _write_doc(source, doc)
                    with self.assertRaises(ContractError) as caught:
                        loader(source)
                    self.assertEqual(caught.exception.path, "reference.topic_weights")

            with tempfile.TemporaryDirectory() as temporary:
                doc = copy.deepcopy(BASE_DOCUMENT)
                doc["reference"]["weight_batches"] = "../outside.yaml"
                source = Path(temporary) / WORKSPACE_FILENAME
                _write_doc(source, doc)
                with self.assertRaises(ContractError) as caught:
                    loader(source)
                self.assertEqual(caught.exception.path, "reference.weight_batches")

    def test_4b_weight_batches_registration_is_optional(self) -> None:
        for loader in LOADERS:
            with self.subTest(loader=loader.__name__), tempfile.TemporaryDirectory() as temporary:
                doc = copy.deepcopy(BASE_DOCUMENT)
                doc["reference"].pop("weight_batches")
                source = Path(temporary) / WORKSPACE_FILENAME
                _write_doc(source, doc)
                workspace = loader(source)
                self.assertIsNone(workspace.weight_batches)
                with self.assertRaises(ContractError) as caught:
                    workspace.require("reference.weight_batches")
                self.assertEqual(caught.exception.path, "reference.weight_batches")

    def test_4c_site_releases_is_an_optional_read_only_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            source = root / WORKSPACE_FILENAME

            # Unregistered (the default registry) loads fine and stays unreadable.
            _write_doc(source, BASE_DOCUMENT)
            workspace = load_workspace(source)
            self.assertIsNone(workspace.site_releases)
            with self.assertRaises(ContractError) as caught:
                workspace.require("state.site_releases")
            self.assertEqual(caught.exception.path, "state.site_releases")
            self.assertIn("not registered", str(caught.exception))
            with self.assertRaises(ContractError) as caught:
                workspace.write_target("state.site_releases")
            self.assertEqual(caught.exception.path, "state.site_releases")

            # Registered directory: require() returns it, write_target() still refuses.
            doc = copy.deepcopy(BASE_DOCUMENT)
            doc["state"]["site_releases"] = "data/releases"
            _write_doc(source, doc)
            (root / "data" / "releases").mkdir(parents=True)
            workspace = load_workspace(source)
            self.assertEqual(workspace.site_releases, root / "data" / "releases")
            self.assertEqual(
                workspace.require("state.site_releases"), root / "data" / "releases"
            )
            with self.assertRaises(ContractError) as caught:
                workspace.write_target("state.site_releases")
            self.assertEqual(caught.exception.path, "state.site_releases")
            # Registering this read-only key does not open the other state.* targets.
            with self.assertRaises(ContractError) as caught:
                workspace.require("state.plans")
            self.assertEqual(caught.exception.path, "state.plans")

            # Missing directory and wrong type are contract errors on require().
            doc["state"]["site_releases"] = "data/missing-releases"
            _write_doc(source, doc)
            with self.assertRaises(ContractError) as caught:
                load_workspace(source).require("state.site_releases")
            self.assertEqual(caught.exception.path, "state.site_releases")
            self.assertIn("registered directory does not exist", str(caught.exception))

            (root / "releases-file").write_text("x", encoding="utf-8")
            doc["state"]["site_releases"] = "releases-file"
            _write_doc(source, doc)
            with self.assertRaises(ContractError) as caught:
                load_workspace(source).require("state.site_releases")
            self.assertEqual(caught.exception.path, "state.site_releases")
            self.assertIn("expected a directory", str(caught.exception))

            # Invalid values are rejected at load time, like any other registered path.
            for invalid in (42, "../outside-releases"):
                with self.subTest(invalid=invalid):
                    doc["state"]["site_releases"] = invalid
                    _write_doc(source, doc)
                    with self.assertRaises(ContractError) as caught:
                        load_workspace(source)
                    self.assertEqual(caught.exception.path, "state.site_releases")

            # The normal home for this key is the local overlay; it behaves the same.
            _write_doc(source, BASE_DOCUMENT)
            _write_local_doc(root, {
                "schema_version": 1,
                "state": {"site_releases": "personal/releases"},
            })
            (root / "personal" / "releases").mkdir(parents=True)
            workspace = load_workspace(source)
            self.assertEqual(workspace.site_releases, root / "personal" / "releases")
            self.assertEqual(
                workspace.require("state.site_releases"),
                root / "personal" / "releases",
            )

    def test_5_lazy_existence_type_and_symlink_checks(self) -> None:
        for loader in LOADERS:
            with self.subTest(loader=loader.__name__), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "workspace"
                root.mkdir()
                source = root / WORKSPACE_FILENAME
                doc = copy.deepcopy(BASE_DOCUMENT)
                doc["reference"]["topic_weights"] = "missing.json"
                doc["materials"]["raw_root"] = "raw-file"
                doc["reference"]["vocabulary_db"] = "as-directory"
                doc["products"]["lecture"] = "raw-file"
                _write_doc(source, doc)
                (root / "raw-file").write_text("x", encoding="utf-8")
                (root / "as-directory").mkdir()
                workspace = loader(source)  # Registered paths need not exist at load time.
                with self.assertRaises(ContractError) as caught:
                    workspace.require("reference.knowledge_trees.unknown")
                self.assertEqual(caught.exception.path, "reference.knowledge_trees.unknown")
                with self.assertRaises(ContractError) as caught:
                    workspace.require("reference.topic_weights")
                self.assertEqual(caught.exception.path, "reference.topic_weights")
                with self.assertRaises(ContractError) as caught:
                    workspace.require("reference.vocabulary_db")
                self.assertEqual(caught.exception.path, "reference.vocabulary_db")
                with self.assertRaises(ContractError) as caught:
                    workspace.require("materials.raw_root")
                self.assertEqual(caught.exception.path, "materials.raw_root")
                with self.assertRaises(ContractError) as caught:
                    workspace.require("products.lecture")
                self.assertEqual(caught.exception.path, "products.lecture")
                with self.assertRaises(ContractError) as caught:
                    workspace.require_all("reference.exam_indexes.alpha")
                self.assertEqual(caught.exception.path, "reference.exam_indexes.alpha")
                with self.assertRaises(ContractError) as caught:
                    workspace.require("reference.exam_indexes.alpha")
                self.assertEqual(caught.exception.path, "reference.exam_indexes.alpha")
                self.assertIn("use require_all", str(caught.exception))
                # Write targets are never require()-able, even when registered (spec section 4).
                for write_target in (
                    "state.review_queue", "state.plans", "staging", "projection",
                ):
                    with self.assertRaises(ContractError) as caught:
                        workspace.require(write_target)
                    self.assertEqual(caught.exception.path, write_target)

                # A directory junction needs no special privilege on Windows, so the
                # escapes-the-workspace check is exercised even where symlinks are refused.
                if os.name == "nt":
                    import _winapi

                    outside_dir = Path(temporary) / "outside-dir"
                    outside_dir.mkdir()
                    junction_doc = copy.deepcopy(doc)
                    junction_doc["products"]["lecture"] = "junction-dir"
                    _write_doc(source, junction_doc)
                    _winapi.CreateJunction(str(outside_dir), str(root / "junction-dir"))
                    junction_workspace = loader(source)
                    with self.assertRaises(ContractError) as caught:
                        junction_workspace.require("products.lecture")
                    self.assertEqual(caught.exception.path, "products.lecture")
                    self.assertIn("outside the workspace", str(caught.exception))
                    _write_doc(source, doc)
                with self.assertRaises(ContractError) as caught:
                    workspace.require_all("reference.topic_weights")
                self.assertEqual(caught.exception.path, "reference.topic_weights")

    def test_write_target_registered_path_does_not_require_or_create_target(self) -> None:
        for loader in LOADERS:
            with self.subTest(loader=loader.__name__), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "workspace"
                root.mkdir()
                source = root / WORKSPACE_FILENAME
                _write_doc(source, BASE_DOCUMENT)
                workspace = loader(source)

                target = workspace.write_target("state.plans")

                self.assertEqual(target, root / "data" / "plans")
                self.assertFalse(target.exists())

    def test_write_target_rejects_existing_targets_with_wrong_type(self) -> None:
        targets = (
            ("state.review_queue", ("state", "review_queue"), "data/queue", False),
            ("state.plans", ("state", "plans"), "data/plans", False),
            ("state.routes", ("state", "routes"), "data/routes", False),
            ("state.timetable", ("state", "timetable"), "data/timetable.yaml", True),
            ("staging", ("staging",), "data/staging", False),
            ("state.availability", ("state", "availability"), "data/availability", True),
            ("projection", ("projection",), "data/projection.sqlite", True),
        )
        for key, document_path, relative, wrong_is_directory in targets:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "workspace"
                root.mkdir()
                doc = copy.deepcopy(BASE_DOCUMENT)
                if document_path[0] == "state":
                    doc["state"][document_path[1]] = relative
                else:
                    doc[document_path[0]] = relative
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                if wrong_is_directory:
                    target.mkdir()
                    expected = "expected a file"
                else:
                    target.write_text("occupied", encoding="utf-8")
                    expected = "expected a directory"
                source = root / WORKSPACE_FILENAME
                _write_doc(source, doc)

                with self.assertRaises(ContractError) as caught:
                    load_workspace(source).write_target(key)

                self.assertEqual(caught.exception.path, key)
                self.assertIn(expected, str(caught.exception))

    def test_write_target_accepts_exactly_the_write_destinations(self) -> None:
        # sol round 90, W2: the allowed-key set was only sampled; pin all of it.
        doc = copy.deepcopy(BASE_DOCUMENT)
        doc["state"] = {**doc["state"], "availability": "data/availability.yaml",
                        "routes": "data/routes", "timetable": "data/timetable.yaml"}
        # Each key must map to its own registered value, not merely to somewhere inside the
        # workspace (sol round 92: "staging" mapped to plans would still have passed).
        expected = {
            "state.review_queue": doc["state"]["review_queue"],
            "state.plans": doc["state"]["plans"],
            "state.availability": doc["state"]["availability"],
            "state.routes": doc["state"]["routes"],
            "state.timetable": doc["state"]["timetable"],
            "staging": doc["staging"],
            "projection": doc["projection"],
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            source = root / WORKSPACE_FILENAME
            _write_doc(source, doc)
            workspace = load_workspace(source)
            for key, relative in expected.items():
                with self.subTest(key=key):
                    self.assertEqual(workspace.write_target(key), root / relative)
            for key in (
                "reference.ledger", "materials.raw_root",
                "reference.timetable_schools.sample",
            ):
                with self.subTest(key=key), self.assertRaises(ContractError) as caught:
                    workspace.write_target(key)
                self.assertEqual(caught.exception.path, key)

    def test_write_target_rejects_unregistered_key(self) -> None:
        for loader in LOADERS:
            with self.subTest(loader=loader.__name__), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "workspace"
                root.mkdir()
                source = root / WORKSPACE_FILENAME
                doc = copy.deepcopy(BASE_DOCUMENT)
                _write_doc(source, doc)

                with self.assertRaises(ContractError) as caught:
                    loader(source).write_target("state.availability")

                self.assertEqual(caught.exception.path, "state.availability")
                self.assertIn("not registered", str(caught.exception))

    def test_timetable_school_registry_keys_paths_and_require(self) -> None:
        cases = (
            ([], "reference.timetable_schools"),
            ({"Sample": "data/sample.yaml"}, "reference.timetable_schools.Sample"),
            ({"sample": "../sample.yaml"}, "reference.timetable_schools.sample"),
            ({"sample": "data\\sample.yaml"}, "reference.timetable_schools.sample"),
        )
        for schools, expected_path in cases:
            with self.subTest(schools=schools), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "workspace"
                root.mkdir()
                document = copy.deepcopy(BASE_DOCUMENT)
                document["reference"]["timetable_schools"] = schools
                source = root / WORKSPACE_FILENAME
                _write_doc(source, document)

                with self.assertRaises(ContractError) as caught:
                    load_workspace(source)

                self.assertEqual(caught.exception.path, expected_path)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            document = copy.deepcopy(BASE_DOCUMENT)
            document["reference"]["timetable_schools"] = {"sample": "data/sample.yaml"}
            source = root / WORKSPACE_FILENAME
            _write_doc(source, document)
            workspace = load_workspace(source)
            self.assertEqual(
                workspace.timetable_schools,
                {"sample": root / "data" / "sample.yaml"},
            )
            with self.assertRaises(TypeError):
                workspace.timetable_schools["other"] = root / "other.yaml"
            with self.assertRaises(ContractError) as missing:
                workspace.require("reference.timetable_schools.unknown")
            self.assertEqual(
                missing.exception.path, "reference.timetable_schools.unknown"
            )
            with self.assertRaises(ContractError) as absent:
                workspace.require("reference.timetable_schools.sample")
            self.assertEqual(absent.exception.path, "reference.timetable_schools.sample")

    def test_timetable_write_target_path_and_registration(self) -> None:
        for bad_value in ("../outside.yaml", "data\\outside.yaml"):
            with self.subTest(bad_value=bad_value), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "workspace"
                root.mkdir()
                document = copy.deepcopy(BASE_DOCUMENT)
                document["state"]["timetable"] = bad_value
                source = root / WORKSPACE_FILENAME
                _write_doc(source, document)

                with self.assertRaises(ContractError) as caught:
                    load_workspace(source)

                self.assertEqual(caught.exception.path, "state.timetable")

        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            _write_doc(source, BASE_DOCUMENT)
            with self.assertRaises(ContractError) as caught:
                load_workspace(source).write_target("state.timetable")
            self.assertEqual(caught.exception.path, "state.timetable")

    @unittest.skipUnless(os.name == "nt", "directory junctions are available on Windows")
    def test_write_target_rejects_junction_that_resolves_outside_workspace(self) -> None:
        import _winapi

        for loader in LOADERS:
            with self.subTest(loader=loader.__name__), tempfile.TemporaryDirectory() as temporary:
                base = Path(temporary)
                root = base / "workspace"
                root.mkdir()
                outside = base / "outside"
                outside.mkdir()
                source = root / WORKSPACE_FILENAME
                doc = copy.deepcopy(BASE_DOCUMENT)
                doc["state"]["plans"] = "linked-plans"
                _write_doc(source, doc)
                try:
                    _winapi.CreateJunction(str(outside), str(root / "linked-plans"))
                except OSError as exc:
                    self.skipTest(f"directory junction unavailable on this account: {exc}")

                with self.assertRaises(ContractError) as caught:
                    loader(source).write_target("state.plans")

                self.assertEqual(caught.exception.path, "state.plans")
                self.assertIn("resolves outside the workspace", str(caught.exception))


    def test_5b_symlink_escaping_the_workspace_is_rejected(self) -> None:
        for loader in LOADERS:
            with self.subTest(loader=loader.__name__), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "workspace"
                root.mkdir()
                source = root / WORKSPACE_FILENAME
                outside = Path(temporary) / "outside.json"
                outside.write_text("outside", encoding="utf-8")
                link = root / "linked.json"
                try:
                    link.symlink_to(outside)
                except (OSError, NotImplementedError) as exc:
                    self.skipTest(f"symbolic link unavailable on this account (the junction case in test_5 still ran): {exc}")
                doc = copy.deepcopy(BASE_DOCUMENT)
                doc["reference"]["topic_weights"] = "linked.json"
                _write_doc(source, doc)
                with self.assertRaises(ContractError) as caught:
                    loader(source).require("reference.topic_weights")
                self.assertEqual(caught.exception.path, "reference.topic_weights")
                self.assertIn("outside the workspace", str(caught.exception))

    @unittest.skipUnless(os.name == "nt", "case aliases are one file only on case-insensitive Windows file systems")
    def test_5c_case_aliased_index_paths_are_one_registration(self) -> None:
        # Round-45 review M2.
        for loader in LOADERS:
            cases = [
                (
                    "same subject",
                    {"alpha": ["data/index.json", "data/INDEX.json"]},
                    "reference.exam_indexes.alpha[1]",
                ),
                (
                    "across subjects",
                    {"alpha": ["data/index.json"], "beta": ["Data/Index.JSON"]},
                    "reference.exam_indexes.beta[0]",
                ),
            ]
            for label, indexes, expected in cases:
                with self.subTest(loader=loader.__name__, case=label), tempfile.TemporaryDirectory() as temporary:
                    source = Path(temporary) / WORKSPACE_FILENAME
                    doc = copy.deepcopy(BASE_DOCUMENT)
                    doc["reference"]["exam_indexes"] = indexes
                    _write_doc(source, doc)
                    with self.assertRaises(ContractError) as caught:
                        loader(source)
                    self.assertEqual(caught.exception.path, expected)

    def test_5d_hash_and_parsed_content_come_from_the_same_read(self) -> None:
        # Round-45 review M3: the registry changing on disk right after it is read must not
        # yield paths from one version and a sha256 of another.
        for loader in LOADERS:
            with self.subTest(loader=loader.__name__), tempfile.TemporaryDirectory() as temporary:
                source = Path(temporary) / WORKSPACE_FILENAME
                first = copy.deepcopy(BASE_DOCUMENT)
                first["reference"]["topic_weights"] = "data/first.json"
                second = copy.deepcopy(BASE_DOCUMENT)
                second["reference"]["topic_weights"] = "data/second.json"
                _write_doc(source, first)
                first_bytes = source.read_bytes()
                real_read_bytes = Path.read_bytes

                def read_then_replace(path: Path) -> bytes:
                    data = real_read_bytes(path)
                    if path == source:
                        _write_doc(source, second)  # a concurrent writer lands mid-load
                    return data

                with patch.object(Path, "read_bytes", read_then_replace):
                    loaded = loader(source)
                self.assertEqual(loaded.topic_weights.name, "first.json")
                self.assertEqual(loaded.sha256, hashlib.sha256(first_bytes).hexdigest())

    def test_6_discovery_precedence_no_fallback_and_cwd_resolution(self) -> None:
        for loader in LOADERS:
            with self.subTest(loader=loader.__name__), tempfile.TemporaryDirectory() as temporary:
                base = Path(temporary)
                root = base / "root"
                nested = root / "nested"
                nested.mkdir(parents=True)
                outer = root / WORKSPACE_FILENAME
                inner = nested / WORKSPACE_FILENAME
                _write_doc(outer, BASE_DOCUMENT)
                inner_doc = copy.deepcopy(BASE_DOCUMENT)
                inner_doc["reference"]["topic_weights"] = "inside.json"
                _write_doc(inner, inner_doc)
                explicit = base / "explicit.yaml"
                _write_doc(explicit, BASE_DOCUMENT)
                env_source = base / "env.yaml"
                _write_doc(env_source, BASE_DOCUMENT)
                cwd = base / "cwd"
                cwd.mkdir()
                with patch("pathlib.Path.cwd", return_value=cwd), patch.dict(os.environ, {WORKSPACE_ENV: str(env_source)}):
                    self.assertEqual(find_workspace(explicit=explicit), explicit.absolute())
                    self.assertEqual(loader(explicit).source, explicit.absolute())
                    self.assertEqual(find_workspace(), env_source.absolute())
                    self.assertEqual(loader().source, env_source.absolute())
                with patch("pathlib.Path.cwd", return_value=nested), patch.dict(os.environ, {}, clear=True):
                    self.assertEqual(find_workspace(), inner.absolute())
                relative_explicit = os.path.relpath(explicit, cwd)
                relative_env = os.path.relpath(env_source, cwd)
                with patch("pathlib.Path.cwd", return_value=cwd), patch.dict(os.environ, {WORKSPACE_ENV: relative_env}):
                    self.assertEqual(find_workspace(explicit=relative_explicit), explicit.absolute())
                    self.assertEqual(find_workspace(), env_source.absolute())
                with patch("pathlib.Path.cwd", return_value=cwd), patch.dict(os.environ, {}, clear=True):
                    with self.assertRaises(ContractError):
                        loader(base / "missing-explicit.yaml")
                with patch("pathlib.Path.cwd", return_value=cwd), patch.dict(os.environ, {WORKSPACE_ENV: "missing-env.yaml"}):
                    with self.assertRaises(ContractError) as caught:
                        loader()
                    self.assertIn(WORKSPACE_ENV, str(caught.exception))
                with patch("pathlib.Path.cwd", return_value=nested), patch.dict(os.environ, {WORKSPACE_ENV: ""}):
                    self.assertEqual(find_workspace(), inner.absolute())
                no_registry = base / "no-registry"
                no_registry.mkdir()
                with patch("pathlib.Path.cwd", return_value=no_registry), patch.dict(os.environ, {}, clear=True):
                    with self.assertRaises(ContractError):
                        find_workspace()

    def test_6b_error_selected_explicitly_names_its_source_once(self) -> None:
        for loader in LOADERS:
            with self.subTest(loader=loader.__name__), tempfile.TemporaryDirectory() as temporary:
                source = Path(temporary) / WORKSPACE_FILENAME
                doc = copy.deepcopy(BASE_DOCUMENT)
                doc["schema_version"] = 1
                _write_doc(source, doc)
                with self.assertRaises(ContractError) as caught:
                    loader(source)
                self.assertEqual(caught.exception.path, "schema_version")
                message = str(caught.exception)
                self.assertEqual(message.count("schema_version:"), 1, message)
                self.assertIn("selected via --workspace", message)

    def test_7_sha256_tracks_original_bytes_including_line_endings(self) -> None:
        lf = yaml.safe_dump(BASE_DOCUMENT, allow_unicode=True, sort_keys=False).encode("utf-8")
        crlf = lf.replace(b"\n", b"\r\n")
        for loader in LOADERS:
            with tempfile.TemporaryDirectory() as temporary:
                source = Path(temporary) / WORKSPACE_FILENAME
                source.write_bytes(lf)
                self.assertEqual(loader(source).sha256, hashlib.sha256(lf).hexdigest())
                source.write_bytes(crlf)
                self.assertEqual(loader(source).sha256, hashlib.sha256(crlf).hexdigest())
                self.assertNotEqual(loader(source).sha256, hashlib.sha256(lf).hexdigest())

    def test_8_loading_is_pure_read_and_mappings_are_immutable(self) -> None:
        for loader in LOADERS:
            with self.subTest(loader=loader.__name__), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source = root / WORKSPACE_FILENAME
                _write_doc(source, BASE_DOCUMENT)
                before = _path_snapshot(root)
                workspace = loader(source)
                after = _path_snapshot(root)
                self.assertEqual(before, after)
                self.assertFalse((root / "state").exists())
                self.assertFalse((root / "staging").exists())
                with self.assertRaises(TypeError):
                    workspace.knowledge_trees["unknown"] = root / "tree.yaml"
                with self.assertRaises(TypeError):
                    workspace.subject_profiles["unknown"] = workspace.subject_profiles["alpha"]
                with self.assertRaises(TypeError):
                    workspace.exam_indexes["alpha"] = ()
                with self.assertRaises(TypeError):
                    workspace.supplementary["alpha_supplement"].files["tree"] = root / "other.yaml"
                with self.assertRaises(TypeError):
                    workspace.products["new"] = root / "other"

    def test_local_overlay_absence_matches_main_registry_and_has_no_hash(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            _write_doc(source, BASE_DOCUMENT)
            without_overlay = load_workspace(source)
            self.assertIsNone(without_overlay.local_sha256)

            local_path = root / "kaoyan.workspace.local.yaml"
            self.assertFalse(local_path.exists())
            same_registry = load_workspace(source)
            for field in fields(without_overlay):
                self.assertEqual(
                    getattr(without_overlay, field.name),
                    getattr(same_registry, field.name),
                    field.name,
                )

    def test_learning_module_targets_are_optional_local_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            _write_doc(source, BASE_DOCUMENT)
            workspace = load_workspace(source)
            for name in ("learning_notes", "diagnostics", "initial_stage"):
                self.assertIsNone(getattr(workspace, name))
                with self.assertRaises(ContractError):
                    workspace.write_target(f"state.{name}")
            _write_local_doc(root, {
                "schema_version": 1,
                "state": {
                    "learning_notes": "data/personal/notes",
                    "diagnostics": "data/personal/diagnostics",
                    "initial_stage": "data/personal/initial-stage",
                },
            })
            workspace = load_workspace(source)
            for name, relative in (
                ("learning_notes", "data/personal/notes"),
                ("diagnostics", "data/personal/diagnostics"),
                ("initial_stage", "data/personal/initial-stage"),
            ):
                target = workspace.write_target(f"state.{name}")
                self.assertEqual(target, root / relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("invalid directory", encoding="utf-8")
                with self.assertRaises(ContractError):
                    workspace.write_target(f"state.{name}")

    def test_slider_plans_is_an_optional_state_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            _write_doc(source, BASE_DOCUMENT)
            unregistered = load_workspace(source)
            self.assertIsNone(unregistered.slider_plans)
            with self.assertRaises(ContractError):
                unregistered.write_target("state.slider_plans")

            registered_doc = copy.deepcopy(BASE_DOCUMENT)
            registered_doc["state"]["slider_plans"] = "state/slider"
            _write_doc(source, registered_doc)
            registered = load_workspace(source)
            self.assertEqual(registered.slider_plans, root / "state" / "slider")
            self.assertEqual(registered.write_target("state.slider_plans"),
                             root / "state" / "slider")
            (root / "state").mkdir()
            (root / "state" / "slider").write_text("not a directory", encoding="utf-8")
            with self.assertRaises(ContractError):
                registered.write_target("state.slider_plans")

    def test_content_sequences_is_an_optional_state_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            document = copy.deepcopy(BASE_DOCUMENT)
            _write_doc(source, document)
            workspace = load_workspace(source)
            self.assertIsNone(workspace.content_sequences)
            with self.assertRaises(ContractError):
                workspace.write_target("state.content_sequences")

            document["state"]["content_sequences"] = "state/sequences"
            _write_doc(source, document)
            workspace = load_workspace(source)
            target = root / "state" / "sequences"
            self.assertEqual(workspace.content_sequences, target)
            self.assertEqual(workspace.write_target("state.content_sequences"), target)
            self.assertFalse(target.exists())

    def test_card_batches_is_an_optional_state_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            document = copy.deepcopy(BASE_DOCUMENT)
            source.write_bytes(yaml.safe_dump(document).encode("utf-8"))
            workspace = load_workspace(source)
            key = "state.card_batches"
            self.assertIsNone(workspace.card_batches)
            with self.assertRaises(ContractError) as error:
                workspace.write_target(key)
            self.assertEqual(error.exception.path, key)

            document["state"]["card_batches"] = "state/batches"
            source.write_bytes(yaml.safe_dump(document).encode("utf-8"))
            workspace = load_workspace(source)
            target = root / "state" / "batches"
            self.assertEqual(workspace.card_batches, target)
            self.assertEqual(workspace.write_target(key), target)
            self.assertFalse(target.exists())

    def test_card_batches_can_be_registered_in_a_local_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            source.write_bytes(yaml.safe_dump(BASE_DOCUMENT).encode("utf-8"))
            local = {"schema_version": 1, "state": {"card_batches": "local/batches"}}
            (root / "kaoyan.workspace.local.yaml").write_bytes(yaml.safe_dump(local).encode())
            workspace = load_workspace(source)
            self.assertEqual(workspace.write_target("state.card_batches"), root / "local/batches")

    def test_stage_calendar_is_an_optional_state_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            document = copy.deepcopy(BASE_DOCUMENT)
            source.write_bytes(yaml.safe_dump(document).encode("utf-8"))
            workspace = load_workspace(source)
            key = "state.stage_calendar"
            self.assertIsNone(workspace.stage_calendar)
            with self.assertRaises(ContractError) as error:
                workspace.require(key)
            self.assertEqual(error.exception.path, key)

            document["state"]["stage_calendar"] = "state/calendar"
            source.write_bytes(yaml.safe_dump(document).encode("utf-8"))
            workspace = load_workspace(source)
            target = root / "state" / "calendar"
            self.assertEqual(workspace.stage_calendar, target)
            self.assertEqual(workspace.write_target(key), target)
            self.assertFalse(target.exists())

    def test_daily_lessons_is_an_optional_state_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            document = copy.deepcopy(BASE_DOCUMENT)
            _write_doc(source, document)
            workspace = load_workspace(source)
            key = "state.daily_lessons"
            self.assertIsNone(workspace.daily_lessons)
            with self.assertRaises(ContractError) as error:
                workspace.write_target(key)
            self.assertEqual(error.exception.path, key)

            document["state"]["daily_lessons"] = "state/lessons"
            _write_doc(source, document)
            workspace = load_workspace(source)
            target = root / "state" / "lessons"
            self.assertEqual(workspace.daily_lessons, target)
            self.assertEqual(workspace.write_target(key), target)
            self.assertFalse(target.exists())

    def test_daily_reviews_is_an_optional_state_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            document = copy.deepcopy(BASE_DOCUMENT)
            _write_doc(source, document)
            workspace = load_workspace(source)
            key = "state.daily_reviews"
            self.assertIsNone(workspace.daily_reviews)
            with self.assertRaises(ContractError) as error:
                workspace.write_target(key)
            self.assertEqual(error.exception.path, key)

            document["state"]["daily_reviews"] = "state/reviews"
            _write_doc(source, document)
            workspace = load_workspace(source)
            target = root / "state" / "reviews"
            self.assertEqual(workspace.daily_reviews, target)
            self.assertEqual(workspace.write_target(key), target)
            self.assertFalse(target.exists())

    def test_stage_calendar_can_be_registered_in_a_local_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            source.write_bytes(yaml.safe_dump(BASE_DOCUMENT).encode("utf-8"))
            local = {"schema_version": 1, "state": {"stage_calendar": "local/calendar"}}
            (root / "kaoyan.workspace.local.yaml").write_bytes(yaml.safe_dump(local).encode())
            target = root / "local" / "calendar"
            workspace = load_workspace(source)
            self.assertEqual(workspace.stage_calendar, target)
            self.assertEqual(workspace.write_target("state.stage_calendar"), target)

    def test_figure_paths_are_optional_in_the_main_registry_and_local_overlay(self) -> None:
        figure_paths = {
            "settings": {"lesson_figure_command": "scripts/lesson_figure.py"},
            "state": {"lesson_figures": "state/figures"},
        }
        for local in (False, True):
            with self.subTest(local=local), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source = root / WORKSPACE_FILENAME
                document = copy.deepcopy(BASE_DOCUMENT)
                _write_doc(source, document)
                unregistered = load_workspace(source)
                self.assertIsNone(unregistered.lesson_figure_command)
                self.assertIsNone(unregistered.lesson_figures)
                if local:
                    _write_local_doc(root, {"schema_version": 1, **figure_paths})
                else:
                    for section, paths in figure_paths.items():
                        document[section].update(paths)
                    _write_doc(source, document)

                script = root / figure_paths["settings"]["lesson_figure_command"]
                script.parent.mkdir()
                script.write_text("# fixture\n", encoding="utf-8")
                expected_store = root / figure_paths["state"]["lesson_figures"]
                workspace = load_workspace(source)
                self.assertEqual(workspace.lesson_figure_command, script)
                self.assertEqual(workspace.require("settings.lesson_figure_command"), script)
                self.assertEqual(workspace.lesson_figures, expected_store)
                self.assertEqual(workspace.write_target("state.lesson_figures"), expected_store)

    def test_lesson_block_registry_keys(self) -> None:
        for local in (False, True):
            with self.subTest(local=local), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source = root / WORKSPACE_FILENAME
                document = copy.deepcopy(BASE_DOCUMENT)
                document["subjects"]["alpha"]["lesson_blocks"] = ["observe", "explain"]
                document["reference"]["lesson_block_library"] = "blocks.yaml"
                state = {"stage_lesson_layouts": "state/layouts"}
                if local:
                    _write_local_doc(root, {"schema_version": 1, "state": state})
                else:
                    document["state"].update(state)
                _write_doc(source, document)
                library = root / "blocks.yaml"
                library.touch()
                workspace = load_workspace(source)
                self.assertEqual(workspace.require("reference.lesson_block_library"), library)
                self.assertEqual(workspace.write_target("state.stage_lesson_layouts"),
                                 root / state["stage_lesson_layouts"])
                self.assertEqual(workspace.subject_profiles["alpha"].lesson_blocks,
                                 ("observe", "explain"))
                self.assertIsNone(workspace.subject_profiles["beta"].lesson_blocks)

    def test_invalid_lesson_block_registry_keys(self) -> None:
        cases = (
            ("reference.lesson_block_library", "../blocks.yaml", ""),
            ("state.stage_lesson_layouts", [], ""),
            ("subjects.alpha.lesson_blocks", [], ""),
            ("subjects.alpha.lesson_blocks", ["observe", "observe"], "[1]"),
            ("subjects.alpha.lesson_blocks", [False], "[0]"),
            ("subjects.alpha.lesson_blocks", ["   "], "[0]"),
        )
        for key, value, suffix in cases:
            with self.subTest(key=key, value=value), tempfile.TemporaryDirectory() as temporary:
                source = Path(temporary) / WORKSPACE_FILENAME
                document = copy.deepcopy(BASE_DOCUMENT)
                set_nested_value(document, tuple(key.split(".")), value)
                _write_doc(source, document)
                with self.assertRaises(ContractError) as caught:
                    load_workspace(source)
                self.assertEqual(caught.exception.path, key + suffix)

    def test_local_overlay_registers_each_allowed_key(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            _write_doc(source, BASE_DOCUMENT)
            local = {
                "schema_version": 1,
                "reference": {"timetable_schools": {"sample": "personal/school.yaml"}},
                "settings": {"exam_config": "personal/config.yaml"},
                "state": {
                    "availability": "personal/availability.yaml",
                    "timetable": "personal/timetable.yaml",
                    "question_bank": "data/personal/question_bank",
                },
            }
            overlay_path = _write_local_doc(root, local)
            for relative in (
                "personal/school.yaml",
                "personal/config.yaml",
                "personal/availability.yaml",
            ):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture", encoding="utf-8")
            workspace = load_workspace(source)

            self.assertEqual(
                workspace.timetable_schools,
                {"sample": root / "personal" / "school.yaml"},
            )
            self.assertEqual(
                workspace.require("settings.exam_config"),
                root / "personal" / "config.yaml",
            )
            self.assertEqual(
                workspace.availability, root / "personal" / "availability.yaml"
            )
            self.assertEqual(
                workspace.write_target("state.timetable"),
                root / "personal" / "timetable.yaml",
            )
            self.assertEqual(
                workspace.write_target("state.question_bank"),
                root / "data" / "personal" / "question_bank",
            )
            with self.assertRaises(ContractError) as caught:
                workspace.require("state.question_bank")
            self.assertEqual(caught.exception.path, "state.question_bank")
            self.assertEqual(
                workspace.local_sha256,
                hashlib.sha256(overlay_path.read_bytes()).hexdigest(),
            )

    def test_local_overlay_rejects_each_registered_duplicate(self) -> None:
        duplicates = (
            ({"reference": {"timetable_schools": {"sample": "personal/school.yaml"}}},
             "local.reference.timetable_schools"),
            ({"settings": {"exam_config": "personal/config.yaml"}},
             "local.settings.exam_config"),
            ({"state": {"availability": "personal/availability.yaml"}},
             "local.state.availability"),
            ({"state": {"timetable": "personal/timetable.yaml"}},
             "local.state.timetable"),
        )
        for addition, expected in duplicates:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source = root / WORKSPACE_FILENAME
                main = copy.deepcopy(BASE_DOCUMENT)
                if "reference" in addition:
                    main["reference"]["timetable_schools"] = {"main": "data/main.yaml"}
                elif "settings" in addition:
                    main["settings"]["exam_config"] = "data/config.yaml"
                else:
                    key = next(iter(addition["state"]))
                    main["state"][key] = "data/main.yaml"
                _write_doc(source, main)
                local = {"schema_version": 1, **addition}
                _write_local_doc(root, local)

                with self.assertRaises(ContractError) as caught:
                    load_workspace(source)

                self.assertEqual(caught.exception.path, expected)

    def test_local_overlay_rejects_unknown_schema_paths_and_invalid_yaml(self) -> None:
        cases = (
            ("schema_version: 2\n", "local.schema_version"),
            ("schema_version: 1\nunknown: value\n", "local.unknown"),
            ("schema_version: 1\nstate:\n  unknown: value\n", "local.state.unknown"),
            ("schema_version: 1\nstate:\n  timetable: ../private.yaml\n",
             "local.state.timetable"),
            ("schema_version: [\n", "local"),
            ("schema_version: 1\nvalue: !unsupported payload\n", "local"),
        )
        for rendered, expected in cases:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source = root / WORKSPACE_FILENAME
                _write_doc(source, BASE_DOCUMENT)
                (root / "kaoyan.workspace.local.yaml").write_text(
                    rendered, encoding="utf-8"
                )

                with self.assertRaises(ContractError) as caught:
                    load_workspace(source)

                self.assertEqual(caught.exception.path, expected)

    def test_explicit_workspace_uses_its_own_local_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            selected = root / "selected"
            elsewhere = root / "elsewhere"
            selected.mkdir()
            elsewhere.mkdir()
            selected_registry = selected / WORKSPACE_FILENAME
            elsewhere_registry = elsewhere / WORKSPACE_FILENAME
            _write_doc(selected_registry, BASE_DOCUMENT)
            _write_doc(elsewhere_registry, BASE_DOCUMENT)
            selected_local = _write_local_doc(selected, {
                "schema_version": 1,
                "state": {"timetable": "personal/selected.yaml"},
            })
            _write_local_doc(elsewhere, {
                "schema_version": 1,
                "state": {"timetable": "personal/elsewhere.yaml"},
            })

            workspace = load_workspace(selected_registry)

            self.assertEqual(workspace.timetable, selected / "personal" / "selected.yaml")
            self.assertEqual(
                workspace.local_sha256,
                hashlib.sha256(selected_local.read_bytes()).hexdigest(),
            )

    def test_daily_script_settings_are_optional_file_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            _write_doc(source, BASE_DOCUMENT)
            workspace = load_workspace(source)
            for key in DAILY_SCRIPT_KEYS:
                with self.subTest(unregistered=key):
                    self.assertIsNone(getattr(workspace, key))
                    with self.assertRaises(ContractError) as caught:
                        workspace.require(f"settings.{key}")
                    self.assertEqual(caught.exception.path, f"settings.{key}")
                    self.assertIn("not registered", str(caught.exception))

            doc = copy.deepcopy(BASE_DOCUMENT)
            doc["settings"] = {key: f"scripts/{key}.py" for key in DAILY_SCRIPT_KEYS}
            _write_doc(source, doc)
            workspace = load_workspace(source)
            for key in DAILY_SCRIPT_KEYS:
                with self.subTest(registered=key):
                    expected = root / "scripts" / f"{key}.py"
                    self.assertEqual(getattr(workspace, key), expected)
                    with self.assertRaises(ContractError) as caught:
                        workspace.require(f"settings.{key}")
                    self.assertIn("registered file does not exist", str(caught.exception))
                    expected.parent.mkdir(exist_ok=True)
                    expected.write_text("print()", encoding="utf-8")
                    self.assertEqual(workspace.require(f"settings.{key}"), expected)

            # A directory is not a script.
            (root / "scripts" / "dir").mkdir()
            doc["settings"] = {"site_pull_script": "scripts/dir"}
            _write_doc(source, doc)
            with self.assertRaises(ContractError) as caught:
                load_workspace(source).require("settings.site_pull_script")
            self.assertEqual(caught.exception.path, "settings.site_pull_script")
            self.assertIn("expected a file", str(caught.exception))

            for invalid in (42, "../outside.py"):
                with self.subTest(invalid=invalid):
                    doc["settings"] = {"daily_ai_command": invalid}
                    _write_doc(source, doc)
                    with self.assertRaises(ContractError) as caught:
                        load_workspace(source)
                    self.assertEqual(caught.exception.path, "settings.daily_ai_command")

    def test_daily_script_settings_register_in_the_local_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            _write_doc(source, BASE_DOCUMENT)
            _write_local_doc(root, {
                "schema_version": 1,
                "settings": {key: f"data/personal/{key}.cmd" for key in DAILY_SCRIPT_KEYS},
            })
            (root / "data" / "personal").mkdir(parents=True)
            for key in DAILY_SCRIPT_KEYS:
                (root / "data" / "personal" / f"{key}.cmd").write_text("rem", encoding="utf-8")
            workspace = load_workspace(source)
            for key in DAILY_SCRIPT_KEYS:
                with self.subTest(key=key):
                    expected = root / "data" / "personal" / f"{key}.cmd"
                    self.assertEqual(workspace.require(f"settings.{key}"), expected)

            # Registering the same key in both registries is the usual "local field is already
            # registered" violation.
            for key in DAILY_SCRIPT_KEYS:
                with self.subTest(duplicate=key):
                    main = copy.deepcopy(BASE_DOCUMENT)
                    main["settings"][key] = f"data/main-{key}.py"
                    _write_doc(source, main)
                    with self.assertRaises(ContractError) as caught:
                        load_workspace(source)
                    self.assertEqual(caught.exception.path, f"local.settings.{key}")

    def test_registries_without_daily_script_keys_load_like_the_baseline(self) -> None:
        seed = self._load_baseline_registry_seed()
        old = self._load_baseline_workspace_module()
        cases = [(name, document) for name, document, _ in _registry_variants(seed)]
        cases.append(("base", copy.deepcopy(BASE_DOCUMENT)))
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            _write_local_doc(Path(temporary), {
                "schema_version": 1,
                "settings": {"exam_config": "personal/config.yaml"},
                "state": {"timetable": "personal/timetable.yaml"},
            })
            for name, document in cases:
                with self.subTest(variant=name):
                    _write_doc(source, document)
                    self._assert_same_outcome(old, source)

    def test_registries_without_question_ai_command_load_like_the_a1_baseline(self) -> None:
        from tests._baseline_harness import fixed_source, load_isolated

        seed = self._load_baseline_registry_seed()
        source = fixed_source(
            ROOT, QUESTION_AI_BASELINE, "ky/workspace.py",
            lambda data: b"question_ai_command" not in data and b"daily_ai_command" in data,
        )
        old = load_isolated(source, "workspace")
        cases = [(name, document) for name, document, _ in _registry_variants(seed)]
        cases.append(("base", copy.deepcopy(BASE_DOCUMENT)))
        with tempfile.TemporaryDirectory() as temporary:
            source_path = Path(temporary) / WORKSPACE_FILENAME
            _write_local_doc(Path(temporary), {
                "schema_version": 1,
                "settings": {"exam_config": "personal/config.yaml",
                             "daily_ai_command": "personal/daily.py"},
                "state": {"timetable": "personal/timetable.yaml"},
            })
            for name, document in cases:
                with self.subTest(variant=name):
                    _write_doc(source_path, document)
                    self._assert_same_fields(old, source_path)

    def test_registries_without_notify_script_load_like_the_m52_baseline(self) -> None:
        from tests._baseline_harness import fixed_source, load_isolated

        seed = self._load_baseline_registry_seed()
        source = fixed_source(
            ROOT, NOTIFY_BASELINE, "ky/workspace.py",
            lambda data: b"notify_script" not in data and b"question_ai_command" in data,
        )
        old = load_isolated(source, "workspace")
        cases = [(name, document) for name, document, _ in _registry_variants(seed)]
        cases.append(("base", copy.deepcopy(BASE_DOCUMENT)))
        with tempfile.TemporaryDirectory() as temporary:
            source_path = Path(temporary) / WORKSPACE_FILENAME
            _write_local_doc(Path(temporary), {
                "schema_version": 1,
                "settings": {"exam_config": "personal/config.yaml",
                             "question_ai_command": "personal/question.py"},
                "state": {"timetable": "personal/timetable.yaml"},
            })
            for name, document in cases:
                with self.subTest(variant=name):
                    _write_doc(source_path, document)
                    self._assert_same_fields(old, source_path, unset="notify_script")

    def _assert_same_fields(
        self, old: types.ModuleType, source: Path, *, unset: str = "question_ai_command",
    ) -> None:
        """Same outcome as the baseline module; the new key is the only extra and is unset."""
        try:
            expected = old.load_workspace(source)
        except ContractError as old_error:
            with self.assertRaises(ContractError) as caught:
                load_workspace(source)
            self.assertEqual((caught.exception.path, str(caught.exception)),
                             (old_error.path, str(old_error)))
            return
        actual = load_workspace(source)
        self._assert_same_workspace_fields(expected, actual)
        self.assertIsNone(getattr(actual, unset))

    def _assert_same_workspace_fields(self, expected, actual) -> None:
        for field in fields(expected):
            if field.name == "subject_profiles":
                continue
            # The baseline module defines its own dataclass types.
            self.assertEqual(
                repr(getattr(actual, field.name)), repr(getattr(expected, field.name)), field.name
            )

        # Even when omitted from YAML, new subject fields appear in the current repr.
        self.assertEqual(tuple(actual.subject_profiles), tuple(expected.subject_profiles))
        for subject, profile in expected.subject_profiles.items():
            current = actual.subject_profiles[subject]
            for field in fields(profile):
                self.assertEqual(getattr(current, field.name), getattr(profile, field.name),
                                 f"subject_profiles.{subject}.{field.name}")

    def _load_baseline_registry_seed(self) -> dict:
        from tests._baseline_harness import fixed_source

        try:
            source = fixed_source(
                ROOT, REGISTRY_SEED_COMMIT, "kaoyan.workspace.yaml",
                lambda data: b"subjects:" in data and b"study_mode" not in data,
            )
        except (FileNotFoundError, subprocess.CalledProcessError):
            self.skipTest(f"baseline registry {REGISTRY_SEED_COMMIT} is not available")
        return yaml.safe_load(source)

    def _load_baseline_workspace_module(self) -> types.ModuleType:
        completed = subprocess.run(
            ["git", "show", f"{BASELINE_COMMIT}:ky/workspace.py"],
            cwd=ROOT, capture_output=True, check=False,
        )
        if completed.returncode != 0:
            self.skipTest(f"baseline commit {BASELINE_COMMIT} is not available in this clone")
        text = completed.stdout.decode("utf-8")
        # The assertion proves the pinned commit is the old version, not the one under test.
        self.assertNotIn("daily_ai_command", text)
        module = types.ModuleType("workspace_baseline")
        # ``@dataclass`` with postponed annotations looks the module up in sys.modules.
        with patch.dict(sys.modules, {module.__name__: module}):
            exec(compile(text, f"{BASELINE_COMMIT}:ky/workspace.py", "exec"), module.__dict__)
        return module

    def _assert_same_outcome(self, old: types.ModuleType, source: Path) -> None:
        try:
            expected = old.load_workspace(source)
        except ContractError as old_error:
            with self.assertRaises(ContractError) as caught:
                load_workspace(source)
            self.assertEqual(
                (caught.exception.path, str(caught.exception)),
                (old_error.path, str(old_error)),
            )
            return
        actual = load_workspace(source)
        self._assert_same_workspace_fields(expected, actual)
        for key in DAILY_SCRIPT_KEYS:
            self.assertIsNone(getattr(actual, key))


class CoreRegistryContractTests(unittest.TestCase):
    def test_subject_question_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / WORKSPACE_FILENAME
            doc = copy.deepcopy(BASE_DOCUMENT)
            _write_doc(source, doc)
            self.assertEqual(load_workspace(source).subject_profiles["alpha"].question_source,
                             "full_exam")
            for value in ("full_exam", "partial_recall", "textbook_only"):
                with self.subTest(value=value):
                    doc["subjects"]["alpha"]["question_source"] = value
                    _write_doc(source, doc)
                    profile = load_workspace(source).subject_profiles["alpha"]
                    self.assertEqual(profile.question_source, value)
            for value, message in (("exam_only", "unknown question source"),
                                   (False, "expected a string")):
                with self.subTest(value=value):
                    doc["subjects"]["alpha"]["question_source"] = value
                    _write_doc(source, doc)
                    with self.assertRaisesRegex(ContractError, message) as caught:
                        load_workspace(source)
                    self.assertEqual(caught.exception.path, "subjects.alpha.question_source")

    def test_reference_paths_required_by_subject_features(self) -> None:
        for key, feature in (("topic_weights", "weighted_mastery"),
                             ("vocabulary_db", "vocabulary")):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as temporary:
                source = Path(temporary) / WORKSPACE_FILENAME
                doc = copy.deepcopy(BASE_DOCUMENT)
                del doc["reference"][key]
                field = f"reference.{key}"
                _write_doc(source, doc)
                workspace = load_workspace(source)
                self.assertIsNone(getattr(workspace, key))
                with self.assertRaisesRegex(ContractError, "not registered") as caught:
                    workspace.require(field)
                self.assertEqual(caught.exception.path, field)

                doc["subjects"]["beta"]["features"] = [feature]
                _write_doc(source, doc)
                with self.assertRaisesRegex(ContractError, "required field is missing") as caught:
                    load_workspace(source)
                self.assertEqual(caught.exception.path, field)

    def test_ai_draft_profiles_registration(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            profiles = root / "executors.yaml"
            profiles.touch()
            doc = copy.deepcopy(BASE_DOCUMENT)
            doc["settings"] = {"ai_draft_profiles": profiles.name}
            _write_doc(source, doc)
            ws = load_workspace(source)
            self.assertEqual(ws.ai_draft_profiles, profiles)
            self.assertEqual(ws.require("settings.ai_draft_profiles"), profiles)

    def test_preferences_registration_in_main_or_local(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / WORKSPACE_FILENAME
            preferences = root / "prefs.yaml"
            preferences.touch()
            doc = copy.deepcopy(BASE_DOCUMENT)
            settings = {"preferences": preferences.name}
            doc["settings"] = settings
            _write_doc(source, doc)
            self.assertEqual(load_workspace(source).require("settings.preferences"), preferences)

            _write_local_doc(root, {"schema_version": 1, "settings": settings})
            with self.assertRaises(ContractError) as caught:
                load_workspace(source)
            self.assertEqual(caught.exception.path, "local.settings.preferences")

            doc["settings"] = {}
            _write_doc(source, doc)
            self.assertEqual(load_workspace(source).require("settings.preferences"), preferences)


if __name__ == "__main__":
    unittest.main()
