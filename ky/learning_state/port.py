"""M61 learning-state snapshot; see ``contracts/learning_state.md``.

Public interfaces: ``LearningState`` and ``read_learning_state``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from types import MappingProxyType
from typing import Mapping

from ky.availability.port import load_availability_with_source
from ky.freeze.port import FreezeEvent, latch_active
from ky.models import ReviewItem
from ky.schedule.completion import CompletionEvent
from ky.schedule.planning import RoutePlan
from ky.learning_state.plan_sources import read_plan_state_sources
from ky.plan_store.day import DayPlanRecord
from ky.storage.review_shards import ReviewShardStore
from ky.plan_store.route import RoutePlanStore
from ky.workspace import Workspace


@dataclass(frozen=True)
class LearningState:
    review_items: tuple[ReviewItem, ...]
    day_plans: tuple[DayPlanRecord, ...]
    completions: tuple[CompletionEvent, ...]
    freeze_events: tuple[FreezeEvent, ...]
    route: RoutePlan | None
    availability: Mapping[date, int]
    state_inputs: Mapping[str, str]
    freeze_events_latched: bool


def read_learning_state(workspace: Workspace) -> LearningState:
    """Read all registered state through its public source ports exactly once."""
    queue = ReviewShardStore(workspace.write_target("state.review_queue"))
    plans = read_plan_state_sources(workspace.write_target("state.plans"))
    queue_sources = queue.read_state_sources()
    route = None
    route_sources: Mapping[str, str] = {}
    if workspace.routes is not None:
        route_result = RoutePlanStore(workspace.write_target("state.routes")).read_state_sources()
        route = route_result.route
        route_sources = route_result.sources
    availability: Mapping[date, int] = MappingProxyType({})
    availability_sources: dict[str, str] = {}
    if workspace.availability is not None:
        path = workspace.write_target("state.availability")
        source = load_availability_with_source(path)
        availability = source.availability.days
        availability_sources[path.name] = source.sha256

    sources: dict[str, str] = {}
    _add_sources(sources, "state.review_queue", queue_sources.sources)
    _add_sources(sources, "state.plans", plans.sources)
    _add_sources(sources, "state.routes", route_sources)
    _add_sources(sources, "state.availability", availability_sources)
    return LearningState(
        review_items=queue_sources.items,
        day_plans=plans.plans,
        completions=plans.completions,
        freeze_events=plans.freeze_events,
        route=route,
        availability=availability,
        state_inputs=MappingProxyType(dict(sorted(sources.items()))),
        freeze_events_latched=latch_active(plans.freeze_events),
    )


def _add_sources(target: dict[str, str], key: str, sources: Mapping[str, str]) -> None:
    for path, digest in sources.items():
        target[f"{key}/{path}"] = digest
