"""M50 review rounds (``contracts/question_supply.md`` §1; rule: M50 细则 §2.1).

A round is derived from history, not stored: it does not follow ``schedule.repetitions``,
because FSRS adds one repetition even after a wrong answer. The count restarts after a wrong
answer, an ``assumed incorrect`` completion, or a resume record that reset the item. Every
other completion with ``check != "none"`` counts, including ``assumed`` correct / partial
(用户 2026-11-13: 假定完成算一轮; M50 细则 §1).

Public interface: :func:`review_round` and :func:`item_round`.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from ky.freeze import ResumeReset
from ky.models import ContractError, ReviewItem
from ky.schedule.completion import CompletionEvent

# Checks that never count as a completion (M10 ``check`` values). ``assumed`` is not listed:
# the user said the whole review was done (用户 2026-11-13), so it is a round like any other.
_UNCHECKED = frozenset({"none"})


def review_round(
    review_id: str, completions: Iterable[CompletionEvent], resets: Iterable[ResumeReset],
) -> int:
    """Return the round this review item is now on: 1 + effective completions since a reset."""
    events, reset_list = _validated(review_id, completions, resets)
    return _round_from_days(_day_facts(review_id, events, reset_list))


def item_round(
    item: ReviewItem, completions: Iterable[CompletionEvent], resets: Iterable[ResumeReset],
) -> int:
    """Round of a queue item; ``repetitions == 0`` is always round 1.

    The fallback covers a lost resume audit record (freeze.md: the queue is written before the
    record), where history alone would still count the rounds before the reset.
    """
    if not isinstance(item, ReviewItem):
        raise ContractError("expected ReviewItem", "item")
    events, reset_list = _validated(item.review_id, completions, resets)
    if item.schedule.repetitions == 0:
        return 1
    return _round_from_days(_day_facts(item.review_id, events, reset_list))


def _validated(review_id, completions, resets):
    """Check every argument before any counting (known defect 6); materialize iterables once."""
    if not isinstance(review_id, str) or not review_id:
        raise ContractError("review_id must be a non-empty string", "review_id")
    events = _checked_tuple(completions, CompletionEvent, "completions")
    reset_list = _checked_tuple(resets, ResumeReset, "resets")
    return events, reset_list


def _checked_tuple(values, kind: type, name: str) -> tuple:
    if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
        raise ContractError(f"{name} must be an iterable of {kind.__name__}", name)
    result = tuple(values)
    for index, value in enumerate(result):
        if not isinstance(value, kind):
            raise ContractError(f"expected {kind.__name__}", f"{name}[{index}]")
    return result


def _day_facts(review_id: str, events, resets) -> list[tuple[bool, bool]]:
    """Per day, ascending: (reset happened, an effective completion happened)."""
    facts: dict[date, list[bool]] = {}
    for reset in resets:
        if reset.review_id == review_id:
            facts.setdefault(reset.day, [False, False])[0] = True
    for event in events:
        for review in event.reviews:
            if review.review_id != review_id:
                continue
            day = facts.setdefault(event.day, [False, False])
            if review.outcome == "incorrect":
                day[0] = True
            elif review.check not in _UNCHECKED:
                day[1] = True
    return [(reset, checked) for _day, (reset, checked) in sorted(facts.items())]


def _round_from_days(days: list[tuple[bool, bool]]) -> int:
    """A reset day only clears the count; any other effective day adds one (细则 §1)."""
    count = 0
    for reset, checked in days:
        if reset:
            count = 0
        elif checked:
            count += 1
    return count + 1
