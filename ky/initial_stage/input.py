"""M37 initial-stage input preparation; see contracts/initial_stage.md."""

from datetime import date
from uuid import uuid4

from ky.learning_notes import load_notes
from ky.daily_learning_content import load_content_history
from ky.models import ContractError
from ky.workspace import Workspace

from .sources import initial_stage_snapshot
from .storage import json_bytes, load_initial_stage, write_once


def build_initial_stage_input(workspace: Workspace, note_id: str, *,
                              start: date, end_exclusive: date) -> dict:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if not isinstance(note_id, str) or not note_id.strip():
        raise ContractError("expected note ID", "note_id")
    _check_dates(start, end_exclusive)
    if workspace.learning_notes is None:
        raise ContractError("not registered", "state.learning_notes")
    note = next((dict(row) for row in load_notes(workspace)
                 if row["note_id"] == note_id), None)
    if note is None:
        raise ContractError("unknown learning note", "note_id")
    if note["recorded_on"] > start.isoformat():
        raise ContractError("source note is after stage start", "note_id")
    snapshot = initial_stage_snapshot(workspace, start, end_exclusive)
    source_texts = snapshot.pop("_source_texts")
    del source_texts
    current = load_initial_stage(workspace, as_of=start)
    if current is not None and current["note_id"] == note_id:
        plan_id = current["plan_id"]
    else:
        plan_id = uuid4().hex
    snapshot["existing_stage"] = current
    snapshot["existing_content_history"] = load_content_history(
        workspace, end_exclusive,
    )
    package = {"schema_version": 1, "kind": "initial_stage_input",
               "input_id": uuid4().hex, "plan_id": plan_id,
               "note": {key: note[key] for key in
                        ("note_id", "recorded_on", "original_text")},
               "start": start.isoformat(), "end_exclusive": end_exclusive.isoformat(),
               "context": snapshot}
    staging = workspace.write_target("staging") / "initial_stage"
    path = staging / f"input--{package['input_id']}.json"
    write_once(path, json_bytes(package))
    return {**package, "path": path.as_posix()}


def _check_dates(start: object, end_exclusive: object) -> None:
    if type(start) is not date:
        raise ContractError("expected date", "start")
    if type(end_exclusive) is not date:
        raise ContractError("expected date", "end_exclusive")
    if end_exclusive <= start:
        raise ContractError("end_exclusive must follow start", "end_exclusive")
