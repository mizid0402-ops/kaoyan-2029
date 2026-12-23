"""goal_store paths and frozen daily-plan JSON layout; see ``contracts/goal_store.md``.

Public interface: load_day_plan_mapping.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from ky.models import ContractError

from .model import _identifier


def _store_path(store_root: Path) -> Path:
    if not isinstance(store_root, Path):
        raise ContractError("expected a Path", "store_root")
    return store_root


def validate_store_root(store_root: Path) -> Path:
    """Validate the public store-root argument before any path construction."""
    return _store_path(store_root)


def _subject_path(store_root: Path, subject_id: str) -> Path:
    root = _store_path(store_root)
    identifier = _identifier(subject_id, "subject_id")
    return root / "subjects" / identifier


def _decision_directory(store_root: Path, subject_id: str) -> Path:
    return _subject_path(store_root, subject_id) / "stage_decisions"


def _day_directory(store_root: Path, subject_id: str, day: date) -> Path:
    if type(day) is not date:
        raise ContractError("expected a date", "day")
    return _subject_path(store_root, subject_id) / "days" / day.isoformat()


def _plan_path(store_root: Path, subject_id: str, day: date) -> Path:
    return _day_directory(store_root, subject_id, day) / "plan.json"


def load_day_plan_mapping(
    store_root: Path, *, subject_id: str, day: date,
) -> dict[str, object] | None:
    """Read the frozen JSON plan for one subject and day."""
    if type(day) is not date:
        raise ContractError("expected a date", "day")
    path = _plan_path(store_root, subject_id, day)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read day plan: {exc}", path.as_posix()) from exc
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise ContractError(f"invalid day plan JSON: {exc}", path.as_posix()) from exc
    if not isinstance(value, dict):
        raise ContractError("expected a JSON mapping", path.as_posix())
    return value
