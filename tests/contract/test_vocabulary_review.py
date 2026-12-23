"""M41 targeted evidence, event idempotency, selection and read-port contracts."""

from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
from functools import partial
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from uuid import uuid4
from unittest.mock import patch

import yaml

from ky.models import ContractError
from ky.vocabulary_review import (
    confirm_batch, confirmed_batches, record_word_event, review_candidates,
    select_review_candidates, select_review_cards, word_events_between,
)
from ky.workspace import WORKSPACE_FILENAME, load_workspace
from tests._baseline_harness import fixed_source, load_isolated
from tests.contract.test_card_formats import CONCEPT_CARD


ROOT = Path(__file__).resolve().parents[2]


def _workspace(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    config_path = root / "config.yaml"
    config_path.write_bytes((ROOT / "tests/fixtures/config/config-minimal.yaml").read_bytes())
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    subjects = {item["subject_id"]: {"name": item["display_name"]}
                for item in config["subjects"]}
    registry = {
        "schema_version": 2, "subjects": subjects,
        "reference": {"knowledge_trees": {}, "exam_indexes": {}, "paper_shapes": {},
                      "topic_weights": "data/weights.json", "weight_batches": "data/batches.yaml",
                      "vocabulary_db": "data/vocab.sqlite", "ledger": "data/ledger.yaml"},
        "supplementary": {}, "materials": {"raw_root": "data/raw"}, "products": {},
        "settings": {"exam_config": "config.yaml"},
        "state": {"review_queue": "state/review_queue", "plans": "state/plans"},
        "staging": "staging", "projection": "data/projection.sqlite",
    }
    path = root / WORKSPACE_FILENAME
    path.write_text(yaml.safe_dump(registry, allow_unicode=True, sort_keys=False),
                    encoding="utf-8")
    return path


CARDS = [
    {"word": "work", "meaning": "工作", "pronunciation": "/wɜːk/"},
    {"word": "year", "meaning": "年", "pronunciation": "/jɪə/"},
    {"word": "word", "meaning": "单词", "pronunciation": "/wɜːd/"},
    {"word": "time", "meaning": "时间", "pronunciation": "/taɪm/"},
]
DAY = date(2026, 10, 14)


def vocabulary_workspace(root):
    registry = _workspace(root)
    data = yaml.safe_load(registry.read_text(encoding="utf-8"))
    subject = next(iter(data["subjects"]))
    data["subjects"][subject]["features"] = ["vocabulary"]
    data["state"]["vocabulary_review"] = "data/personal/vocabulary_review"
    registry.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_workspace(registry), subject


def with_second_vocabulary_subject(workspace, first):
    """The same registry with one more registered subject able to record words."""
    other = next(subject for subject in workspace.subjects if subject != first)
    profile = replace(workspace.subject_profiles[other], features=("vocabulary",))
    profiles = {**workspace.subject_profiles, other: profile}
    return replace(workspace, subject_profiles=profiles), other


BASELINE = "92414d177c6b17a7e612983e37ccd04a83db3759"


class VocabularyReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace, self.subject = vocabulary_workspace(Path(self.temp.name))

    def confirm(self):
        confirm_batch(self.workspace, self.subject, DAY - timedelta(days=2), "first",
                      CARDS[:2], evidence="explicit first batch feedback")
        confirm_batch(self.workspace, self.subject, DAY - timedelta(days=1), "second",
                      CARDS[2:], evidence="explicit second batch feedback")

    def event(self, action, *, event_id=None, day=DAY, mode="review"):
        return record_word_event(
            self.workspace, self.subject, day, "first", CARDS[0],
            event_id=event_id or str(uuid4()), action=action, mode=mode,
        )

    def test_read_only_then_both_confirmed_batches_and_no_unconfirmed_batch(self):
        self.assertEqual(review_candidates(self.workspace, self.subject, DAY), [])
        self.assertFalse(self.workspace.vocabulary_review.exists())
        self.confirm()
        rows = review_candidates(self.workspace, self.subject, DAY)
        self.assertEqual({row["card"]["word"] for row in rows},
                         {card["word"] for card in CARDS})
        self.assertEqual({row["batch_id"] for row in rows}, {"first", "second"})

    def test_concept_records_and_candidates_do_not_merge_with_same_key_word(self):
        self.confirm()
        self.event("revealed")
        concept = {**CONCEPT_CARD, "card_id": CARDS[0]["word"]}
        learned = DAY - timedelta(days=1)
        confirm_batch(self.workspace, self.subject, learned, "concepts", [concept],
                      evidence="explicit synthetic feedback", card_format="concept_v1")
        event = dict(event_id=str(uuid4()), action="skipped", mode="review",
                     card_format="concept_v1")
        self.assertTrue(record_word_event(self.workspace, self.subject, DAY, "concepts",
                                          concept, **event))
        self.assertFalse(record_word_event(self.workspace, self.subject, DAY, "concepts",
                                           concept, **event))
        batches = {row["batch_id"]: row for row in confirmed_batches(self.workspace, self.subject)}
        self.assertEqual(batches["concepts"]["card_format"], "concept_v1")
        self.assertEqual(batches["concepts"]["cards"], [concept])
        self.assertNotIn("card_format", batches["first"])
        word, concept_event = word_events_between(self.workspace, self.subject, DAY, DAY)
        self.assertNotIn("card_format", word)
        self.assertEqual(concept_event["card_format"], "concept_v1")
        plan = select_review_cards(self.workspace, self.subject, DAY, len(CARDS) + 1)
        concept_row, *word_rows = plan["candidates"]
        self.assertEqual(concept_row["card_format"], "concept_v1")
        self.assertEqual((concept_row["card"], concept_row["weight"]), (concept, 3))
        word_row = next(row for row in word_rows if row["card"] == CARDS[0])
        self.assertNotIn("card_format", word_row)
        self.assertEqual(word_row["weight"], 1)
        self.assertIn(concept_row, plan["selected"])

    def test_word_review_and_written_payloads_match_fixed_baseline(self):
        source = fixed_source(
            Path(__file__).resolve().parents[2], "60a0e8ed5f6f0d1636a429822f8b398c1aa37a9f",
            "ky/vocabulary_review/port.py",
            lambda data: b'word = card["word"].casefold()' in data and b"card_format" not in data,
        )
        old = load_isolated(source.replace(b"from .storage import",
                                           b"from ky.vocabulary_review.storage import"), "p4a_m41")
        self.addCleanup(sys.modules.pop, old.__name__, None)
        old_workspace, old_subject = vocabulary_workspace(self.workspace.root / "old")
        self.assertEqual(self.subject, old_subject)
        event_id = str(uuid4())
        for workspace, confirm, record in (
            (old_workspace, old.confirm_batch, old.record_word_event),
            (self.workspace, confirm_batch, record_word_event),
        ):
            confirm(workspace, self.subject, DAY - timedelta(days=1), "first", CARDS,
                    evidence="synthetic feedback")
            record(workspace, self.subject, DAY, "first", CARDS[0], event_id=event_id,
                   action="skipped", mode="review")
        self.assertEqual(review_candidates(self.workspace, self.subject, DAY),
                         old.review_candidates(old_workspace, old_subject, DAY))
        self.assertEqual(select_review_cards(self.workspace, self.subject, DAY, 1),
                         old.select_review_cards(old_workspace, old_subject, DAY, 1))
        self.assertEqual(self._payload_bytes(self.workspace), self._payload_bytes(old_workspace))
        self.assertFalse(record_word_event(old_workspace, old_subject, DAY, "first", CARDS[0],
                                           event_id=event_id, action="skipped", mode="review"))

    @staticmethod
    def _payload_bytes(workspace):
        path = workspace.vocabulary_review / "practice.sqlite"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return [row[0] for row in db.execute(
                "SELECT CAST(payload AS BLOB) FROM records ORDER BY sequence",
            )]

    def test_skip_retry_reveal_and_explicit_recall_across_days(self):
        self.confirm()
        event_id = str(uuid4())
        self.assertTrue(self.event("skipped", event_id=event_id))
        self.assertFalse(self.event("skipped", event_id=event_id))
        self.event("revealed")
        next_day = review_candidates(self.workspace, self.subject, DAY + timedelta(days=1))
        row = next(row for row in next_day if row["card"]["word"] == CARDS[0]["word"])
        self.assertEqual((row["weight"], row["skip_count"]), (3, 1))
        self.event("remembered", day=DAY + timedelta(days=1))
        # A delayed older action cannot override a later dated recall.
        self.event("skipped")
        rows = review_candidates(self.workspace, self.subject, DAY + timedelta(days=1))
        self.assertEqual(next(row["weight"] for row in rows
                              if row["card"]["word"] == CARDS[0]["word"]), 1)

    def test_conflicting_retry_rejected_and_interrupted_write_can_retry(self):
        self.confirm()
        event_id = str(uuid4())
        with patch("ky.vocabulary_review.storage.sqlite3.connect", side_effect=OSError("disk")):
            with self.assertRaises(ContractError):
                self.event("skipped", event_id=event_id)
        self.assertTrue(self.event("skipped", event_id=event_id))
        with self.assertRaises(ContractError):
            self.event("revealed", event_id=event_id)

    def test_weighted_no_replacement_and_time_budget(self):
        self.confirm()
        self.event("skipped")
        result = select_review_cards(self.workspace, self.subject, DAY, 1)
        self.assertEqual(len(result["cards"]), min(len(CARDS), result["cards_per_minute"]))
        self.assertEqual(len({card["word"] for card in result["cards"]}), len(result["cards"]))
        self.assertEqual(result, select_review_cards(self.workspace, self.subject, DAY, 1))
        self.assertEqual(select_review_cards(self.workspace, self.subject, DAY, 0)["cards"], [])
        counts = {card["word"]: 0 for card in CARDS}
        for offset in range(240):
            chosen = select_review_cards(self.workspace, self.subject,
                                         DAY + timedelta(days=offset), 1, cards_per_minute=1)
            counts[chosen["cards"][0]["word"]] += 1
        self.assertGreater(counts[CARDS[0]["word"]], max(counts[c["word"]] for c in CARDS[1:]))
        self.assertTrue(all(counts.values()))

    def test_new_learning_actions_only_add_acted_words_on_next_day(self):
        self.event("revealed", mode="learning")
        self.assertEqual(review_candidates(self.workspace, self.subject, DAY), [])
        rows = review_candidates(self.workspace, self.subject, DAY + timedelta(days=1))
        self.assertEqual([row["card"] for row in rows], CARDS[:1])
        self.assertEqual(rows[0]["weight"], 1)

    def test_review_count_follows_learned_pool_and_budget_with_daily_cap(self):
        learned = CARDS[:2]
        confirm_batch(self.workspace, self.subject, DAY - timedelta(days=1), "small",
                      learned, evidence="synthetic learned batch")
        small = select_review_cards(self.workspace, self.subject, DAY, 100)
        self.assertEqual(len(small["cards"]), len(learned))
        self.assertEqual(small["card_limit"], 50)  # User's explicit limit, not a data count.
        extra = [{"word": f"synthetic-{index}", "meaning": "合成词义",
                  "pronunciation": "/test/"}
                 for index in range(small["card_limit"] + len(CARDS))]
        confirm_batch(self.workspace, self.subject, DAY - timedelta(days=1), "more",
                      extra, evidence="synthetic additional learned words")
        grown = select_review_cards(self.workspace, self.subject, DAY, 100)
        self.assertEqual(grown["candidate_count"], len(learned) + len(extra))
        self.assertEqual(len(grown["cards"]), grown["card_limit"])
        self.assertEqual(len({card["word"] for card in grown["cards"]}), len(grown["cards"]))
        short = select_review_cards(self.workspace, self.subject, DAY, 1)
        self.assertEqual(len(short["cards"]), short["cards_per_minute"])
        fast = select_review_cards(self.workspace, self.subject, DAY, 100, cards_per_minute=10)
        self.assertEqual(len(fast["cards"]), fast["card_limit"])

    def test_unreviewed_words_are_drawn_first_and_default_matches_fixed_baseline(self):
        rows = [{"card": {"word": f"synthetic-{index}", "meaning": "合成词义",
                          "pronunciation": "/test/"}, "weight": 1 + index % 3,
                 "last_reviewed_on": None if index % 2 else DAY.isoformat()}
                for index in range(12)]
        fresh = {row["card"]["word"] for row in rows if row["last_reviewed_on"] is None}
        select = partial(select_review_candidates, self.subject, DAY, 100, rows)
        some = select(target_count=len(fresh) - 1, unreviewed_first=True)
        self.assertLessEqual({card["word"] for card in some["cards"]}, fresh)
        more = select(target_count=len(fresh) + 2, unreviewed_first=True)
        words = [card["word"] for card in more["cards"]]
        self.assertEqual(set(words[:len(fresh)]), fresh)
        self.assertEqual(len(set(words)), len(fresh) + 2)
        self.assertEqual(more, select(target_count=len(fresh) + 2, unreviewed_first=True))
        capped = select(unreviewed_first=True)
        self.assertLessEqual(len(capped["cards"]), capped["card_limit"])
        with self.assertRaises(ContractError):
            select(unreviewed_first=1)
        # Fixed commit, not HEAD (AGENTS.md 12a); the assertion proves it is the old version.
        source = subprocess.run(
            ["git", "show", f"{BASELINE}:ky/vocabulary_review/port.py"],
            cwd=Path(__file__).resolve().parents[2], capture_output=True, check=True,
        ).stdout.decode("utf-8")
        self.assertNotIn("unreviewed_first", source)
        old = types.ModuleType("baseline_vocabulary_review_port")
        old.__package__ = "ky.vocabulary_review"
        exec(compile(source, "baseline", "exec"), old.__dict__)
        for target in (None, 0, 5, len(rows)):
            self.assertEqual(
                repr(select(target_count=target)),
                repr(old.select_review_candidates(self.subject, DAY, 100, rows,
                                                  target_count=target)),
            )

    def test_invalid_public_parameters_fail_before_selection(self):
        for minutes in (None, "5", -1, True):
            with self.assertRaises(ContractError):
                select_review_cards(self.workspace, self.subject, DAY, minutes)

    def test_select_review_candidates_rejects_list_card_format(self):
        rows = [{"card": CONCEPT_CARD, "card_format": ["concept_v1"], "weight": 1}]
        with self.assertRaises(ContractError) as ctx:
            select_review_candidates(self.subject, DAY, 1, rows)
        self.assertEqual(ctx.exception.path, "candidates[0].card_format")

    def test_word_events_between_is_subject_scoped_and_inclusive(self):
        start, end = DAY - timedelta(days=1), DAY + timedelta(days=1)
        days = (start - timedelta(days=1), start, DAY, end, end + timedelta(days=1))
        for day in days:
            self.event("skipped", day=day)
        other_workspace, other = with_second_vocabulary_subject(self.workspace, self.subject)
        record_word_event(other_workspace, other, DAY, "first", CARDS[0],
                          event_id=str(uuid4()), action="skipped", mode="review")
        rows = word_events_between(self.workspace, self.subject, start, end)
        self.assertEqual([row["date"] for row in rows],
                         [start.isoformat(), DAY.isoformat(), end.isoformat()])
        self.assertEqual({row["subject_id"] for row in rows}, {self.subject})
        self.assertEqual({row["kind"] for row in rows}, {"word_event"})
        rows[0]["action"] = "forgotten"
        again = word_events_between(self.workspace, self.subject, start, end)
        self.assertEqual(again[0]["action"], "skipped")

    def test_word_events_between_rejects_invalid_arguments(self):
        cases = (
            ((self.subject, DAY, DAY - timedelta(days=1)), "start"),
            ((self.subject, DAY.isoformat(), DAY), "start"),
            ((self.subject, DAY, DAY.isoformat()), "end"),
            (("absent", DAY, DAY), "subject_id"),
            ((None, DAY, DAY), "subject_id"),
        )
        for args, path in cases:
            with self.subTest(args=args), self.assertRaises(ContractError) as ctx:
                word_events_between(self.workspace, *args)
            self.assertEqual(ctx.exception.path, path)
        with self.assertRaises(ContractError) as ctx:
            word_events_between(None, self.subject, DAY, DAY)
        self.assertEqual(ctx.exception.path, "workspace")

    def test_confirmed_batches_are_sorted_and_exclude_unconfirmed_events(self):
        earlier, later = DAY - timedelta(days=1), DAY
        confirm_batch(self.workspace, self.subject, later, "later", CARDS[:1],
                      evidence="synthetic later batch")
        confirm_batch(self.workspace, self.subject, earlier, "z", CARDS[1:2],
                      evidence="synthetic earlier batch")
        confirm_batch(self.workspace, self.subject, later, "alpha", CARDS[2:3],
                      evidence="synthetic same-day batch")
        self.event("skipped")
        other_workspace, other = with_second_vocabulary_subject(self.workspace, self.subject)
        confirm_batch(other_workspace, other, DAY, "other", CARDS[:1],
                      evidence="synthetic other-subject batch")
        rows = confirmed_batches(self.workspace, self.subject)
        self.assertEqual([(row["date"], row["batch_id"]) for row in rows],
                         [(earlier.isoformat(), "z"), (later.isoformat(), "alpha"),
                          (later.isoformat(), "later")])
        self.assertEqual({row["subject_id"] for row in rows}, {self.subject})
        self.assertEqual({row["kind"] for row in rows}, {"confirmed_batch"})
        self.assertNotIn("first", {row["batch_id"] for row in rows})

    def test_confirmed_batches_rejects_invalid_subject(self):
        for subject_id in ("absent", None):
            with self.assertRaises(ContractError) as ctx:
                confirmed_batches(self.workspace, subject_id)
            self.assertEqual(ctx.exception.path, "subject_id")

    def test_unregistered_vocabulary_storage_reads_as_empty(self):
        unregistered = replace(self.workspace, vocabulary_review=None)
        self.assertEqual(word_events_between(unregistered, self.subject, DAY, DAY), [])
        self.assertEqual(confirmed_batches(unregistered, self.subject), [])


if __name__ == "__main__":
    unittest.main()
