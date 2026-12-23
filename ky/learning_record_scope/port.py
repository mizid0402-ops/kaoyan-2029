"""M40 note-scope classification; see ``contracts/learning_record_scope.md``.

Public ports classify and filter M34 notes without changing their source or planning context.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ky.learning_notes import load_notes
from ky.models import ContractError
from ky.file_io.atomic import replace_bytes
from ky.workspace import Workspace

SCOPES = frozenset({"study_record", "planning_context"})


def _check_workspace(value: object) -> Workspace:
    if not isinstance(value, Workspace):
        raise ContractError("expected Workspace", "workspace")
    return value


def _check_note_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError("note_id must be non-empty text", "note_id")
    return value


def _scope_paths(workspace: Workspace) -> tuple[Path, Path]:
    root = workspace.write_target("state.learning_notes")
    visibility = root / "visibility"
    target = visibility / "scopes.json"
    try:
        real_root = root.resolve(strict=False)
        real_visibility = visibility.resolve(strict=False)
        real_visibility.relative_to(real_root)
        real_target = target.resolve(strict=False)
        real_target.relative_to(real_visibility)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ContractError(
            "scope path resolves outside registered notes", target.as_posix(),
        ) from exc
    if visibility.exists() and not visibility.is_dir():
        raise ContractError("visibility path must be a directory", visibility.as_posix())
    if target.exists() and not target.is_file():
        raise ContractError("scopes path must be a file", target.as_posix())
    return visibility, target


def _validate_scopes(value: object, path: Path) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != {"schema_version", "scopes"}:
        raise ContractError("scope document fields are invalid", path.as_posix())
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ContractError("schema_version must be integer 1", path.as_posix())
    scopes = value["scopes"]
    if not isinstance(scopes, dict):
        raise ContractError("scopes must be an object", f"{path.as_posix()}.scopes")
    result: dict[str, str] = {}
    for note_id, scope in scopes.items():
        if not isinstance(note_id, str) or not note_id.strip():
            raise ContractError("scope key must be a non-empty note ID", path.as_posix())
        if not isinstance(scope, str) or scope not in SCOPES:
            raise ContractError("unknown note scope", f"{path.as_posix()}.scopes.{note_id}")
        result[note_id] = scope
    return result


def load_note_scopes(workspace: Workspace) -> dict[str, str]:
    """Load validated explicit classifications; missing registration or file means defaults."""
    selected = _check_workspace(workspace)
    if selected.learning_notes is None:
        return {}
    _, path = _scope_paths(selected)
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot read valid scope JSON: {exc}", path.as_posix()) from exc
    return _validate_scopes(value, path)


def classify_note(workspace: Workspace, note_id: str, scope: str) -> dict[str, str]:
    """Classify an existing M34 note without rewriting its original record."""
    selected = _check_workspace(workspace)
    selected_note_id = _check_note_id(note_id)
    if not isinstance(scope, str) or scope not in SCOPES:
        raise ContractError("scope must be study_record or planning_context", "scope")
    if selected.learning_notes is None:
        raise ContractError("state.learning_notes is not registered", "state.learning_notes")
    notes = load_notes(selected)
    if not any(note["note_id"] == selected_note_id for note in notes):
        raise ContractError("note_id does not exist in current learning notes", "note_id")
    scopes = load_note_scopes(selected)
    scopes[selected_note_id] = scope
    visibility, path = _scope_paths(selected)
    try:
        visibility.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "scopes": scopes,
        }
        data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        replace_bytes(path, data)
    except (OSError, ContractError) as exc:
        raise ContractError(f"cannot save note scope: {exc}", path.as_posix()) from exc
    return {"note_id": selected_note_id, "scope": scope}


def visible_learning_notes(
    workspace: Workspace,
    notes: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Filter planning-context notes from the visible M16 learning-record list."""
    selected = _check_workspace(workspace)
    if isinstance(notes, (str, bytes)) or not isinstance(notes, Sequence):
        raise ContractError("notes must be a sequence of note mappings", "notes")
    for index, note in enumerate(notes):
        if not isinstance(note, Mapping):
            raise ContractError("note must be a mapping", f"notes[{index}]")
        _check_note_id(note.get("note_id"))
    scopes = load_note_scopes(selected)
    return [
        note for note in notes
        if scopes.get(note["note_id"], "study_record") == "study_record"
    ]
