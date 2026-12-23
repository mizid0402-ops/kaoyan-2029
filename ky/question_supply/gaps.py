"""M50 question gaps (``contracts/question_supply.md`` §4a; rule: M50 细则 §2 and §5a).

Public interface: :class:`LevelGap`, :class:`GapReport` and :func:`missing_level_gaps`. Which
review items still lack a question they can be given: a level the knowledge point has no
question for, or the level the item's round asks for when the item has used them all (the
same "used" set that M31 question picking uses). M47's question step asks the AI to fill them.
When a level is full of questions the item already used, the gap lists those to retire first
(用户 2026-11-13: 自动停用最早用过的题).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from ky.freeze import ResumeReset
from ky.models import ContractError, ReviewItem
from ky.question_bank import question_id_from_ref
from ky.schedule.completion import CompletionEvent

from .levels import LEVELS, target_difficulty
from .rounds import item_round

# Only items that will be reviewed need questions; suspended and retired ones never come back.
_ACTIVE_STATES = frozenset({"queued", "scheduled"})
# Vocabulary goes through M41 word by word, so it has no L1-L3 questions (细则 §2.2).
_NO_QUESTIONS_GRANULARITY = "vocabulary_batch"
# M31 capacity (``contracts/question_bank.md`` §3): the bank refuses a submission beyond these.
_MAX_ACTIVE_PER_LEVEL = 3
_MAX_ACTIVE_PER_POINT = 9


@dataclass(frozen=True)
class LevelGap:
    """One knowledge point that lacks ``levels`` (shallow to deep), via its earliest-due item.

    ``retire_first`` are question ids to retire before the new ones can be stored.
    """

    knowledge_point_id: str
    review_id: str
    due_date: date
    levels: tuple[str, ...]
    retire_first: tuple[str, ...] = ()


@dataclass(frozen=True)
class GapReport:
    """The gaps, plus ``(knowledge_point_id, level)`` pairs that are full and cannot be freed."""

    gaps: tuple[LevelGap, ...]
    blocked: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class _Demand:
    """What one candidate item lacks, and which questions it has used (id -> last day)."""

    item: ReviewItem
    levels: frozenset[str]
    used: Mapping[str, date]


def missing_level_gaps(
    items: Iterable[ReviewItem], questions: Iterable[Mapping[str, Any]],
    *, completions: Iterable[CompletionEvent], resets: Iterable[ResumeReset],
) -> GapReport:
    """Return the gaps ordered by ``due_date`` then ``review_id``, and the blocked levels.

    The knowledge point's own active questions decide, with no fallback to an ancestor's: a
    sparse bank would otherwise look complete and the point would never get its own questions
    (A1 review). One gap per knowledge point, taken from its earliest-due item that still lacks
    something; its levels are the union over the point's items.
    """
    item_list = _checked_items(items)
    bank = _checked_questions(questions)
    events = _checked_history(completions, CompletionEvent, "completions")
    reset_list = _checked_history(resets, ResumeReset, "resets")
    active = _active_by_point(bank)
    used = _used_index(events)
    demands, everyone = _demands_by_point(item_list, active, used, events, reset_list)
    gaps: list[LevelGap] = []
    blocked: list[tuple[str, str]] = []
    for point, point_demands in demands.items():
        gap, point_blocked = _point_gap(
            point, point_demands, active.get(point, ()), everyone[point])
        if gap is not None:
            gaps.append(gap)
        blocked.extend(point_blocked)
    ordered = sorted(gaps, key=lambda gap: (gap.due_date, gap.review_id))
    return GapReport(tuple(ordered), tuple(sorted(blocked, key=_blocked_order)))


def _blocked_order(entry: tuple[str, str]) -> tuple[str, int]:
    return entry[0], LEVELS.index(entry[1])


def _checked_items(items: object) -> tuple[ReviewItem, ...]:
    result = _materialized(items, "items")
    for index, item in enumerate(result):
        if not isinstance(item, ReviewItem):
            raise ContractError("expected ReviewItem", f"items[{index}]")
    return result


def _checked_questions(questions: object) -> tuple[Mapping[str, Any], ...]:
    result = _materialized(questions, "questions")
    for index, question in enumerate(result):
        path = f"questions[{index}]"
        if not isinstance(question, Mapping):
            raise ContractError("expected a question mapping", path)
        if not isinstance(question.get("id"), str):
            raise ContractError("question requires id", path)
        if not isinstance(question.get("knowledge_point_id"), str):
            raise ContractError("question requires knowledge_point_id", path)
        if question.get("difficulty") not in LEVELS:
            raise ContractError("question requires a known difficulty", path)
    return result


def _checked_history(values: object, kind: type, name: str) -> tuple:
    """Same argument rule as ``item_round``; checked here so it runs before any counting."""
    result = _materialized(values, name)
    for index, value in enumerate(result):
        if not isinstance(value, kind):
            raise ContractError(f"expected {kind.__name__}", f"{name}[{index}]")
    return result


def _materialized(values: object, name: str) -> tuple:
    if isinstance(values, (str, bytes, Mapping)) or not isinstance(values, Iterable):
        raise ContractError(f"{name} must be an iterable", name)
    return tuple(values)


def _active_by_point(
    questions: Iterable[Mapping[str, Any]],
) -> dict[str, tuple[Mapping[str, Any], ...]]:
    """Per knowledge point, its questions that are not retired."""
    found: dict[str, list[Mapping[str, Any]]] = {}
    for question in questions:
        if question.get("retired", False):
            continue
        found.setdefault(question["knowledge_point_id"], []).append(question)
    return {point: tuple(rows) for point, rows in found.items()}


def _used_index(events: Iterable[CompletionEvent]) -> dict[str, dict[str, date]]:
    """Per review id, the adapted questions it was given and the last day each was given.

    Same inference as M31's picking (``used`` is any ``qb:`` reference, whatever the outcome
    and across resets), so "the page has no question" and "the gap says nothing is missing"
    cannot disagree (用户 2026-11-13).
    """
    index: dict[str, dict[str, date]] = {}
    for event in events:
        for review in event.reviews:
            question_id = question_id_from_ref(review.question_ref)
            if question_id is None:
                continue
            days = index.setdefault(review.review_id, {})
            days[question_id] = max(event.day, days.get(question_id, event.day))
    return index


def _demands_by_point(
    items: Iterable[ReviewItem], active: Mapping[str, tuple[Mapping[str, Any], ...]],
    used: Mapping[str, Mapping[str, date]], events: tuple, resets: tuple,
) -> tuple[dict[str, list[_Demand]], dict[str, list[Mapping[str, date]]]]:
    """Candidate items that lack at least one level, grouped by knowledge point.

    The second part is every candidate's used map per point, lacking or not: a question may
    be retired only when none of them still has it unseen (用户 2026-11-13 裁定).
    """
    demands: dict[str, list[_Demand]] = {}
    everyone: dict[str, list[Mapping[str, date]]] = {}
    for item in items:
        if item.state not in _ACTIVE_STATES or item.granularity == _NO_QUESTIONS_GRANULARITY:
            continue
        own = active.get(item.knowledge_point_id, ())
        item_used = used.get(item.review_id, {})
        everyone.setdefault(item.knowledge_point_id, []).append(item_used)
        levels = _missing_levels(own, item_used, item_round(item, events, resets))
        if levels:
            demands.setdefault(item.knowledge_point_id, []).append(
                _Demand(item, levels, item_used))
    return demands, everyone


def _missing_levels(
    own: Iterable[Mapping[str, Any]], used: Mapping[str, date], round_number: int,
) -> frozenset[str]:
    """Levels this item lacks: no question at all, or the round's level used up (细则 §2.2)."""
    own = tuple(own)
    present = {question["difficulty"] for question in own}
    missing = {level for level in LEVELS if level not in present}
    target = target_difficulty(round_number)
    if target is not None:
        if all(question["id"] in used for question in own if question["difficulty"] == target):
            missing.add(target)
    elif all(question["id"] in used for question in own):
        # From round 4 on M31 prefers the deepest level, so that is the one worth adding.
        missing.add(LEVELS[-1])
    return frozenset(missing)


def _point_gap(
    point: str, demands: list[_Demand], active: tuple[Mapping[str, Any], ...],
    everyone: list[Mapping[str, date]],
) -> tuple[LevelGap | None, list[tuple[str, str]]]:
    """One point's gap: levels that fit (after retiring used questions), and blocked levels."""
    levels: list[str] = []
    retire: list[str] = []
    blocked: list[tuple[str, str]] = []
    for level in LEVELS:
        wanting = [demand for demand in demands if level in demand.levels]
        if not wanting:
            continue
        freed = _room_for(level, wanting, everyone, active, set(retire), len(levels))
        if freed is None:
            blocked.append((point, level))
            continue
        levels.append(level)
        retire.extend(freed)
    if not levels:
        return None, blocked
    first = min((demand.item for demand in demands if demand.levels & set(levels)),
                key=lambda item: (item.due_date, item.review_id))
    gap = LevelGap(point, first.review_id, first.due_date, tuple(levels), tuple(retire))
    return gap, blocked


def _room_for(
    level: str, wanting: list[_Demand], everyone: list[Mapping[str, date]],
    active: tuple[Mapping[str, Any], ...], retired: set[str], added: int,
) -> list[str] | None:
    """Ids to retire so one more ``level`` question fits, or None when that cannot be done.

    Only questions every active item of the point has used may go (one an item has not seen
    yet is never touched), oldest use first (the day is the latest among the wanting items).
    Question ids end in a two-digit sequence, so within one point sorting ids sorts sequences.
    """
    live = [question for question in active if question["id"] not in retired]
    same = [question["id"] for question in live if question["difficulty"] == level]
    need = max(len(same) - (_MAX_ACTIVE_PER_LEVEL - 1),
               len(live) + added - (_MAX_ACTIVE_PER_POINT - 1), 0)
    eligible = [question_id for question_id in same
                if all(question_id in used for used in everyone)]
    eligible.sort(key=lambda question_id: (
        max(demand.used[question_id] for demand in wanting), question_id))
    if need > len(eligible):
        return None
    return eligible[:need]
