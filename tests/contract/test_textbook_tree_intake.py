"""M73 synthetic contracts for contracts/textbook_tree_intake.md; no public ports."""

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import yaml
from pypdf import PdfWriter

from ky.__main__ import main
from ky.knowledge import load_knowledge_points
from ky.textbook_text import OutlineEntry
from ky.textbook_tree_intake import (
    TextbookIntakeProblems, approve_textbook_tree, land_textbook_tree, open_textbook_tree,
    preview_textbook_tree, show_textbook_tree, skeleton_nodes, verify_textbook_tree,
)
from ky.unit_landing import FileTarget, LandingConflict, UnitKey, file_item, prepare_unit
from ky.workspace import WORKSPACE_FILENAME, load_workspace

SUBJECT, BOOK, RESOURCE = "alpha", "primer", "specimen-book"
TREE = "knowledge_tree.yaml"
LANDINGS = "landings"
PDF = "raw/book.pdf"
LEDGER = "ref/ledger.yaml"
OUTLINE = (("第一章", ("第一节", "第二节")), ("第二章", ()),
           ("第三章", ("第三节",)), ("第四章", ("第四节",)))
PAGE_COUNT = sum(1 + len(sections) for _, sections in OUTLINE)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _dump(path: Path, document) -> None:
    text = yaml.safe_dump(document, allow_unicode=True, sort_keys=False)
    _write(path, text.encode("utf-8"))


def _pdf(path: Path, *, bookmarks: bool = True) -> bytes:
    writer = PdfWriter()
    for _ in range(PAGE_COUNT):
        writer.add_blank_page(width=72, height=72)
    if bookmarks:
        page = 0
        for title, sections in OUTLINE:
            chapter = writer.add_outline_item(title, page)
            page += 1
            for section in sections:
                writer.add_outline_item(section, page, parent=chapter)
                page += 1
    buffer = io.BytesIO()
    writer.write(buffer)
    raw = buffer.getvalue()
    _write(path, raw)
    return raw


class SkeletonTests(unittest.TestCase):
    def test_depth_selection_order_and_node_fields(self):
        entries = [OutlineEntry("章前的一节", 1, 1), OutlineEntry("前言", 2, 0),
                   OutlineEntry("节 1", 3, 1), OutlineEntry("更深", 4, 2),
                   OutlineEntry("节 2", 5, 1), OutlineEntry("叶子章", 6, 0),
                   OutlineEntry("后续章", 7, 0), OutlineEntry("后续节", 8, 1)]
        source = {"path": PDF, "sha256": "f" * 64}
        opened_at = "2026-12-04T06:00:00+00:00"
        args = {"subject_id": SUBJECT, "book": BOOK, "source": source, "opened_at": opened_at}
        result = skeleton_nodes(entries, chapters=(1, 2), **args)
        prefix = f"{SUBJECT}.{BOOK}"
        self.assertEqual([p["knowledge_point_id"] for p in result.nodes], [
            f"{prefix}.ch01", f"{prefix}.ch01.s01", f"{prefix}.ch01.s02", f"{prefix}.ch02",
        ])
        self.assertEqual([p["scope"] for p in result.nodes], ["section", "item", "item", "section"])
        self.assertEqual(result.chapters, [
            {"ordinal": 1, "id": f"{prefix}.ch01", "title": "前言", "page": 2, "sections": 2},
            {"ordinal": 2, "id": f"{prefix}.ch02", "title": "叶子章", "page": 6, "sections": 0},
        ])
        self.assertEqual(result.skipped, [
            {"title": entry.title, "page": entry.page, "depth": entry.depth, "reason": reason}
            for entry, reason in zip((entries[0], entries[3], *entries[6:]),
                                     ("before_first_chapter", "deeper_level",
                                      "outside_chapters", "outside_chapters"), strict=True)
        ])
        expected_citation = {**source, "locator": {"page": 5, "section": "节 2"}}
        expected_node = {"knowledge_point_id": f"{prefix}.ch01.s02", "title": "节 2",
                         "status": "extracted", "source_kind": "textbook",
                         "sources": [expected_citation], "transition_history": [{
                             "from": "raw", "to": "extracted", "actor": "human", "at": opened_at,
                             "source": expected_citation,
                         }], "scope": "item"}
        self.assertEqual(result.nodes[2], expected_node)
        self.assertEqual(list(result.nodes[2]), list(expected_node))
        selected = skeleton_nodes(entries, chapters=(2, 3), **args)
        self.assertEqual(selected.chapters[0]["id"], f"{prefix}.ch02")


class TextbookIntakeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.registry = self.root / WORKSPACE_FILENAME
        self.document = {
            "schema_version": 2,
            "subjects": {SUBJECT: {"name": "合成科目", "tree_grammar": "flat",
                                   "question_source": "textbook_only"}},
            "reference": {"knowledge_trees": {}, "exam_indexes": {}, "paper_shapes": {},
                          "ledger": LEDGER},
            "materials": {"raw_root": "raw"}, "products": {}, "settings": {},
            "state": {"review_queue": "queue", "plans": "plans", "unit_landings": LANDINGS,
                      "content_sequences": "sequences"},
            "staging": "staging", "projection": "projection.sqlite",
        }
        self._write_registry()
        self._write_book()

    def _write_registry(self):
        _dump(self.registry, self.document)

    def _write_book(self, *, bookmarks=True):
        content = _pdf(self.root / PDF, bookmarks=bookmarks)
        self.source = {"path": PDF, "sha256": hashlib.sha256(content).hexdigest()}
        _dump(self.root / LEDGER, [{
            "resource_id": RESOURCE, "title": "合成教材", "material_kind": "textbook",
            "subjects": [SUBJECT], "acquisition": "user_provided",
            "rights": {"status": "personal_use", "may_store": True, "may_display": False,
                       "may_redistribute": False, "may_be_structured": True},
            "storage": {"mode": "local_file", "byte_size": len(content), **self.source},
            "provenance": {"source_url": "https://example.invalid/book"},
        }])

    def _workspace(self):
        return load_workspace(self.registry)

    def _open(self, **options):
        return open_textbook_tree(self._workspace(), subject=SUBJECT, resource=RESOURCE,
                                  book=BOOK, **options)

    def _preview(self, opened):
        return preview_textbook_tree(self._workspace(), opened["intake_id"])

    def _approve(self, opened, preview):
        approve_textbook_tree(self._workspace(), opened["intake_id"], preview["preview_id"])

    def _land(self, opened):
        return land_textbook_tree(self.registry, opened["intake_id"])

    def _preview_approved(self, **options):
        opened = self._open(confirm=True, **options)
        preview = self._preview(opened)
        self._approve(opened, preview)
        return opened, preview

    def _passes(self, result):
        self.assertEqual(result["checks"], {name: {"status": "passed", "problems": []}
                                            for name in ("tree", "citations", "old_nodes")})

    def _stage_file(self, opened, row):
        return Path(opened["draft"]).parent / row["source"]

    def _prepare_landing(self, opened, preview):
        unit = UnitKey("textbook-intake", (opened["intake_id"],))
        items = []
        for row in preview["items"]:
            key = "textbook.registry" if row["operation"] == "register" else "textbook.reference"
            root = Path(opened["draft"]).parent
            previous = (root / row["before"]).read_bytes() if row["before"] else None
            items.append(file_item(key, row["target"], self._stage_file(opened, row).read_bytes(),
                                   previous=previous))
        targets = {"file": FileTarget(lambda target: self.root / target["name"])}
        prepare_unit(self.root / LANDINGS, unit, items, targets)
        return self.root / LANDINGS / unit.as_text()

    def _cli(self, *args, command="textbook-intake"):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main([command, *args, "--workspace", str(self.registry)])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_open_summary_draft_targets_hints_and_duplicate(self):
        summary = self._open(chapters=(1, 2))
        self.assertEqual(summary["mode"], "new_tree")
        self.assertEqual(summary["outline_source"], "outline")
        self.assertEqual(summary["resource"], {"id": RESOURCE, "title": "合成教材"})
        self.assertEqual([row["title"] for row in summary["chapters"]],
                         [title for title, _ in OUTLINE[:2]])
        self.assertIsNone(summary["draft"])
        self.assertFalse((self.root / "staging").exists())
        opened = self._open(chapters=(1, 2), confirm=True)
        draft = Path(opened["draft"])
        self.assertTrue((draft / TREE).is_file())
        self.assertEqual(json.loads((draft / "targets.json").read_bytes()),
                         {"tree": summary["target"]})
        hints = json.loads((draft.parent / "hints" / "toc.json").read_bytes())
        self.assertEqual(hints["source"], "outline")
        self.assertEqual(sum(not row["used"] for row in hints["entries"]), summary["skipped"])
        self.assertEqual(hints["entries"][-1]["reason"], "outside_chapters")
        with self.assertRaisesRegex(TextbookIntakeProblems, "已有草稿"):
            self._open(chapters=(1, 2), confirm=True)

    def test_open_refuses_pdf_without_outline(self):
        self._write_book(bookmarks=False)
        with self.assertRaisesRegex(TextbookIntakeProblems, "textbook-toc build --resource"):
            self._open(confirm=True)
        self.assertFalse((self.root / "staging").exists())

    def test_new_tree_sequence_landing_verification_and_completed(self):
        ledger_path = self.root / LEDGER
        ledger = yaml.safe_load(ledger_path.read_bytes())
        general_path = "raw/general.pdf"
        content = _pdf(self.root / general_path, bookmarks=False)
        ledger.append({**ledger[0], "resource_id": "general-fixture", "subjects": ["general"],
                       "storage": {"mode": "local_file", "path": general_path,
                                   "byte_size": len(content),
                                   "sha256": hashlib.sha256(content).hexdigest()}})
        _dump(ledger_path, ledger)
        opened, preview = self._preview_approved()
        row = preview["items"][0]
        staged = self._stage_file(opened, row).read_bytes()
        self.assertEqual(staged, (Path(opened["draft"]) / TREE).read_bytes())
        self.assertIsNone(preview["summary"]["sequence"])
        verification = self._land(opened)
        self._passes(verification)
        self.assertEqual(verification["preview_id"], preview["preview_id"])
        tree = self._workspace().knowledge_trees[SUBJECT]
        self.assertEqual(tree, self.root / row["target"])
        self.assertEqual(tree.read_bytes(), staged)
        self.assertFalse((self.root / "sequences").exists())
        self.assertEqual(self._land(opened), {**verification, "already_completed": True})
        standalone = verify_textbook_tree(self.registry, opened["intake_id"])
        self._passes(standalone)
        self.assertNotIn("unit", standalone)
        relanded = self._land(opened)
        self._passes(relanded)
        self.assertFalse(relanded["already_completed"])
        self.assertEqual(relanded["unit"], verification["unit"])

    def test_new_tree_adds_missing_grammar(self):
        del self.document["subjects"][SUBJECT]["tree_grammar"]
        self._write_registry()
        opened, preview = self._preview_approved()
        self.assertEqual(preview["items"][-1]["changed_keys"], [
            f"reference.knowledge_trees.{SUBJECT}", f"subjects.{SUBJECT}.tree_grammar",
        ])
        self._passes(self._land(opened))
        self.assertEqual(self._workspace().subject_profiles[SUBJECT].tree_grammar, "flat")

    def test_extend_tree_preserves_old_nodes_and_refuses_overlap(self):
        opened, _ = self._preview_approved(chapters=(1, 2))
        self._passes(self._land(opened))
        ws = self._workspace()
        tree = ws.knowledge_trees[SUBJECT]
        tree.write_bytes(b"# existing layout\n" + tree.read_bytes())
        old = load_knowledge_points(tree)
        registry = self.registry.read_bytes()
        with self.assertRaisesRegex(TextbookIntakeProblems, rf"{SUBJECT}\.{BOOK}\.ch02"):
            self._open(chapters=(2, 3))
        opened, preview = self._preview_approved(chapters=(3, 4))
        self.assertEqual(preview["summary"]["mode"], "extend_tree")
        self.assertEqual([row["operation"] for row in preview["items"]], ["replace"])
        self.assertTrue(preview["summary"]["reformatted"])
        result = self._land(opened)
        self._passes(result)
        self.assertNotIn("sequence_note", result)
        self.assertEqual(load_knowledge_points(tree)[:len(old)], old)
        self.assertEqual(self.registry.read_bytes(), registry)

    def test_extend_tree_refuses_turning_old_leaf_into_parent(self):
        self._assert_old_leaf_kept(f"{SUBJECT}.{BOOK}")

    def test_extend_tree_refuses_hanging_chapters_under_old_subject_leaf(self):
        # M4 hangs a node without a prefix parent under <subject>.<domain>.subject.
        self._assert_old_leaf_kept(f"{SUBJECT}.{BOOK}.subject")

    def _assert_old_leaf_kept(self, node_id: str):
        relative = "ref/current.yaml"
        tree = self.root / relative
        _dump(tree, {"items": [{"knowledge_point_id": node_id, "title": "原叶子",
                               "status": "raw", "source_kind": "textbook", "scope": "section",
                               "sources": [{**self.source, "locator": {"page": 1}}],
                               "transition_history": []}]})
        self.document["reference"]["knowledge_trees"][SUBJECT] = relative
        self._write_registry()
        before = tree.read_bytes()
        opened = self._open(confirm=True)
        with self.assertRaises(TextbookIntakeProblems) as raised:
            self._preview(opened)
        self.assertIn(f"已有叶子不得成为父节点：{node_id}", raised.exception.problems)
        self.assertEqual(tree.read_bytes(), before)

    def test_versioned_tree_requires_view_and_can_extend_view(self):
        ref = self.document["reference"]
        current, previous = "ref/current.yaml", "ref/previous.yaml"
        ref["knowledge_trees"][SUBJECT] = current
        ref["syllabus_versions"] = {SUBJECT: {"versions": {"2041": previous, "2042": current}}}
        formal = {"items": [{"knowledge_point_id": f"{SUBJECT}.formal", "title": "原树",
                             "status": "raw", "source_kind": "textbook", "scope": "section",
                             "sources": [{**self.source, "locator": {"page": 1}}],
                             "transition_history": []}]}
        for path in (current, previous):
            _dump(self.root / path, formal)
        self._write_registry()
        before = (self.root / current).read_bytes()
        with self.assertRaisesRegex(TextbookIntakeProblems, "多版本登记"):
            self._open()
        name = "study_primer"
        opened, preview = self._preview_approved(chapters=(1, 2), view=name)
        self.assertEqual(preview["summary"]["mode"], "new_view")
        self.assertIsNone(preview["summary"]["sequence"])
        self._passes(self._land(opened))
        view = self._workspace().supplementary[name]
        self.assertEqual((view.kind, view.subject), ("textbook_tree", SUBJECT))
        self.assertEqual(view.files["tree"], self.root / opened["target"])
        opened, preview = self._preview_approved(chapters=(3, 4), view=name)
        self.assertEqual(preview["summary"]["mode"], "extend_view")
        self.assertEqual([row["operation"] for row in preview["items"]], ["replace"])
        self._passes(self._land(opened))
        self.assertEqual(self._workspace().knowledge_trees[SUBJECT], self.root / current)
        self.assertEqual((self.root / current).read_bytes(), before)

    def test_preview_without_hints_reports_skipped_unavailable(self):
        opened = self._open(confirm=True)
        root = Path(opened["draft"]).parent
        (root / "hints" / "toc.json").unlink()
        preview = self._preview(opened)
        self.assertIsNone(preview["summary"]["skipped"])
        summary = root / "previews" / str(preview["preview_id"]) / "preview.md"
        self.assertIn("跳过：目录提示不可用", summary.read_text(encoding="utf-8"))

    def test_preview_cli_reports_missing_pdf_as_file_error(self):
        opened = self._open(confirm=True)
        pdf = self.root / PDF
        pdf.rename(pdf.with_name("moved.pdf"))
        code, _, stderr = self._cli("preview", opened["intake_id"])
        self.assertEqual(code, 2, stderr)
        self.assertIn("无法读取 PDF 页数", stderr)

    def test_preview_refuses_invalid_page_without_publishing(self):
        opened = self._open(confirm=True)
        draft = Path(opened["draft"])
        path = draft / TREE
        document = yaml.safe_load(path.read_bytes())
        document["items"][0]["sources"][0]["locator"]["page"] = PAGE_COUNT + 1
        _dump(path, document)
        with self.assertRaisesRegex(TextbookIntakeProblems, r"locator\.page"):
            self._preview(opened)
        self.assertIsNone(show_textbook_tree(self._workspace(), opened["intake_id"])[
            "current_preview"])
        self.assertEqual(list((draft.parent / "previews").iterdir()), [])

    def test_land_refuses_edit_after_approval(self):
        opened, _ = self._preview_approved()
        tree = Path(opened["draft"]) / TREE
        tree.write_bytes(tree.read_bytes() + b"# edited after approval\n")
        with self.assertRaisesRegex(TextbookIntakeProblems, "与预览输入不同"):
            self._land(opened)
        self.assertFalse((self.root / opened["target"]).exists())

    def test_resume_after_tree_write_lands_registry_and_verifies(self):
        opened, preview = self._preview_approved()
        unit = self._prepare_landing(opened, preview)
        tree_row = preview["items"][0]
        tree = self.root / tree_row["target"]
        _write(tree, self._stage_file(opened, tree_row).read_bytes())
        self.assertNotIn(SUBJECT, self._workspace().knowledge_trees)
        self._passes(self._land(opened))
        self.assertTrue((unit / "done.json").is_file())
        self.assertEqual(self._workspace().knowledge_trees[SUBJECT], tree)

    def test_resume_refuses_third_tree_contents(self):
        opened, preview = self._preview_approved()
        unit = self._prepare_landing(opened, preview)
        tree = self.root / opened["target"]
        _write(tree, b"third contents\n")
        with self.assertRaises(LandingConflict):
            self._land(opened)
        code, _, stderr = self._cli("land", opened["intake_id"])
        self.assertEqual(code, 2, stderr)
        self.assertEqual(tree.read_bytes(), b"third contents\n")
        self.assertNotIn(SUBJECT, self._workspace().knowledge_trees)
        self.assertFalse((unit / "done.json").exists())

    def test_cli_open_exit_codes_and_resume_redirect(self):
        flags = ("--subject", SUBJECT, "--resource", RESOURCE, "--book", BOOK,
                 "--chapters", "2", "--confirm-sources")
        code, stdout, stderr = self._cli("open", *flags)
        intake_id = f"tree-{SUBJECT}-{BOOK}-2-2"
        self.assertEqual(code, 0, stderr)
        self.assertIn("已开单", stdout)
        self.assertIn(intake_id, stdout)
        code, _, stderr = self._cli("open", *flags)
        self.assertEqual(code, 1, stderr)
        self.assertIn("已有草稿", stderr)
        code, _, stderr = self._cli("open", *flags, "--resource", "missing-book")
        self.assertEqual(code, 2, stderr)
        code, _, stderr = self._cli("open", "--subject", SUBJECT)
        self.assertEqual(code, 3, stderr)
        code, stdout, stderr = self._cli(
            "resume", f"textbook-intake/{intake_id}", command="landing",
        )
        self.assertEqual(code, 2, stderr)
        self.assertEqual(stdout, "")
        self.assertIn(f"py -3.12 -m ky textbook-intake land {intake_id} --workspace", stderr)
