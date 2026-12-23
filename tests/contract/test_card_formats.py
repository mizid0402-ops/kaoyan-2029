"""M58 card validation, identifiers and rendering; see contracts/card_formats.md."""

import json
import unittest

from bs4 import BeautifulSoup

from ky.card_formats import CARD_FORMATS, card_key, card_text, render_practice, review_key
from ky.card_formats import validate_cards
from ky.models import ContractError


CONCEPT_CARD = {"card_id": "recall-example", "question": "为什么保留来源？",
                "answer": "便于核对。"}
WORD_CARD = {"word": "Example", "pronunciation": "/test/", "meaning": "示例"}


class CardFormatsTests(unittest.TestCase):
    def test_validate_both_formats_with_caller_paths(self):
        self.assertEqual(CARD_FORMATS, ("vocabulary_v1", "concept_v1"))
        path = "task.payload.cards"
        for fmt, card, key in (("vocabulary_v1", WORD_CARD, "word"),
                               ("concept_v1", CONCEPT_CARD, "card_id")):
            validate_cards(fmt, [card], path)
            missing = {name: value for name, value in card.items() if name != key}
            duplicate = {**card, key: card[key].lower() if key == "word" else card[key]}
            cases = (
                ([], ""), ([missing], "[0]"), ([{**card, "extra": "x"}], "[0]"),
                ([{**card, key: "  "}], f"[0].{key}"), ([card, duplicate], f"[1].{key}"),
            )
            for cards, suffix in cases:
                with self.subTest(fmt=fmt, cards=cards), self.assertRaises(ContractError) as ctx:
                    validate_cards(fmt, cards, path)
                self.assertEqual(ctx.exception.path, path + suffix)
        validate_cards("concept_v1", [{**CONCEPT_CARD, "source": "合成来源"}], path)
        with self.assertRaises(ContractError) as ctx:
            validate_cards("concept_v1", [{**CONCEPT_CARD, "source": " "}], path)
        self.assertEqual(ctx.exception.path, path + "[0].source")
        with self.assertRaises(ContractError) as ctx:
            validate_cards("unknown", [CONCEPT_CARD], path)
        self.assertEqual((ctx.exception.message, ctx.exception.path),
                         ("unsupported card format", path))

    def test_keys_and_summary_text_follow_format(self):
        concept = {**CONCEPT_CARD, "card_id": "Example"}
        self.assertEqual(card_key("vocabulary_v1", WORD_CARD), "Example")
        self.assertEqual(review_key("vocabulary_v1", WORD_CARD), "example")
        self.assertEqual(card_text("vocabulary_v1", WORD_CARD), "Example")
        self.assertEqual(card_key("concept_v1", concept), "Example")
        self.assertEqual(review_key("concept_v1", concept), "Example")
        self.assertEqual(card_text("concept_v1", concept), concept["question"])

    def test_concept_widget_escapes_values_and_keeps_all_answers_without_script(self):
        special = {"card_id": "<id>'", "question": "<b>问题</b>",
                   "answer": "<script>答案</script>", "source": "<源> & '引文'"}
        html = render_practice("concept_v1", [special, CONCEPT_CARD])
        self.assertIn("data-key='&lt;id&gt;&#x27;'", html)
        self.assertIn("&lt;script&gt;答案&lt;/script&gt;", html)
        soup = BeautifulSoup(html, "html.parser")
        self.assertEqual(soup.select_one("[data-vocab-sub]").get_text(), special["source"])
        self.assertEqual([item.get_text() for item in soup.select("noscript li")], [
            f"{special['question']} {special['source']} — {special['answer']}",
            f"{CONCEPT_CARD['question']}  — {CONCEPT_CARD['answer']}",
        ])
        self.assertIsNone(soup.select_one("[data-vocab-context]"))
        self.assertIsNone(soup.select_one("[data-vocab-save-retry]"))
        self.assertEqual(soup.select_one("[data-vocab-status]").get_text(), "浏览卡片：1 / 2")

    def test_concept_review_widget_has_event_context(self):
        context = {"storage_key": "synthetic", "mode": "review"}
        html = render_practice("concept_v1", [CONCEPT_CARD], event_context=context,
                               review_mode=True)
        soup = BeautifulSoup(html, "html.parser")
        root = soup.select_one("[data-vocab-context]")
        self.assertEqual(json.loads(root["data-vocab-context"]), context)
        self.assertEqual(root.select_one("[data-vocab-status]").get_text(), "顺序复习：1 / 1")
        self.assertEqual(root.select_one("[data-vocab-save-retry]").get_text(), "重试保存")
