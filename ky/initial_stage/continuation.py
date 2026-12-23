"""M37 stage continuation records; see contracts/initial_stage.md.

Public ports (re-exported by ky.initial_stage): record_stage_continuation,
stage_continuations, stage_lineage. continuing_stage lives in port.py beside
active_learning_stage because it calls that adapter.
Package-internal helpers: continuation_chains, continuation_windows, chain_plan_ids.

A continuation keeps a stage key alive past its planned window and absorbs the
lessons another stage already taught, so the stage key never changes. This module
checks record shape and key format only; it does not import M42 or read formal
lessons (their semantics are M45's job, which avoids a stage_outline <-> M37 cycle).
"""

import re
from copy import deepcopy
from datetime import date
from pathlib import Path

from ky.models import ContractError
from ky.workspace import Workspace

from .storage import json_bytes, read_json, stage_root, write_once

KEY_PATTERN = re.compile(r"self_report/([0-9a-f]{32})/([1-9][0-9]*)/(0|[1-9][0-9]*)")
FILE_PATTERN = re.compile(r"continuation--([0-9a-f]{32})--([1-9][0-9]*)\.json")
LESSON_FIELDS = {"date", "task_index", "outline_date", "stage_item_index"}


def record_stage_continuation(workspace: Workspace, record: object) -> dict:
    """Append one continuation record; same content or an already covered window is a no-op."""
    root = stage_root(workspace, writing=True)
    normalized = _normalize_record(record, "record")
    plan_id = _parse_stage_key(normalized["stage_key"], "record.stage_key")[0]
    chain = _read_chains(root).get(plan_id, [])
    if chain:
        covering = _existing_for(chain, normalized)
        if covering is not None:
            return deepcopy(covering)
    elif "absorbs" not in normalized:
        raise ContractError("the first continuation record must carry absorbs",
                            "record.absorbs")
    if "absorbs" in normalized:
        _check_anchor_dates(root, normalized)
    path = root / f"continuation--{plan_id}--{len(chain) + 1}.json"
    write_once(path, json_bytes(normalized))
    return deepcopy(normalized)


def stage_continuations(workspace: Workspace) -> list[dict]:
    """All records, ordered by plan_id then n; unregistered or empty means []."""
    chains = continuation_chains(workspace)
    return [deepcopy(record) for plan_id in sorted(chains) for record in chains[plan_id]]


def stage_lineage(workspace: Workspace, key: object) -> dict | None:
    """Return {root_key, lessons} when key is a continuation root or an absorbed stage."""
    if not isinstance(key, str) or not key.strip():
        raise ContractError("expected stage key", "key")
    chains = continuation_chains(workspace)
    for plan_id in sorted(chains):
        first = chains[plan_id][0]
        for entry in first["absorbs"]:
            if entry["stage_key"] == key:
                return {"root_key": first["stage_key"], "lessons": deepcopy(entry["lessons"])}
    for plan_id in sorted(chains):
        if chains[plan_id][0]["stage_key"] == key:
            return {"root_key": key, "lessons": []}
    return None


def continuation_chains(workspace: Workspace) -> dict[str, list[dict]]:
    """Validated records per plan_id in n order; fail-closed on any bad file."""
    root = stage_root(workspace)
    if root is None:
        return {}
    return _read_chains(root)


def continuation_windows(workspace: Workspace) -> dict[str, str]:
    """Largest registered window end per stage key (strictly increasing, so the last)."""
    return {chain[0]["stage_key"]: chain[-1]["window_end_exclusive"]
            for chain in continuation_chains(workspace).values()}


def chain_plan_ids(chain: list[dict]) -> set[str]:
    """plan_id of the continued stage and of every absorbed stage in one chain."""
    keys = [chain[0]["stage_key"], *(entry["stage_key"] for entry in chain[0]["absorbs"])]
    return {_parse_stage_key(key, "stage_key")[0] for key in keys}


def _read_chains(root: Path) -> dict[str, list[dict]]:
    if root.exists() and not root.is_dir():
        raise ContractError("expected initial-stage directory", root.as_posix())
    if not root.is_dir():
        return {}
    files: dict[str, list[tuple[int, Path]]] = {}
    for path in sorted(root.glob("continuation--*.json")):
        match = FILE_PATTERN.fullmatch(path.name)
        if match is None:
            raise ContractError("invalid continuation filename", path.as_posix())
        files.setdefault(match.group(1), []).append((int(match.group(2)), path))
    return {plan_id: _read_chain(plan_id, sorted(rows)) for plan_id, rows in files.items()}


def _read_chain(plan_id: str, rows: list[tuple[int, Path]]) -> list[dict]:
    chain = []
    for position, (number, path) in enumerate(rows, 1):
        if number != position:
            raise ContractError("continuation numbers must be consecutive from 1",
                                path.as_posix())
        record = _normalize_record(read_json(path), path.as_posix())
        if _parse_stage_key(record["stage_key"], path.as_posix())[0] != plan_id:
            raise ContractError("continuation filename does not match stage_key",
                                path.as_posix())
        if (number == 1) != ("absorbs" in record):
            raise ContractError("absorbs belong to the first record only", path.as_posix())
        if chain and record["stage_key"] != chain[0]["stage_key"]:
            raise ContractError("a plan continues one stage only", path.as_posix())
        if chain and record["window_end_exclusive"] <= chain[-1]["window_end_exclusive"]:
            raise ContractError("window_end_exclusive must increase", path.as_posix())
        chain.append(record)
    return chain


def _existing_for(chain: list[dict], record: dict) -> dict | None:
    """Return the record that already covers this request, or None when it must be written."""
    if record["stage_key"] != chain[0]["stage_key"]:
        raise ContractError("a plan continues one stage only", "record.stage_key")
    if "absorbs" in record and record["absorbs"] != chain[0]["absorbs"]:
        raise ContractError("absorbs differ from the registered continuation",
                            "record.absorbs")
    for existing in chain:
        if existing["window_end_exclusive"] >= record["window_end_exclusive"]:
            return existing
    if "absorbs" in record:
        raise ContractError("absorbs can only be recorded in the first record",
                            "record.absorbs")
    return None


def _check_anchor_dates(root: Path, record: dict) -> None:
    """An anchor inside the absorbed window would let that older-numbered plan win (M37 ties)."""
    for index, entry in enumerate(record["absorbs"]):
        start, end = _stage_window(root, entry["stage_key"])
        for lesson_index, lesson in enumerate(entry["lessons"]):
            if start <= date.fromisoformat(lesson["outline_date"]) < end:
                raise ContractError(
                    "anchor date falls inside the absorbed stage window",
                    f"record.absorbs[{index}].lessons[{lesson_index}].outline_date")


def _stage_window(root: Path, key: str) -> tuple[date, date]:
    plan_id, revision, index = _parse_stage_key(key, "stage_key")
    plan = read_json(root / f"plan--{plan_id}--r{revision}.json")
    phases = plan.get("phases")
    if not isinstance(phases, list) or index >= len(phases):
        raise ContractError("absorbed stage phase not found", key)
    try:
        return (date.fromisoformat(phases[index]["start"]),
                date.fromisoformat(phases[index]["end_exclusive"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ContractError("absorbed stage phase has invalid dates", key) from exc


def _normalize_record(value: object, path: str) -> dict:
    if not isinstance(value, dict):
        raise ContractError("expected continuation record", path)
    fields = {"schema_version", "kind", "stage_key", "window_end_exclusive",
              "reason", "recorded_on"}
    if set(value) not in (fields, fields | {"absorbs"}):
        raise ContractError("invalid continuation fields", path)
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["kind"] != "stage_continuation"):
        raise ContractError("invalid continuation identity", path + ".kind")
    _parse_stage_key(value["stage_key"], path + ".stage_key")
    _iso_day(value["window_end_exclusive"], path + ".window_end_exclusive")
    _text(value["reason"], path + ".reason")
    _iso_day(value["recorded_on"], path + ".recorded_on")
    result = {key: value[key] for key in ("schema_version", "kind", "stage_key",
                                           "window_end_exclusive")}
    if "absorbs" in value:
        result["absorbs"] = _normalize_absorbs(value["absorbs"], value["stage_key"],
                                               path + ".absorbs")
    result.update(reason=value["reason"], recorded_on=value["recorded_on"])
    return result


def _normalize_absorbs(value: object, root_key: str, path: str) -> list[dict]:
    if not isinstance(value, list) or not value:
        raise ContractError("expected non-empty absorbs", path)
    seen = set()
    rows = []
    for index, entry in enumerate(value):
        field = f"{path}[{index}]"
        if not isinstance(entry, dict) or set(entry) != {"stage_key", "lessons"}:
            raise ContractError("invalid absorbed stage fields", field)
        key = entry["stage_key"]
        _parse_stage_key(key, field + ".stage_key")
        if key == root_key or key in seen:
            raise ContractError("absorbed stage must be distinct", field + ".stage_key")
        seen.add(key)
        rows.append({"stage_key": key,
                     "lessons": _normalize_lessons(entry["lessons"], field + ".lessons")})
    return rows


def _normalize_lessons(value: object, path: str) -> list[dict]:
    if not isinstance(value, list) or not value:
        raise ContractError("expected non-empty lessons", path)
    seen = set()
    rows = []
    for index, lesson in enumerate(value):
        field = f"{path}[{index}]"
        if not isinstance(lesson, dict) or set(lesson) != LESSON_FIELDS:
            raise ContractError("invalid lesson fields", field)
        _iso_day(lesson["date"], field + ".date")
        _iso_day(lesson["outline_date"], field + ".outline_date")
        for name in ("task_index", "stage_item_index"):
            if type(lesson[name]) is not int or lesson[name] < 0:
                raise ContractError("expected non-negative integer", f"{field}.{name}")
        identity = (lesson["date"], lesson["task_index"])
        if identity in seen:
            raise ContractError("repeated lesson", field)
        seen.add(identity)
        rows.append({name: lesson[name] for name in (
            "date", "task_index", "outline_date", "stage_item_index")})
    return rows


def _parse_stage_key(value: object, path: str) -> tuple[str, int, int]:
    """Return (plan_id, revision, phase_index) of a self_report stage key."""
    match = KEY_PATTERN.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ContractError("expected self_report stage key", path)
    return match.group(1), int(match.group(2)), int(match.group(3))


def _iso_day(value: object, path: str) -> date:
    if not isinstance(value, str):
        raise ContractError("expected ISO date", path)
    try:
        day = date.fromisoformat(value)
    except ValueError as exc:
        raise ContractError("expected ISO date", path) from exc
    if day.isoformat() != value:
        raise ContractError("expected ISO date", path)
    return day


def _text(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError("expected non-empty text", path)
    return value
