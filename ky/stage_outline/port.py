"""M42 stage/day outline ports; see contracts/stage_outline.md.

Public: save_stage_outline, extend_stage_outline, check_outline_extension, revise_outline_day,
load_stage_outlines, daily_outline_context.
Stage selection crosses M35/M37's public adapter; no learning or budget writes occur here.
"""

import re
from copy import deepcopy
from datetime import date, timedelta
from uuid import uuid4

from ky.initial_stage import active_learning_stage, active_learning_stage_if_extended
from ky.models import ContractError

from . import validation as check
from .storage import outline_root, read_json, write_once


def _baselines(workspace):
    root = outline_root(workspace)
    if root is None or not root.exists():
        return []
    values = []
    for path in sorted(root.glob("outline--*.json")):
        value = read_json(path)
        if set(value) != check.OUTLINE_FIELDS | {"schema_version", "outline_id"}:
            raise ContractError("invalid saved outline", path.as_posix())
        if type(value["schema_version"]) is not int or value["schema_version"] != 1:
            raise ContractError("invalid outline schema", path.as_posix())
        check.identifier(value["outline_id"])
        if path.name != f"outline--{value['outline_id']}.json":
            raise ContractError("outline filename mismatch", path.as_posix())
        check.outline({key: value[key] for key in check.OUTLINE_FIELDS}, workspace.subjects)
        if any(row["stage_key"] == value["stage_key"] for row in values):
            raise ContractError("duplicate stage outline", path.as_posix())
        values.append(value)
    return values


def _extensions(root, baseline, allowed):
    """Appended-day records of one outline, in n order; fail-closed on any bad file."""
    pattern = re.compile(rf"extension--{baseline['outline_id']}--([1-9][0-9]*)\.json")
    files = []
    for path in root.glob(f"extension--{baseline['outline_id']}--*.json"):
        match = pattern.fullmatch(path.name)
        if match is None:
            raise ContractError("invalid extension filename", path.as_posix())
        files.append((int(match.group(1)), path))
    records, earlier_days = [], []
    for position, (number, path) in enumerate(sorted(files), 1):
        if number != position:
            raise ContractError("extension numbers must be consecutive from 1",
                                path.as_posix())
        value = check.extension(read_json(path), baseline, earlier_days, allowed)
        records.append(value)
        earlier_days.extend(value["days"])
    return records


def _extension_days(workspace, root, baseline):
    """Appended days of one outline in date order (empty when none were recorded)."""
    if root is None or not root.exists():
        return []
    records = _extensions(root, baseline, set(workspace.subjects))
    return [deepcopy(row) for record in records for row in record["days"]]


def _revisions(root, baseline, extension_days=()):
    directory = root / "revisions"
    if directory.exists() and not directory.is_dir():
        raise ContractError("expected revision directory", directory.as_posix())
    histories = {}
    for path in directory.glob(f"revision--{baseline['outline_id']}--*.json"):
        value = read_json(path)
        day = check.iso_day(value.get("date"), "revision.date").isoformat()
        number = value.get("revision")
        if type(number) is not int or number < 1:
            raise ContractError("invalid revision number", path.as_posix())
        expected = f"revision--{baseline['outline_id']}--{day}--r{number}.json"
        if path.name != expected:
            raise ContractError("revision filename mismatch", path.as_posix())
        histories.setdefault(day, []).append(value)
    current = {}
    for day, rows in histories.items():
        for expected, value in enumerate(sorted(rows, key=lambda row: row["revision"]), 1):
            current[day] = check.revision(value, baseline, expected, extension_days)
    return current


def _stage(workspace, day, key, window_end=None):
    """The stage in effect on ``day``; with ``window_end`` as if the key's window reached it."""
    if window_end is None:
        selected = active_learning_stage(workspace, as_of=day)
    else:
        selected = active_learning_stage_if_extended(
            workspace, as_of=day, stage_key=key, window_end_exclusive=window_end)
    if selected is None or selected["stage_key"] != key:
        raise ContractError("outline does not match adopted teaching stage", "stage_key")
    return selected


def save_stage_outline(workspace, outline: dict, *, confirmed: bool) -> dict:
    root = outline_root(workspace, writing=True)
    if type(confirmed) is not bool or not confirmed:
        raise ContractError("explicit confirmation is required", "confirmed")
    normalized = check.outline(outline, workspace.subjects)
    start = check.iso_day(normalized["start"], "start")
    end = check.iso_day(normalized["end_exclusive"], "end_exclusive")
    selected = _stage(workspace, start, normalized["stage_key"])
    if end.isoformat() > selected["current_phase"]["end_exclusive"]:
        raise ContractError("outline exceeds adopted teaching stage", "end_exclusive")
    allowed = {item["subject_id"] for item in selected["current_phase"]["content"]}
    for row in normalized["days"]:
        check.subjects(row["subjects"], allowed)
    for baseline in _baselines(workspace):
        if baseline["stage_key"] == normalized["stage_key"]:
            if all(baseline[key] == value for key, value in normalized.items()):
                return baseline
            raise ContractError("baseline is immutable; revise individual days", "stage_key")
    saved = {"schema_version": 1, "outline_id": str(uuid4()), **normalized}
    write_once(root / f"outline--{saved['outline_id']}.json", saved)
    return saved


def load_stage_outlines(workspace) -> list[dict]:
    baselines = _baselines(workspace)
    if not baselines:
        return []
    root = outline_root(workspace)
    results = []
    for baseline in baselines:
        appended = _extension_days(workspace, root, baseline)
        current = _revisions(root, baseline, appended)
        days = []
        for row in [*baseline["days"], *appended]:
            revised = current.get(row["date"])
            days.append({**row, "current_subjects": deepcopy(
                revised["subjects"] if revised else row["subjects"]),
                "revision": revised["revision"] if revised else 0,
                "reason": revised["reason"] if revised else None})
        merged = {**baseline, "days": days}
        if appended:
            merged["end_exclusive"] = _merged_end(workspace, baseline, appended)
        results.append(merged)
    return sorted(results, key=lambda value: (value["start"], value["outline_id"]), reverse=True)


def _merged_end(workspace, baseline, appended) -> str:
    """Later of the effective M37 window end and the day after the last appended day.

    The window end matters when the computer sat idle: the M37 window may already reach
    the next day while the last appended row is long past, and the daily run must not stall.
    """
    last = date.fromisoformat(appended[-1]["date"])
    ends = [last + timedelta(days=1)]
    selected = active_learning_stage(workspace, as_of=last)
    if selected is not None and selected["stage_key"] == baseline["stage_key"]:
        ends.append(date.fromisoformat(selected["current_phase"]["end_exclusive"]))
    return max(ends).isoformat()


def extend_stage_outline(workspace, outline_id: str, days: list, *, reason: str) -> dict:
    """Append outline days after the baseline; the days must lie in the effective window."""
    root = outline_root(workspace, writing=True)
    normalized, records, written = _checked_extension(
        workspace, root, outline_id, days, reason, None)
    if written:
        return normalized
    name = f"extension--{outline_id}--{len(records) + 1}.json"
    write_once(root / name, normalized)
    return normalized


def check_outline_extension(workspace, outline_id: str, days: list, *, reason: str,
                            window_end_exclusive: date | None = None) -> dict:
    """Read-only: validate ``days`` exactly as ``extend_stage_outline`` would, write nothing.

    Returns the normalized record (an equal record that is already saved comes back
    unchanged). ``window_end_exclusive`` checks each day against the stage as if its M37
    window already reached that date, which is how a caller validates the outline days of a
    continuation before the window record exists.
    """
    root = outline_root(workspace)
    if window_end_exclusive is not None and type(window_end_exclusive) is not date:
        raise ContractError("expected date", "window_end_exclusive")
    return _checked_extension(workspace, root, outline_id, days, reason,
                              window_end_exclusive)[0]


def _checked_extension(workspace, root, outline_id, days, reason, window_end):
    """Shared by the writer and the read-only check, so the two can never drift apart.

    Returns (record, saved records, True when an equal record was already saved).
    """
    check.identifier(outline_id)
    check.text(reason, "reason")
    if not isinstance(days, list):
        raise ContractError("expected days", "days")
    baseline = next((row for row in _baselines(workspace)
                     if row["outline_id"] == outline_id), None)
    if baseline is None:
        raise ContractError("unknown outline", "outline_id")
    records = _extensions(root, baseline, set(workspace.subjects)) if root.exists() else []
    value = {"schema_version": 1, "kind": "outline_extension", "outline_id": outline_id,
             "days": days, "reason": reason}
    for record in records:
        if record == value:
            return record, records, True
    earlier = [row for record in records for row in record["days"]]
    normalized = check.extension(value, baseline, earlier, set(workspace.subjects))
    for row in normalized["days"]:
        selected = _stage(workspace, date.fromisoformat(row["date"]),
                          baseline["stage_key"], window_end)
        stage_subjects = {item["subject_id"] for item in selected["current_phase"]["content"]}
        check.subjects(row["subjects"], stage_subjects)
    return normalized, records, False


def revise_outline_day(workspace, outline_id: str, day: date, subjects: list,
                       *, reason: str) -> dict:
    root = outline_root(workspace, writing=True)
    check.identifier(outline_id)
    if type(day) is not date:
        raise ContractError("expected date", "day")
    check.text(reason, "reason")
    baseline = next((row for row in _baselines(workspace)
                     if row["outline_id"] == outline_id), None)
    if baseline is None:
        raise ContractError("unknown outline", "outline_id")
    _stage(workspace, day, baseline["stage_key"])
    appended = _extension_days(workspace, root, baseline)
    current = _revisions(root, baseline, appended).get(day.isoformat())
    value = {"schema_version": 1, "outline_id": outline_id, "date": day.isoformat(),
             "revision": current["revision"] + 1 if current else 1,
             "subjects": subjects, "reason": reason}
    check.revision(value, baseline, value["revision"], appended)
    if current and current["subjects"] == subjects and current["reason"] == reason:
        return current
    name = f"revision--{outline_id}--{day.isoformat()}--r{value['revision']}.json"
    write_once(root / "revisions" / name, value)
    return value


def daily_outline_context(workspace, day: date, stage_key: str | None) -> dict | None:
    outline_root(workspace)
    if type(day) is not date:
        raise ContractError("expected date", "day")
    if stage_key is None:
        return None
    check.text(stage_key, "stage_key")
    for baseline in load_stage_outlines(workspace):
        if baseline["stage_key"] == stage_key:
            row = next((entry for entry in baseline["days"]
                        if entry["date"] == day.isoformat()), None)
            if row is not None:
                return {"outline_id": baseline["outline_id"], "title": baseline["title"], **row}
    return None
