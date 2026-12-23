from __future__ import annotations

import importlib.util
import json
import subprocess
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

from ky.knowledge import KnowledgePoint
from ky.mastery import (
    CONSOLIDATED_MIN_DAYS,
    LEARNED_MAX_DAYS,
    SCHEDULE_TIERS,
    SOURCE_STATES,
    WEAK_MIN_LAPSES,
    item_level,
    mastery_gap,
    subject_columns,
    subject_mastery,
)
from ky.models import ContractError, ReviewItem, ReviewSchedule
from ky.schedule.planning import Phase, RoutePlan


SUBJECT = "alpha"
ROOT = f"{SUBJECT}.area.subject"
CHAPTER_ONE = f"{SUBJECT}.area.chapter-01"
SECTION_ONE = f"{CHAPTER_ONE}.section-01"
LEAF_A = f"{SECTION_ONE}.item-01"
LEAF_B = f"{SECTION_ONE}.item-02"
CHAPTER_TWO = f"{SUBJECT}.area.chapter-02"
SECTION_TWO = f"{CHAPTER_TWO}.section-01"
LEAF_C = f"{SECTION_TWO}.item-01"
LEAF_D = f"{SECTION_TWO}.item-02"
TRACKER = f"{SUBJECT}.goal.subject"

# The pre-V4 module is loaded from this fixed commit, never from HEAD (AGENTS.md 12a):
# after the commit that adds ``assumed_review_ids``, HEAD is the new module and the
# comparison would silently become "new against new".
BASELINE_COMMIT = "0a4149f"
BASELINE_SOURCE = "ky/mastery/port.py"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _baseline_port():
    """Import ``ky/mastery/port.py`` as it was before the V4 ``assumed`` parameter."""
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        capture = directory / "baseline_source.py"
        # Redirect to a file instead of a pipe: the sandboxed test runner refuses pipe
        # creation, and the file path works identically on every host.
        with capture.open("wb") as output:
            subprocess.run(
                ["git", "show", f"{BASELINE_COMMIT}:{BASELINE_SOURCE}"],
                cwd=REPO_ROOT, stdout=output, stderr=subprocess.STDOUT, check=True,
            )
        source = capture.read_bytes().decode("utf-8")
        if "def item_level" not in source or "assumed_review_ids" in source:
            raise AssertionError(
                f"{BASELINE_COMMIT}:{BASELINE_SOURCE} is not the pre-V4 mastery module"
            )
        path = directory / "baseline_mastery_port.py"
        path.write_text(source, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("mastery_port_baseline", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


COLUMNS_BASELINE_COMMIT = "f15d697"


def _pre_columns_port():
    """Load the fixed pre-columns M30 revision for the default-output comparison."""
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "pre_columns_mastery_port.py"
        with path.open("wb") as output:
            subprocess.run(
                ["git", "show", f"{COLUMNS_BASELINE_COMMIT}:{BASELINE_SOURCE}"],
                cwd=REPO_ROOT, stdout=output, stderr=subprocess.STDOUT, check=True,
            )
        source = path.read_text(encoding="utf-8")
        if "def subject_mastery" not in source or "consolidation_requires_exam" in source:
            raise AssertionError(
                f"{COLUMNS_BASELINE_COMMIT}:{BASELINE_SOURCE} is not the pre-columns port"
            )
        spec = importlib.util.spec_from_file_location("mastery_port_pre_columns", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def _serialized(result) -> bytes:
    """Serialize a port mapping to bytes for byte-for-byte output comparison."""
    return json.dumps(result, ensure_ascii=False, sort_keys=False).encode("utf-8")


def _point(point_id: str, scope: str, title: str | None = None) -> KnowledgePoint:
    return KnowledgePoint(
        point_id, title or point_id, "active", "manual", (), None, (), (), None, 1, scope,
    )


def _item(
    point_id: str, *, state: str = "queued", mode: str = "ladder",
    interval: int = 1, stability: float | None = None, lapses: int = 0,
    review_id: str | None = None, self_rating: str | None = None,
) -> ReviewItem:
    return ReviewItem(
        review_id or f"review-{point_id}-{state}-{interval}-{lapses}", 1, SUBJECT,
        point_id, point_id, "item", state, 10, date(2026, 1, 1), date(2026, 1, 2), None,
        ReviewSchedule(mode, 0, interval, 2.5, 0, lapses, stability), 0, None, self_rating,
    )


def _tree() -> tuple[KnowledgePoint, ...]:
    return (
        _point(ROOT, "subject", "科目根"),
        _point(CHAPTER_ONE, "chapter", "第一章"),
        _point(SECTION_ONE, "section", "第一节"),
        _point(LEAF_A, "item", "叶子甲"),
        _point(LEAF_B, "item", "叶子乙"),
        _point(CHAPTER_TWO, "chapter", "第二章"),
        _point(SECTION_TWO, "section", "第二节"),
        _point(LEAF_C, "item", "叶子丙"),
        _point(LEAF_D, "item", "叶子丁"),
        _point(TRACKER, "subject", "跟踪节点"),
    )


class MasteryPortTests(unittest.TestCase):
    def test_item_level_boundaries_and_self_rating_has_no_effect(self) -> None:
        self.assertEqual(LEARNED_MAX_DAYS, 7)
        self.assertEqual(CONSOLIDATED_MIN_DAYS, 30)
        self.assertEqual(WEAK_MIN_LAPSES, 2)
        cases = ((6, "learned"), (7, "progressing"),
                 (29, "progressing"), (30, "consolidated"))
        for interval, expected in cases:
            item = _item(LEAF_A, interval=interval)
            self.assertEqual(item_level(item, True), expected)
            self.assertEqual(item_level(_item(LEAF_A, interval=interval,
                                              self_rating="fluent"), True), expected)
            self.assertEqual(item_level(_item(LEAF_A, interval=interval,
                                              self_rating="vague"), True), expected)
        fsrs_cases = ((6.9, "learned"), (7, "progressing"),
                      (29.9, "progressing"), (30, "consolidated"))
        for stability, expected in fsrs_cases:
            self.assertEqual(
                item_level(_item(LEAF_A, mode="fsrs", interval=1, stability=stability), True),
                expected,
            )
        self.assertEqual(
            item_level(_item(LEAF_A, mode="fsrs", interval=1, stability=30), False),
            "progressing",
        )
        self.assertEqual(
            item_level(_item(LEAF_A, mode="fsrs", interval=1, stability=30), True),
            "consolidated",
        )
        self.assertEqual(
            item_level(_item(LEAF_A, interval=30), False), "progressing",
        )
        self.assertIsNone(item_level(_item(LEAF_A, state="suspended"), False))
        self.assertIsNone(item_level(_item(LEAF_A, state="retired"), False))

    def test_past_question_gate_requires_correct_past_question(self) -> None:
        item = _item(LEAF_A, mode="fsrs", interval=1, stability=30,
                     review_id="question-review")
        exercise = _item(LEAF_B, mode="fsrs", interval=1, stability=30,
                         review_id="exercise-review")
        result = subject_mastery(
            SUBJECT, _tree(), "numbered_chapters", (item, exercise), None,
            {"question-review"},
        )
        self.assertEqual(result["leaves"][LEAF_A]["level"], "consolidated")
        self.assertEqual(result["leaves"][LEAF_B]["level"], "progressing")
        self.assertEqual(result["covered"], "0.5000")

    def test_assumed_records_never_raise_the_tier(self) -> None:
        long_ladder = _item(LEAF_A, interval=100, review_id="assumed-long")
        long_fsrs = _item(LEAF_B, mode="fsrs", interval=1, stability=100,
                          review_id="assumed-fsrs")
        self.assertEqual(item_level(long_ladder, True, {"assumed-long"}), "learned")
        self.assertEqual(item_level(long_fsrs, True, frozenset({"assumed-fsrs"})), "learned")
        self.assertEqual(
            item_level(_item(LEAF_A, interval=100, state="scheduled",
                             review_id="assumed-long"), True, {"assumed-long"}),
            "learned",
        )
        # Assumed records do not resurrect excluded states (§3).
        self.assertIsNone(item_level(
            _item(LEAF_A, state="suspended", review_id="assumed-long"),
            True, {"assumed-long"},
        ))
        # Review IDs outside the collection keep the ordinary interval-driven tier.
        self.assertEqual(item_level(long_ladder, True), "consolidated")
        self.assertEqual(item_level(long_ladder, False, {"other-review"}), "progressing")

    def test_subject_mastery_reports_assumed_items_as_learned_only(self) -> None:
        items = (
            _item(LEAF_A, interval=100, review_id="assumed-review"),
            _item(LEAF_B, interval=100, review_id="real-review"),
            _item(LEAF_C, interval=6, review_id="short-review"),
        )
        result = subject_mastery(
            SUBJECT, _tree(), "numbered_chapters", items, None,
            {"assumed-review", "real-review"}, {"assumed-review"},
        )
        self.assertEqual(result["leaves"][LEAF_A]["level"], "learned")
        self.assertEqual(result["leaves"][LEAF_B]["level"], "consolidated")
        self.assertEqual(result["leaves"][LEAF_C]["level"], "learned")
        self.assertEqual(result["leaves"][LEAF_D]["level"], "unlearned")
        self.assertEqual(result["counts"], {
            "unlearned": 1, "learned": 2, "progressing": 0, "consolidated": 1,
        })
        self.assertEqual(result["ability"], "0.2500")
        self.assertEqual(result["covered"], "0.7500")
        # A mixed item (real completion plus assumed) cannot be reconstructed from the
        # pure port; the caller decides. Leaving it out of the collection keeps today's
        # §2 tier, putting it in forces ``learned`` -- M30 cannot tell the difference.
        mixed = subject_mastery(
            SUBJECT, _tree(), "numbered_chapters", items, None,
            {"assumed-review", "real-review"}, (),
        )
        self.assertEqual(mixed["leaves"][LEAF_A]["level"], "consolidated")

    def test_default_assumed_collection_matches_pre_v4_baseline(self) -> None:
        baseline = _baseline_port()
        matrix = (
            (_item(LEAF_A, interval=0), False),
            (_item(LEAF_A, interval=6), True),
            (_item(LEAF_A, interval=7), False),
            (_item(LEAF_A, interval=29, state="scheduled"), True),
            (_item(LEAF_A, interval=30), False),
            (_item(LEAF_A, interval=30), True),
            (_item(LEAF_A, mode="fsrs", interval=1, stability=6.9), True),
            (_item(LEAF_A, mode="fsrs", interval=1, stability=30), True),
            (_item(LEAF_A, state="suspended"), False),
            (_item(LEAF_A, state="retired"), True),
        )
        for item, passed in matrix:
            self.assertEqual(item_level(item, passed), baseline.item_level(item, passed))
        items = (
            _item(LEAF_A, interval=6, review_id="a-learned"),
            _item(LEAF_A, interval=30, state="scheduled", lapses=3,
                  review_id="a-consolidated"),
            _item(LEAF_B, mode="fsrs", interval=1, stability=29.9, lapses=2,
                  review_id="b-progressing"),
            _item(CHAPTER_ONE, interval=45, review_id="chapter-one"),
            _item(LEAF_C, state="suspended", review_id="c-suspended"),
            _item(TRACKER, review_id="tracker-reference"),
            _item(f"{SUBJECT}.outside.item", state="retired",
                  review_id="unknown-reference"),
        )
        inputs = (
            (items, None, ()),
            (items, {CHAPTER_ONE: 10}, {"chapter-one", "a-consolidated"}),
            (items, None, {"b-progressing"}),
            ((), None, ()),
        )
        for tree_items, weights, passed in inputs:
            old = baseline.subject_mastery(
                SUBJECT, _tree(), "numbered_chapters", tree_items, weights, passed,
            )
            new = subject_mastery(
                SUBJECT, _tree(), "numbered_chapters", tree_items, weights, passed,
            )
            self.assertEqual(_serialized(new), _serialized(old))
            # An explicit empty collection is the default; an unrelated assumed set
            # must not change any output either.
            for assumed in ((), frozenset(), {"no-such-review"}):
                variant = subject_mastery(
                    SUBJECT, _tree(), "numbered_chapters", tree_items, weights,
                    passed, assumed,
                )
                self.assertEqual(_serialized(variant), _serialized(old))

    def test_subject_mastery_inheritance_weights_and_reference_classes(self) -> None:
        items = (
            _item(LEAF_A, interval=6, lapses=1, review_id="a-learned"),
            _item(LEAF_A, interval=30, lapses=3, state="scheduled", review_id="a-consolidated"),
            _item(CHAPTER_ONE, interval=1, mode="fsrs", stability=30, lapses=2,
                  review_id="chapter-one"),
            _item(LEAF_C, state="suspended", review_id="c-suspended"),
            _item(TRACKER, review_id="tracker-reference"),
            _item(f"{SUBJECT}.outside.item", state="retired", review_id="unknown-reference"),
        )
        weighted = subject_mastery(
            SUBJECT, _tree(), "numbered_chapters", items, {CHAPTER_ONE: 10},
            {"chapter-one"},
        )
        self.assertEqual(weighted["leaves"][LEAF_A]["level"], "learned")
        self.assertEqual(weighted["leaves"][LEAF_A]["lapses"], 3)
        self.assertTrue(weighted["leaves"][LEAF_A]["weak"])
        self.assertEqual(weighted["leaves"][LEAF_B]["level"], "consolidated")
        self.assertEqual(weighted["leaves"][LEAF_B]["lapses"], 2)
        self.assertTrue(weighted["leaves"][LEAF_B]["weak"])
        self.assertEqual(weighted["leaves"][LEAF_C]["level"], "unlearned")
        self.assertEqual(weighted["leaves"][LEAF_C]["lapses"], 0)
        self.assertEqual(weighted["leaves"][LEAF_A]["weight"], "5.0000")
        self.assertEqual(weighted["leaves"][LEAF_B]["weight"], "5.0000")
        self.assertEqual(weighted["unweighted_leaves"], [LEAF_C, LEAF_D])
        self.assertEqual(weighted["counts"], {
            "unlearned": 2, "learned": 1, "progressing": 0, "consolidated": 1,
        })
        self.assertEqual(weighted["shares"], {
            "unlearned": "0.0000", "learned": "0.5000",
            "progressing": "0.0000", "consolidated": "0.5000",
        })
        self.assertEqual(weighted["covered"], "1.0000")
        self.assertEqual(weighted["ability"], "0.5000")
        self.assertEqual(weighted["weak_leaves"], [LEAF_A, LEAF_B])
        self.assertEqual(weighted["unknown_refs"], [f"{SUBJECT}.outside.item"])
        self.assertEqual(weighted["tracker_refs"], [TRACKER])
        self.assertEqual(weighted["excluded_refs"], ["c-suspended"])

        equal = subject_mastery(
            SUBJECT, _tree(), "numbered_chapters", items, None, {"chapter-one"},
        )
        self.assertEqual(equal["unweighted_leaves"], [])
        self.assertEqual(equal["shares"], {
            "unlearned": "0.5000", "learned": "0.2500",
            "progressing": "0.0000", "consolidated": "0.2500",
        })
        self.assertEqual(equal["ability"], "0.2500")
        self.assertEqual(equal["covered"], "0.5000")

        no_weights = subject_mastery(
            SUBJECT, _tree(), "numbered_chapters", items, {}, {"chapter-one"},
        )
        self.assertIsNone(no_weights["ability"])
        self.assertIsNone(no_weights["covered"])
        self.assertTrue(all(value is None for value in no_weights["shares"].values()))
        self.assertEqual(no_weights["unweighted_leaves"], [LEAF_A, LEAF_B, LEAF_C, LEAF_D])

    def test_subject_mastery_rounds_exact_fractions_half_even(self) -> None:
        third_leaf = f"{SECTION_ONE}.item-03"
        points = (_point(ROOT, "subject"), _point(CHAPTER_ONE, "chapter"),
                  _point(SECTION_ONE, "section"), _point(LEAF_A, "item"),
                  _point(LEAF_B, "item"), _point(third_leaf, "item"))
        mastery = subject_mastery(
            SUBJECT, points, "numbered_chapters", (),
            {LEAF_A: 0.12345, LEAF_B: 0.87655}, (),
        )
        self.assertEqual(mastery["leaves"][LEAF_A]["weight"], "0.1234")
        self.assertEqual(mastery["leaves"][LEAF_B]["weight"], "0.8766")
        self.assertEqual(mastery["shares"]["unlearned"], "1.0000")
        equal = subject_mastery(
            SUBJECT, points, "numbered_chapters",
            (_item(LEAF_A, interval=1), _item(LEAF_B, interval=7),
             _item(third_leaf, interval=30)), None,
            {f"review-{third_leaf}-queued-30-0"},
        )
        self.assertEqual(equal["shares"]["learned"], "0.3333")
        self.assertEqual(equal["shares"]["progressing"], "0.3333")
        self.assertEqual(equal["shares"]["consolidated"], "0.3333")
        self.assertNotEqual(sum(float(value) for value in equal["shares"].values()), 1)

    def test_mastery_gap_interpolates_targets_clamps_signs_and_nulls(self) -> None:
        subjects = [
            {"subject_id": "alpha", "covered": "0.2500", "ability": "0.2500"},
            {"subject_id": "beta", "covered": "0.7500", "ability": "0.7500"},
            {"subject_id": "gamma", "covered": None, "ability": None},
        ]
        start = date(2026, 1, 1)
        middle_route = RoutePlan(
            "route-synthetic", 1, start, date(2026, 1, 21), "policy", "a" * 64,
            (
                Phase(0, start, date(2026, 1, 11), "first", {"alpha": 1},
                      targets={"covered": 50, "consolidated": 20}),
                Phase(1, date(2026, 1, 11), date(2026, 1, 21), "second", {"alpha": 1},
                      targets={"covered": 100, "consolidated": 80}),
            ),
        )
        middle = mastery_gap(subjects, date(2026, 1, 16), middle_route)
        self.assertEqual(middle["expected"], {"covered": "0.7500", "consolidated": "0.5000"})
        self.assertEqual(
            [(row["gap_covered"], row["gap_consolidated"]) for row in middle["subjects"]],
            [("-0.5000", "-0.2500"), ("+0.0000", "+0.2500"), (None, None)],
        )
        early = mastery_gap(subjects, date(2025, 12, 1), middle_route)
        self.assertEqual(early["expected"], {"covered": "0.0000", "consolidated": "0.0000"})
        late = mastery_gap(subjects, date(2027, 1, 1), middle_route)
        self.assertEqual(late["expected"], {"covered": "1.0000", "consolidated": "0.8000"})
        self.assertEqual(mastery_gap(subjects, date(2026, 1, 1), None)["status"],
                         "missing_route")
        no_targets = RoutePlan(
            "route-empty", 1, start, date(2026, 1, 11), "policy", "b" * 64,
            (Phase(0, start, date(2026, 1, 11), "phase", {"alpha": 1}),),
        )
        self.assertEqual(mastery_gap(subjects, start, no_targets)["status"], "no_targets")

    def test_public_parameters_fail_with_contract_paths(self) -> None:
        with self.assertRaises(ContractError) as caught:
            item_level(object(), False)
        self.assertEqual(caught.exception.path, "item")
        with self.assertRaises(ContractError) as caught:
            item_level(_item(LEAF_A), 1)
        self.assertEqual(caught.exception.path, "past_question_passed")
        with self.assertRaises(ContractError) as caught:
            item_level(_item(LEAF_A), False, "review-1")
        self.assertEqual(caught.exception.path, "assumed_review_ids")
        with self.assertRaises(ContractError) as caught:
            item_level(_item(LEAF_A), False, [""])
        self.assertEqual(caught.exception.path, "assumed_review_ids[0]")
        with self.assertRaises(ContractError) as caught:
            subject_mastery(SUBJECT, _tree(), "unknown", (), None, ())
        self.assertEqual(caught.exception.path, "grammar")
        with self.assertRaises(ContractError) as caught:
            subject_mastery(1, _tree(), "numbered_chapters", (), None, ())
        self.assertEqual(caught.exception.path, "subject_id")
        with self.assertRaises(ContractError) as caught:
            subject_mastery(SUBJECT, [object()], "numbered_chapters", (), None, ())
        self.assertEqual(caught.exception.path, "points[0]")
        with self.assertRaises(ContractError) as caught:
            subject_mastery(SUBJECT, _tree(), "numbered_chapters", (), [], ())
        self.assertEqual(caught.exception.path, "weights")
        with self.assertRaises(ContractError) as caught:
            subject_mastery(SUBJECT, _tree(), "numbered_chapters", (), None, "review-1")
        self.assertEqual(caught.exception.path, "past_question_passed")
        with self.assertRaises(ContractError) as caught:
            subject_mastery(SUBJECT, _tree(), "numbered_chapters", (), None, (), None)
        self.assertEqual(caught.exception.path, "assumed_review_ids")
        with self.assertRaises(ContractError) as caught:
            subject_mastery(SUBJECT, _tree(), "numbered_chapters", (), None, (), [1])
        self.assertEqual(caught.exception.path, "assumed_review_ids[0]")
        with self.assertRaises(ContractError) as caught:
            mastery_gap([], datetime(2026, 1, 1), None)
        self.assertEqual(caught.exception.path, "today")
        with self.assertRaises(ContractError) as caught:
            mastery_gap([], date(2026, 1, 1), object())
        self.assertEqual(caught.exception.path, "route")
        with self.assertRaises(ContractError) as caught:
            mastery_gap([{"subject_id": "alpha", "ability": 0.5}],
                        date(2026, 1, 1), None)
        self.assertEqual(caught.exception.path, "subjects[0].ability")

    def test_default_output_matches_fixed_pre_columns_baseline_byte_for_byte(self) -> None:
        baseline = _pre_columns_port()
        items = (
            _item(LEAF_A, interval=6, review_id="a-learned"),
            _item(LEAF_A, interval=30, state="scheduled", lapses=3, review_id="a-consolidated"),
            _item(CHAPTER_ONE, mode="fsrs", stability=30, lapses=2, review_id="chapter-one"),
            _item(LEAF_C, state="suspended", review_id="c-suspended"),
            _item(TRACKER, review_id="tracker-reference"),
            _item(f"{SUBJECT}.outside.item", state="retired", review_id="unknown-reference"),
        )
        for item in items:
            for passed in (False, True):
                for assumed in ((), {item.review_id}):
                    args = (item, passed, assumed)
                    self.assertEqual(
                        _serialized(item_level(*args)), _serialized(baseline.item_level(*args)),
                    )
        cases = (
            (items, None, (), ()),
            (items, {CHAPTER_ONE: 10}, {"chapter-one", "a-consolidated"}, {"a-consolidated"}),
            ((), None, (), ()),
        )
        for case in cases:
            args = (SUBJECT, _tree(), "numbered_chapters", *case)
            self.assertEqual(
                _serialized(subject_mastery(*args)), _serialized(baseline.subject_mastery(*args)),
            )

    def test_exam_gate_can_be_waived_but_assumed_items_stay_learned(self) -> None:
        stable = _item(LEAF_A, interval=30)
        assumed = _item(LEAF_B, mode="fsrs", stability=40)
        assumed_ids = {assumed.review_id}
        self.assertEqual(item_level(stable, False, consolidation_requires_exam=False),
                         "consolidated")
        self.assertEqual(
            item_level(assumed, False, assumed_ids, consolidation_requires_exam=False), "learned",
        )
        result = subject_mastery(
            SUBJECT, _tree(), "numbered_chapters", (stable, assumed), None, (), assumed_ids,
            consolidation_requires_exam=False,
        )
        self.assertEqual(result["leaves"][LEAF_A]["level"], "consolidated")
        self.assertEqual(result["leaves"][LEAF_B]["level"], "learned")

        with self.assertRaises(ContractError) as caught:
            item_level(stable, False, consolidation_requires_exam=0)
        self.assertEqual(caught.exception.path, "consolidation_requires_exam")
        with self.assertRaises(ContractError) as caught:
            subject_mastery(
                SUBJECT, _tree(), "numbered_chapters", (), None, (),
                consolidation_requires_exam=0,
            )
        self.assertEqual(caught.exception.path, "consolidation_requires_exam")


class SubjectColumnsTests(unittest.TestCase):
    def test_textbook_only_inherits_exercise_evidence_and_has_no_exam_source(self) -> None:
        chapter = _item(CHAPTER_ONE, interval=10)
        exam = _item(LEAF_C, interval=40)
        items = (chapter, _item(LEAF_A), exam)
        args = (SUBJECT, _tree(), "numbered_chapters", items, "textbook_only")
        exercise_ids = {chapter.review_id}
        result = subject_columns(
            *args, exercise_passed=exercise_ids, past_question_passed={exam.review_id},
        )
        self.assertEqual(result, subject_columns(
            *args, exercise_passed=exercise_ids, past_question_passed=(),
        ))
        self.assertEqual(set(result), {
            "subject_id", "question_source", "leaves", "counts", "weak_leaves",
            "unknown_refs", "tracker_refs", "excluded_refs",
        })
        self.assertEqual(result["subject_id"], SUBJECT)
        self.assertEqual(result["question_source"], "textbook_only")
        leaves = result["leaves"]
        self.assertEqual(list(leaves), [LEAF_A, LEAF_B, LEAF_C, LEAF_D])
        verified_leaves = (LEAF_A, LEAF_B)
        for leaf, row in leaves.items():
            expected = "verified" if leaf in verified_leaves else "unverified"
            self.assertEqual(row["textbook"], expected)
            self.assertEqual(row["exam"], "no_source")
        self.assertEqual(result["counts"]["textbook"], {
            "no_source": 0, "unverified": len(leaves) - len(verified_leaves),
            "verified": len(verified_leaves),
        })
        self.assertEqual(result["counts"]["exam"], {
            "no_source": len(leaves), "unverified": 0, "verified": 0,
        })

    def test_partial_recall_keeps_review_evidence_in_its_own_column(self) -> None:
        exercise = _item(LEAF_A)
        exam = _item(LEAF_C, state="scheduled")
        foreign = replace(_item(LEAF_D), subject_id="other-subject")
        result = subject_columns(
            SUBJECT, _tree(), "numbered_chapters", (exercise, exam, foreign), "partial_recall",
            exercise_passed={exercise.review_id, foreign.review_id, "missing-review"},
            past_question_passed={exam.review_id, foreign.review_id},
        )
        self.assertEqual(
            {leaf: (row["textbook"], row["exam"]) for leaf, row in result["leaves"].items()},
            {
                LEAF_A: ("verified", "unverified"), LEAF_B: ("unverified", "unverified"),
                LEAF_C: ("unverified", "verified"), LEAF_D: ("unverified", "unverified"),
            },
        )

    def test_quiz_answers_evidence_and_reference_order_without_schedule_changes(self) -> None:
        review_unknown = f"{SUBJECT}.outside.review"
        quiz_unknown = f"{SUBJECT}.outside.quiz"
        quiz_tracker = f"{SUBJECT}.other_goal.subject"
        items = (_item(review_unknown), _item(TRACKER))
        answers = (
            {"point_id": CHAPTER_ONE, "source": "adapted", "subject_id": "ignored"},
            {"point_id": LEAF_C, "source": "past_question"},
            {"point_id": quiz_unknown, "source": "adapted"},
            {"point_id": review_unknown, "source": "past_question"},
            {"point_id": quiz_unknown, "source": "past_question"},
            {"point_id": quiz_tracker, "source": "past_question"},
            {"point_id": TRACKER, "source": "adapted"},
        )
        result = subject_columns(
            SUBJECT, (*_tree(), _point(quiz_tracker, "subject")), "numbered_chapters",
            items, "partial_recall", exercise_passed=(), past_question_passed=(),
            quiz_correct=answers,
        )
        self.assertEqual(result["unknown_refs"], [review_unknown, quiz_unknown])
        self.assertEqual(result["tracker_refs"], [TRACKER, quiz_tracker])
        self.assertEqual(
            {leaf: (row["textbook"], row["exam"]) for leaf, row in result["leaves"].items()},
            {
                LEAF_A: ("verified", "unverified"), LEAF_B: ("verified", "unverified"),
                LEAF_C: ("unverified", "verified"), LEAF_D: ("unverified", "unverified"),
            },
        )
        self.assertEqual({row["schedule"] for row in result["leaves"].values()}, {"unlearned"})

    def test_schedule_uses_nearest_group_and_excludes_suspended_evidence(self) -> None:
        stable = _item(LEAF_C, interval=1, mode="fsrs", stability=40)
        suspended = _item(LEAF_D, interval=40, state="suspended", lapses=3)
        items = (
            _item(LEAF_A, interval=3, lapses=1),
            _item(LEAF_A, interval=40, lapses=3),
            _item(CHAPTER_ONE, interval=10, lapses=2),
            stable, suspended,
        )
        args = (SUBJECT, _tree(), "numbered_chapters", items, "partial_recall")
        result = subject_columns(
            *args, exercise_passed={suspended.review_id}, past_question_passed=(),
        )
        expected = {
            LEAF_A: ("learned", 3, True), LEAF_B: ("progressing", 2, True),
            LEAF_C: ("stable", 0, False), LEAF_D: ("unlearned", 0, False),
        }
        self.assertEqual(
            {leaf: (row["schedule"], row["lapses"], row["weak"])
             for leaf, row in result["leaves"].items()},
            expected,
        )
        self.assertEqual(result["weak_leaves"], [leaf for leaf, row in expected.items() if row[2]])
        self.assertEqual(result["excluded_refs"], [suspended.review_id])
        self.assertEqual(result["leaves"][LEAF_D]["textbook"], "unverified")
        self.assertEqual(tuple(result["counts"]["schedule"]), SCHEDULE_TIERS)
        self.assertEqual(result["counts"]["schedule"], {
            tier: sum(row[0] == tier for row in expected.values()) for tier in SCHEDULE_TIERS
        })
        for column in ("textbook", "exam"):
            self.assertEqual(tuple(result["counts"][column]), SOURCE_STATES)
        assumed = subject_columns(
            *args, exercise_passed=(), past_question_passed=(),
            assumed_review_ids={stable.review_id},
        )
        self.assertEqual(assumed["leaves"][LEAF_C]["schedule"], "learned")
        self.assertEqual(assumed["leaves"][LEAF_C]["textbook"], "unverified")
        self.assertEqual(assumed["leaves"][LEAF_C]["exam"], "unverified")

    def test_columns_reject_invalid_source_and_quiz_rows_with_paths(self) -> None:
        args = (SUBJECT, _tree(), "numbered_chapters", ())
        cases = (
            ("full_exam", (), "question_source"),
            ("partial_recall", (None,), "quiz_correct[0].point_id"),
            ("partial_recall", ({"source": "adapted"},), "quiz_correct[0].point_id"),
            ("partial_recall", ({"point_id": LEAF_A},), "quiz_correct[0].source"),
            ("partial_recall", ({"point_id": LEAF_A, "source": "exercise"},),
             "quiz_correct[0].source"),
        )
        for source, answers, path in cases:
            with self.subTest(source=source, answers=answers):
                with self.assertRaises(ContractError) as caught:
                    subject_columns(
                        *args, source, exercise_passed=(), past_question_passed=(),
                        quiz_correct=answers,
                    )
                self.assertEqual(caught.exception.path, path)


if __name__ == "__main__":
    unittest.main()
