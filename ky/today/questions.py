"""M33 review question selection; see ``contracts/today.md`` and ``contracts/question_bank.md``.

Public ports: QuestionPick, ReadyQuestion, MissingQuestion, load_review_question_sources,
review_question_records, and review_question_picks.

With ``question_levels.enabled`` (M50-A1, ``contracts/question_supply.md``) the loader stores
each item's review round once in ``check_sources["rounds"]``; ``review_question_records`` picks
by that round. Without the key the original learned / progressing rules run unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

from ky.knowledge import learnable_tree, load_knowledge_points
from ky.models import ContractError
from ky.mastery import item_level
from ky.question_bank import (
    adapted_question_group_all_retired, question_id_from_ref, question_ref,
    select_adapted_question,
)
from ky.question_supply import LEVELS, item_round, target_difficulty
from ky.review.check_questions import (
    candidate_check_questions_loaded, load_check_question_sources,
)
from ky.workspace import Workspace

__all__ = [
    "MissingQuestion", "QuestionPick", "ReadyQuestion", "load_review_question_sources",
    "review_question_picks", "review_question_records",
]


@dataclass(frozen=True)
class ReadyQuestion:
    review_id: str
    question_ref: str
    check: Literal["past_question", "exercise"]
    question_level: str
    question_type: str | None
    estimated_minutes: int | None
    display: dict[str, Any]


@dataclass(frozen=True)
class MissingQuestion:
    review_id: str
    reason: Literal["no_bank", "no_question", "all_retired"]


QuestionPick = ReadyQuestion | MissingQuestion

# First round without a level of its own: the single-point past / adapted question rule
# (细则 §2.5, weekly_review off). A named constant so the A1 rule has one place to change.
_FIRST_UNLEVELED_ROUND = len(LEVELS) + 1


def load_review_question_sources(workspace: Workspace, items, completions, *,
                                 config=None, plan_store=None) -> dict[str, Any]:
    """Load the trees and M24 references needed by the selected M31 items once.

    ``config`` / ``plan_store`` only matter when ``config.question_levels.enabled``: the rounds
    are then computed here, once, and the M24 sources are loaded for the subjects that have an
    item at round 4 or later.
    """
    outlines = {}
    for item in items:
        subject = item.subject_id
        if subject in outlines:
            continue
        points = load_knowledge_points(
            workspace.require(f"reference.knowledge_trees.{subject}")
        )
        grammar = workspace.subject_profiles[subject].tree_grammar
        if grammar is None:
            raise ContractError("tree grammar is not registered", f"subjects.{subject}")
        outlines[subject] = learnable_tree(points, grammar)
    rounds = None
    if config is not None and config.question_levels.enabled:
        rounds = _item_rounds(workspace, items, completions, plan_store)
        subjects = {
            item.subject_id for item in items
            if rounds[item.review_id] >= _FIRST_UNLEVELED_ROUND
        }
    else:
        passed = {
            review.review_id
            for event in completions
            for review in event.reviews
            if review.check == "past_question" and review.outcome == "correct"
        }
        subjects = {
            item.subject_id for item in items
            if item_level(item, item.review_id in passed) != "learned"
        }
    check_sources = (
        load_check_question_sources(workspace, tuple(sorted(subjects)))
        if subjects else {"per_question": {}, "indexes": {}}
    )
    check_sources["outlines"] = outlines
    if rounds is not None:
        check_sources["rounds"] = rounds
    return check_sources


def _item_rounds(workspace: Workspace, items, completions, plan_store) -> dict[str, int]:
    """Read the resume resets once and derive every item's round from the same history."""
    from ky.freeze.event_store import FreezeEventStore

    store = plan_store or FreezeEventStore(workspace.write_target("state.plans"))
    resets = store.resume_resets()
    return {item.review_id: item_round(item, completions, resets) for item in items}


def review_question_records(items, bank_path: Path | None, bank: tuple,
                            completions, check_sources,
                            outlines) -> list[dict[str, Any]]:
    records = _selected_records(
        items, bank_path, bank, completions, check_sources, outlines, include_details=False,
    )
    for record in records:
        record.pop("missing_reason", None)
    return records


def review_question_picks(items, bank_path: Path | None, bank: tuple,
                          completions, check_sources) -> tuple[QuestionPick, ...]:
    records = _selected_records(
        items, bank_path, bank, completions, check_sources, check_sources["outlines"],
        include_details=True,
    )
    return tuple(_structured_pick(record) for record in records)


def _structured_pick(record: dict[str, Any]) -> QuestionPick:
    if "missing_reason" in record:
        return MissingQuestion(record["review_id"], record["missing_reason"])
    question = record["question"]
    if record["check"] == "past_question":
        question_type = question.get("question_type")
        display = {key: question[key] for key in ("exam_year", "number", "locator")}
    else:
        question_type = "single_choice" if question.get("choices") else None
        display = question
    return ReadyQuestion(
        record["review_id"], record["question_ref"], record["check"],
        record["question_level"], question_type, None, display,
    )


def _selected_records(items, bank_path, bank, completions, check_sources, outlines,
                      *, include_details) -> list[dict[str, Any]]:
    past_passed: set[str] = set()
    references: dict[str, date] = {}
    past_used: dict[str, set[str]] = {}
    adapted_used: dict[str, set[str]] = {}
    for event in completions:
        for review in event.reviews:
            if review.check == "past_question" and review.outcome == "correct":
                past_passed.add(review.review_id)
            if not review.question_ref:
                continue
            adapted_id = question_id_from_ref(review.question_ref)
            if adapted_id is not None:
                adapted_used.setdefault(review.review_id, set()).add(adapted_id)
                prior = references.get(adapted_id)
                if prior is None or event.day > prior:
                    references[adapted_id] = event.day
            elif review.check == "past_question":
                past_used.setdefault(review.review_id, set()).add(review.question_ref)
    ancestors = _ancestor_map(items, outlines)
    rounds = check_sources.get("rounds")
    if rounds is not None:
        return [
            _round_question_record(item, rounds[item.review_id], bank_path, bank,
                                   adapted_used.get(item.review_id, set()),
                                   past_used.get(item.review_id, set()), past_passed,
                                   ancestors.get(item.knowledge_point_id, ()), check_sources,
                                   include_details=include_details)
            for item in items
        ]
    return [
        _question_record(item, bank_path, bank, references, past_used,
                         past_passed, ancestors.get(item.knowledge_point_id, ()),
                         check_sources, include_details=include_details)
        for item in items
    ]


def _question_record(item, bank_path, bank, references,
                     past_used, past_passed, ancestors, check_sources,
                     *, include_details) -> dict[str, Any]:
    level = item_level(item, item.review_id in past_passed)
    record: dict[str, Any] = {
        "review_id": item.review_id, "knowledge_point_id": item.knowledge_point_id,
        "title": item.title, "level": level,
    }
    if level != "learned":
        candidate = _unused_past_question(
            item, past_used.get(item.review_id, ()), check_sources, include_details,
        )
        if candidate is not None:
            record.update(question_level="past_question", check="past_question",
                          question_ref=candidate["question_id"], question=candidate)
            return record
        if bank_path is None:
            record.update(status="未登记题库", missing_reason="no_bank")
            return record
    elif bank_path is None:
        record.update(status="未登记题库", missing_reason="no_bank",
                      generation_command=_adapted_question_command(item.knowledge_point_id))
        return record
    question = select_adapted_question(bank, item.knowledge_point_id, ancestors, references)
    if question is None:
        retired = adapted_question_group_all_retired(bank, item.knowledge_point_id, ancestors)
        record["missing_reason"] = "all_retired" if retired else "no_question"
        if level == "learned":
            status = "缺改编题：先生成"
            if retired:
                status += "（该点改编题已全部停用）"
            record.update(status=status,
                          generation_command=_adapted_question_command(item.knowledge_point_id))
        else:
            # sol 282 M3: progressing needs a generation command when its adapted bank is retired.
            if retired and level == "progressing":
                record.update(
                    status="缺改编题：先生成（该点改编题已全部停用）",
                    generation_command=_adapted_question_command(item.knowledge_point_id),
                )
                return record
            record["status"] = "缺题（该点改编题已全部停用）" if retired else "缺题"
        return record
    record.update(question_level="adapted", check="exercise",
                  question_ref=question_ref(question["id"]), question=dict(question))
    return record


def _round_question_record(item, round_number, bank_path, bank, adapted_used, past_used,
                           past_passed, ancestors, check_sources,
                           *, include_details) -> dict[str, Any]:
    """One record when ``question_levels`` is on (细则 §2.5): pick by round, never reuse."""
    record: dict[str, Any] = {
        "review_id": item.review_id, "knowledge_point_id": item.knowledge_point_id,
        "title": item.title, "level": item_level(item, item.review_id in past_passed),
        "round": round_number,
    }
    target = target_difficulty(round_number)
    if target is None:
        past = _unused_past_question(item, past_used, check_sources, include_details)
        if past is not None:
            record.update(question_level="past_question", check="past_question",
                          question_ref=past["question_id"], question=past)
            return record
        if bank_path is None:
            record.update(status="未登记题库", missing_reason="no_bank")
            return record
        # Round 4+ prefers the deepest adapted question the item has not used yet.
        order = tuple(reversed(LEVELS))
    else:
        if bank_path is None:
            record.update(status="未登记题库", missing_reason="no_bank",
                          generation_command=_adapted_question_command(item.knowledge_point_id))
            return record
        # Target level first, then the nearest lower ones (never a higher one).
        order = tuple(reversed(LEVELS[:LEVELS.index(target) + 1]))
    question = _unused_adapted_question(item, bank, ancestors, adapted_used, order)
    if question is not None:
        record.update(question_level="adapted", check="exercise",
                      question_ref=question_ref(question["id"]), question=dict(question))
        return record
    retired = adapted_question_group_all_retired(bank, item.knowledge_point_id, ancestors)
    # Round 4+ ends the same way as rounds 1-3 (细则 §2.5): ask for a new question.
    status = "缺改编题：先生成"
    if retired:
        status += "（该点改编题已全部停用）"
    record.update(status=status, missing_reason="all_retired" if retired else "no_question",
                  generation_command=_adapted_question_command(item.knowledge_point_id))
    return record


def _unused_past_question(item, past_used, check_sources, include_details):
    subject = item.subject_id
    past = candidate_check_questions_loaded(
        subject, item.knowledge_point_id,
        check_sources["indexes"][subject], check_sources["per_question"],
        outline=check_sources["outlines"][subject],
        exclude=past_used, ancestor_fallback=True, include_details=include_details,
    )
    return past["candidates"][0] if past["candidates"] else None


def _unused_adapted_question(item, bank, ancestors, adapted_used, levels):
    """First hit over ``levels`` in the nearest populated group, skipping this item's used."""
    for level in levels:
        question = select_adapted_question(
            bank, item.knowledge_point_id, ancestors, {},
            difficulty=level, exclude_ids=adapted_used,
        )
        if question is not None:
            return question
    return None


def _ancestor_map(items, by_subject) -> dict[str, tuple[str, ...]]:
    result = {}
    for item in items:
        outline = by_subject[item.subject_id]
        if item.knowledge_point_id not in outline.parents:
            raise ContractError("knowledge point is not in the effective tree",
                                item.knowledge_point_id)
        chain = []
        parent = outline.parents[item.knowledge_point_id]
        while parent is not None:
            chain.append(parent)
            parent = outline.parents[parent]
        result[item.knowledge_point_id] = tuple(chain)
    return result


def _adapted_question_command(point_id: str) -> str:
    return f"py -3.12 -m ky planner-input --kind adapted-questions --knowledge-point {point_id}"
