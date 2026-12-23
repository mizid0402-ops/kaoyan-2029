"""M30 mastery calculations; see ``contracts/mastery.md`` §§2–6.

Public interfaces: ``item_level``, ``subject_mastery``, ``subject_columns``,
``mastery_gap``, ``SOURCE_STATES``, ``SCHEDULE_TIERS``, ``LEARNED_MAX_DAYS``,
``CONSOLIDATED_MIN_DAYS``, and ``WEAK_MIN_LAPSES``.
All inputs are loaded values; this module has no file or state access.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime
from fractions import Fraction
from typing import Any

from ky.knowledge import KnowledgePoint, LearnableTree, learnable_tree
from ky.knowledge.tree_grammar import TreeGrammarError
from ky.models import ContractError, ReviewItem, ReviewSchedule
from ky.schedule.planning import RoutePlan, RoutePlanError, validate_route_plan


LEARNED_MAX_DAYS = 7
CONSOLIDATED_MIN_DAYS = 30
WEAK_MIN_LAPSES = 2

LEVELS = ("unlearned", "learned", "progressing", "consolidated")
_ITEM_LEVELS = ("learned", "progressing", "consolidated")
SOURCE_STATES = ("no_source", "unverified", "verified")
SCHEDULE_TIERS = ("unlearned", "learned", "progressing", "stable")


def _contract(message: str, path: str) -> ContractError:
    return ContractError(message, path)


def item_level(
    item: ReviewItem, past_question_passed: bool,
    assumed_review_ids: Collection[str] = (), *, consolidation_requires_exam: bool = True,
) -> str | None:
    """Return the memory-state tier for an active review item.

    ``assumed_review_ids`` names review IDs whose every completion record is the
    V3 ``assumed`` default (design doc §2.3): those items count as queued for
    scheduling, but the learner demonstrated nothing (V4), so they never rise
    above ``learned``. The default empty collection keeps the pre-V4 behaviour.
    ``consolidation_requires_exam=False`` waives only the exam-answer gate.
    """
    if not isinstance(item, ReviewItem):
        raise _contract("expected ReviewItem", "item")
    if not isinstance(past_question_passed, bool):
        raise _contract("expected a boolean", "past_question_passed")
    if not isinstance(consolidation_requires_exam, bool):
        raise _contract("expected a boolean", "consolidation_requires_exam")
    assumed_ids = frozenset(_review_ids(assumed_review_ids, "assumed_review_ids"))
    if item.state not in {"queued", "scheduled"}:
        return None
    schedule = item.schedule
    if not isinstance(schedule, ReviewSchedule):
        raise _contract("expected ReviewSchedule", "item.schedule")
    if schedule.mode == "fsrs":
        days = schedule.stability
        path = "item.schedule.stability"
        if isinstance(days, bool) or not isinstance(days, (int, float)):
            raise _contract("FSRS stability must be a number", path)
        if not math.isfinite(days) or days < 0:
            raise _contract("FSRS stability must be finite and non-negative", path)
    else:
        days = schedule.interval_days
        path = "item.schedule.interval_days"
        if isinstance(days, bool) or not isinstance(days, int) or days < 0:
            raise _contract("interval_days must be a non-negative integer", path)
    if item.review_id in assumed_ids:
        return "learned"
    if days < LEARNED_MAX_DAYS:
        return "learned"
    if days < CONSOLIDATED_MIN_DAYS:
        return "progressing"
    if consolidation_requires_exam and not past_question_passed:
        return "progressing"
    return "consolidated"


def _sequence(value: object, path: str, item_type: type | None = None) -> Sequence[Any]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise _contract("expected a sequence", path)
    if item_type is not None:
        for index, item in enumerate(value):
            if not isinstance(item, item_type):
                raise _contract(f"expected {item_type.__name__}", f"{path}[{index}]")
    return value


def _weights(value: object) -> Mapping[str, Fraction] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise _contract("expected a mapping or null", "weights")
    result = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key:
            raise _contract("weight keys must be non-empty strings", "weights")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise _contract("weights must be numbers", f"weights.{key}")
        if not math.isfinite(raw) or raw < 0:
            raise _contract("weights must be finite and non-negative", f"weights.{key}")
        result[key] = Fraction(str(raw))
    return result


def _review_ids(value: object, path: str) -> Collection[str]:
    if (not isinstance(value, Collection) or isinstance(value, (str, bytes))):
        raise _contract("expected a collection of review IDs", path)
    for index, review_id in enumerate(value):
        if not isinstance(review_id, str) or not review_id:
            raise _contract("review IDs must be non-empty strings", f"{path}[{index}]")
    return value


def _outline(points: object, grammar: object) -> LearnableTree:
    _sequence(points, "points", KnowledgePoint)
    if not isinstance(grammar, str):
        raise _contract("expected a string", "grammar")
    try:
        return learnable_tree(points, grammar)
    except (ValueError, TreeGrammarError) as exc:
        raise _contract(str(exc), "grammar") from exc


def _leaf_sets(outline: LearnableTree) -> dict[str, tuple[str, ...]]:
    leaves = set(outline.leaves)
    result = {}
    for point_id in outline.points_by_id:
        if point_id not in outline.children:
            continue
        if point_id in leaves:
            result[point_id] = (point_id,)
            continue
        pending = list(outline.children[point_id])
        found = []
        while pending:
            child = pending.pop()
            if child in leaves:
                found.append(child)
            else:
                pending.extend(outline.children[child])
        result[point_id] = tuple(
            leaf for leaf in outline.leaves if leaf in set(found)
        )
    return result


def _weights_by_leaf(
    outline: LearnableTree, weights: Mapping[str, Fraction] | None,
) -> tuple[dict[str, Fraction], list[str]]:
    if weights is None:
        return {leaf: Fraction(1) for leaf in outline.leaves}, []
    subtree_leaves = _leaf_sets(outline)
    result: dict[str, Fraction] = {}
    unweighted = []
    for leaf in outline.leaves:
        current: str | None = leaf
        while current is not None and current not in weights:
            current = outline.parents[current]
        if current is None:
            result[leaf] = Fraction(0)
            unweighted.append(leaf)
        else:
            denominator = len(subtree_leaves[current])
            result[leaf] = weights[current] / denominator
    return result, unweighted


def _nearest_items(
    leaf: str, parents: Mapping[str, str | None],
    items_by_node: Mapping[str, list[ReviewItem]],
) -> tuple[ReviewItem, ...]:
    current: str | None = leaf
    while current is not None:
        group = items_by_node.get(current)
        if group:
            return tuple(group)
        current = parents[current]
    return ()


def _learnable_ref(
    point_id: str, outline: LearnableTree, unknown_refs: list[str], tracker_refs: list[str],
) -> bool:
    if point_id not in outline.points_by_id:
        refs = unknown_refs
    elif point_id in outline.trackers:
        refs = tracker_refs
    else:
        return True
    if point_id not in refs:
        refs.append(point_id)
    return False


def _group_items(
    subject_id: str, outline: LearnableTree, items: Sequence[ReviewItem],
    passed_ids: Collection[str], assumed_ids: Collection[str], *,
    consolidation_requires_exam: bool,
) -> tuple[dict[str, list[ReviewItem]], list[str], list[str], list[str]]:
    unknown_refs: list[str] = []
    tracker_refs: list[str] = []
    excluded_refs: list[str] = []
    items_by_node: dict[str, list[ReviewItem]] = defaultdict(list)
    for item in items:
        if item.subject_id != subject_id:
            continue
        point_id = item.knowledge_point_id
        if not _learnable_ref(point_id, outline, unknown_refs, tracker_refs):
            continue
        level = item_level(
            item, item.review_id in passed_ids, assumed_ids,
            consolidation_requires_exam=consolidation_requires_exam,
        )
        if level is None:
            excluded_refs.append(item.review_id)
        else:
            items_by_node[point_id].append(item)
    return items_by_node, unknown_refs, tracker_refs, excluded_refs


def _leaf_tier(
    selected: Sequence[ReviewItem], passed_ids: Collection[str],
    assumed_ids: Collection[str], *, consolidation_requires_exam: bool,
) -> tuple[str, int]:
    if not selected:
        return "unlearned", 0
    item_tiers = [
        item_level(
            item, item.review_id in passed_ids, assumed_ids,
            consolidation_requires_exam=consolidation_requires_exam,
        )
        for item in selected
    ]
    level = min(item_tiers, key=_ITEM_LEVELS.index)
    return level, max(item.schedule.lapses for item in selected)


def _format_fraction(value: Fraction, places: int = 4, *, signed: bool = False) -> str:
    scale = 10 ** places
    numerator = abs(value.numerator) * scale
    quotient, remainder = divmod(numerator, value.denominator)
    if remainder * 2 > value.denominator or (
        remainder * 2 == value.denominator and quotient % 2
    ):
        quotient += 1
    sign = "-" if value < 0 else "+" if signed else ""
    return f"{sign}{quotient // scale}.{quotient % scale:0{places}d}"


def _share_mapping(
    leaf_weights: Mapping[str, Fraction], leaves: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, str | None], str | None, str | None]:
    totals = {level: Fraction(0) for level in LEVELS}
    for leaf_id, data in leaves.items():
        totals[data["level"]] += leaf_weights[leaf_id]
    denominator = sum(leaf_weights.values(), Fraction(0))
    if denominator == 0:
        return {level: None for level in LEVELS}, None, None
    shares = {level: _format_fraction(totals[level] / denominator) for level in LEVELS}
    covered = sum((totals[level] for level in LEVELS if level != "unlearned"), Fraction(0))
    return shares, _format_fraction(covered / denominator), shares["consolidated"]


def subject_mastery(
    subject_id: str, points: Sequence[KnowledgePoint], grammar: str,
    items: Sequence[ReviewItem], weights: Mapping[str, float] | None,
    past_question_passed: Collection[str],
    assumed_review_ids: Collection[str] = (), *, consolidation_requires_exam: bool = True,
) -> dict[str, Any]:
    """Calculate ordered leaf tiers, lapse weakness, and weighted ability.

    ``assumed_review_ids`` has the :func:`item_level` meaning: items completed
    only through the V3 ``assumed`` default stay at ``learned`` (V4: mastery
    counts real answers only). The default empty collection is byte-identical
    to the pre-V4 output for the same inputs.
    The exam-answer gate is on by default, as in :func:`item_level`.
    """
    if not isinstance(subject_id, str) or not subject_id:
        raise _contract("expected a non-empty string", "subject_id")
    if not isinstance(consolidation_requires_exam, bool):
        raise _contract("expected a boolean", "consolidation_requires_exam")
    outline = _outline(points, grammar)
    _sequence(items, "items", ReviewItem)
    converted_weights = _weights(weights)
    passed_ids = _review_ids(past_question_passed, "past_question_passed")
    assumed_ids = frozenset(_review_ids(assumed_review_ids, "assumed_review_ids"))
    items_by_node, unknown_refs, tracker_refs, excluded_refs = _group_items(
        subject_id, outline, items, passed_ids, assumed_ids,
        consolidation_requires_exam=consolidation_requires_exam,
    )

    leaf_results: dict[str, dict[str, Any]] = {}
    counts = dict.fromkeys(LEVELS, 0)
    for leaf in outline.leaves:
        selected = _nearest_items(leaf, outline.parents, items_by_node)
        level, lapses = _leaf_tier(
            selected, passed_ids, assumed_ids,
            consolidation_requires_exam=consolidation_requires_exam,
        )
        counts[level] += 1
        leaf_results[leaf] = {
            "level": level, "lapses": lapses, "weak": lapses >= WEAK_MIN_LAPSES,
        }

    leaf_weights, unweighted = _weights_by_leaf(outline, converted_weights)
    for leaf, data in leaf_results.items():
        data["weight"] = _format_fraction(leaf_weights[leaf])
    shares, covered, ability = _share_mapping(leaf_weights, leaf_results)
    return {
        "subject_id": subject_id,
        "leaves": leaf_results,
        "counts": counts,
        "shares": shares,
        "covered": covered,
        "ability": ability,
        "weak_leaves": [leaf for leaf in outline.leaves if leaf_results[leaf]["weak"]],
        "unweighted_leaves": unweighted,
        "unknown_refs": unknown_refs,
        "tracker_refs": tracker_refs,
        "excluded_refs": excluded_refs,
    }


def _quiz_answers(value: object) -> list[tuple[str, str]]:
    answers = []
    for index, row in enumerate(_sequence(value, "quiz_correct")):
        path = f"quiz_correct[{index}]"
        if not isinstance(row, Mapping):
            raise _contract("expected a mapping", f"{path}.point_id")
        point_id = row.get("point_id")
        if not isinstance(point_id, str) or not point_id:
            raise _contract("expected a non-empty string", f"{path}.point_id")
        source = row.get("source")
        if not isinstance(source, str) or source not in ("adapted", "past_question"):
            raise _contract("expected adapted or past_question", f"{path}.source")
        answers.append((point_id, source))
    return answers


def _column_evidence(
    outline: LearnableTree, items_by_node: Mapping[str, list[ReviewItem]],
    exercise_ids: Collection[str], exam_ids: Collection[str],
    answers: Sequence[tuple[str, str]], unknown_refs: list[str], tracker_refs: list[str],
) -> tuple[set[str], set[str]]:
    textbook_points = set()
    exam_points = set()
    for point_id, group in items_by_node.items():
        for item in group:
            if item.review_id in exercise_ids:
                textbook_points.add(point_id)
            if item.review_id in exam_ids:
                exam_points.add(point_id)
    for point_id, source in answers:
        if _learnable_ref(point_id, outline, unknown_refs, tracker_refs):
            evidence = textbook_points if source == "adapted" else exam_points
            evidence.add(point_id)
    return textbook_points, exam_points


def _source_state(
    leaf: str, parents: Mapping[str, str | None], evidence: set[str],
) -> str:
    # Unlike scheduling, a nearer item does not hide an ancestor's correct answer.
    current: str | None = leaf
    while current is not None:
        if current in evidence:
            return "verified"
        current = parents[current]
    return "unverified"


def subject_columns(
    subject_id: str, points: Sequence[KnowledgePoint], grammar: str,
    items: Sequence[ReviewItem], question_source: str, *,
    exercise_passed: Collection[str], past_question_passed: Collection[str],
    quiz_correct: Sequence[Mapping[str, Any]] = (), assumed_review_ids: Collection[str] = (),
) -> dict[str, Any]:
    """Report scheduling, textbook and exam evidence separately (mastery §6a)."""
    if not isinstance(subject_id, str) or not subject_id:
        raise _contract("expected a non-empty string", "subject_id")
    if not isinstance(question_source, str) or question_source not in (
        "partial_recall", "textbook_only",
    ):
        raise _contract(
            "subject_columns is for partial_recall or textbook_only", "question_source",
        )
    _sequence(items, "items", ReviewItem)
    exercise_ids = frozenset(_review_ids(exercise_passed, "exercise_passed"))
    exam_ids = frozenset(_review_ids(past_question_passed, "past_question_passed"))
    assumed_ids = frozenset(_review_ids(assumed_review_ids, "assumed_review_ids"))
    answers = _quiz_answers(quiz_correct)
    outline = _outline(points, grammar)
    items_by_node, unknown_refs, tracker_refs, excluded_refs = _group_items(
        subject_id, outline, items, (), assumed_ids, consolidation_requires_exam=False,
    )
    textbook_points, exam_points = _column_evidence(
        outline, items_by_node, exercise_ids, exam_ids, answers, unknown_refs, tracker_refs,
    )

    leaf_results = {}
    counts = {
        "schedule": dict.fromkeys(SCHEDULE_TIERS, 0),
        "textbook": dict.fromkeys(SOURCE_STATES, 0),
        "exam": dict.fromkeys(SOURCE_STATES, 0),
    }
    for leaf in outline.leaves:
        selected = _nearest_items(leaf, outline.parents, items_by_node)
        tier, lapses = _leaf_tier(selected, (), assumed_ids, consolidation_requires_exam=False)
        schedule = "stable" if tier == "consolidated" else tier
        textbook = _source_state(leaf, outline.parents, textbook_points)
        exam = "no_source" if question_source == "textbook_only" else _source_state(
            leaf, outline.parents, exam_points,
        )
        leaf_results[leaf] = {
            "schedule": schedule, "lapses": lapses, "weak": lapses >= WEAK_MIN_LAPSES,
            "textbook": textbook, "exam": exam,
        }
        counts["schedule"][schedule] += 1
        counts["textbook"][textbook] += 1
        counts["exam"][exam] += 1
    return {
        "subject_id": subject_id, "question_source": question_source, "leaves": leaf_results,
        "counts": counts,
        "weak_leaves": [leaf for leaf in outline.leaves if leaf_results[leaf]["weak"]],
        "unknown_refs": unknown_refs, "tracker_refs": tracker_refs, "excluded_refs": excluded_refs,
    }


def _subject_rows(subjects: object) -> Sequence[Mapping[str, Any]]:
    rows = _sequence(subjects, "subjects")
    for index, row in enumerate(rows):
        path = f"subjects[{index}]"
        if not isinstance(row, Mapping):
            raise _contract("expected a mapping", path)
        if not isinstance(row.get("subject_id"), str) or not row["subject_id"]:
            raise _contract("expected a non-empty string", f"{path}.subject_id")
        for field in ("covered", "ability"):
            value = row.get(field)
            if value is None:
                continue
            if not isinstance(value, str):
                raise _contract("expected a decimal string or null", f"{path}.{field}")
            try:
                parsed = Fraction(value)
            except (ValueError, ZeroDivisionError) as exc:
                raise _contract("expected a decimal fraction", f"{path}.{field}") from exc
            if not 0 <= parsed <= 1:
                raise _contract(f"{field} must be between 0 and 1", f"{path}.{field}")
    return rows


def mastery_gap(
    subjects: Sequence[Mapping[str, Any]], today: date, route: RoutePlan | None,
) -> dict[str, Any]:
    """Compare current subject values with interpolated route-stage targets."""
    rows = _subject_rows(subjects)
    if isinstance(today, datetime) or not isinstance(today, date):
        raise _contract("expected a date", "today")
    if route is not None and not isinstance(route, RoutePlan):
        raise _contract("expected RoutePlan or null", "route")
    if route is None:
        status = "missing_route"
        expected = None
        expected_fractions = None
    else:
        try:
            validate_route_plan(route)
        except RoutePlanError as exc:
            raise _contract(str(exc), "route") from exc
        targets = [
            (phase.end_exclusive, Fraction(phase.targets["covered"], 100),
             Fraction(phase.targets["consolidated"], 100))
            for phase in route.phases if phase.targets is not None
        ]
        if not targets:
            status = "no_targets"
            expected = None
            expected_fractions = None
        else:
            status = "ok"
            expected_fractions = _expected_targets(route.start_date, targets, today)
            expected = {key: _format_fraction(value) for key, value in
                        zip(("covered", "consolidated"), expected_fractions)}
    subject_gaps = []
    for row in rows:
        gaps = {"gap_covered": None, "gap_consolidated": None}
        if status == "ok":
            for field, expected_value in zip(("covered", "ability"), expected_fractions):
                value = row[field]
                if value is not None:
                    key = "gap_covered" if field == "covered" else "gap_consolidated"
                    gaps[key] = _format_fraction(Fraction(value) - expected_value, signed=True)
        subject_gaps.append({
            "subject_id": row["subject_id"], "covered": row["covered"],
            "ability": row["ability"], **gaps,
        })
    return {"status": status, "expected": expected, "subjects": subject_gaps}


def _expected_targets(
    start: date, targets: Sequence[tuple[date, Fraction, Fraction]], today: date,
) -> tuple[Fraction, Fraction]:
    previous_date = start
    previous_values = (Fraction(0), Fraction(0))
    for target_date, covered, consolidated in targets:
        values = (covered, consolidated)
        if today < target_date:
            if today <= previous_date:
                return previous_values
            elapsed = (today - previous_date).days
            duration = (target_date - previous_date).days
            portion = Fraction(elapsed, duration)
            return tuple(
                before + (after - before) * portion
                for before, after in zip(previous_values, values)
            )
        previous_date = target_date
        previous_values = values
    return previous_values
