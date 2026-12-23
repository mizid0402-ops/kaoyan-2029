"""goal_api frozen-store reader (contracts/goal_api.md).

Public ports: DayView, list_subject_days and load_day_view.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
import math
from pathlib import Path
from typing import Any

from ky.models import ContractError, load_yaml_text

from .errors import DayNotFound, InvalidDay, InvalidFrozenData, StoreReadFailed


@dataclass(frozen=True)
class DayView:
    subject_id: str
    day: date
    plan: dict[str, Any]
    draft: dict[str, Any] | None
    template_text: str | None
    template_data: dict[str, Any] | None = None


def _days_dir(store_root: Path, subject_id: str) -> Path:
    if not isinstance(store_root, Path):
        raise InvalidFrozenData("expected a Path", "store_root")
    if not isinstance(subject_id, str) or not subject_id.strip():
        raise InvalidFrozenData("expected non-empty text", "subject_id")
    if "/" in subject_id or "\\" in subject_id or ".." in subject_id or subject_id == ".":
        raise InvalidFrozenData("invalid path segment", "subject_id")
    return store_root / "subjects" / subject_id / "days"


def list_subject_days(store_root: Path, *, subject_id: str) -> tuple[date, ...]:
    """Return ascending ISO dates with a frozen plan, or an empty tuple."""
    root = _days_dir(store_root, subject_id)
    days = []
    try:
        if not root.is_dir():
            return ()
        for entry in root.iterdir():
            if not entry.is_dir() or not (entry / "plan.json").is_file():
                continue
            try:
                parsed = date.fromisoformat(entry.name)
            except ValueError:
                continue
            if parsed.isoformat() == entry.name:
                days.append(parsed)
    except OSError as exc:
        raise StoreReadFailed(str(exc), root.as_posix()) from exc
    return tuple(sorted(days))


def _read_text(path: Path, *, optional: bool = False) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        if optional:
            return None
        raise DayNotFound(path=path.as_posix()) from exc
    except UnicodeError as exc:
        raise InvalidFrozenData(str(exc), path.as_posix()) from exc
    except OSError as exc:
        raise StoreReadFailed(str(exc), path.as_posix()) from exc


def _mapping(raw: object, source: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise InvalidFrozenData("expected an object", source)
    return raw


def _read_json(path: Path, *, optional: bool = False) -> dict[str, Any] | None:
    text = _read_text(path, optional=optional)
    if text is None:
        return None
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise InvalidFrozenData(f"invalid JSON: {exc}", path.as_posix()) from exc
    return _mapping(raw, path.as_posix())


def _fields(row: dict, fields: tuple[str, ...], expected: type, source: str) -> None:
    for key in fields:
        if type(row.get(key)) is not expected:
            raise InvalidFrozenData(f"expected {expected.__name__}", f"{source}.{key}")


def _rows(raw: object, source: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise InvalidFrozenData("expected a list", source)
    for index, row in enumerate(raw):
        _mapping(row, f"{source}[{index}]")
    return raw


def _validate_plan(plan: dict, source: str) -> None:
    _fields(plan, ("plan_id", "subject_id", "as_of", "current_stage_id"), str, source)
    _fields(plan, ("available_minutes", "total_allocated_minutes", "unused_minutes"),
            int, source)
    for index, row in enumerate(_rows(plan.get("channels"), f"{source}.channels")):
        path = f"{source}.channels[{index}]"
        _fields(row, ("channel",), str, path)
        _fields(row, ("allocated_minutes",), int, path)
        _fields(row, ("selected_ids", "deferred_ids"), list, path)
    for index, row in enumerate(_rows(plan.get("training_items"), f"{source}.training_items")):
        path = f"{source}.training_items[{index}]"
        _fields(row, ("requirement_id", "knowledge_point_id", "channel", "kind"), str, path)
        _fields(row, ("estimated_minutes",), int, path)
        spec = _mapping(row.get("practice_spec"), f"{path}.practice_spec")
        _rows(spec.get("probes", []), f"{path}.practice_spec.probes")
    for key in ("review_selected", "card_selected"):
        _rows(plan.get(key, []), f"{source}.{key}")
    if not isinstance(plan.get("excluded_unchecked_targets", []), list):
        raise InvalidFrozenData("expected a list", f"{source}.excluded_unchecked_targets")
    pacing = plan.get("deadline_pacing")
    if pacing is not None:
        path = f"{source}.deadline_pacing"
        _mapping(pacing, path)
        _fields(pacing, ("deadline", "mode", "budget_source", "pace_status"), str, path)
        _fields(pacing, (
            "remaining_total_days", "remaining_plan_days", "buffer_days",
            "remaining_requirement_count", "remaining_requirement_minutes",
            "recommended_daily_minutes", "min_daily_minutes", "gap_minutes",
        ), int, path)


def _validate_draft(draft: dict, plan: dict, source: str) -> None:
    if draft.get("plan_id") != plan["plan_id"]:
        raise InvalidFrozenData("draft plan_id does not match plan", f"{source}.plan_id")
    identifiers = []
    for index, row in enumerate(_rows(draft.get("items"), f"{source}.items")):
        path = f"{source}.items[{index}]"
        _fields(row, ("requirement_id", "variant_id", "prompt", "pass_criterion"), str, path)
        identifiers.append(row["requirement_id"])
        # M1: historical HTML deliveries may contain only a single explanation.
        if "lesson_blocks" in row:
            blocks = _rows(row["lesson_blocks"], f"{path}.lesson_blocks")
            order = ["concept", "principle", "worked_example", "transfer_and_pitfalls"]
            if [block.get("id") for block in blocks] != order:
                raise InvalidFrozenData("expected four ordered lesson blocks", path)
            for block in blocks:
                _fields(block, ("id", "content"), str, f"{path}.lesson_blocks")
        if "probe_prompts" in row:
            for probe in _rows(row["probe_prompts"], f"{path}.probe_prompts"):
                _fields(probe, ("requirement_id", "prompt"), str, f"{path}.probe_prompts")
    expected = [row["requirement_id"] for row in plan["training_items"]]
    if sorted(identifiers) != sorted(expected):
        raise InvalidFrozenData("draft requirements do not match plan", f"{source}.items")


def _template_value(raw: object, source: str) -> Any:
    # YAML timestamps are native dates. The JSON port exposes their ISO representation.
    if isinstance(raw, date):
        return raw.isoformat()
    if isinstance(raw, dict):
        if any(not isinstance(key, str) for key in raw):
            raise InvalidFrozenData("expected text keys", source)
        return {key: _template_value(value, f"{source}.{key}") for key, value in raw.items()}
    if isinstance(raw, list):
        return [_template_value(value, source) for value in raw]
    if raw is None or type(raw) in (str, bool, int):
        return raw
    if type(raw) is float and math.isfinite(raw):
        return raw
    raise InvalidFrozenData("expected a JSON-serializable value", source)


def _read_template(path: Path) -> tuple[str | None, dict[str, Any] | None]:
    text = _read_text(path, optional=True)
    if text is None:
        return None, None
    source = path.as_posix()
    try:
        data = _mapping(load_yaml_text(text, source=source), source)
    except ContractError as exc:
        raise InvalidFrozenData(exc.message, exc.path) from exc
    except ValueError as exc:
        raise InvalidFrozenData(f"invalid YAML value: {exc}", source) from exc
    _rows(data.get("attempts"), f"{source}.attempts")
    return text, _template_value(data, source)


def load_day_view(store_root: Path, *, subject_id: str, day: date) -> DayView:
    """Read and validate one frozen day without changing the store."""
    if type(day) is not date:
        raise InvalidDay("expected a date")
    day_dir = _days_dir(store_root, subject_id) / day.isoformat()
    plan_path = day_dir / "plan.json"
    plan = _read_json(plan_path)
    _validate_plan(plan, plan_path.as_posix())
    draft_path = day_dir / "draft_accepted.json"
    draft = _read_json(draft_path, optional=True)
    if draft is None:
        draft_path = day_dir / "draft.json"
        draft = _read_json(draft_path, optional=True)
    if draft is not None:
        _validate_draft(draft, plan, draft_path.as_posix())
    text, data = _read_template(day_dir / "response_template.yaml")
    return DayView(subject_id, day, plan, draft, text, data)
