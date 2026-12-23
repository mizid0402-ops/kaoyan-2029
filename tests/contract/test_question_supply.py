"""M50 review rounds, level mapping and question gaps; see ``contracts/question_supply.md``.

Fixtures build completion events, resets, review items and stored questions by hand; no
counts of repository data appear here.
"""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import date, timedelta

from ky.freeze import ResumeReset
from ky.models import ContractError, ReviewItem, ReviewSchedule
from ky.question_supply import (
    LEVELS, LevelGap, item_round, missing_level_gaps, review_round, target_difficulty,
)
from ky.schedule.completion import CompletionEvent, ReviewCompletion

START = date(2026, 10, 1)
RID = "review-a"


def _day(offset: int) -> date:
    return START + timedelta(days=offset)


def _done(offset: int, check: str = "exercise", outcome: str | None = "correct",
          review_id: str = RID) -> CompletionEvent:
    """One completion event with a single review completion on day ``offset``."""
    day = _day(offset)
    return CompletionEvent(day, (ReviewCompletion(
        review_id, day, check=check, outcome=None if check == "none" else outcome,
    ),))


def _item(repetitions: int, review_id: str = RID) -> ReviewItem:
    return ReviewItem(
        review_id, 1, "math1", "math1.demo.item", "条目", "concept", "queued", 5,
        START, START, None, ReviewSchedule("fixed_bootstrap", 1, 4, 2.5, repetitions, 0),
        0, None,
    )


class ReviewRoundTests(unittest.TestCase):
    def test_no_history_is_round_one_and_each_checked_completion_adds_one(self) -> None:
        self.assertEqual(review_round(RID, [], []), 1)
        events = []
        for expected, offset in enumerate(range(3), start=2):
            events.append(_done(offset))
            self.assertEqual(review_round(RID, events, []), expected)

    def test_partial_counts_as_a_round(self) -> None:
        self.assertEqual(review_round(RID, [_done(0, outcome="partial")], []), 2)

    def test_only_assumed_correct_or_partial_makes_round_two(self) -> None:
        for outcome in ("correct", "partial"):
            with self.subTest(outcome=outcome):
                events = [_done(0, check="assumed", outcome=outcome)]
                self.assertEqual(review_round(RID, events, []), 2)
        self.assertEqual(
            review_round(RID, [_done(0, check="assumed", outcome="incorrect")], []), 1)

    def test_unchecked_completion_does_not_count(self) -> None:
        self.assertEqual(review_round(RID, [_done(0, check="none")], []), 1)

    def test_other_review_ids_are_ignored(self) -> None:
        events = [_done(0, review_id="other"), _done(1, review_id="other")]
        self.assertEqual(review_round(RID, events, [ResumeReset(_day(2), "other")]), 1)

    def test_several_completions_on_one_day_count_once(self) -> None:
        day = _day(0)
        event = CompletionEvent(day, tuple(
            ReviewCompletion(RID, day, check="exercise", outcome="correct",
                             completion_id=f"{day.isoformat()}#{index}")
            for index in range(3)
        ))
        self.assertEqual(review_round(RID, [event], []), 2)

    def test_incorrect_answer_resets_to_round_one_and_counting_resumes(self) -> None:
        events = [_done(0), _done(1), _done(2, outcome="incorrect")]
        self.assertEqual(review_round(RID, events, []), 1)
        events.append(_done(3))
        self.assertEqual(review_round(RID, events, []), 2)

    def test_assumed_completions(self) -> None:
        history = [_done(0), _done(1)]
        cases = (
            ("correct", 4),     # 用户 2026-11-13: an assumed completion is a round
            ("partial", 4),     # same
            ("incorrect", 1),   # a user note named it as not mastered: reset
        )
        for outcome, expected in cases:
            with self.subTest(outcome=outcome):
                events = [*history, _done(2, check="assumed", outcome=outcome)]
                self.assertEqual(review_round(RID, events, []), expected)

    def test_a_day_with_both_a_wrong_and_a_right_answer_only_resets(self) -> None:
        day = _day(2)
        mixed = CompletionEvent(day, (
            ReviewCompletion(RID, day, check="exercise", outcome="incorrect",
                             completion_id=f"{day.isoformat()}#0"),
            ReviewCompletion(RID, day, check="exercise", outcome="correct",
                             completion_id=f"{day.isoformat()}#1"),
        ))
        self.assertEqual(review_round(RID, [_done(0), _done(1), mixed], []), 1)
        reordered = CompletionEvent(day, tuple(reversed(mixed.reviews)))
        self.assertEqual(review_round(RID, [_done(0), _done(1), reordered], []), 1)

    def test_resume_reset_clears_the_count_and_a_same_day_completion_does_not_add(self) -> None:
        events = [_done(0), _done(1)]
        self.assertEqual(review_round(RID, events, [ResumeReset(_day(2), RID)]), 1)
        # Reset first, then the day's completions are not counted as a new round.
        events.append(_done(2))
        self.assertEqual(review_round(RID, events, [ResumeReset(_day(2), RID)]), 1)
        events.append(_done(3))
        self.assertEqual(review_round(RID, events, [ResumeReset(_day(2), RID)]), 2)

    def test_events_and_resets_may_come_in_any_order(self) -> None:
        events = [_done(3), _done(0), _done(1)]
        resets = [ResumeReset(_day(2), RID)]
        self.assertEqual(review_round(RID, events, resets), 2)
        self.assertEqual(review_round(RID, iter(events), iter(resets)), 2)

    def test_item_round_repetitions_zero_is_round_one_even_if_history_says_more(self) -> None:
        events = [_done(0), _done(1)]
        self.assertEqual(review_round(RID, events, []), 3)
        self.assertEqual(item_round(_item(0), events, []), 1)
        self.assertEqual(item_round(_item(2), events, []), 3)
        self.assertEqual(item_round(_item(2), events, [ResumeReset(_day(5), RID)]), 1)

    def test_invalid_arguments_are_contract_errors_with_the_parameter_path(self) -> None:
        good = [_done(0)]
        cases = (
            (lambda: review_round("", good, []), "review_id"),
            (lambda: review_round(None, good, []), "review_id"),
            (lambda: review_round(RID, 5, []), "completions"),
            (lambda: review_round(RID, "abc", []), "completions"),
            (lambda: review_round(RID, ["x"], []), "completions[0]"),
            (lambda: review_round(RID, good, None), "resets"),
            (lambda: review_round(RID, good, [object()]), "resets[0]"),
            (lambda: item_round("not-an-item", good, []), "item"),
            (lambda: item_round(_item(0), good, ["x"]), "resets[0]"),
            (lambda: item_round(_item(0), 5, []), "completions"),
        )
        for call, path in cases:
            with self.subTest(path=path), self.assertRaises(ContractError) as caught:
                call()
            self.assertEqual(caught.exception.path, path)


class TargetDifficultyTests(unittest.TestCase):
    def test_rounds_one_to_three_map_to_the_levels_and_later_rounds_have_none(self) -> None:
        self.assertEqual(tuple(target_difficulty(number) for number in range(1, len(LEVELS) + 1)),
                         LEVELS)
        for number in (len(LEVELS) + 1, len(LEVELS) + 10):
            self.assertIsNone(target_difficulty(number))

    def test_levels_are_shallow_to_deep_m31_difficulties(self) -> None:
        self.assertEqual(LEVELS, ("basic", "intermediate", "advanced"))

    def test_non_positive_or_non_integer_rounds_are_contract_errors(self) -> None:
        for bad in (0, -1, 1.0, True, "1", None):
            with self.subTest(bad=bad), self.assertRaises(ContractError) as caught:
                target_difficulty(bad)
            self.assertEqual(caught.exception.path, "round_number")


def _gap_item(point: str, review_id: str, due_offset: int = 0, state: str = "queued",
              granularity: str = "concept") -> ReviewItem:
    base = _item(1, review_id)
    return replace(base, knowledge_point_id=point, state=state, granularity=granularity,
                   due_date=_day(due_offset))


def _stored(point: str, level: str, number: int = 1, **extra) -> dict:
    return {"id": f"qb-{point}-{number:02d}", "knowledge_point_id": point,
            "difficulty": level, **extra}


def _all_levels(point: str, **extra) -> list[dict]:
    return [_stored(point, level, number, **extra) for number, level in enumerate(LEVELS, 1)]


def _report(items, questions, completions=(), resets=()):
    return missing_level_gaps(items, questions, completions=completions, resets=resets)


def _gaps(items, questions, completions=(), resets=()):
    return _report(items, questions, completions, resets).gaps


def _gave(offset: int, review_id: str, point: str, number: int,
          check: str = "none") -> CompletionEvent:
    """The review item was given adapted question ``number`` of ``point`` on day ``offset``."""
    day = _day(offset)
    return CompletionEvent(day, (ReviewCompletion(
        review_id, day, check=check, outcome=None if check == "none" else "correct",
        question_ref=f"qb:qb-{point}-{number:02d}",
    ),))


def _basic_bank(point: str, count: int) -> list[dict]:
    """``count`` basic questions plus one of each other level (sequence follows the list)."""
    rows = [_stored(point, LEVELS[0], number) for number in range(1, count + 1)]
    rows += [_stored(point, level, count + offset)
             for offset, level in enumerate(LEVELS[1:], 1)]
    return rows


class MissingLevelGapsTests(unittest.TestCase):
    """M50-A2: knowledge points that still lack L1 / L2 / L3 (question_supply.md §4a)."""

    POINT = "demo.point.one"

    def test_a_point_with_all_three_levels_is_not_a_gap(self) -> None:
        self.assertEqual(
            _gaps([_gap_item(self.POINT, "r1")], _all_levels(self.POINT)), ())

    def test_missing_one_two_or_all_levels_are_listed_shallow_to_deep(self) -> None:
        item = _gap_item(self.POINT, "r1", due_offset=3)
        every = _all_levels(self.POINT)
        for keep, expected in (
            ((0, 1), (LEVELS[2],)),
            ((1,), (LEVELS[0], LEVELS[2])),
            ((), LEVELS),
        ):
            with self.subTest(kept=keep):
                bank = [every[index] for index in keep]
                gap, = _gaps([item], bank)
                self.assertEqual(gap, LevelGap(self.POINT, "r1", _day(3), expected))

    def test_retired_questions_do_not_count(self) -> None:
        bank = _all_levels(self.POINT)
        bank[1] = {**bank[1], "retired": True}
        gap, = _gaps([_gap_item(self.POINT, "r1")], bank)
        self.assertEqual(gap.levels, (LEVELS[1],))

    def test_only_the_points_own_questions_count_not_an_ancestors(self) -> None:
        parent = "demo.point"
        gap, = _gaps([_gap_item(self.POINT, "r1")], _all_levels(parent))
        self.assertEqual(gap.levels, LEVELS)
        other = _all_levels("demo.point.two")
        self.assertEqual(_gaps([_gap_item(self.POINT, "r1")], other)[0].levels,
                         LEVELS)

    def test_vocabulary_batches_and_inactive_states_are_skipped(self) -> None:
        items = [
            _gap_item("demo.vocab", "v1", granularity="vocabulary_batch"),
            _gap_item("demo.suspended", "s1", state="suspended"),
            _gap_item("demo.retired", "x1", state="retired"),
            _gap_item("demo.scheduled", "c1", state="scheduled"),
            _gap_item("demo.queued", "q1", state="queued"),
        ]
        self.assertEqual({gap.knowledge_point_id for gap in _gaps(items, [])},
                         {"demo.scheduled", "demo.queued"})

    def test_several_items_of_one_point_keep_the_earliest_due_then_review_id(self) -> None:
        items = [_gap_item(self.POINT, "r-b", 5), _gap_item(self.POINT, "r-z", 2),
                 _gap_item(self.POINT, "r-a", 2)]
        gap, = _gaps(items, [])
        self.assertEqual((gap.review_id, gap.due_date), ("r-a", _day(2)))

    def test_a_skipped_item_does_not_hide_a_later_one_of_the_same_point(self) -> None:
        items = [_gap_item(self.POINT, "early", 1, state="suspended"),
                 _gap_item(self.POINT, "late", 4)]
        self.assertEqual(_gaps(items, [])[0].review_id, "late")

    def test_gaps_are_ordered_by_due_date_then_review_id(self) -> None:
        items = [_gap_item("demo.c", "r3", 2), _gap_item("demo.a", "r2", 2),
                 _gap_item("demo.b", "r9", 1)]
        self.assertEqual([gap.review_id for gap in _gaps(items, [])],
                         ["r9", "r2", "r3"])

    def test_iterables_are_read_once(self) -> None:
        gaps = _gaps(iter([_gap_item(self.POINT, "r1")]), iter([]))
        self.assertEqual(len(gaps), 1)

    def test_invalid_arguments_are_contract_errors_before_any_work(self) -> None:
        good_item = _gap_item(self.POINT, "r1")
        no_id = {"knowledge_point_id": self.POINT, "difficulty": LEVELS[0]}
        cases = (
            (lambda: _gaps(5, []), "items"),
            (lambda: _gaps("abc", []), "items"),
            (lambda: _gaps([good_item, "x"], []), "items[1]"),
            (lambda: _gaps([good_item], None), "questions"),
            (lambda: _gaps([good_item], {"a": 1}), "questions"),
            (lambda: _gaps([good_item], ["x"]), "questions[0]"),
            (lambda: _gaps([good_item], [{"difficulty": "basic"}]), "questions[0]"),
            (lambda: _gaps([good_item], [_stored(self.POINT, "hard")]), "questions[0]"),
            (lambda: _gaps([good_item], [no_id]), "questions[0]"),
            (lambda: _gaps([good_item], [], completions=5), "completions"),
            (lambda: _gaps([good_item], [], completions=["x"]), "completions[0]"),
            (lambda: _gaps([good_item], [], resets=None), "resets"),
            (lambda: _gaps([good_item], [], resets=[object()]), "resets[0]"),
            # Checked before any counting, even when no item needs the history.
            (lambda: _gaps([], [], resets=["x"]), "resets[0]"),
        )
        for call, path in cases:
            with self.subTest(path=path), self.assertRaises(ContractError) as caught:
                call()
            self.assertEqual(caught.exception.path, path)


class UsedQuestionGapTests(unittest.TestCase):
    """M50 细则 §2: a gap also means "everything the item may be given was used" (用户 2026-11-13)."""

    POINT = "demo.point.one"

    def test_the_only_target_level_question_used_by_the_item_is_a_gap(self) -> None:
        bank = _all_levels(self.POINT)
        gap, = _gaps([_gap_item(self.POINT, "r1")], bank,
                     [_gave(0, "r1", self.POINT, 1)])
        self.assertEqual(gap, LevelGap(self.POINT, "r1", _day(0), (LEVELS[0],)))

    def test_a_question_used_by_another_item_is_not_a_gap(self) -> None:
        bank = _all_levels(self.POINT)
        self.assertEqual(
            _gaps([_gap_item(self.POINT, "r1")], bank, [_gave(0, "r2", self.POINT, 1)]), ())

    def test_used_counts_whatever_the_outcome_or_check(self) -> None:
        bank = _all_levels(self.POINT)
        done = [_gave(0, "r1", self.POINT, 1)]
        self.assertEqual(len(_gaps([_gap_item(self.POINT, "r1")], bank, done)), 1)

    def test_round_two_asks_for_intermediate_when_it_is_used_up(self) -> None:
        bank = _all_levels(self.POINT)
        history = [_gave(0, "r1", self.POINT, 2, check="exercise")]  # one effective round
        gap, = _gaps([_gap_item(self.POINT, "r1")], bank, history)
        self.assertEqual(gap.levels, (LEVELS[1],))

    def test_an_assumed_completion_moves_the_item_to_the_next_level(self) -> None:
        bank = _all_levels(self.POINT)
        history = [_gave(0, "r1", self.POINT, 1, check="assumed")]
        # Round 2 now: basic was used but is no longer the target, intermediate is unused.
        self.assertEqual(_gaps([_gap_item(self.POINT, "r1")], bank, history), ())

    def test_round_four_needs_a_question_not_yet_used_at_any_level(self) -> None:
        bank = _all_levels(self.POINT)
        history = [_done(offset, review_id="r1") for offset in range(3)]
        item = _gap_item(self.POINT, "r1")
        self.assertEqual(_gaps([item], bank, history), (), "unused questions remain")
        history += [_gave(10 + number, "r1", self.POINT, number) for number in (1, 2, 3)]
        gap, = _gaps([item], bank, history)
        self.assertEqual(gap.levels, (LEVELS[2],))

    def test_a_reset_starts_the_item_again_at_round_one(self) -> None:
        bank = _all_levels(self.POINT)
        history = [_done(0, review_id="r1")]
        reset = [ResumeReset(_day(1), "r1")]
        # Round 1 after the reset: basic is the target and it is still unused.
        self.assertEqual(_gaps([_gap_item(self.POINT, "r1")], bank, history, reset), ())

    def test_two_items_of_one_point_merge_levels_and_keep_the_earliest_lacking_item(self) -> None:
        bank = _all_levels(self.POINT)
        early = _gap_item(self.POINT, "r-early", 1)
        later = _gap_item(self.POINT, "r-later", 2)
        history = [_gave(0, "r-later", self.POINT, 1),   # later: round 1, basic used up
                   _done(0, review_id="r-early"), _gave(0, "r-early", self.POINT, 2)]
        gap, = _gaps([early, later], bank, history)
        self.assertEqual(gap.levels, (LEVELS[0], LEVELS[1]))
        self.assertEqual((gap.review_id, gap.due_date), ("r-early", _day(1)))

    def test_the_item_that_lacks_nothing_does_not_name_the_gap(self) -> None:
        bank = _all_levels(self.POINT)
        fine = _gap_item(self.POINT, "r-fine", 1)
        lacking = _gap_item(self.POINT, "r-lacking", 5)
        gap, = _gaps([fine, lacking], bank, [_gave(0, "r-lacking", self.POINT, 1)])
        self.assertEqual(gap.review_id, "r-lacking")


class RetireFirstTests(unittest.TestCase):
    """M50 细则 §2.5 / §5a 1: a full level frees its oldest question the item has used."""

    POINT = "demo.point.one"

    def _full_basic(self):
        return _basic_bank(self.POINT, 3)

    def test_a_full_level_used_up_names_the_oldest_used_question_to_retire(self) -> None:
        history = [_gave(5, "r1", self.POINT, 1), _gave(2, "r1", self.POINT, 2),
                   _gave(3, "r1", self.POINT, 3)]
        gap, = _gaps([_gap_item(self.POINT, "r1")], self._full_basic(), history)
        self.assertEqual(gap.levels, (LEVELS[0],))
        self.assertEqual(gap.retire_first, (f"qb-{self.POINT}-02",))

    def test_same_day_ties_retire_the_lower_sequence_first(self) -> None:
        history = [_gave(2, "r1", self.POINT, number) for number in (3, 1, 2)]
        gap, = _gaps([_gap_item(self.POINT, "r1")], self._full_basic(), history)
        self.assertEqual(gap.retire_first, (f"qb-{self.POINT}-01",))

    def test_a_level_with_room_retires_nothing(self) -> None:
        bank = _basic_bank(self.POINT, 2)
        history = [_gave(0, "r1", self.POINT, 1), _gave(0, "r1", self.POINT, 2)]
        gap, = _gaps([_gap_item(self.POINT, "r1")], bank, history)
        self.assertEqual(gap.retire_first, ())

    def test_the_latest_use_among_the_wanting_items_orders_the_retirement(self) -> None:
        # Question 1 was used long ago by r-a but recently by r-b, so question 2 is older.
        history = [_gave(1, "r-a", self.POINT, number) for number in (1, 2, 3)]
        history += [_gave(9, "r-b", self.POINT, 1), _gave(2, "r-b", self.POINT, 2),
                    _gave(2, "r-b", self.POINT, 3)]
        items = [_gap_item(self.POINT, "r-a"), _gap_item(self.POINT, "r-b", 1)]
        gap, = _gaps(items, self._full_basic(), history)
        self.assertEqual(gap.retire_first, (f"qb-{self.POINT}-02",))

    def test_a_question_another_item_has_not_used_is_never_retired(self) -> None:
        # r-a used up basic; r-b (same point, not lacking) has not seen question 3 yet.
        history = [_gave(1, "r-a", self.POINT, number) for number in (1, 2, 3)]
        history += [_gave(5, "r-b", self.POINT, number) for number in (1, 2)]
        items = [_gap_item(self.POINT, "r-a"), _gap_item(self.POINT, "r-b", 1)]
        gap, = _gaps(items, self._full_basic(), history)
        self.assertEqual(gap.retire_first, (f"qb-{self.POINT}-01",))
        # Only question 3 is unseen by r-b and it is also the newest for r-a: still not picked
        # even when it would be the oldest of r-a's.
        history = [_gave(1, "r-a", self.POINT, 3), _gave(2, "r-a", self.POINT, 1),
                   _gave(3, "r-a", self.POINT, 2),
                   _gave(1, "r-b", self.POINT, 1), _gave(1, "r-b", self.POINT, 2)]
        gap, = _gaps(items, self._full_basic(), history)
        self.assertNotIn(f"qb-{self.POINT}-03", gap.retire_first)

    def test_nothing_both_items_used_means_blocked(self) -> None:
        history = [_gave(1, "r-a", self.POINT, number) for number in (1, 2, 3)]
        items = [_gap_item(self.POINT, "r-a"), _gap_item(self.POINT, "r-b", 1)]
        report = _report(items, self._full_basic(), history)
        self.assertEqual(report.gaps, ())
        self.assertEqual(report.blocked, ((self.POINT, LEVELS[0]),))

    def test_retired_questions_do_not_fill_the_level(self) -> None:
        bank = self._full_basic()
        bank[0] = {**bank[0], "retired": True}
        history = [_gave(0, "r1", self.POINT, number) for number in (1, 2, 3)]
        gap, = _gaps([_gap_item(self.POINT, "r1")], bank, history)
        self.assertEqual(gap.retire_first, ())

    def test_an_overfull_bank_that_cannot_be_freed_is_blocked_not_a_gap(self) -> None:
        # Older banks may hold more than the current limits: nothing of the missing levels'
        # own can be retired, so the point is blocked rather than reported.
        bank = [_stored(self.POINT, LEVELS[0], number) for number in range(1, 10)]
        report = _report([_gap_item(self.POINT, "r1")], bank)
        self.assertEqual(report.gaps, ())
        self.assertEqual(report.blocked, ((self.POINT, LEVELS[1]), (self.POINT, LEVELS[2])))


if __name__ == "__main__":
    unittest.main()
