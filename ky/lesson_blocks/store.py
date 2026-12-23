"""M57 immutable stage layouts (contracts/lesson_blocks.md).

Public ports: stage_key_parts, freeze_stage_lesson_layouts, load_stage_lesson_layouts.
"""

import json
import os
import re
import tempfile
from datetime import date
from pathlib import Path

from ky.models import ContractError
from ky.workspace import Workspace

from .schema import check_entries, fields, text, version_one


_DIRECTORY = "state.stage_lesson_layouts"
_STAGE_KEY = re.compile(r"[a-z0-9_-]+(?:/[a-z0-9_-]+){3}")
_REVISION = re.compile(r"[1-9][0-9]*")
_PHASE = re.compile(r"0|[1-9][0-9]*")


def stage_key_parts(key: str) -> tuple[str, int, int]:
    """Identify the plan across revisions without tying it to a phase (P2-1)."""
    if not isinstance(key, str) or _STAGE_KEY.fullmatch(key) is None:
        raise ContractError("expected a four-part stage key", "stage_key")
    first, second, third, fourth = key.split("/")
    if first == "self_report":
        prefix, revision, phase = f"{first}/{second}", third, fourth
    else:
        prefix, revision, phase = first, second, third
        try:
            start = date.fromisoformat(fourth)
        except ValueError as exc:
            raise ContractError("expected ISO phase start", "stage_key") from exc
        if start.isoformat() != fourth:
            raise ContractError("expected ISO phase start", "stage_key")
    if _REVISION.fullmatch(revision) is None or _PHASE.fullmatch(phase) is None:
        raise ContractError("expected a positive revision and nonnegative phase", "stage_key")
    return prefix, int(revision), int(phase)


def _filename(stage_key: str) -> str:
    if not isinstance(stage_key, str) or _STAGE_KEY.fullmatch(stage_key) is None:
        raise ContractError("expected a four-part stage key", "stage_key")
    # Both M35 and M37 keys have four parts. A separator outside their alphabet
    # keeps the filename reversible, including on case-insensitive filesystems.
    return "layout--" + stage_key.replace("/", "!") + ".json"


def _snapshot_path(workspace: Workspace, filename: str) -> Path:
    # The filename comes from a checked stage key, so it cannot leave the directory.
    return workspace.write_target(_DIRECTORY) / filename


def _check_snapshot(value: object, stage_key: str, path: str) -> dict:
    row = fields(value, {"schema_version", "stage_key", "subjects"}, path)
    version_one(row["schema_version"], path + ".schema_version")
    if row["stage_key"] != stage_key:
        raise ContractError("snapshot does not match its stage key", path + ".stage_key")
    subjects = row["subjects"]
    if not isinstance(subjects, dict) or not subjects:
        raise ContractError("expected a non-empty subject mapping", path + ".subjects")
    for subject, layout in subjects.items():
        field = f"{path}.subjects.{subject}"
        text(subject, field)
        check_entries(layout, field, shape="frozen")
    return row


def _read(path: Path, stage_key: str, *, missing_ok: bool = False) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if missing_ok:
            return None
        raise ContractError("snapshot file not found", path.as_posix()) from exc
    except (OSError, UnicodeError, ValueError) as exc:
        raise ContractError(f"cannot read lesson layout snapshot: {exc}", path.as_posix()) from exc
    return _check_snapshot(value, stage_key, path.as_posix())


def load_stage_lesson_layouts(workspace: Workspace, stage_key: str) -> dict | None:
    """Read a frozen layout without consulting the current library or profiles."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    filename = _filename(stage_key)
    if workspace.stage_lesson_layouts is None:
        return None
    return _read(_snapshot_path(workspace, filename), stage_key, missing_ok=True)


def freeze_stage_lesson_layouts(workspace: Workspace, stage_key: str, layouts: dict) -> dict:
    """Publish already resolved definitions once (AGENTS.md known defects 1 and 2)."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    path = _snapshot_path(workspace, _filename(stage_key))
    snapshot = {"schema_version": 1, "stage_key": stage_key, "subjects": layouts}
    _check_snapshot(snapshot, stage_key, path.as_posix())
    saved = _read(path, stage_key, missing_ok=True)
    if saved is None:
        try:
            return _publish(path, snapshot)
        except FileExistsError:
            saved = _read(path, stage_key)
        except OSError as exc:
            raise ContractError(f"cannot publish lesson layout snapshot: {exc}",
                                path.as_posix()) from exc
    if saved != snapshot:
        raise ContractError("stage lesson layouts are already frozen", path.as_posix())
    return saved


def _publish(path: Path, snapshot: dict) -> dict:
    data = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data.encode("utf-8"))
        checked = _read(temporary, snapshot["stage_key"])
        os.link(temporary, path)
        return checked
    finally:
        temporary.unlink(missing_ok=True)
