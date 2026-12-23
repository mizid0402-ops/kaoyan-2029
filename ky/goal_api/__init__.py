"""goal_api read-only JSON adapter (contracts/goal_api.md).

Public ports: errors, DayView, frozen-store loaders and versioned projections.
"""

from .errors import DayNotFound, GoalApiError, InvalidDay, InvalidFrozenData, StoreReadFailed
from .loader import DayView, list_subject_days, load_day_view
from .projection import project_context, project_day, project_days

__all__ = [
    "DayNotFound", "DayView", "GoalApiError", "InvalidDay", "InvalidFrozenData",
    "StoreReadFailed", "list_subject_days", "load_day_view", "project_context",
    "project_day", "project_days",
]
