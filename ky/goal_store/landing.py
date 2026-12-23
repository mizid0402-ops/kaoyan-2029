"""goal_store frozen-plan landing; see ``contracts/goal_store.md``.

Public interfaces: prepare_day_plan and resume_goal_unit.
"""

from __future__ import annotations

import json
from pathlib import Path

from ky.models import ContractError
from ky.unit_landing import FileTarget, UnitKey, file_item, prepare_unit, resume_unit

from .layout import _plan_path


def _target(store_root: Path) -> FileTarget:
    def resolve(target):
        name = target.get("name")
        if not isinstance(name, str) or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ContractError("invalid target path", "target.name")
        root = store_root.resolve()
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise ContractError("target is outside store root", "target.name")
        return path

    return FileTarget(resolve)


def _root(landing_root: Path | None, store_root: Path) -> Path:
    if landing_root is not None and not isinstance(landing_root, Path):
        raise ContractError("expected a Path or None", "landing_root")
    return landing_root if landing_root is not None else store_root / "landings"


def prepare_day_plan(store_root: Path, plan, *, landing_root: Path | None = None) -> UnitKey:
    """Freeze a goal_daily plan as deterministic JSON in an M64 unit."""
    from ky.goal_daily import DayPlan, day_plan_to_mapping

    if not isinstance(plan, DayPlan):
        raise ContractError("expected a DayPlan", "plan")
    mapping = day_plan_to_mapping(plan)
    data = (json.dumps(mapping, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
        "utf-8",
    )
    path = _plan_path(store_root, plan.subject_id, plan.as_of)
    unit = UnitKey("goal", (plan.subject_id, "plan", plan.as_of.isoformat()))
    prepare_unit(_root(landing_root, store_root), unit,
                 [file_item("store", str(path.relative_to(store_root)), data, previous=None)],
                 {"file": _target(store_root)})
    return unit


def resume_goal_unit(
    store_root: Path, unit: UnitKey, *, landing_root: Path | None = None, dry_run: bool = False,
):
    """Replay one prepared goal unit against paths under ``store_root``."""
    if not isinstance(store_root, Path):
        raise ContractError("expected a Path", "store_root")
    if not isinstance(unit, UnitKey):
        raise ContractError("expected a UnitKey", "unit")
    return resume_unit(_root(landing_root, store_root), unit, {"file": _target(store_root)},
                       dry_run=dry_run)
