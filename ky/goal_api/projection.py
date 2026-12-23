"""goal_api pure JSON projections (contracts/goal_api.md).

Public ports: project_context, project_days and project_day.
"""

from collections.abc import Sequence
from copy import deepcopy
from datetime import date

from .errors import InvalidDay, InvalidFrozenData
from .loader import DayView


def _dates(subject_id: str, days: Sequence[date]) -> list[str]:
    if not isinstance(subject_id, str) or not subject_id.strip():
        raise InvalidFrozenData("expected non-empty text", "subject_id")
    if not isinstance(days, Sequence) or any(type(day) is not date for day in days):
        raise InvalidDay("expected a sequence of dates")
    return [day.isoformat() for day in sorted(days)]


def project_context(
    *, subject_id: str, days: Sequence[date], default_day: date | None = None,
) -> dict[str, object]:
    """Project the subject and effective default date for the read-only client."""
    if default_day is not None and type(default_day) is not date:
        raise InvalidDay("expected a date or None")
    dates = _dates(subject_id, days)
    latest = dates[-1] if dates else None
    return {
        "api_version": 1, "subject_id": subject_id,
        "default_day": default_day.isoformat() if default_day is not None else latest,
        "latest_day": latest, "day_count": len(dates), "read_only": True,
    }


def project_days(*, subject_id: str, days: Sequence[date]) -> dict[str, object]:
    """Project ascending available dates."""
    return {"api_version": 1, "subject_id": subject_id, "days": _dates(subject_id, days)}


def _pick(row: dict, keys: tuple[str, ...]) -> dict[str, object]:
    return {key: deepcopy(row.get(key)) for key in keys}


def _practice(spec: dict) -> dict[str, object]:
    result = _pick(spec, (
        "mode", "focus_action", "focus_condition", "focus_pass_anchor", "focus_state",
        "target_id",
    ))
    result["probes"] = [_pick(probe, (
        "requirement_id", "knowledge_point_id", "action", "condition", "pass_anchor",
        "state", "why",
    )) for probe in spec.get("probes", [])]
    return result


def _lesson(row: dict | None) -> dict[str, object] | None:
    if row is None:
        return None
    blocks = row.get("lesson_blocks")
    order = ["concept", "principle", "worked_example", "transfer_and_pitfalls"]
    if (not isinstance(blocks, list)
            or any(not isinstance(block, dict) for block in blocks)
            or [block.get("id") for block in blocks] != order):
        raise InvalidFrozenData("expected four ordered lesson blocks", "lesson_blocks")
    if any(not isinstance(block.get("content"), str) for block in blocks):
        raise InvalidFrozenData("expected str", "lesson_blocks.content")
    result = _pick(row, ("variant_id", "prompt", "pass_criterion"))
    result["lesson_blocks"] = [_pick(block, ("id", "content"))
                               for block in blocks]
    if "probe_prompts" in row:
        result["probe_prompts"] = [_pick(probe, ("requirement_id", "prompt"))
                                   for probe in row["probe_prompts"]]
    return result


def _training_items(view: DayView) -> list[dict[str, object]]:
    draft_rows = {} if view.draft is None else {
        row["requirement_id"]: row for row in view.draft["items"]
    }
    result = []
    for row in view.plan["training_items"]:
        item = _pick(row, (
            "requirement_id", "knowledge_point_id", "channel", "kind", "estimated_minutes",
            "reason",
        ))
        item["practice"] = _practice(row["practice_spec"])
        item["lesson"] = _lesson(draft_rows.get(row["requirement_id"]))
        result.append(item)
    return result


def project_day(view: DayView) -> dict[str, object]:
    """Project explicit display fields from a loaded day, detached from its data."""
    if not isinstance(view, DayView):
        raise InvalidFrozenData("expected a DayView", "view")
    plan = view.plan
    pacing = plan.get("deadline_pacing")
    return {
        "api_version": 1, "subject_id": view.subject_id, "day": view.day.isoformat(),
        "plan_id": plan["plan_id"], "stage_id": plan["current_stage_id"],
        "budget": {
            "available_minutes": plan["available_minutes"],
            "allocated_minutes": plan["total_allocated_minutes"],
            "unused_minutes": plan["unused_minutes"],
        },
        "pacing": None if pacing is None else _pick(pacing, (
            "deadline", "mode", "remaining_total_days", "remaining_plan_days", "buffer_days",
            "remaining_requirement_count", "remaining_requirement_minutes",
            "recommended_daily_minutes", "min_daily_minutes", "budget_source", "pace_status",
            "gap_minutes",
        )),
        "channels": [{"id": row["channel"], **_pick(row, (
            "allocated_minutes", "selected_ids", "deferred_ids",
        ))} for row in plan["channels"]],
        "training_items": _training_items(view),
        "review_items": deepcopy(plan.get("review_selected", [])),
        "card_items": deepcopy(plan.get("card_selected", [])),
        "excluded_unchecked_targets": deepcopy(plan.get("excluded_unchecked_targets", [])),
        "receipt": {
            "available": view.template_text is not None, "template_text": view.template_text,
            "structured": deepcopy(view.template_data),
        },
    }
