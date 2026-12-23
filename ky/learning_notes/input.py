"""M34 input packaging and read-only context from ``contracts/learning_notes.md``.

Public ports: ``append_note``, ``load_notes``, ``load_note_texts``, ``build_notes_input``,
``learning_context``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

from ky.models import ContractError
from ky.workspace import Workspace

from .storage import (
    _INPUT_KEYS, _INPUT_NOTE_KEYS, _INTERPRETATION_KEYS, _NOTE_KEYS, _check_date,
    _check_knowledge_point, _check_workspace, _checked_child,
    _json_bytes, _load_history, _load_originals, _mapping, _nonempty, _notes_root,
    _parse_date, _schema_version, _validate_interpretation, _version, _write_once,
)

def append_note(
    workspace: Workspace,
    original_text: str,
    *,
    recorded_on: date,
) -> Mapping[str, Any]:
    """Append one exact user note without rewriting earlier records."""
    selected = _check_workspace(workspace)
    day = _check_date(recorded_on, "recorded_on")
    text = _nonempty(original_text, "original_text")
    root = _notes_root(selected, writing=True)
    assert root is not None
    _load_history(selected, writing=True)
    note_id = str(uuid4())
    note = {
        "schema_version": 1,
        "note_id": note_id,
        "recorded_on": day.isoformat(),
        "original_text": text,
    }
    notes_dir = _checked_child(root, "notes", "state.learning_notes.notes")
    day_dir = _checked_child(notes_dir, day.isoformat(), "state.learning_notes.notes.date")
    target = _checked_child(day_dir, f"{note_id}.json", "state.learning_notes.notes.note")
    _write_once(target, _json_bytes(note))
    return {**note, "latest_interpretation": None}


def load_notes(
    workspace: Workspace,
    *,
    through: date | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Load every saved note and interpretation version, validating full history."""
    selected = _check_workspace(workspace)
    cutoff = _check_date(through, "through") if through is not None else None
    if selected.learning_notes is None:
        return ()
    entries, _, _ = _load_history(selected)
    if cutoff is None:
        return entries
    return tuple(entry for entry in entries if entry["recorded_on"] <= cutoff.isoformat())


def load_note_texts(workspace: Workspace, *, through: date) -> tuple[Mapping[str, Any], ...]:
    """Read original notes without depending on interpretations or knowledge trees."""
    selected = _check_workspace(workspace)
    cutoff = _check_date(through, "through").isoformat()
    originals = _load_originals(selected)
    return tuple(
        {key: note[key] for key in ("note_id", "recorded_on", "original_text")}
        for note in originals if note["recorded_on"] <= cutoff
    )


def _catalog_entries(catalog: Mapping[str, Mapping[str, Any]]):
    return [dict(entry) for entry in catalog.values()]


def _matches_point(entry, knowledge_point_id: str | None) -> bool:
    if knowledge_point_id is None:
        return True
    interpretation = entry["latest_interpretation"]
    if interpretation is None:
        return True
    points = interpretation["knowledge_points"]
    suggestions = interpretation["review_suggestions"]
    if not points or any(item["knowledge_point_id"] == knowledge_point_id for item in points):
        return True
    if any(
        item["knowledge_point_id"] is None or item["uncertainty"] is not None
        for item in points
    ):
        return True
    if any(item["knowledge_point_id"] is None for item in suggestions):
        return True
    if any(item["knowledge_point_id"] == knowledge_point_id for item in suggestions):
        return True
    return bool(interpretation["preferences"] or interpretation["burdens"])


def _input_package(workspace, as_of, knowledge_point_id):
    history, _, catalog = _load_history(workspace)
    point_id = _check_knowledge_point(knowledge_point_id, catalog, "knowledge_point_id")
    selected_notes = []
    for entry in history:
        if entry["recorded_on"] > as_of.isoformat() or not _matches_point(entry, point_id):
            continue
        note = {key: entry[key] for key in _NOTE_KEYS}
        selected_notes.append({
            "note": note,
            "latest_interpretation": entry["latest_interpretation"],
        })
    return {
        "schema_version": 1,
        "kind": "learning_notes_input",
        "input_id": str(uuid4()),
        "as_of": as_of.isoformat(),
        "knowledge_point_id": point_id,
        "knowledge_point_catalog": _catalog_entries(catalog),
        "notes": selected_notes,
    }


def build_notes_input(
    workspace: Workspace,
    *,
    as_of: date,
    knowledge_point_id: str | None = None,
) -> Mapping[str, Any]:
    """Build a local, replaceable AI package including the active learnable catalog."""
    selected = _check_workspace(workspace)
    day = _check_date(as_of, "as_of")
    if knowledge_point_id is not None:
        _nonempty(knowledge_point_id, "knowledge_point_id")
    package = _input_package(selected, day, knowledge_point_id)
    staging_root = selected.write_target("staging")
    inputs_dir = _checked_child(staging_root, "inputs", "staging.inputs")
    notes_dir = _checked_child(inputs_dir, "learning_notes", "staging.inputs.learning_notes")
    target = _checked_child(notes_dir, f"{package['input_id']}.json", "input_id")
    _write_once(target, _json_bytes(package))
    return package


def _check_staging_file(workspace: Workspace, proposal: str | Path) -> Path:
    if not isinstance(proposal, (str, Path)):
        raise ContractError("proposal must be a path", "proposal")
    path = Path(proposal)
    staging = workspace.write_target("staging")
    proposal_dir = _checked_child(staging, "learning_notes", "staging.learning_notes")
    try:
        real_dir = proposal_dir.resolve(strict=True)
        real_path = path.resolve(strict=True)
        real_path.relative_to(real_dir)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ContractError("proposal must be inside staging/learning_notes", "proposal") from exc
    if not real_path.is_file() or real_path.suffix != ".json":
        raise ContractError("proposal must be a JSON file", "proposal")
    return real_path


def _validate_input_package(raw, path: Path, catalog):
    value = _mapping(raw, _INPUT_KEYS, path.as_posix())
    _schema_version(value["schema_version"], f"{path.as_posix()}.schema_version")
    if value["kind"] != "learning_notes_input":
        raise ContractError("invalid input package kind", f"{path.as_posix()}.kind")
    input_id = _nonempty(value["input_id"], f"{path.as_posix()}.input_id")
    if path.stem != input_id:
        raise ContractError("input filename does not match input_id", f"{path.as_posix()}.input_id")
    _parse_date(value["as_of"], f"{path.as_posix()}.as_of")
    point_id = value["knowledge_point_id"]
    if point_id is not None:
        _nonempty(point_id, f"{path.as_posix()}.knowledge_point_id")
    if not isinstance(value["knowledge_point_catalog"], list):
        raise ContractError("expected a list", f"{path.as_posix()}.knowledge_point_catalog")
    expected_catalog = _catalog_entries(catalog)
    if value["knowledge_point_catalog"] != expected_catalog:
        raise ContractError("input catalog does not match the effective catalog",
                            f"{path.as_posix()}.knowledge_point_catalog")
    if not isinstance(value["notes"], list):
        raise ContractError("expected a list", f"{path.as_posix()}.notes")
    note_ids: set[str] = set()
    for index, item in enumerate(value["notes"]):
        item_path = f"{path.as_posix()}.notes[{index}]"
        pair = _mapping(item, _INPUT_NOTE_KEYS, item_path)
        note = _mapping(pair["note"], _NOTE_KEYS, f"{item_path}.note")
        _schema_version(note["schema_version"], f"{item_path}.note.schema_version")
        note_id = _nonempty(note["note_id"], f"{item_path}.note.note_id")
        if note_id in note_ids:
            raise ContractError("duplicate note_id in input package", f"{item_path}.note.note_id")
        note_ids.add(note_id)
        _nonempty(note["original_text"], f"{item_path}.note.original_text")
        _parse_date(note["recorded_on"], f"{item_path}.note.recorded_on")
        interpretation = pair["latest_interpretation"]
        if interpretation is not None:
            version = _mapping(interpretation, _INTERPRETATION_KEYS,
                               f"{item_path}.latest_interpretation")["version"]
            expected_version = _version(version, f"{item_path}.latest_interpretation.version")
            interpretation_input = _nonempty(
                interpretation["input_id"], f"{item_path}.latest_interpretation.input_id"
            )
            _validate_interpretation(
                interpretation,
                note=note,
                catalog=catalog,
                expected_version=expected_version,
                expected_input_id=interpretation_input,
                path=f"{item_path}.latest_interpretation",
            )
    return value


def _input_path(workspace: Workspace, input_id: str) -> Path:
    staging = workspace.write_target("staging")
    inputs = _checked_child(staging, "inputs", "staging.inputs")
    notes = _checked_child(inputs, "learning_notes", "staging.inputs.learning_notes")
    path = _checked_child(notes, f"{input_id}.json", "input_id")
    if not path.is_file():
        raise ContractError("input package does not exist", "input_id")
    return path


def learning_context(
    workspace: Workspace,
    *,
    as_of: date,
    knowledge_point_id: str | None = None,
) -> Mapping[str, Any]:
    """Return real note context without changing mastery or review state."""
    selected = _check_workspace(workspace)
    day = _check_date(as_of, "as_of")
    if selected.learning_notes is None:
        point_id = (
            _nonempty(knowledge_point_id, "knowledge_point_id")
            if knowledge_point_id is not None else None
        )
        return {
            "schema_version": 1,
            "as_of": day.isoformat(),
            "knowledge_point_id": point_id,
            "notes": [],
        }
    entries, _, catalog = _load_history(selected)
    point_id = _check_knowledge_point(knowledge_point_id, catalog, "knowledge_point_id")
    result = []
    for entry in entries:
        if entry["recorded_on"] > day.isoformat() or not _matches_point(entry, point_id):
            continue
        result.append({
            "note_id": entry["note_id"],
            "recorded_on": entry["recorded_on"],
            "original_text": entry["original_text"],
            "interpretation": entry["latest_interpretation"],
        })
    return {
        "schema_version": 1,
        "as_of": day.isoformat(),
        "knowledge_point_id": point_id,
        "notes": result,
    }
