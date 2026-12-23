"""M61 plan-related state sources; see ``contracts/state_sources.md`` and
``contracts/learning_state.md``.

Public interface: ``DayPlanStateSources`` and ``read_plan_state_sources``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from ky.file_io.records import StorageError
from ky.freeze.event_store import FreezeEventStore
from ky.freeze.port import FreezeEvent
from ky.plan_store.day import DayPlanRecord, DayPlanStore
from ky.schedule.completion import CompletionEvent
from ky.schedule.completion_store import CompletionStore

__all__ = ["DayPlanStateSources", "read_plan_state_sources"]


@dataclass(frozen=True)
class DayPlanStateSources:
    """Current M61 planning facts and hashes of the exact bytes parsed for them."""

    plans: tuple[DayPlanRecord, ...]
    completions: tuple[CompletionEvent, ...]
    freeze_events: tuple[FreezeEvent, ...]
    sources: Mapping[str, str]


def read_plan_state_sources(root: str | Path) -> DayPlanStateSources:
    """Read current plans and recorded events once, with hashes of their parsed bytes."""
    root = Path(root)
    if root.exists() and not root.is_dir():
        # An existing non-directory is an invalid registered path, not an empty store
        # (sol round 136, M2).
        raise StorageError("store root is not a directory", root.as_posix())
    if not root.exists():
        return DayPlanStateSources((), (), (), MappingProxyType({}))
    files = sorted(path for path in root.rglob("*") if path.is_file())
    manifest_candidates = [
        path for path in files if path.name == "day_plans_manifest.yaml"
    ]
    manifest_paths = []
    for path in manifest_candidates:
        if not _is_day_plan_manifest_path(root, path):
            raise StorageError("day-plan manifest is not at its store path", path.as_posix())
        manifest_paths.append(path)
    completion_paths = [
        path for path in files
        if path.name.startswith("completion--") and path.suffix == ".yaml"
    ]
    freeze_root = root / "freeze"
    freeze_paths = [
        path for path in files
        if path.suffix == ".yaml" and freeze_root in path.parents
    ]
    sources: dict[str, str] = {}
    plans = DayPlanStore(root).read_plan_sources(manifest_paths, sources)
    completions = CompletionStore(root).read_sources(completion_paths, sources)
    events = FreezeEventStore(root).read_sources(freeze_paths, sources)
    plans.sort(key=lambda item: item.plan.day)
    return DayPlanStateSources(
        tuple(plans), tuple(completions), tuple(events), MappingProxyType(sources)
    )


def _is_day_plan_manifest_path(root: Path, path: Path) -> bool:
    """Accept only the M11 ``<root>/<YYYY-MM>/`` manifest layout."""
    month_name = path.parent.name
    if (path.parent.parent != root or len(month_name) != 7
            or month_name[4] != "-" or not month_name[:4].isdigit()
            or not month_name[5:].isdigit()):
        return False
    year, month = int(month_name[:4]), int(month_name[5:])
    if not 1 <= month <= 12:
        return False
    return path == root / f"{year:04d}-{month:02d}" / "day_plans_manifest.yaml"
