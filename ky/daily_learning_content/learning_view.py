"""M36 learning view; see ``contracts/daily_learning_content.md``.

Public interface: ``load_learning_view``.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from ky.learning_context import planning_learning_context
from ky.today import load_today
from ky.workspace import Workspace

from .storage import load_daily_content


def load_learning_view(workspace: Workspace, day: date) -> dict[str, Any]:
    """Extend the M33 today view with the stage read model and the saved day."""
    view = load_today(workspace, day)
    context = planning_learning_context(workspace, day)
    if context is not None:
        _add_self_report_stage(workspace, day, context)
        view["learning_context"] = context
    if workspace.daily_learning_content is not None:
        view["daily_content"] = load_daily_content(workspace, day)
    return view


def _add_self_report_stage(workspace: Workspace, day: date, context: dict[str, Any]) -> None:
    if workspace.initial_stage is None:
        return
    # M37 imports this package at module level, so its port is imported on use.
    from ky.initial_stage import active_learning_stage

    diagnostic = context.get("diagnostics") or {}
    if diagnostic:
        stage = active_learning_stage(
            workspace, as_of=day, diagnostic_snapshot=diagnostic.get("active_stage_plan"),
        )
    else:
        stage = active_learning_stage(workspace, as_of=day)
    if stage is not None and stage.get("source_kind") == "self_report":
        context["active_learning_stage"] = stage
        context["initial_stage"] = stage
