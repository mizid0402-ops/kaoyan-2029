"""M36 immutable daily content storage; see contracts/daily_learning_content.md.

Public ports: load_daily_content, load_content_history, latest_content_date, lesson_titles
and lesson_titles_from_history.
Internal writes use temporary verification and link publication, following M13's write-once rule.
"""

import json
import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from ky.lesson_blocks import task_blocks
from ky.file_io.atomic import replace_bytes
from ky.models import ContractError
from ky.workspace import Workspace

from .common import check_day, child_path, object_fields


# Fixed second-level heading in prompts/daily_routine.md and prompts/daily_learning_content.md.
LESSON_GOALS_TITLE = "学习目标"


def read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise ContractError(f"cannot read JSON: {exc}", path.as_posix()) from exc
    if not isinstance(value, dict):
        raise ContractError("expected JSON object", path.as_posix())
    return value


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_once(path: Path, value: dict) -> None:
    payload = json_bytes(value)
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".daily-", suffix=".tmp", dir=path.parent,
        )
        temporary = Path(temporary_name)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
        if temporary.read_bytes() != payload:
            raise ContractError("temporary write verification failed", path.as_posix())
        os.link(temporary, path)
    except OSError as exc:
        raise ContractError(f"cannot publish content: {exc}", path.as_posix()) from exc
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as exc:
                raise ContractError(f"cannot clean temporary content: {exc}",
                                    temporary.as_posix()) from exc


def content_root(workspace: Workspace, *, writing: bool = False) -> Path | None:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if workspace.daily_learning_content is None:
        if writing:
            raise ContractError("not registered", "state.daily_learning_content")
        return None
    root = workspace.write_target("state.daily_learning_content")
    if root.exists() and not root.is_dir():
        raise ContractError("expected directory", root.as_posix())
    return root


def load_daily_content(workspace: Workspace, day: date) -> dict[str, Any] | None:
    """Read one saved day without creating or re-planning anything."""
    check_day(workspace, day)
    root = content_root(workspace)
    if root is None:
        return None
    pointer = _active_revision(root, day)
    path = (child_path(root, pointer["path"]) if pointer is not None
            else child_path(root, day.isoformat() + ".json"))
    if not path.exists():
        if pointer is not None:
            raise ContractError("active daily content revision is missing", path.as_posix())
        return None
    value = _saved_content(path, day)
    if pointer is not None:
        if value.get("revision") != pointer["revision"]:
            raise ContractError("active revision does not match content", path.as_posix())
    return value


def _saved_content(path: Path, day: date) -> dict[str, Any]:
    raw = read_json(path)
    keys = {"schema_version", "kind", "input_id", "date", "stage_key", "tasks"}
    if "revision" in raw:
        keys.add("revision")
    if "source_kind" in raw:
        keys.add("source_kind")
    value = object_fields(raw, keys, path.as_posix())
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["kind"] != "daily_learning_content" or value["date"] != day.isoformat()):
        raise ContractError("invalid saved daily content identity", path.as_posix())
    if "source_kind" in value and value["source_kind"] != "self_report":
        raise ContractError("invalid daily content source kind", path.as_posix())
    if "revision" in value and (type(value["revision"]) is not int
                                 or value["revision"] < 1):
        raise ContractError("invalid revision number", path.as_posix())
    from .validation import validate_saved_tasks

    validate_saved_tasks(value["tasks"])
    return value


def _active_revision(root: Path, day: date) -> dict[str, Any] | None:
    pointer_path = child_path(root, f"revisions/active--{day.isoformat()}.json")
    if not pointer_path.exists():
        return None
    pointer = object_fields(read_json(pointer_path), {
        "schema_version", "kind", "date", "revision", "path",
    }, pointer_path.as_posix())
    revision = pointer["revision"]
    if (type(pointer["schema_version"]) is not int or pointer["schema_version"] != 1
            or pointer["kind"] != "daily_learning_content_active_revision"
            or pointer["date"] != day.isoformat() or type(revision) is not int
            or revision < 1):
        raise ContractError("invalid active daily content revision", pointer_path.as_posix())
    expected = f"revisions/revision--{day.isoformat()}--r{revision}.json"
    if pointer["path"] != expected:
        raise ContractError("invalid active revision path", pointer_path.as_posix())
    return pointer


def publish_content_revision(workspace: Workspace, day: date, base_revision: int,
                             content: dict[str, Any]) -> dict[str, Any]:
    """Append a day revision, then atomically point readers at it."""
    check_day(workspace, day)
    if type(base_revision) is not int or base_revision < 0:
        raise ContractError("expected non-negative base revision", "base_revision")
    root = content_root(workspace, writing=True)
    revision = base_revision + 1
    record = {**content, "revision": revision}
    relative = f"revisions/revision--{day.isoformat()}--r{revision}.json"
    record_path = child_path(root, relative)
    if record_path.exists():
        if read_json(record_path) != record:
            raise ContractError("revision file already contains other content",
                                record_path.as_posix())
    else:
        write_once(record_path, record)
    pointer_path = child_path(root, f"revisions/active--{day.isoformat()}.json")
    pointer = {
        "schema_version": 1, "kind": "daily_learning_content_active_revision",
        "date": day.isoformat(), "revision": revision, "path": relative,
    }
    try:
        replace_bytes(pointer_path, json_bytes(pointer))
    except OSError as exc:
        raise ContractError(f"cannot activate daily content revision: {exc}",
                            pointer_path.as_posix()) from exc
    return record


def latest_content_date(workspace: Workspace, not_after: date) -> date | None:
    """Find the latest formal day without reading lesson bodies a caller will load once."""
    check_day(workspace, not_after)
    root = content_root(workspace)
    if root is None or not root.exists():
        return None
    latest = None
    try:
        for path in root.glob("*.json"):
            try:
                day = date.fromisoformat(path.stem)
            except ValueError as exc:
                raise ContractError("invalid content filename", path.as_posix()) from exc
            if day.isoformat() != path.stem:
                raise ContractError("expected ISO content filename", path.as_posix())
            if day <= not_after and (latest is None or day > latest):
                latest = day
    except OSError as exc:
        raise ContractError("cannot list daily content", root.as_posix()) from exc
    return latest


def load_content_history(workspace: Workspace, before: date) -> list[dict[str, Any]]:
    """Return earlier allocations; they are not completion evidence."""
    check_day(workspace, before)
    root = content_root(workspace)
    if root is None or not root.exists():
        return []
    result = []
    for path in sorted(root.glob("*.json")):
        try:
            day = date.fromisoformat(path.stem)
        except ValueError as exc:
            raise ContractError("invalid content filename", path.as_posix()) from exc
        if day < before:
            result.append(load_daily_content(workspace, day))
    return result


def lesson_titles(workspace: Workspace, before: date) -> list[dict] | None:
    """List earlier formal task titles and goals, excluding same-day publications."""
    check_day(workspace, before)
    if content_root(workspace) is None:
        return None
    return lesson_titles_from_history(load_content_history(workspace, before))


def lesson_titles_from_history(history: list[dict[str, Any]]) -> list[dict]:
    """Project task titles and goals from the history already loaded for the requested day."""
    return [
        {"date": content["date"], "title": task["title"],
         "knowledge_point_ids": task["knowledge_point_ids"], "goals": _lesson_goals(task)}
        for content in history
        for task in content["tasks"]
    ]


def _lesson_goals(task: dict) -> str | None:
    for block in task_blocks(task):
        if block.get("title") == LESSON_GOALS_TITLE:
            return block["payload"]["markdown"]
    return None
