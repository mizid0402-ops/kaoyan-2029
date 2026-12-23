"""M42 outline reading helpers; see contracts/stage_outline.md「大纲读取辅助」.

Read-only views of one saved outline: which outline covers a day for a stage key, a
subject's scope on a day, and the first day whose scope a subject has not consumed. They
moved here from M45 (``ky.daily_routine.common``) so that M45 and M53 read the outline
through the same functions instead of each keeping a copy.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from ky.models import ContractError
from ky.workspace import Workspace

from .port import load_stage_outlines

__all__ = ["outline_baseline_scope", "outline_scope", "stage_outline", "unconsumed_day"]


def stage_outline(
    workspace: Workspace,
    day: date,
    stage_key: str | None,
) -> dict[str, Any] | None:
    """Return the current stage outline that covers ``day`` for ``stage_key``.

    The pack and the outline shift both derive the unconsumed day U(s) and its
    scope from this one outline (design draft §2.2a), so they must not read the
    outline twice from different sources.
    """
    if stage_key is None:
        return None
    day_iso = day.isoformat()
    for outline in load_stage_outlines(workspace):
        if outline.get("stage_key") != stage_key:
            continue
        window = _outline_window(outline)
        if window is None:
            continue
        if window[0] <= day_iso < window[1]:
            return outline
    return None


def outline_scope(
    outline: dict[str, Any] | None,
    day: date,
    subject_id: str,
) -> str | None:
    """Return ``day``'s current scope for one subject in an outline."""
    if outline is None:
        return None
    day_iso = day.isoformat()
    for row in outline.get("days") or ():
        if not isinstance(row, dict) or row.get("date") != day_iso:
            continue
        return _scope_in(row.get("current_subjects"), subject_id)
    return None


def outline_baseline_scope(
    outline: dict[str, Any] | None,
    day: date,
    subject_id: str,
) -> str | None:
    """Return ``day``'s original (pre-revision) scope for one subject."""
    if outline is None:
        return None
    day_iso = day.isoformat()
    for row in outline.get("days") or ():
        if not isinstance(row, dict) or row.get("date") != day_iso:
            continue
        return _scope_in(row.get("subjects"), subject_id)
    return None


def unconsumed_day(
    outline: dict[str, Any] | None,
    previous_day: date | None,
    mode: str,
) -> date | None:
    """Return U(s), the first outline day whose scope the subject has not consumed.

    ``mode`` is the mode the subject will be submitted with: a reissue keeps the
    previous lesson's scope, a new task starts after it. ``None`` means the day
    falls outside the outline window and nothing can be shifted (design draft
    §2.2a/§2.3). The ``new`` / ``reissue`` values are M45's vocabulary; this function
    only computes with them.
    """
    if mode not in {"new", "reissue"}:
        raise ContractError("unknown subject mode", mode)
    if outline is None:
        return None
    window = _outline_window(outline)
    if window is None:
        return None
    start_iso, end_iso = window
    start = date.fromisoformat(start_iso)
    end = date.fromisoformat(end_iso)
    if previous_day is None:
        candidate = start
    elif mode == "reissue":
        candidate = previous_day
    else:
        candidate = previous_day + timedelta(days=1)
    if candidate < start:
        candidate = start
    if candidate >= end:
        return None
    return candidate


def _outline_window(outline: dict[str, Any]) -> tuple[str, str] | None:
    start = outline.get("start")
    end = outline.get("end_exclusive")
    if not isinstance(start, str) or not isinstance(end, str):
        raise ContractError("outline window is malformed", str(outline.get("outline_id")))
    return start, end


def _scope_in(entries: object, subject_id: str) -> str | None:
    for entry in entries or ():
        if not isinstance(entry, dict) or entry.get("subject_id") != subject_id:
            continue
        scope = entry.get("scope")
        if isinstance(scope, str) and scope:
            return scope
        return None
    return None
