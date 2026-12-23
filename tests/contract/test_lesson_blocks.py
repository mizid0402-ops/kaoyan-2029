"""M57 public port acceptance; see contracts/lesson_blocks.md."""

import copy
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import yaml

from ky.lesson_blocks import (
    check_saved_blocks, fill_blocks, freeze_stage_lesson_layouts, load_lesson_block_library,
    load_stage_lesson_layouts, resolve_lesson_layouts, stage_key_parts, task_blocks, task_cards,
)
from ky.models import ContractError
from ky.workspace import WORKSPACE_FILENAME, load_workspace
from tests.contract.test_card_formats import CONCEPT_CARD
from tests.contract.test_workspace import BASE_DOCUMENT


class StageKeyPartsTests(unittest.TestCase):
    def test_plan_prefix_revision_and_phase(self):
        self.assertEqual(stage_key_parts("self_report/synthetic/3/0"),
                         ("self_report/synthetic", 3, 0))
        self.assertEqual(stage_key_parts("dgn-synthetic/7/2/2026-01-02"),
                         ("dgn-synthetic", 7, 2))

    def test_rejects_non_stage_keys(self):
        for key in ("self_report/synthetic/3", "self_report/synthetic/r3/0",
                    "dgn-synthetic/2/1/yesterday", "dgn-synthetic/0/1/2026-01-02"):
            with self.subTest(key=key), self.assertRaises(ContractError):
                stage_key_parts(key)


def block_library():
    return {
        "schema_version": 1,
        "default_layout": ["observe", "practice"],
        "card_types": {"word_card": {"format": "vocabulary_v1"},
                       "concept_card": {"format": "concept_v1"}},
        "blocks": {
            "observe": {"title": "自己加的观察板块", "kind": "markdown",
                        "writing_instructions": "写一条观察。"},
            "practice": {"title": "练习", "kind": "markdown",
                         "writing_instructions": "让读者先作答。",
                         "checks": [{"contains_text": "先独立作答"},
                                    {"has_heading": {"level": 3, "text": "答案与解析"}}],
                         "display": {"default_open": True}},
            "words": {"title": "词卡", "kind": "cards", "card_type": "word_card",
                      "writing_instructions": "为本批词写卡片。"},
            "concepts": {"title": "概念卡", "kind": "cards", "card_type": "concept_card",
                         "writing_instructions": "用问题和简短答案写卡片。"},
        },
    }


class LessonBlocksTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.registry = copy.deepcopy(BASE_DOCUMENT)
        self.registry["reference"]["lesson_block_library"] = "blocks.yaml"
        self.registry["state"]["stage_lesson_layouts"] = "state/layouts"
        self.registry["subjects"]["beta"].update(features=["vocabulary"], lesson_blocks=["words"])
        self.library = block_library()
        self.write_library()
        self.workspace = self.load_registry()

    def write_library(self, library=None):
        (self.root / "blocks.yaml").write_text(
            yaml.safe_dump(self.library if library is None else library, allow_unicode=True),
            encoding="utf-8",
        )

    def load_registry(self):
        source = self.root / WORKSPACE_FILENAME
        source.write_text(yaml.safe_dump(self.registry), encoding="utf-8")
        return load_workspace(source)

    def test_library_and_default_and_explicit_layouts(self):
        self.assertEqual(load_lesson_block_library(self.workspace), self.library)
        layouts = resolve_lesson_layouts(self.workspace)
        self.assertEqual(list(layouts), list(self.workspace.subjects))
        self.assertEqual([row["id"] for row in layouts["alpha"]], self.library["default_layout"])
        self.assertEqual(layouts["alpha"][0], {
            "id": "observe", **self.library["blocks"]["observe"],
            "checks": [], "display": {"default_open": False},
        })
        self.assertEqual([row["id"] for row in layouts["beta"]], ["words"])
        self.assertEqual(layouts["beta"][0]["card_format"], "vocabulary_v1")
        self.assertEqual(layouts["beta"][0]["checks"], [])

    def test_unregistered_and_missing_library_are_distinct(self):
        unregistered = replace(self.workspace, lesson_block_library=None)
        self.assertIsNone(load_lesson_block_library(unregistered))
        with self.assertRaises(ContractError):
            resolve_lesson_layouts(unregistered)
        with self.assertRaises(ContractError) as caught:
            load_lesson_block_library(replace(self.workspace,
                                              lesson_block_library=self.root / "missing.yaml"))
        self.assertEqual(caught.exception.path, "reference.lesson_block_library")

    def test_concept_type_freezes_and_validates_without_vocabulary_feature(self):
        subject = next(s for s in self.workspace.subjects
                       if "vocabulary" not in self.workspace.subject_profiles[s].features)
        self.registry["subjects"][subject]["lesson_blocks"] = ["concepts"]
        workspace = self.load_registry()
        library = load_lesson_block_library(workspace)
        self.assertEqual(library["card_types"]["concept_card"]["format"], "concept_v1")
        layouts = resolve_lesson_layouts(workspace)
        key = "self_report/synthetic/1/0"
        snapshot = freeze_stage_lesson_layouts(workspace, key, layouts)
        self.assertEqual(load_stage_lesson_layouts(workspace, key), snapshot)
        payload = {"cards": [CONCEPT_CARD]}
        saved = fill_blocks([{"id": "concepts", "payload": payload}],
                            snapshot["subjects"][subject], "lesson_blocks")
        check_saved_blocks(saved, "lesson_blocks")
        (entry,) = saved["entries"]
        self.assertEqual((entry["card_format"], entry["payload"]), ("concept_v1", payload))

    def test_invalid_library_fields_and_selection(self):
        cases = (
            ("blocks.observe.writing_instructions", None),
            ("blocks.observe.kind", "other"),
            ("blocks.observe.unexpected", True),
            ("blocks.observe.checks", [{"unknown": "text"}]),
            ("blocks.words.checks", []),
            ("blocks.words.card_type", "missing"),
            ("card_types.word_card.format", "not_implemented"),
            ("default_layout", []),
            ("default_layout", ["observe", "observe"]),
            ("default_layout", ["missing"]),
        )
        for path, value in cases:
            with self.subTest(path=path, value=value):
                library = copy.deepcopy(self.library)
                *parents, key = path.split(".")
                row = library
                for name in parents:
                    row = row[name]
                if value is None:
                    del row[key]
                else:
                    row[key] = value
                self.write_library(library)
                with self.assertRaises(ContractError) as caught:
                    load_lesson_block_library(self.workspace)
                self.assertIn("." + path, caught.exception.path)

    def test_invalid_subject_selections(self):
        self.library["blocks"]["other_words"] = self.library["blocks"]["words"].copy()
        self.write_library()
        for subject, selection, index in (
            ("alpha", ["words"], 0),
            ("beta", ["missing"], 0),
            ("beta", ["words", "other_words"], 1),
        ):
            with self.subTest(subject=subject, selection=selection):
                original = self.registry["subjects"][subject]
                self.registry["subjects"][subject] = {**original, "lesson_blocks": selection}
                with self.assertRaises(ContractError) as caught:
                    resolve_lesson_layouts(self.load_registry())
                self.assertEqual(caught.exception.path, f"subjects.{subject}.lesson_blocks[{index}]")
                self.registry["subjects"][subject] = original

    def test_saved_markdown_checks(self):
        layout = resolve_lesson_layouts(self.workspace)["alpha"][1:]
        answers_layout = [
            {**layout[0], "checks": [{"has_heading": {"level": 3, "text": "Answers"}}]},
        ]
        valid = "先独立作答\n### 答案与解析\n解析内容。\n## 下节\n继续。"
        fenced_heading = "### 答案与解析\n先独立作答。"
        for case_layout, markdown, error in (
            (layout, valid, None),
            (layout, valid.replace("先独立作答", "直接看答案"), "missing required text"),
            (layout, "先独立作答\n### 答案与解析\n\n## 下节\n正文不属于答案。",
             "missing non-empty heading"),
            (layout, "先独立作答\n```markdown\n### 答案与解析\n假标题。\n```",
             "missing non-empty heading"),
            (layout, f"~~~markdown\n{fenced_heading}\n~~~", "missing non-empty heading"),
            (layout, f"~~~\n```\n{fenced_heading}\n~~~", "missing non-empty heading"),
            (layout, f"~~~~\n~~~\n{fenced_heading}\n~~~~", "missing non-empty heading"),
            (layout, f"~~~\n~~~markdown\n{fenced_heading}\n~~~", "missing non-empty heading"),
            (layout, f"~~~markdown\n{fenced_heading}\n~~~~\n{valid}", None),
            (answers_layout, "- ~~~markdown\n  ### Example\n  Sample prose\n  ~~~\n\n"
             "### Answers\nReal answer", None),
            (answers_layout, "- ~~~markdown\n  ### Answers\n  Sample prose\n  ~~~",
             "missing non-empty heading"),
            (answers_layout, "1. ```markdown\n   ### Answers\n   Sample prose\n   ```",
             "missing non-empty heading"),
        ):
            with self.subTest(markdown=markdown):
                blocks = fill_blocks([{"id": "practice", "payload": {"markdown": markdown}}],
                                     case_layout, "lesson_blocks")
                if error is None:
                    check_saved_blocks(blocks, "lesson_blocks")
                else:
                    with self.assertRaisesRegex(ContractError, error):
                        check_saved_blocks(blocks, "lesson_blocks")

    def test_stage_freeze_is_independent_of_library_and_only_written_once(self):
        keys = ("self_report/" + "a" * 32 + "/1/0", "dgn-" + "b" * 32 + "/2/1/2026-01-02")
        layouts = resolve_lesson_layouts(self.workspace)
        snapshots = {}
        for key in keys:
            self.assertIsNone(load_stage_lesson_layouts(self.workspace, key))
            snapshots[key] = freeze_stage_lesson_layouts(self.workspace, key, layouts)
            self.assertEqual(snapshots[key], {"schema_version": 1, "stage_key": key,
                                              "subjects": layouts})
        self.library["blocks"]["practice"]["title"] = "改标题"
        del self.library["blocks"]["observe"]
        self.library["default_layout"] = ["practice", "words"]
        self.registry["subjects"]["alpha"]["features"] = ["vocabulary"]
        self.write_library()
        changed = resolve_lesson_layouts(self.load_registry())
        for key in keys:
            self.assertEqual(load_stage_lesson_layouts(self.workspace, key), snapshots[key])
            self.assertEqual(freeze_stage_lesson_layouts(self.workspace, key, layouts),
                             snapshots[key])
            with self.assertRaises(ContractError):
                freeze_stage_lesson_layouts(self.workspace, key, changed)
        self.assertIsNone(load_stage_lesson_layouts(
            replace(self.workspace, stage_lesson_layouts=None), keys[0],
        ))

    def test_read_views_preserve_legacy_and_new_order(self):
        cards = [{"word": "example", "meaning": "例子", "pronunciation": "example"}]
        titles = ["学习目标", "知识讲解", "最小例子", "练习", "完成标准"]
        body = "\n".join(f"## {title}\n{title}的正文。" for title in titles)
        legacy = {"body": body, "vocabulary_cards": cards}
        sections = task_blocks(legacy)
        for index, title in enumerate(titles):
            self.assertEqual(sections[index], {
                "id": None, "title": title, "kind": "markdown", "checks": [],
                "display": {"default_open": index == 0},
                "payload": {"markdown": title + "的正文。"},
            })
        self.assertEqual(sections[len(titles):], task_blocks({"vocabulary_cards": cards}))
        self.assertEqual(sections[-1]["id"], None)
        self.assertEqual(sections[-1]["kind"], "cards")
        self.assertEqual(sections[-1]["card_format"], "vocabulary_v1")
        self.assertEqual(sections[-1]["payload"], {"cards": cards})
        self.assertEqual(legacy["body"], body)
        intro = "课前先回忆昨天的例题。"
        body_with_intro = f"\n  {intro}  \n\n{body}"
        with_intro = {**legacy, "body": body_with_intro}
        self.assertEqual(task_blocks(with_intro), [{
            "id": None, "title": None, "kind": "markdown", "checks": [],
            "display": {"default_open": False}, "payload": {"markdown": intro},
        }, *sections])
        self.assertEqual(with_intro["body"], body_with_intro)
        layout = resolve_lesson_layouts(self.workspace)["beta"]
        new = {"lesson_blocks": fill_blocks([{"id": "words", "payload": {"cards": cards}}],
                                            layout, "lesson_blocks")}
        self.assertEqual(task_blocks(new), new["lesson_blocks"]["entries"])
        self.assertEqual(task_cards(new), cards)
        self.assertEqual(task_cards(legacy), cards)
        self.assertIsNone(task_cards({"body": body}))
