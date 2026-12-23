"""goal_web offline HTML renderer backed by goal_api and goal_ui (contracts/goal_web.md).

Public interface: render_day_html.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from ky.goal_api import DayView, project_context, project_day, project_days
from ky.goal_ui import render_inline_html
from ky.models import ContractError


def render_day_html(view: DayView, *, days: Sequence[date] = ()) -> str:
    """Render one day into a self-contained offline HTML file sharing goal_ui."""
    if not isinstance(view, DayView):
        raise ContractError("expected a DayView", "view")
    effective_days = tuple(days) if days else (view.day,)
    context = project_context(
        subject_id=view.subject_id, days=effective_days, default_day=view.day,
    )
    days_payload = project_days(subject_id=view.subject_id, days=effective_days)
    day_payload = project_day(view)
    return render_inline_html(
        context=context, days_payload=days_payload, day_payload=day_payload,
    )
