"""M64 unit plans and replay; see ``contracts/unit_landing.md``.

Public interfaces: UnitKey, Target, LandingResult, LandingConflict, prepare_unit,
resume_unit and open_units.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Protocol, Sequence

from ky.file_io.atomic import write_once_checked
from ky.models import ContractError

_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class UnitKey:
    namespace: str
    parts: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.parts:
            raise ContractError("expected at least one unit part", "unit.parts")
        for segment in (self.namespace, *self.parts):
            if not _SEGMENT.fullmatch(segment):
                raise ContractError(f"invalid unit segment {segment!r}", "unit")

    def as_text(self) -> str:
        return "/".join((self.namespace, *self.parts))

    @classmethod
    def parse(cls, text: str) -> UnitKey:
        namespace, *parts = text.split("/")
        return cls(namespace, tuple(parts))


class Target(Protocol):
    def observe(self, item: Mapping[str, Any]) -> Literal["before", "after", "other"]: ...
    def apply(self, item: Mapping[str, Any]) -> None: ...
    def describe(self, item: Mapping[str, Any]) -> str: ...


class LandingConflict(ContractError):
    """A target is neither replayable nor already in the expected state."""


@dataclass(frozen=True)
class LandingResult:
    unit: UnitKey
    outcomes: tuple[tuple[int, str], ...]
    done: bool


def _header(unit: UnitKey) -> dict[str, Any]:
    return {"schema_version": _SCHEMA_VERSION, "unit": unit.as_text()}


def _unit_dir(root: str | Path, unit: UnitKey) -> Path:
    return Path(root).joinpath(unit.namespace, *unit.parts)


def _json_bytes(record: Mapping[str, Any]) -> bytes:
    text = json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2)
    return (text + "\n").encode("utf-8")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ContractError(f"无效 JSON: {exc}", str(path)) from exc


def _validate_items(items: Sequence[Any], targets: Mapping[str, Target], path: Path) -> None:
    seen: list[Mapping[str, Any]] = []
    for index, item in enumerate(items):
        item_path = f"{path}.items[{index}]"
        if not isinstance(item, Mapping) or not {"target", "before", "after"} <= item.keys():
            raise ContractError("清单项必须包含 target、before、after", item_path)
        target = item["target"]
        if not isinstance(target, Mapping):
            raise ContractError("target 必须是映射", item_path)
        kind = target.get("kind")
        if not isinstance(kind, str) or kind not in targets:
            raise ContractError(f"未登记的目标类型: {kind!r}", item_path)
        if target in seen:
            raise ContractError("同一清单中目标重复", item_path)
        seen.append(target)


def _read_plan(path: Path, unit: UnitKey, targets: Mapping[str, Target]) -> dict[str, Any]:
    plan = _read_json(path)
    if (not isinstance(plan, dict) or type(plan.get("schema_version")) is not int
            or plan["schema_version"] != _SCHEMA_VERSION or plan.get("unit") != unit.as_text()
            or not isinstance(plan.get("items"), list)):
        raise ContractError("无效的单元清单", str(path))
    _validate_items(plan["items"], targets, path)
    return plan


def prepare_unit(
    root: str | Path, unit: UnitKey, items: Sequence[Mapping[str, Any]],
    targets: Mapping[str, Target],
) -> Path:
    """Publish the unit's plan exactly once, without touching its targets."""
    path = _unit_dir(root, unit) / "plan.json"
    _validate_items(items, targets, path)
    plan_items = [dict(item, target=dict(item["target"])) for item in items]
    data = _json_bytes({**_header(unit), "items": plan_items})
    try:
        previous = _read_json(path)
    except FileNotFoundError:
        write_once_checked(path, data, reread_check=lambda temp: _read_plan(temp, unit, targets))
    else:
        # Compare the serialized form: Python treats false == 0, JSON does not (Astra p2 r1).
        if _json_bytes(previous) != data:
            raise ContractError("已有清单，请续做", str(path))
    return path


def _resume_item(target: Target, item: Mapping[str, Any], path: str, dry_run: bool) -> str:
    state = target.observe(item)
    if state == "after":
        return "already"
    if state == "before":
        if dry_run:
            return "pending"
        target.apply(item)
        state = target.observe(item)
        if state == "after":
            return "applied"
        raise LandingConflict(f"{target.describe(item)}: 写入后看到 {state}", path)
    raise LandingConflict(f"{target.describe(item)}: 看到 {state}", path)


def _write_done(path: Path, unit: UnitKey) -> None:
    record = _header(unit)

    def check(temporary: Path) -> None:
        if _read_json(temporary) != record:
            raise ContractError("完成记录重读不匹配", str(path))

    write_once_checked(path, _json_bytes(record), reread_check=check)


def resume_unit(
    root: str | Path, unit: UnitKey, targets: Mapping[str, Target], *, dry_run: bool = False,
) -> LandingResult:
    """Replay from the start, stopping at the first conflict without rolling back."""
    directory = _unit_dir(root, unit)
    done_path = directory / "done.json"
    if done_path.is_file():
        return LandingResult(unit, (), True)
    path = directory / "plan.json"
    try:
        plan = _read_plan(path, unit, targets)
    except FileNotFoundError as exc:
        raise ContractError("没有清单", str(path)) from exc

    outcomes = []
    for index, item in enumerate(plan["items"]):
        target = targets[item["target"]["kind"]]
        outcome = _resume_item(target, item, f"{path}.items[{index}]", dry_run)
        outcomes.append((index, outcome))
    if not dry_run:
        _write_done(done_path, unit)
    return LandingResult(unit, tuple(outcomes), not dry_run)


def open_units(root: str | Path) -> tuple[UnitKey, ...]:
    """Return unfinished unit keys without opening plans or observing their targets."""
    directory = Path(root)
    units = [
        UnitKey.parse(plan.parent.relative_to(directory).as_posix())
        for plan in directory.rglob("plan.json")
        if plan.is_file() and not plan.with_name("done.json").is_file()
    ]
    return tuple(sorted(units, key=UnitKey.as_text))
