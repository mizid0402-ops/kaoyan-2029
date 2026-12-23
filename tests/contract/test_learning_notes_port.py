from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

import yaml

from ky.learning_notes import (
    append_note, build_notes_input, learning_context, load_note_texts, load_notes,
    submit_interpretation,
)
from ky.learning_notes.cli import note_main
from ky.models import ContractError
from ky.workspace import WORKSPACE_FILENAME, load_workspace


ROOT = Path(__file__).resolve().parents[2]
POINT = "math1.demo.chapter.limit"


def _node(point_id: str, title: str, scope: str) -> dict:
    return {
        "schema_version": 1,
        "knowledge_point_id": point_id,
        "title": title,
        "scope": scope,
        "status": "raw",
        "source_kind": "manual",
        "sources": [{"path": "synthetic.pdf", "sha256": "0" * 64,
                     "locator": {"page": 1}}],
    }


def _workspace(root: Path, *, registered: bool = True) -> Path:
    document = copy.deepcopy(yaml.safe_load(
        (ROOT / WORKSPACE_FILENAME).read_text(encoding="utf-8")
    ))
    document["subjects"] = {"math1": {"name": "数学一", "tree_grammar": "flat"}}
    document["reference"]["knowledge_trees"] = {"math1": "trees/tree.yaml"}
    document["reference"]["syllabus_versions"] = {}
    document["reference"]["exam_indexes"] = {"math1": ["indexes/questions.json"]}
    document["reference"]["topic_weights"] = "weights/topic_weights.json"
    document["reference"]["paper_shapes"] = {}
    document["supplementary"] = {}
    document["settings"] = {"exam_config": "config.yaml"}
    document["state"] = {
        "review_queue": "state/review_queue",
        "plans": "state/plans",
        "question_bank": "state/question_bank",
    }
    if registered:
        document["state"]["learning_notes"] = "state/learning_notes"
    document["staging"] = "staging"
    config = yaml.safe_load(
        (ROOT / "tests/fixtures/config/config-minimal.yaml").read_text(encoding="utf-8")
    )
    config["subjects"] = [{
        "subject_id": "math1", "display_name": "数学一", "weight": 1.0,
        "active": True, "min_daily_minutes": 0,
    }]
    (root / "trees").mkdir()
    (root / "trees/tree.yaml").write_text(yaml.safe_dump([
        _node("math1.demo.chapter", "示例章节", "chapter"),
        _node(POINT, "极限", "item"),
    ], allow_unicode=True), encoding="utf-8")
    (root / "indexes").mkdir()
    (root / "indexes/questions.json").write_text('{"entries": []}', encoding="utf-8")
    (root / "weights").mkdir()
    (root / "weights/topic_weights.json").write_text('{"per_question": {}}', encoding="utf-8")
    (root / "config.yaml").write_text(
        yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    path = root / WORKSPACE_FILENAME
    path.write_text(yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
                    encoding="utf-8")
    return path


def _proposal(package: dict, note_id: str, text: str, version: int = 1) -> dict:
    first = package["notes"][0]
    entry = first["note"]
    return {
        "schema_version": 1,
        "kind": "learning_note_interpretation_proposal",
        "input_id": package["input_id"],
        "note_id": note_id,
        "based_on_version": version - 1 if version > 1 else None,
        "interpretation": {
            "schema_version": 1,
            "note_id": note_id,
            "version": version,
            "input_id": package["input_id"],
            "knowledge_points": [{
                "knowledge_point_id": POINT,
                "activity": "practiced",
                "mention": "练习极限",
                "evidence_quotes": ["练了极限"],
                "uncertainty": None,
            }],
            "difficulties": [{"description": "符号容易混淆", "evidence_quotes": ["符号总混"]}],
            "preferences": [{"description": "希望先看例题", "evidence_quotes": ["先看例题"]}],
            "burdens": [{"description": "时间紧", "evidence_quotes": ["时间不够"]}],
            "review_suggestions": [{
                "knowledge_point_id": POINT,
                "description": "再练一题符号辨析",
                "evidence_quotes": ["符号总混"],
            }],
        },
    }


class LearningNotesPortTests(unittest.TestCase):
    def test_originals_survive_another_subjects_stale_interpretation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            document = yaml.safe_load(registry.read_bytes())
            sid = "otherfixture"
            document["subjects"][sid] = {"name": "合成乙", "tree_grammar": "flat"}
            document["reference"]["knowledge_trees"][sid] = "trees/other.yaml"
            registry.write_bytes(yaml.safe_dump(document).encode("utf-8"))
            chapter = _node(f"{sid}.demo", "合成章节", "chapter")
            point = _node(f"{sid}.demo.point", "合成知识点", "item")
            tree = root / "trees/other.yaml"
            tree.write_bytes(yaml.safe_dump([chapter, point]).encode("utf-8"))
            workspace = load_workspace(registry)
            day = date.today()
            note = append_note(workspace, "练了极限，符号总混；先看例题，时间不够。",
                               recorded_on=day)
            package = build_notes_input(workspace, as_of=day)
            proposal = _proposal(package, note["note_id"], note["original_text"])
            for key in ("knowledge_points", "review_suggestions"):
                proposal["interpretation"][key][0]["knowledge_point_id"] = (
                    point["knowledge_point_id"]
                )
            proposal_path = root / "staging/learning_notes/other.json"
            proposal_path.parent.mkdir(parents=True)
            proposal_path.write_bytes(json.dumps(proposal, ensure_ascii=False).encode("utf-8"))
            submit_interpretation(workspace, proposal_path)
            append_note(workspace, "今天练了第一科", recorded_on=day)
            originals = load_note_texts(workspace, through=day)
            self.assertEqual(originals, tuple({key: row[key] for key in (
                "note_id", "recorded_on", "original_text",
            )} for row in load_notes(workspace, through=day)))

            renamed = {**point, "knowledge_point_id": f"{sid}.demo.revised"}
            tree.write_bytes(yaml.safe_dump([chapter, renamed]).encode("utf-8"))
            with self.assertRaisesRegex(ContractError, "knowledge_point_id"):
                load_notes(workspace, through=day)
            self.assertEqual(load_note_texts(workspace, through=day), originals)

    def test_cli_missing_required_argument_is_usage_error(self) -> None:
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code = note_main(["append"])
        self.assertEqual(code, 3)
        self.assertIn("usage:", errors.getvalue())

    def test_cli_text_file_preserves_crlf(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            text_file = root / "note.txt"
            original = "第一行\r\n第二行\r\n"
            text_file.write_bytes(original.encode("utf-8"))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = note_main([
                    "append", "--date", "2026-10-11", "--text-file", str(text_file),
                    "--workspace", str(registry),
                ])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue())["original_text"], original)

    def test_append_preserves_original_and_all_same_day_notes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            registry = _workspace(Path(temporary))
            workspace = load_workspace(registry)
            originals = ["  今天练了极限。\n", "今天练了极限。 "]
            added = [append_note(workspace, text, recorded_on=date(2026, 10, 11))
                     for text in originals]
            loaded = load_notes(workspace)
            self.assertEqual({item["note_id"] for item in loaded},
                             {item["note_id"] for item in added})
            self.assertEqual({item["original_text"] for item in loaded}, set(originals))

    def test_input_catalog_and_interpretation_context_and_correction(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = load_workspace(_workspace(root))
            note = append_note(workspace, "练了极限，符号总混；先看例题，时间不够。",
                               recorded_on=date(2026, 10, 11))
            package = build_notes_input(workspace, as_of=date(2026, 10, 11))
            self.assertIn(POINT, {row["knowledge_point_id"]
                                  for row in package["knowledge_point_catalog"]})
            self.assertEqual(package["notes"][0]["note"]["note_id"], note["note_id"])
            proposal = _proposal(package, note["note_id"], note["original_text"])
            proposal_path = root / "staging/learning_notes/first.json"
            proposal_path.parent.mkdir(parents=True)
            proposal_path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
            saved = submit_interpretation(workspace, proposal_path)
            self.assertEqual(saved["version"], 1)
            versions = root / "state/learning_notes/interpretations" / note["note_id"]
            original = (versions / "1.json").read_bytes()
            self.assertEqual(submit_interpretation(workspace, proposal_path), saved)
            self.assertEqual((versions / "1.json").read_bytes(), original)
            tree = root / "trees/tree.yaml"
            kept = tree.read_bytes()
            tree.write_bytes(kept.replace("极限".encode(), "极限（改名）".encode()))
            self.assertEqual(submit_interpretation(workspace, proposal_path), saved)
            tree.write_bytes(kept)
            changed = {**proposal, "interpretation": {**proposal["interpretation"], "burdens": []}}
            proposal_path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ContractError):
                submit_interpretation(workspace, proposal_path)
            proposal_path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
            context = learning_context(workspace, as_of=date(2026, 10, 11))
            self.assertEqual(context["notes"][0]["interpretation"]["burdens"][0]["description"],
                             "时间紧")
            second_package = build_notes_input(workspace, as_of=date(2026, 10, 11))
            corrected = _proposal(second_package, note["note_id"], note["original_text"], 2)
            second_path = root / "staging/learning_notes/second.json"
            second_path.write_text(json.dumps(corrected, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(submit_interpretation(workspace, second_path)["version"], 2)
            with self.assertRaises(ContractError):
                submit_interpretation(workspace, proposal_path)
            self.assertTrue((root / "state/learning_notes/interpretations" /
                             note["note_id"] / "1.json").is_file())

    def test_invalid_quote_and_knowledge_point_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = load_workspace(_workspace(root))
            note = append_note(
                workspace, "练了极限，符号总混；先看例题，时间不够。",
                recorded_on=date(2026, 10, 11),
            )
            package = build_notes_input(workspace, as_of=date(2026, 10, 11))
            for field, value in (("evidence_quotes", ["不存在"]),
                                 ("knowledge_point_id", "math1.unknown.point")):
                proposal = _proposal(package, note["note_id"], note["original_text"])
                proposal["interpretation"]["knowledge_points"][0][field] = value
                path = root / f"staging/learning_notes/{field}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
                with self.assertRaises(ContractError):
                    submit_interpretation(workspace, path)
            self.assertEqual(list((root / "state/learning_notes/interpretations").glob("**/*.json")), [])

    def test_unresolved_interpretation_remains_in_knowledge_point_context(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = load_workspace(_workspace(root))
            note = append_note(
                workspace, "练了极限，符号总混；先看例题，时间不够。",
                recorded_on=date(2026, 10, 11),
            )
            package = build_notes_input(workspace, as_of=date(2026, 10, 11))
            proposal = _proposal(package, note["note_id"], note["original_text"])
            point = proposal["interpretation"]["knowledge_points"][0]
            point["knowledge_point_id"] = None
            point["uncertainty"] = "无法确定具体知识点"
            path = root / "staging/learning_notes/unresolved.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
            submit_interpretation(workspace, path)
            context = learning_context(
                workspace, as_of=date(2026, 10, 11), knowledge_point_id=POINT,
            )
            self.assertEqual([item["note_id"] for item in context["notes"]],
                             [note["note_id"]])

    def test_numeric_interpretation_versions_remain_contiguous_past_nine(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = load_workspace(_workspace(root))
            note = append_note(workspace, "练了极限，符号总混；先看例题，时间不够。",
                               recorded_on=date(2026, 10, 11))
            for version in range(1, 11):
                package = build_notes_input(workspace, as_of=date(2026, 10, 11))
                proposal = _proposal(
                    package, note["note_id"], note["original_text"], version,
                )
                path = root / f"staging/learning_notes/version-{version}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
                submit_interpretation(workspace, path)
            loaded = load_notes(workspace)
            self.assertEqual(loaded[0]["latest_interpretation"]["version"], 10)

    def test_owned_temporary_files_do_not_block_interrupted_write_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            workspace = load_workspace(registry)
            notes_day = root / "state/learning_notes/notes/2026-10-11"
            notes_day.mkdir(parents=True)
            (notes_day / ".00000000-0000-0000-0000-000000000001.json.abcd1234.tmp").write_text(
                "interrupted", encoding="utf-8",
            )
            note = append_note(
                workspace, "练了极限，符号总混；先看例题，时间不够。",
                recorded_on=date(2026, 10, 11),
            )
            package = build_notes_input(workspace, as_of=date(2026, 10, 11))
            version_dir = root / "state/learning_notes/interpretations" / note["note_id"]
            version_dir.mkdir(parents=True)
            (version_dir / ".1.json.abcd1234.tmp").write_text(
                "interrupted", encoding="utf-8",
            )
            proposal = _proposal(package, note["note_id"], note["original_text"])
            proposal_path = root / "staging/learning_notes/recovered.json"
            proposal_path.parent.mkdir(parents=True)
            proposal_path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
            submit_interpretation(workspace, proposal_path)
            loaded = load_notes(workspace)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["latest_interpretation"]["version"], 1)

    def test_unregistered_reads_are_empty_and_writes_fail_with_field(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            workspace = load_workspace(_workspace(Path(temporary), registered=False))
            self.assertEqual(load_notes(workspace), ())
            self.assertEqual(learning_context(workspace, as_of=date(2026, 10, 11))["notes"], [])
            self.assertEqual(
                learning_context(
                    workspace, as_of=date(2026, 10, 11), knowledge_point_id=POINT,
                ),
                {
                    "schema_version": 1,
                    "as_of": "2026-10-11",
                    "knowledge_point_id": POINT,
                    "notes": [],
                },
            )
            with self.assertRaises(ContractError) as error:
                append_note(workspace, "练了极限", recorded_on=date(2026, 10, 11))
            self.assertEqual(error.exception.path, "state.learning_notes")

    def test_corrupt_filtered_history_is_not_skipped_and_cli_emits_json(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            workspace = load_workspace(registry)
            note = append_note(workspace, "练了极限", recorded_on=date(2026, 10, 11))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = note_main(["append", "--date", "2026-10-11", "--text", "先看例题",
                                  "--workspace", str(registry)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue())["original_text"], "先看例题")
            corrupt = root / "state/learning_notes/notes/2026-10-11" / f"{note['note_id']}.json"
            corrupt.write_text("{bad", encoding="utf-8")
            with self.assertRaises(ContractError):
                load_notes(workspace, through=date(2026, 10, 1))

    def test_cli_input_interpret_and_list_emit_json(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = _workspace(root)
            workspace = load_workspace(registry)
            note = append_note(workspace, "练了极限，符号总混；先看例题，时间不够。",
                               recorded_on=date(2026, 10, 11))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = note_main(["input", "--as-of", "2026-10-11", "--workspace",
                                  str(registry)])
            self.assertEqual(code, 0)
            package = json.loads(output.getvalue())
            self.assertIn(POINT, {item["knowledge_point_id"]
                                  for item in package["knowledge_point_catalog"]})
            proposal = _proposal(package, note["note_id"], note["original_text"])
            proposal_path = root / "staging/learning_notes/cli-proposal.json"
            proposal_path.parent.mkdir(parents=True)
            proposal_path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = note_main(["interpret", "--proposal", str(proposal_path), "--workspace",
                                  str(registry)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue())["version"], 1)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = note_main(["list", "--through", "2026-10-11", "--workspace",
                                  str(registry)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue())[0]["note_id"], note["note_id"])
