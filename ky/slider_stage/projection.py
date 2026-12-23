"""M54 projection onto the dated outline; see contracts/slider_stage.md (spec 4.4, 2.4).

The block list is the source of truth; the M42 outline is only its date projection. These
functions only compute: ``baseline_outline`` is the original outline of a plan with no
sliding, ``slider_revisions`` the rows that lay each subject's remaining blocks onto
D, D+1, ... (the caller, M53, writes them). The row-merge rule is copied from M53's
continuation shift, so a subject that is not projected keeps the target row's own value.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Collection, Mapping, Sequence

from ky.models import ContractError

from .blocks import effective_block, subject_blocks
from .common import require_int, require_iso_day, require_text

__all__ = ["baseline_outline", "slider_revisions"]


def baseline_outline(plan: Mapping[str, Any], title: str) -> dict[str, Any]:
    """The M42 baseline outline of ``plan``: planned days, every subject on every day.

    The outline covers the planned days only; the buffer has no row until a subject slides
    into it (U3).
    """
    require_text(title, "title")
    if not isinstance(plan, Mapping):
        raise ContractError("expected a slider plan", "plan")
    start = require_iso_day(plan["start"], "plan.start")
    days = []
    for offset in range(plan["planned_days"]):
        subjects = [{"subject_id": entry["subject_id"],
                     "scope": entry["blocks"][offset]["scope"]} for entry in plan["subjects"]]
        days.append({"date": (start + timedelta(days=offset)).isoformat(),
                     "subjects": subjects})
    return {"stage_key": plan["stage_key"], "title": title,
            "start": plan["start"], "end_exclusive": plan["planned_end_exclusive"],
            "days": days}


def slider_revisions(
    plan: Mapping[str, Any],
    outline: Mapping[str, Any],
    day: date,
    cursors: Mapping[str, int],
    *,
    skipped: Collection[str] = (),
    card_subjects: Collection[str] = (),
) -> list[dict[str, Any]]:
    """Target rows ``{date, subjects}`` for D = ``day`` and the days after it.

    ``cursors`` maps each projected subject to its ``next_block`` value; subjects missing
    from it keep the target rows' own values. A ``skipped`` subject (``mode: none`` or
    ``slider_skip``) takes no block today, so its blocks start on D+1 and it is removed from
    D. Rows stop at the last day on which some subject still has a block and at the window
    end. A D row that would be left with no subject is not written (spec 4.2).
    """
    blocks = _projected_blocks(plan, outline, day, cursors, skipped)
    rows = {str(row["date"]): row for row in outline["days"]}
    order = _subject_order(outline["days"], [entry["subject_id"] for entry in plan["subjects"]])
    window_end = require_iso_day(plan["window_end_exclusive"], "plan.window_end_exclusive")
    # A skipped subject's block k lands one day later than an active subject's.
    delay = {subject_id: 1 if subject_id in skipped else 0 for subject_id in blocks}
    last = max((len(blocks[sid]) - 1 - cursors[sid] + delay[sid] for sid in blocks),
               default=-1)
    revisions = []
    for position in range(min(last, (window_end - day).days - 1) + 1):
        target = (day + timedelta(days=position)).isoformat()
        existing = rows.get(target)
        scopes = _row_scopes(existing)
        for subject_id, own_blocks in blocks.items():
            index = cursors[subject_id] + position - delay[subject_id]
            # Before its delayed start a skipped subject has nothing on the row; the block
            # before the cursor is not its block (it was taken by an earlier day).
            if position >= delay[subject_id] and index < len(own_blocks):
                block = effective_block(plan, subject_id, index,
                                        cards=subject_id in card_subjects)
                scopes[subject_id] = block["scope"]
            else:
                scopes.pop(subject_id, None)
        subjects = _ordered_subjects(existing, scopes, order)
        if subjects:
            revisions.append({"date": target, "subjects": subjects})
        elif position > 0 and existing is not None:
            # v1 plans give every subject N blocks, so this cannot happen; refuse rather
            # than leave a row that M42 would reject (spec 4.4).
            raise ContractError("a projected target day would have no subject", target)
    return revisions


def _projected_blocks(
    plan: Mapping[str, Any],
    outline: Mapping[str, Any],
    day: date,
    cursors: Mapping[str, int],
    skipped: Collection[str],
) -> dict[str, Sequence[Mapping[str, Any]]]:
    if not isinstance(plan, Mapping) or not isinstance(outline, Mapping):
        raise ContractError("expected a slider plan and an outline", "plan")
    if outline.get("stage_key") != plan["stage_key"]:
        raise ContractError("outline belongs to another stage", "outline.stage_key")
    if not isinstance(day, date):
        raise ContractError("expected a date", "day")
    if not isinstance(cursors, Mapping):
        raise ContractError("expected a cursor mapping", "cursors")
    blocks = {}
    for subject_id, cursor in cursors.items():
        blocks[subject_id] = subject_blocks(plan, subject_id)
        if require_int(cursor, f"cursors.{subject_id}", minimum=0) > len(blocks[subject_id]):
            raise ContractError("cursor is beyond the subject's blocks", f"cursors.{subject_id}")
    if not set(skipped) <= set(blocks):
        raise ContractError("skipped subjects must have a cursor", "skipped")
    return blocks


def _row_scopes(row: Mapping[str, Any] | None) -> dict[str, str]:
    if row is None:
        return {}
    return {entry["subject_id"]: entry["scope"] for entry in row["current_subjects"]}


def _subject_order(rows: Sequence[Mapping[str, Any]], plan_subjects: Sequence[str]) -> list[str]:
    """Subjects in order of first appearance in the outline, then any only the plan has."""
    order: list[str] = []
    for row in rows:
        for entry in row["subjects"]:
            if entry["subject_id"] not in order:
                order.append(entry["subject_id"])
    return order + [subject_id for subject_id in plan_subjects if subject_id not in order]


def _ordered_subjects(
    existing: Mapping[str, Any] | None,
    scopes: Mapping[str, str],
    order: Sequence[str],
) -> list[dict[str, str]]:
    """Keep the existing row's order; a subject new to the row goes in at its place in
    the outline-wide order, so {a, c} plus b gives {a, b, c}."""
    kept = ([entry["subject_id"] for entry in existing["current_subjects"]
             if entry["subject_id"] in scopes] if existing is not None else [])
    for subject_id in order:
        if subject_id not in scopes or subject_id in kept:
            continue
        rank = order.index(subject_id)
        place = next((index for index, other in enumerate(kept)
                      if order.index(other) > rank), len(kept))
        kept.insert(place, subject_id)
    return [{"subject_id": subject_id, "scope": scopes[subject_id]} for subject_id in kept]
