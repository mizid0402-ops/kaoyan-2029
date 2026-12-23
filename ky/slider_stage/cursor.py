"""M54 block cursor and backlog; see contracts/slider_stage.md (spec 4.1, 2.6).

Pure functions over a plan returned by ``load_slider_plan``. The cursor is the number of
the next block a subject takes; it is derived from the subject's previous lesson (the
caller reads M36 and M45 and passes the facts in), never stored.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Mapping, Sequence

from ky.models import ContractError

from .blocks import effective_block, subject_blocks
from .common import require_int, require_iso_day

__all__ = ["backlog", "next_block"]

_STATUSES = ("studied", "not_studied", "no_previous")


def _previous_seq(value: object) -> int:
    """The one ``slider_seq`` of the previous lesson's tasks for this subject.

    ``value`` is that seq, or the seqs of every non-supplement task the subject had that
    day (``None`` for a task without one). No seq, or two different seqs, is inconsistent
    data and is refused rather than guessed (spec 4.1).
    """
    values = value if isinstance(value, (list, tuple)) else [value]
    distinct = {require_int(seq, "previous_seq", minimum=0) for seq in values if seq is not None}
    if not distinct:
        raise ContractError("the previous lesson of this stage has no slider_seq",
                            "previous_seq")
    if len(distinct) > 1:
        raise ContractError("the previous lesson has two different slider_seq values",
                            "previous_seq")
    return distinct.pop()


def next_block(
    plan: Mapping[str, Any],
    subject_id: str,
    *,
    status: str,
    previous_stage_key: str | None,
    previous_seq: int | Sequence[int | None] | None,
    cards: bool = False,
    previous_issued_batch: bool | None = None,
) -> int:
    """The block the subject takes next; a value >= its block count means it is done.

    A previous lesson of another stage (or none) starts at block 0; of this stage, a lesson
    judged ``studied`` moves on one block, ``not_studied`` repeats the same block.
    A legacy cards review that was already issued cannot be reused as a batch position.
    """
    blocks = subject_blocks(plan, subject_id)
    if status not in _STATUSES:
        raise ContractError(f"expected one of {list(_STATUSES)}", "status")
    if previous_stage_key is not None and not isinstance(previous_stage_key, str):
        raise ContractError("expected a stage key or None", "previous_stage_key")
    if previous_stage_key != plan["stage_key"]:
        return 0
    seq = _previous_seq(previous_seq)
    if seq >= len(blocks):
        raise ContractError("previous_seq is outside the subject's blocks", "previous_seq")
    if previous_issued_batch is False and effective_block(
            plan, subject_id, seq, cards=cards) is not blocks[seq]:
        # An already issued v1 review is historical, not a newly available batch slot.
        return seq + 1
    if status == "studied":
        return seq + 1
    if status == "not_studied":
        return seq
    raise ContractError("a lesson of this stage cannot have status no_previous", "status")


def backlog(plan: Mapping[str, Any], cursors: Mapping[str, int]) -> dict[str, Any]:
    """Remaining learning blocks; review blocks are only counted (stage intent §4.1).

    ``cursors`` maps every plan subject to its ``next_block`` value.
    """
    if not isinstance(plan, Mapping):
        raise ContractError("expected a slider plan", "plan")
    if not isinstance(cursors, Mapping):
        raise ContractError("expected a cursor mapping", "cursors")
    subject_ids = [entry["subject_id"] for entry in plan["subjects"]]
    if set(cursors) != set(subject_ids):
        raise ContractError("cursors must cover exactly the plan's subjects", "cursors")
    start = require_iso_day(plan["start"], "plan.start")
    rows = []
    for subject_id in subject_ids:
        blocks = subject_blocks(plan, subject_id)
        cursor = require_int(cursors[subject_id], f"cursors.{subject_id}", minimum=0)
        if cursor > len(blocks):
            raise ContractError("cursor is beyond the subject's blocks", f"cursors.{subject_id}")
        remaining = _remaining_learning_blocks(plan, blocks, cursor)
        rows.append({
            "subject_id": subject_id,
            "next_seq": cursor,
            "learn_blocks": [_backlog_block(block, start) for block in remaining],
            "review_blocks_left": sum(block["kind"] == "review" for block in blocks[cursor:]),
        })
    return {"stage_key": plan["stage_key"], "subjects": rows}


def _remaining_learning_blocks(
    plan: Mapping[str, Any], blocks: Sequence[Mapping[str, Any]], cursor: int,
) -> Sequence[Mapping[str, Any]]:
    if plan.get("schema_version") == 3:
        return [block for block in blocks[cursor:] if block["kind"] == "learn"]
    return blocks[cursor:plan["learning_days"]]


def _backlog_block(block: Mapping[str, Any], start: date) -> dict[str, Any]:
    # planned_date is where the block sits without any sliding, for people and for the
    # source_date of relay rows (spec 2.6).
    return {"seq": block["seq"], "scope": block["scope"],
            "planned_date": (start + timedelta(days=block["seq"])).isoformat()}
