"""M39 vocabulary widget and M16 formal-content adapter contract tests."""

from __future__ import annotations

import unittest
from copy import deepcopy
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from ky.models import ContractError
from ky.vocabulary_practice import render_vocabulary_practice, validate_vocabulary_cards
from ky.workspace import SubjectProfile


class VocabularyPracticeContractTests(unittest.TestCase):
    def test_review_starts_in_order_with_remember_without_a_browse_gate(self):
        from bs4 import BeautifulSoup
        cards = [{"word": "work", "meaning": "工作", "pronunciation": "/wɜːk/"}]
        soup = BeautifulSoup(render_vocabulary_practice(cards, review_mode=True), "html.parser")
        self.assertIsNotNone(soup.select_one('[data-vocab-review]'))
        self.assertEqual(soup.select_one('[data-vocab-remember]').get_text(), '我已记住')
        self.assertNotIn('开始乱序回忆', soup.select_one('[data-vocab-start]').get_text())
        self.assertIsNone(soup.select_one('[data-vocab-context]'))
        with self.assertRaises(ContractError):
            render_vocabulary_practice(cards, review_mode="yes")

    def test_card_shape_must_be_nonempty_exact_and_unique(self):
        valid = [{"word": "work", "meaning": "工作", "pronunciation": "/wɜːk/"}]
        validate_vocabulary_cards(valid)
        invalid = [
            [],
            [{"word": "work", "meaning": "工作"}],
            [{"word": "work", "meaning": "工作", "pronunciation": " ", "extra": "x"}],
            [*valid, {"word": "WORK", "meaning": "劳动", "pronunciation": "/wɜːk/"}],
        ]
        for cards in invalid:
            with self.subTest(cards=cards), self.assertRaises(ContractError):
                validate_vocabulary_cards(cards)

    def test_render_escapes_values_and_keeps_full_noscript_list(self):
        cards = [
            {"word": "<work>", "meaning": "工作 & 活动", "pronunciation": "/wɜːk/"},
            {"word": "year", "meaning": "年", "pronunciation": "/jɪə(r)/"},
        ]
        html = render_vocabulary_practice(cards)
        self.assertIn("&lt;work&gt;", html)
        self.assertIn("工作 &amp; 活动", html)
        self.assertIn("<noscript>", html)
        self.assertIn("<strong>year</strong>", html)
        self.assertIn("开始乱序回忆", html)
        self.assertIn("data-vocab-skip", html)
        self.assertIn("再练跳过的词", html)
        self.assertIn("data-vocab-browse-show>揭晓释义", html)
        self.assertNotIn("先浏览，再回忆", html)
        self.assertNotIn("先想一想它的意思", html)


if __name__ == "__main__":
    unittest.main()
