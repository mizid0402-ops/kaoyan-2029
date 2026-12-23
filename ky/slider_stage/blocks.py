"""M54 block queries and stage completion; see ``contracts/slider_stage.md``.

Ports: ``card_subject_ids``, ``plan_card_subjects``, ``effective_block``,
``subject_block_kinds``, ``relay_window``, and ``stage_blocks_finished``.
"""

from __future__ import annotations

from typing import Any, Collection, Mapping, Sequence

from ky.models import ContractError
from ky.workspace import SubjectProfile

__all__ = ["card_subject_ids", "effective_block", "plan_card_subjects", "relay_window",
           "stage_blocks_finished", "subject_block_kinds"]


def card_subject_ids(profiles: Mapping[str, SubjectProfile]) -> frozenset[str]:
    """Use the profile branch, not the vocabulary feature (user 2026-11-30)."""
    return frozenset(subject for subject, profile in profiles.items()
                     if profile.study_mode == "cards")


def plan_card_subjects(
    plan: Mapping[str, Any], profiles: Mapping[str, SubjectProfile],
) -> Collection[str]:
    """Use a checked plan's snapshot; only legacy plans depend on current profiles."""
    if plan["schema_version"] in (2, 3):
        return plan["card_subjects"]
    return card_subject_ids(profiles)


def subject_blocks(plan: Mapping[str, Any], subject_id: str) -> Sequence[Mapping[str, Any]]:
    """The original block list of one subject in a checked plan."""
    return _subject_entry(plan, subject_id)["blocks"]


def _subject_entry(plan: Mapping[str, Any], subject_id: str) -> Mapping[str, Any]:
    if not isinstance(plan, Mapping):
        raise ContractError("expected a slider plan", "plan")
    for entry in plan["subjects"]:
        if entry["subject_id"] == subject_id:
            return entry
    raise ContractError("subject is not in the slider plan", "subject_id")


def subject_block_kinds(plan: Mapping[str, Any], subject_id: str) -> list[str]:
    """The expected saved block kinds of one subject (stage intent §3.1)."""
    entry = _subject_entry(plan, subject_id)
    return _subject_block_kinds(plan, entry)


def _subject_block_kinds(plan: Mapping[str, Any], entry: Mapping[str, Any]) -> list[str]:
    count = plan["planned_days"]
    if entry["subject_id"] in plan.get("card_subjects", ()):
        return ["learn"] * count
    if plan["schema_version"] == 3:
        pattern = entry["pattern"]
        if pattern["kind"] == "review_only":
            return ["review"] * count
        if pattern["kind"] == "cycle":
            learn, review = pattern["learn"], pattern["review"]
            return ["learn" if seq % (learn + review) < learn else "review"
                    for seq in range(count)]
    learning = plan["learning_days"]
    return ["learn"] * learning + ["review"] * (count - learning)


def relay_window(plan: Mapping[str, Any], subject_id: str) -> int:
    """How many learning blocks of a subject can be filled by relay (stage intent §6)."""
    entry = _subject_entry(plan, subject_id)
    if plan["schema_version"] != 3:
        return plan["learning_days"]
    if subject_id in plan["card_subjects"]:
        return plan["planned_days"]
    if entry["learn_scope"]["source"] != "tree_next":
        return 0
    return _subject_block_kinds(plan, entry).count("learn")


def effective_block(
    plan: Mapping[str, Any], subject_id: str, seq: int, *, cards: bool,
) -> Mapping[str, Any]:
    """Resolve an available position without changing its saved accounting index.

    Only a v1 cards review position borrows its teaching item and scope from the last
    learning block. Consumers of historical issues keep the original no-batch review.
    """
    blocks = subject_blocks(plan, subject_id)
    if type(seq) is not int or not 0 <= seq < len(blocks):
        raise ContractError("slider_seq is outside the subject's blocks", subject_id)
    block = blocks[seq]
    if not cards or plan["schema_version"] != 1 or block["kind"] != "review":
        return block
    teaching = blocks[plan["learning_days"] - 1]
    return {**block, "kind": "learn", "scope": teaching["scope"],
            "teaching_item_index": teaching["stage_item_index"]}


def stage_blocks_finished(done: Mapping[str, bool], cards: Collection[str]) -> bool:
    """Inside the window, only lesson subjects decide completion (never an empty set)."""
    lessons = [finished for subject, finished in done.items() if subject not in cards]
    return bool(lessons) and all(lessons)
