"""M34 interpretation submission from ``contracts/learning_notes.md``.

Public port: ``submit_interpretation``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ky.models import ContractError
from ky.workspace import Workspace

from .storage import (
    _NOTE_KEYS, _PROPOSAL_KEYS, _check_workspace, _checked_child,
    _load_history, _mapping, _nonempty, _notes_root, _read_json,
    _schema_version, _validate_interpretation, _version, _write_once, _json_bytes,
)
from .input import _check_staging_file, _input_path, _validate_input_package

def submit_interpretation(workspace: Workspace, proposal: str | Path) -> Mapping[str, Any]:
    """Append a new interpretation, or return the identical latest version on replay."""
    selected = _check_workspace(workspace)
    root = _notes_root(selected, writing=True)
    assert root is not None
    proposal_path = _check_staging_file(selected, proposal)
    raw_proposal = _mapping(_read_json(proposal_path), _PROPOSAL_KEYS,
                            proposal_path.as_posix())
    _schema_version(raw_proposal["schema_version"], f"{proposal_path.as_posix()}.schema_version")
    if raw_proposal["kind"] != "learning_note_interpretation_proposal":
        raise ContractError("invalid proposal kind", f"{proposal_path.as_posix()}.kind")
    input_id = _nonempty(raw_proposal["input_id"], f"{proposal_path.as_posix()}.input_id")
    note_id = _nonempty(raw_proposal["note_id"], f"{proposal_path.as_posix()}.note_id")
    entries, versions, catalog = _load_history(selected, writing=True)
    entry_by_id = {entry["note_id"]: entry for entry in entries}
    if note_id not in entry_by_id:
        raise ContractError("note_id does not exist", f"{proposal_path.as_posix()}.note_id")
    current_versions = versions[note_id]
    latest = current_versions[-1] if current_versions else None
    # Before the package checks: the saved version passed them, and a later edit of a
    # knowledge-point title must not block the replay (Astra review 2026-11-24).
    if latest is not None and _replays_latest(raw_proposal, latest):
        return latest
    package_path = _input_path(selected, input_id)
    package = _validate_input_package(_read_json(package_path), package_path, catalog)
    package_entry = next(
        (item for item in package["notes"] if item["note"]["note_id"] == note_id), None,
    )
    if package_entry is None:
        raise ContractError("input package does not contain note_id", "input_id")
    current_entry = entry_by_id[note_id]
    current_note = {key: current_entry[key] for key in _NOTE_KEYS}
    if package_entry["note"] != current_note:
        raise ContractError("input package is stale", "input_id")
    if package_entry["latest_interpretation"] != latest:
        raise ContractError("input package is stale", "input_id")
    based_on = raw_proposal["based_on_version"]
    if based_on is not None:
        based_on = _version(based_on, f"{proposal_path.as_posix()}.based_on_version")
    expected_base = latest["version"] if latest else None
    if based_on != expected_base:
        raise ContractError("proposal is based on a stale interpretation", "based_on_version")
    expected_version = (latest["version"] + 1) if latest else 1
    note = current_note
    interpretation = _validate_interpretation(
        raw_proposal["interpretation"],
        note=note,
        catalog=catalog,
        expected_version=expected_version,
        expected_input_id=input_id,
        path=f"{proposal_path.as_posix()}.interpretation",
    )
    if interpretation["note_id"] != note_id:
        raise ContractError("proposal note_id mismatch", "interpretation.note_id")
    interpretations_dir = _checked_child(root, "interpretations",
                                          "state.learning_notes.interpretations")
    note_dir = _checked_child(interpretations_dir, note_id,
                              "state.learning_notes.interpretations.note_id")
    target = _checked_child(note_dir, f"{expected_version}.json", "interpretation.version")
    _write_once(target, _json_bytes(interpretation))
    return interpretation


def _replays_latest(proposal: Mapping[str, Any], latest: Mapping[str, Any]) -> bool:
    base = proposal["based_on_version"]
    if base is not None and (type(base) is not int or base < 1):
        return False
    payload = proposal["interpretation"]
    # Only the version that immediately followed this proposal's base is a replay.
    return (latest["input_id"] == proposal["input_id"]
            and latest["version"] == (base or 0) + 1
            and isinstance(payload, dict)
            and type(payload.get("schema_version")) is int
            and type(payload.get("version")) is int
            and payload == latest)


