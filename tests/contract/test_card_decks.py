"""M59 deck and candidate contract (contracts/card_decks.md), synthetic fixtures only."""

from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

import yaml

from ky.card_decks import (
    concept_subjects, deck_candidates, deck_candidates_from_history, load_card_deck,
)
from ky.models import ContractError
from ky.workspace import WORKSPACE_FILENAME, load_workspace


SUBJECT = "lesson"
SECOND_SUBJECT = "solo"
SECOND_POINT = "solo.chapter.point"
PREVIOUS = date(2026, 10, 31)
CONCEPT_DECK = [
    {"card_id": "first", "question": "第一个合成问题？", "answer": "第一条答案。",
     "source": "合成资料", "knowledge_point_ids": [SECOND_POINT]},
    {"card_id": "second", "question": "第二个合成问题？", "answer": "第二条答案。"},
    {"card_id": "third", "question": "第三个合成问题？", "answer": "第三条答案。"},
]


def _mixed_card_workspace(root: Path):
    registry = {
        "schema_version": 2,
        "subjects": {
            SUBJECT: {"name": "合成主科", "tree_grammar": "named_chapters"},
            SECOND_SUBJECT: {"name": "合成概念科", "tree_grammar": "named_chapters"},
        },
        "reference": {
            "knowledge_trees": {SUBJECT: "tree.yaml", SECOND_SUBJECT: "tree.yaml"},
            "exam_indexes": {},
            "paper_shapes": {},
            "topic_weights": "weights.json",
            "weight_batches": "batches.yaml",
            "ledger": "materials.yaml",
            "card_sources": {
                SECOND_SUBJECT: {"concept_v1": {"path": "concepts.yaml"}},
            },
        },
        "materials": {"raw_root": "raw"},
        "products": {},
        "settings": {},
        "state": {
            "review_queue": "state/review_queue",
            "plans": "state/plans",
            "routes": "state/routes",
            "daily_learning_content": "state/daily_learning_content",
        },
        "staging": "staging",
        "projection": "projection.sqlite",
    }
    (root / "concepts.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "cards": CONCEPT_DECK}, allow_unicode=True),
        encoding="utf-8",
    )
    registry_path = root / WORKSPACE_FILENAME
    registry_path.write_text(
        yaml.safe_dump(registry, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return load_workspace(registry_path)


def _saved_concept_task(cards):
    faces = [{k: v for k, v in card.items() if k != "knowledge_point_ids"} for card in cards]
    return {
        "subject_id": SECOND_SUBJECT,
        "knowledge_point_ids": [SECOND_POINT],
        "knowledge_point_names": ["合成第二概念"],
        "title": "合成第二概念与例子",
        "stage_item_index": 1,
        "quantity": 1,
        "minutes": 10,
        "citations": [{"resource_id": "mat-1", "source_title": "合成资料",
                       "locator": {"type": "quote", "quote": "合成引用"}}],
        "lesson_blocks": {
            "schema_version": 1,
            "entries": [
                {
                    "id": "concepts",
                    "title": "概念卡",
                    "kind": "cards",
                    "card_type": "concept",
                    "card_format": "concept_v1",
                    "display": {"default_open": True},
                    "payload": {"cards": faces},
                },
            ],
        },
    }


def _save_course(workspace, day: date, tasks) -> Path:
    directory = workspace.write_target("state.daily_learning_content")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{day.isoformat()}.json"
    content = {
        "schema_version": 1,
        "kind": "daily_learning_content",
        "input_id": f"inp-{day.isoformat()}",
        "date": day.isoformat(),
        "stage_key": "stage-1",
        "tasks": tasks,
    }
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class CardDeckTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = _mixed_card_workspace(self.root)
        self.deck = self.root / "concepts.yaml"

    def test_source_missing_or_not_registered(self):
        self.assertEqual(concept_subjects(self.workspace), [SECOND_SUBJECT])
        with self.assertRaisesRegex(ContractError, "not registered") as caught:
            load_card_deck(self.workspace, SUBJECT)
        self.assertIn(".concept_v1.path", caught.exception.path)
        self.deck.unlink()
        with self.assertRaisesRegex(ContractError, "does not exist") as caught:
            load_card_deck(self.workspace, SECOND_SUBJECT)
        self.assertIn(self.deck.name, caught.exception.message)

    def test_invalid_decks_report_the_source(self):
        first = CONCEPT_DECK[0]
        cases = (
            ([first, first], "duplicate"),
            ([{**first, "card_id": "Invalid ID"}], "invalid card_id"),
            ([{"card_id": "missing-fields"}], "invalid concept card fields"),
            ([{**first, "knowledge_point_ids": [""]}], "non-empty text list"),
        )
        for cards, message in cases:
            with self.subTest(message=message):
                self.deck.write_text(yaml.safe_dump({"schema_version": 1, "cards": cards}),
                                     encoding="utf-8")
                self._assert_invalid(message)
        self.deck.write_text("cards: [", encoding="utf-8")
        self._assert_invalid("invalid YAML")

    def _assert_invalid(self, message):
        with self.assertRaisesRegex(ContractError, message) as caught:
            load_card_deck(self.workspace, SECOND_SUBJECT)
        self.assertTrue(caught.exception.path.startswith(self.deck.as_posix()))

    def test_candidates_preserve_deck_order_and_exclude_issued_ids_before_limit(self):
        self.assertEqual(load_card_deck(self.workspace, SECOND_SUBJECT), CONCEPT_DECK)
        issued = _saved_concept_task(CONCEPT_DECK[1:2])
        _save_course(self.workspace, PREVIOUS, [issued])
        expected = CONCEPT_DECK[:1] + CONCEPT_DECK[2:]
        self.assertEqual(deck_candidates(self.workspace, SECOND_SUBJECT), expected)
        self.assertEqual(deck_candidates(self.workspace, SECOND_SUBJECT, limit=1), expected[:1])

    def test_candidate_ports_reject_non_positive_integer_limits(self):
        for port, args in ((deck_candidates, ()), (deck_candidates_from_history, ([],))):
            for limit in (0, -1, True, 1.5, "1"):
                with self.subTest(port=port.__name__, limit=limit):
                    with self.assertRaises(ContractError) as caught:
                        port(self.workspace, SECOND_SUBJECT, *args, limit=limit)
                    self.assertEqual(caught.exception.path, "limit")
                    self.assertEqual(caught.exception.message, "expected a positive integer")
