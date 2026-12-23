"""goal_daily records (contracts/goal_daily.md).

Public ports: ChannelItem, ChannelBudget, PlannedTrainingItem, DeadlinePacing and DayPlan.
"""

from dataclasses import dataclass
from datetime import date

from ky.training_selection import PracticeSpec


@dataclass(frozen=True)
class ChannelItem:
    item_id: str
    source_module: str
    estimated_minutes: int


@dataclass(frozen=True)
class ChannelBudget:
    channel: str
    allocated_minutes: int
    selected_ids: tuple[str, ...]
    deferred_ids: tuple[str, ...]


@dataclass(frozen=True)
class PlannedTrainingItem:
    channel: str
    requirement_id: str
    knowledge_point_id: str
    kind: str
    estimated_minutes: int
    reason: str
    practice_spec: PracticeSpec


@dataclass(frozen=True)
class DeadlinePacing:
    deadline: date
    mode: str
    remaining_total_days: int
    remaining_plan_days: int
    buffer_days: int
    remaining_requirement_count: int
    remaining_requirement_minutes: int
    recommended_daily_minutes: int
    min_daily_minutes: int
    budget_source: str
    pace_status: str
    gap_minutes: int


@dataclass(frozen=True)
class DayPlan:
    plan_id: str
    subject_id: str
    as_of: date
    graph_id: str
    graph_revision: int
    ladder_id: str
    ladder_revision: int
    current_stage_id: str
    available_minutes: int
    total_allocated_minutes: int
    unused_minutes: int
    checked_target_ids: tuple[str, ...]
    excluded_unchecked_targets: tuple[str, ...]
    channels: tuple[ChannelBudget, ...]
    review_selected: tuple[ChannelItem, ...]
    card_selected: tuple[ChannelItem, ...]
    training_items: tuple[PlannedTrainingItem, ...]
    deadline_pacing: DeadlinePacing | None = None
