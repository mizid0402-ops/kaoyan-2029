"""Contract tests for M10's replaceable review-progress algorithm port."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from ky.models import (
    KaoyanConfig,
    ContractError,
    SubjectBudget,
    VALID_SELF_RATINGS,
    validate_config,
    validate_review_item,
)
from ky.schedule.completion import (
    CompletionEvent,
    CompletionError,
    LadderSm2Algorithm,
    ReviewAlgorithm,
    ReviewCompletion,
    parse_completion_event,
    validate_review_completion,
)
from ky.schedule.fsrs_algorithm import FsrsAlgorithm
from ky.schedule.queue_advance import advance_review_queue, advance_with
from ky.schedule.review_clip import select_daily_reviews
from ky.storage.review_shards import ReviewShardStore
from tests._baseline_harness import fixed_source, load_isolated, output_tree

ALGORITHMS: list[ReviewAlgorithm] = [LadderSm2Algorithm(), LadderSm2Algorithm("lenient")]
COMPLETED_ON = date(2026, 9, 25)
# ``parse_completion_event`` prefixes error paths with its default ``source``.
REVIEW_PATH = "<completion_event>.reviews[0]"


def make_item(**schedule_overrides):
    schedule = {
        "mode": "fixed_bootstrap",
        "phase": 0,
        "interval_days": 1,
        "ease_factor": 2.5,
        "repetitions": 0,
        "lapses": 0,
    }
    schedule.update(schedule_overrides)
    return validate_review_item({
        "review_id": "rv1",
        "revision": 1,
        "subject_id": "math1",
        "knowledge_point_id": "math1.demo.rv1",
        "title": "demo",
        "granularity": "concept",
        "state": "queued",
        "estimated_minutes": 10,
        "introduced_on": "2026-09-01",
        "due_date": "2026-09-25",
        "schedule": schedule,
        "defer_count": 0,
        "last_quality": None,
    })


class ReviewProgressPortContractTest(unittest.TestCase):
    def test_advance_with_and_queue_match_fixed_baseline(self) -> None:
        source = fixed_source(
            Path(__file__).resolve().parents[2], "ab5b2da", "ky/schedule/queue_advance.py",
            lambda raw: b"advanced_item = active_algorithm.advance(original, completion)" in raw
            and b"def advance_with(" not in raw,
        )
        old = load_isolated(source, "queue_advance")
        self.addCleanup(sys.modules.pop, old.__name__, None)
        item = make_item()
        day = item.due_date
        original = replace(item, last_reviewed_on=day + timedelta(days=1))
        later = replace(item, review_id=f"{item.review_id}-later")
        event = CompletionEvent(day, (
            ReviewCompletion(original.review_id, day, "past_question", "correct"),
            ReviewCompletion(later.review_id, day, "assumed", "partial"),
        ))
        for algorithm in (LadderSm2Algorithm(), FsrsAlgorithm()):
            with self.subTest(algorithm=type(algorithm).__name__), TemporaryDirectory() as temp:
                old_queue = ReviewShardStore(Path(temp) / "before")
                new_queue = ReviewShardStore(Path(temp) / "after")
                for queue in (old_queue, new_queue):
                    queue.write((original, later))
                before_report = old.advance_review_queue(old_queue, event, algorithm=algorithm)
                after_report = advance_review_queue(new_queue, event, algorithm=algorithm)
                self.assertEqual(before_report.advanced_review_ids,
                                 after_report.advanced_review_ids)
                self.assertEqual(before_report.late_review_ids, after_report.late_review_ids)
                self.assertEqual(old_queue.load(), new_queue.load())
                self.assertEqual(old_queue.calculated_completion_ids(),
                                 new_queue.calculated_completion_ids())
                self.assertEqual(output_tree(old_queue.root), output_tree(new_queue.root))
                expected = {after.review_id: after for after in new_queue.load()}
                for initial, completion in zip((original, later), event.reviews):
                    self.assertEqual(advance_with(algorithm, initial, completion),
                                     expected[initial.review_id])

    def test_unchecked_self_ratings_follow_both_policies_without_lengthening(self) -> None:
        item = make_item(interval_days=7)
        strict = LadderSm2Algorithm()
        strict_baseline = strict.advance(item, ReviewCompletion("rv1", COMPLETED_ON, "none"))
        for mode in ("strict", "lenient"):
            algorithm = LadderSm2Algorithm(mode)
            results = [algorithm.advance(item, ReviewCompletion(
                "rv1", COMPLETED_ON, "none", self_rating=rating,
            )) for rating in VALID_SELF_RATINGS]
            for rating, result in zip(VALID_SELF_RATINGS, results):
                with self.subTest(mode=mode, rating=rating):
                    self.assertLessEqual(result.due_date, strict_baseline.due_date)
                    self.assertLessEqual(result.schedule.interval_days,
                                         strict_baseline.schedule.interval_days)
                    self.assertEqual(result.last_self_rating, rating)
            if mode == "strict":
                self.assertEqual({(r.due_date, r.schedule) for r in results},
                                 {(strict_baseline.due_date, strict_baseline.schedule)})
            else:
                by_rating = dict(zip(VALID_SELF_RATINGS, results))
                self.assertEqual(by_rating["unknown"].schedule.phase, item.schedule.phase)
                self.assertEqual(by_rating["unknown"].schedule.ease_factor,
                                 item.schedule.ease_factor)
                self.assertEqual(by_rating["unknown"].schedule.repetitions,
                                 item.schedule.repetitions)
                self.assertEqual(by_rating["unknown"].schedule.lapses, item.schedule.lapses)
                self.assertEqual(by_rating["unknown"].schedule.interval_days, 1)
                self.assertEqual(by_rating["vague"].schedule.phase, item.schedule.phase)
                self.assertEqual(by_rating["vague"].schedule.ease_factor,
                                 item.schedule.ease_factor)
                self.assertEqual(by_rating["vague"].schedule.repetitions,
                                 item.schedule.repetitions)
                self.assertEqual(by_rating["vague"].schedule.lapses, item.schedule.lapses)
                self.assertEqual(by_rating["vague"].schedule.interval_days,
                                 max(1, item.schedule.interval_days // 2))
                for rating in ("basic", "fluent"):
                    self.assertEqual(by_rating[rating].schedule, strict_baseline.schedule)
                    self.assertEqual(by_rating[rating].due_date, strict_baseline.due_date)

    def test_review_policy_defaults_to_strict_and_rejects_unknown_values(self) -> None:
        mapping = {
            "schema_version": 1, "project_id": "demo", "default_daily_minutes": 10,
            "review_reserve_ratio": 0.2, "hard_max_ratio": 0.5,
            "subjects": [{"subject_id": "math1", "display_name": "Math", "weight": 1,
                          "active": True}],
        }
        self.assertEqual(validate_config(mapping).review_policy.self_rating_mode, "strict")
        mapping["review_policy"] = {"self_rating_mode": "unsupported"}
        with self.assertRaises(ContractError):
            validate_config(mapping)

    def test_algorithm_owns_exact_quality_mapping_and_sm2_ceiling(self) -> None:
        for algorithm in ALGORITHMS:
            with self.subTest(algorithm=type(algorithm).__name__):
                expected = {"correct": 4, "partial": 3, "incorrect": 1}
                for outcome, quality in expected.items():
                    completion = ReviewCompletion(
                        "rv1", COMPLETED_ON, "past_question", outcome
                    )
                    self.assertEqual(algorithm.progress_quality(completion), quality)

                boundary_item = make_item(
                    mode="sm2_lite", phase=5, interval_days=180, ease_factor=3.0,
                    repetitions=5, lapses=0,
                )
                boundary_result = algorithm.advance(boundary_item, ReviewCompletion(
                    "rv1", COMPLETED_ON, "past_question", "correct"
                ))
                self.assertEqual(boundary_result.schedule.interval_days, 180)
                self.assertEqual(boundary_result.schedule.ease_factor, 3.0)

    def test_recorded_self_rating_changes_the_clip_tiebreak(self) -> None:
        for algorithm in ALGORITHMS:
            with self.subTest(algorithm=type(algorithm).__name__):
                initial = replace(make_item(), review_id="rv_a", last_self_rating="unknown")
                updated = algorithm.advance(initial, ReviewCompletion(
                    "rv_a", COMPLETED_ON, "none", self_rating="fluent"
                ))
                other = replace(
                    initial,
                    review_id="rv_z",
                    due_date=updated.due_date,
                    last_self_rating="unknown",
                )
                subject = SubjectBudget(
                    subject_id="math1", display_name="Math", weight=1.0,
                    active=True, min_daily_minutes=0,
                )
                config = KaoyanConfig(
                    schema_version=1,
                    project_id="review-progress-contract",
                    default_daily_minutes=10,
                    review_reserve_ratio=1.0,
                    hard_max_ratio=1.0,
                    subjects=(subject,),
                )
                result = select_daily_reviews(
                    config, [updated, other], updated.due_date + timedelta(days=1)
                )
                self.assertEqual(updated.last_self_rating, "fluent")
                self.assertEqual(result.selected_ids, ("rv_z",))

    def test_anchored_outcomes_follow_fixed_mapping(self) -> None:
        for algorithm in ALGORITHMS:
            with self.subTest(algorithm=type(algorithm).__name__):
                item = make_item()
                for outcome in ("correct", "partial"):
                    result = algorithm.advance(item, ReviewCompletion(
                        item.review_id, COMPLETED_ON, "past_question", outcome
                    ))
                    self.assertGreater(result.schedule.phase, item.schedule.phase)
                    self.assertEqual(result.schedule.lapses, item.schedule.lapses)
                    self.assertGreater(result.due_date, COMPLETED_ON)
                incorrect = algorithm.advance(item, ReviewCompletion(
                    item.review_id, COMPLETED_ON, "exercise", "incorrect"
                ))
                self.assertEqual(incorrect.schedule.interval_days, 1)
                self.assertEqual(incorrect.schedule.lapses, item.schedule.lapses + 1)
                self.assertEqual(incorrect.schedule.phase, item.schedule.phase)
                self.assertGreater(incorrect.due_date, COMPLETED_ON)

    def test_v1_self_assessment_advances_as_unchecked(self) -> None:
        event = parse_completion_event({
            "schema_version": 1,
            "day": COMPLETED_ON.isoformat(),
            "reviews": [{
                "review_id": "rv1",
                "completed_on": COMPLETED_ON.isoformat(),
                "quality": 5,
            }],
        })
        for algorithm in ALGORITHMS:
            with self.subTest(algorithm=type(algorithm).__name__):
                item = make_item(interval_days=7)
                result = algorithm.advance(item, event.reviews[0])
                self.assertEqual(result.schedule, item.schedule)
                self.assertEqual(result.due_date,
                                 COMPLETED_ON + timedelta(days=item.schedule.interval_days))
                self.assertEqual(result.last_quality, None)
                self.assertGreater(result.due_date, COMPLETED_ON)


class AssumedCompletionContractTest(unittest.TestCase):
    """M13 ``check: assumed`` -- the V3 default completion (round-321 design doc §2.3)."""

    def _event(self, **review_overrides):
        day = COMPLETED_ON.isoformat()
        record = {"review_id": "rv1", "completed_on": day}
        record.update(review_overrides)
        return parse_completion_event({
            "schema_version": 2,
            "day": day,
            "reviews": [record],
        })

    def test_assumed_completion_parses_round_trip(self) -> None:
        expected = {"correct": 4, "partial": 3, "incorrect": 1}
        for outcome, quality in expected.items():
            with self.subTest(outcome=outcome):
                review = self._event(
                    check="assumed", outcome=outcome, question_ref="demo-2023-1",
                    self_rating="basic", completion_id="assumed-1",
                ).reviews[0]
                self.assertEqual(review.check, "assumed")
                self.assertEqual(review.outcome, outcome)
                self.assertEqual(review.question_ref, "demo-2023-1")
                self.assertEqual(review.self_rating, "basic")
                self.assertEqual(review.completion_id, "assumed-1")
                self.assertEqual(LadderSm2Algorithm().progress_quality(review), quality)

    def test_assumed_requires_an_outcome(self) -> None:
        for record in ({"check": "assumed"}, {"check": "assumed", "outcome": None}):
            with self.subTest(record=record):
                with self.assertRaises(CompletionError) as caught:
                    self._event(**record)
                self.assertEqual(caught.exception.path, f"{REVIEW_PATH}.outcome")
        with self.assertRaises(CompletionError) as caught:
            validate_review_completion(
                make_item(), ReviewCompletion("rv1", COMPLETED_ON, "assumed")
            )
        self.assertEqual(caught.exception.path, "outcome")

    def test_unknown_check_is_still_rejected(self) -> None:
        with self.assertRaises(CompletionError) as caught:
            self._event(check="guessed", outcome="correct")
        self.assertEqual(caught.exception.path, f"{REVIEW_PATH}.check")
        with self.assertRaises(CompletionError):
            LadderSm2Algorithm().progress_quality(
                ReviewCompletion("rv1", COMPLETED_ON, "guessed", "correct")
            )

    def test_assumed_quality_matches_anchored_checks(self) -> None:
        expected = {"correct": 4, "partial": 3, "incorrect": 1}
        for algorithm in (LadderSm2Algorithm(), FsrsAlgorithm()):
            for outcome, quality in expected.items():
                with self.subTest(algorithm=type(algorithm).__name__, outcome=outcome):
                    anchored = algorithm.progress_quality(
                        ReviewCompletion("rv1", COMPLETED_ON, "past_question", outcome)
                    )
                    assumed = algorithm.progress_quality(
                        ReviewCompletion("rv1", COMPLETED_ON, "assumed", outcome)
                    )
                    self.assertEqual(assumed, anchored)
                    self.assertEqual(assumed, quality)

    def _assert_assumed_advance_matches_anchored(
        self, algorithm: ReviewAlgorithm
    ) -> None:
        for outcome in ("correct", "partial", "incorrect"):
            with self.subTest(algorithm=type(algorithm).__name__, outcome=outcome):
                item = make_item()
                anchored = algorithm.advance(
                    item, ReviewCompletion("rv1", COMPLETED_ON, "past_question", outcome)
                )
                assumed = algorithm.advance(
                    item, ReviewCompletion("rv1", COMPLETED_ON, "assumed", outcome)
                )
                self.assertEqual(assumed, anchored)

    def test_ladder_assumed_advances_like_anchored_check(self) -> None:
        self._assert_assumed_advance_matches_anchored(LadderSm2Algorithm())

    def test_fsrs_assumed_advances_like_anchored_check(self) -> None:
        self._assert_assumed_advance_matches_anchored(FsrsAlgorithm())

    def test_check_none_behaviour_is_unchanged(self) -> None:
        review = self._event(check="none").reviews[0]
        self.assertEqual(review.check, "none")
        self.assertIsNone(review.outcome)
        for algorithm in (LadderSm2Algorithm(), FsrsAlgorithm()):
            with self.subTest(algorithm=type(algorithm).__name__):
                item = make_item(interval_days=7)
                result = algorithm.advance(item, review)
                self.assertEqual(result.schedule, item.schedule)
                self.assertEqual(result.due_date, COMPLETED_ON + timedelta(days=7))
                self.assertIsNone(result.last_quality)
                self.assertEqual(result.last_reviewed_on, COMPLETED_ON)
        with self.assertRaises(CompletionError) as caught:
            self._event(check="none", outcome="correct")
        self.assertEqual(caught.exception.path, f"{REVIEW_PATH}.outcome")


if __name__ == "__main__":
    unittest.main()
