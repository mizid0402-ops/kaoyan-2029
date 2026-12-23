"""goal_web loader exports backed by goal_api (contracts/goal_web.md).

Public interfaces: DayView, list_subject_days and load_day_view.
"""

from ky.goal_api import DayView, list_subject_days, load_day_view

__all__ = ["DayView", "list_subject_days", "load_day_view"]
