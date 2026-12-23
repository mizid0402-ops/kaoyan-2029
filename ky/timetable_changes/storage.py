"""M43 local atomic event storage; contracts/timetable_changes.md.

Public ports: load_course_changes, reset_course_changes, publish_course_changes.
One state file commits all moved periods together. Backups remain recoverable.
"""

import hashlib
import json
import os
import tempfile
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

from ky.models import ContractError
from ky.file_io.atomic import replace_bytes
from ky.workspace import Workspace
from .models import CourseChanges


def change_root(workspace, *, writing=False):
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if workspace.timetable_changes is None and not writing:
        return None
    return workspace.write_target("state.timetable_changes")


def identifier(value):
    try:
        if not isinstance(value, str) or UUID(value).hex != value:
            raise ValueError()
    except (ValueError, AttributeError, TypeError) as exc:
        raise ContractError("无效的调课操作标识", "request_id") from exc
    return value


def _position(value):
    if (not isinstance(value, list) or len(value) != 2 or type(value[1]) is not int
            or value[1] < 1 or not isinstance(value[0], str)):
        raise ValueError("invalid position")
    if date.fromisoformat(value[0]).isoformat() != value[0]:
        raise ValueError("invalid date")
    return value


def _replay(events):
    positions, stack, identifiers = {}, [], set()
    for event in events:
        if set(event) != {"id", "kind", "request", "changes", "undo_of"}:
            raise ValueError("invalid event fields")
        identifier(event["id"])
        if event["id"] in identifiers or not isinstance(event["request"], dict):
            raise ValueError("duplicate request or invalid request")
        identifiers.add(event["id"])
        if event["kind"] == "undo":
            if not stack or event["undo_of"] != stack[-1]["id"]:
                raise ValueError("invalid undo order")
            original = stack.pop()
            expected = [{"origin": row["origin"], "from": row["to"], "to": row["from"]}
                        for row in original["changes"]]
            if event["changes"] != expected:
                raise ValueError("undo does not restore previous positions")
        elif event["kind"] == "move" and event["undo_of"] is None:
            stack.append(event)
        else:
            raise ValueError("invalid event kind")
        if not isinstance(event["changes"], list) or not event["changes"]:
            raise ValueError("empty changes")
        for row in event["changes"]:
            if set(row) != {"origin", "from", "to"}:
                raise ValueError("invalid change fields")
            key = row["origin"]
            if (not isinstance(key, list) or len(key) != 4 or not isinstance(key[0], str)
                    or not key[0] or type(key[2]) is not int or key[2] < 0):
                raise ValueError("invalid origin")
            _position([key[1], key[3]])
            before, after = _position(row["from"]), _position(row["to"])
            origin = tuple(key)
            if positions.get(origin, (key[1], key[3])) != tuple(before):
                raise ValueError("change is not based on current position")
            if after == [key[1], key[3]]:
                positions.pop(origin, None)
            else:
                positions[origin] = tuple(after)
    return positions


def load_course_changes(workspace, base_sources=None):
    root = change_root(workspace)
    basis = dict(base_sources or {})
    if root is None:
        return None
    path = root / "changes.json"
    if not path.exists():
        return CourseChanges(basis, path=path)
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
        if (set(value) != {"schema_version", "basis", "events"}
                or type(value["schema_version"]) is not int or value["schema_version"] != 1
                or not isinstance(value["basis"], dict) or not isinstance(value["events"], list)):
            raise ValueError("invalid change set")
        positions = _replay(value["events"])
    except (OSError, ValueError, TypeError, KeyError, UnicodeError) as exc:
        raise ContractError(f"无法读取调课记录：{exc}", path.as_posix()) from exc
    if base_sources is not None and value["events"] and value["basis"] != basis:
        raise ContractError("原课表或作息已变化，请恢复原文件或让AI清除并重新确认调课记录",
                            path.as_posix())
    fingerprint = {path.relative_to(workspace.root).as_posix(): hashlib.sha256(raw).hexdigest()}
    return CourseChanges(value["basis"] if value["events"] else basis, tuple(value["events"]),
                         positions, path, raw, fingerprint)


def _backup(root, raw):
    temporary = None
    try:
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(raw)
        if temporary.read_bytes() != raw:
            raise OSError("backup verification failed")
        target = root / ("backup--" + uuid4().hex + ".json")
        os.link(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def publish_course_changes(workspace, state, events):
    root = change_root(workspace, writing=True)
    value = {"schema_version": 1, "basis": state.basis, "events": events}
    _replay(events)
    payload = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        root.mkdir(parents=True, exist_ok=True)
        if state.raw is not None:
            _backup(root, state.raw)
        replace_bytes(root / "changes.json", payload)
    except OSError as exc:
        raise ContractError(f"调课保存失败，可重试：{exc}", root.as_posix()) from exc


def reset_course_changes(workspace):
    """Archive existing bytes and clear overrides after an explicitly requested reset."""
    state = load_course_changes(workspace)
    if state is None:
        change_root(workspace, writing=True)
    publish_course_changes(workspace, state, [])
