"""M37 confirmation and unified stage adapter; see contracts/initial_stage.md."""

from collections.abc import Mapping
from datetime import date
from pathlib import Path
from uuid import UUID

from ky.diagnostics import active_stage_plan
from ky.daily_learning_content import load_content_history
from ky.learning_notes import load_notes
from ky.models import ContractError
from ky.workspace import Workspace

from .continuation import chain_plan_ids, continuation_chains, continuation_windows
from .sources import initial_stage_snapshot
from .storage import (activate_revision, json_bytes, last_adopted_plan_id,
                      load_initial_stage_with_windows, publish_revision, read_json,
                      stage_root)
from .validation import validate_proposal

_NOT_LOADED = object()


def submit_initial_stage(workspace: Workspace, staged_path: str | Path, *,
                         confirmed: bool) -> dict:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if type(confirmed) is not bool or not confirmed:
        raise ContractError("explicit confirmed=True is required", "confirmed")
    path = _staged_path(workspace, staged_path)
    proposal = read_json(path)
    input_id = proposal.get("input_id")
    if not isinstance(input_id, str):
        raise ContractError("invalid proposal input identity", "input_id")
    try:
        UUID(input_id)
    except (ValueError, TypeError) as exc:
        raise ContractError("invalid proposal input identity", "input_id") from exc
    if path.name != f"proposal--{input_id}.json":
        raise ContractError("proposal filename does not match input_id", "input_id")
    input_path = path.parent / f"input--{input_id}.json"
    package = read_json(input_path)
    _validate_input(package, input_path)
    note = next((row for row in load_notes(workspace)
                 if row["note_id"] == package["note"]["note_id"]), None)
    if note is None or note["original_text"] != package["note"]["original_text"]:
        raise ContractError("source note changed", "note_id")
    start = date.fromisoformat(package["start"])
    end = date.fromisoformat(package["end_exclusive"])
    snapshot = initial_stage_snapshot(workspace, start, end)
    snapshot["existing_stage"] = load_initial_stage_for_adapter(workspace, start)
    snapshot["existing_content_history"] = load_content_history(workspace, end)
    normalized = validate_proposal(proposal, package, snapshot)
    plan = {key: normalized[key] for key in (
        "schema_version", "kind", "plan_id", "note_id", "source_kind", "start",
        "end_exclusive", "available_minutes", "overall_route", "phases")}
    root = stage_root(workspace, writing=True)
    comparable = {key: value for key, value in snapshot.items() if key != "_source_texts"}
    if comparable != package["context"] and not _is_retry_of_current(
            root, package, normalized, snapshot["existing_stage"], snapshot):
        raise ContractError("initial-stage input changed; prepare a new input", "input_id")
    revision, destination = publish_revision(root, plan["plan_id"], plan)
    activate_revision(root, plan["plan_id"], revision, destination, plan["start"])
    return {**plan, "revision": revision, "path": destination.as_posix()}


def _is_retry_of_current(root: Path, package: dict, proposal: dict,
                          current: dict | None, snapshot: dict) -> bool:
    if current is None or current["source_kind"] != "self_report":
        return False
    if current["plan_id"] != package["plan_id"]:
        return False
    fresh_context = {key: value for key, value in snapshot.items()
                     if key not in {"_source_texts", "existing_stage"}}
    input_context = {key: value for key, value in package["context"].items()
                     if key != "existing_stage"}
    if fresh_context != input_context:
        return False
    previous = package["context"].get("existing_stage")
    expected_revision = (previous["revision"] + 1 if previous is not None else 1)
    if current["revision"] != expected_revision:
        return False
    path = root / f"plan--{current['plan_id']}--r{current['revision']}.json"
    stored = read_json(path)
    comparable = {key: value for key, value in stored.items() if key != "revision"}
    expected = {key: proposal[key] for key in (
        "schema_version", "kind", "plan_id", "note_id", "source_kind", "start",
        "end_exclusive", "available_minutes", "overall_route", "phases")}
    return comparable == expected


def _staged_path(workspace: Workspace, staged_path: object) -> Path:
    if not isinstance(staged_path, (str, Path)):
        raise ContractError("expected staged proposal path", "staged_path")
    root = workspace.write_target("staging") / "initial_stage"
    candidate = Path(staged_path)
    path = candidate if candidate.is_absolute() else workspace.root / candidate
    try:
        path = path.resolve(strict=True)
        path.relative_to(root.resolve(strict=True))
    except (OSError, RuntimeError, ValueError) as exc:
        raise ContractError("proposal must be inside staging/initial_stage",
                            "staged_path") from exc
    if not path.is_file() or not path.name.startswith("proposal--"):
        raise ContractError("expected proposal file", "staged_path")
    return path


def _validate_input(package: dict, path: Path) -> None:
    if (package.get("schema_version") != 1 or package.get("kind") != "initial_stage_input"
            or path.name != f"input--{package.get('input_id')}.json"):
        raise ContractError("invalid initial-stage input", path.as_posix())
    for key in ("input_id", "plan_id"):
        if not isinstance(package.get(key), str):
            raise ContractError("invalid input identity", key)
        try:
            UUID(package[key])
        except (ValueError, TypeError, KeyError) as exc:
            raise ContractError("invalid input identity", key) from exc


def active_learning_stage(workspace: Workspace, *, as_of: date,
                          diagnostic_snapshot: object = _NOT_LOADED) -> dict | None:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if type(as_of) is not date:
        raise ContractError("expected date", "as_of")
    if diagnostic_snapshot is _NOT_LOADED:
        diagnostic = active_stage_plan(workspace, as_of=as_of)
    elif diagnostic_snapshot is None:
        diagnostic = None
    elif isinstance(diagnostic_snapshot, Mapping):
        diagnostic = dict(diagnostic_snapshot)
    else:
        raise ContractError("expected diagnostic plan mapping or None",
                            "diagnostic_snapshot")
    return _resolve_stage(workspace, as_of, diagnostic, continuation_windows(workspace))


def active_learning_stage_if_extended(workspace: Workspace, *, as_of: date, stage_key: str,
                                      window_end_exclusive: date) -> dict | None:
    """Read-only: what ``active_learning_stage`` returns if ``stage_key``'s window reached
    ``window_end_exclusive`` (a window is only ever widened, never shortened).

    It answers "would this day belong to that stage once its window is extended", so a
    caller can check a planned extension before the continuation record is written.
    """
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if type(as_of) is not date:
        raise ContractError("expected date", "as_of")
    if not isinstance(stage_key, str) or not stage_key.strip():
        raise ContractError("expected stage key", "stage_key")
    if type(window_end_exclusive) is not date:
        raise ContractError("expected date", "window_end_exclusive")
    windows = continuation_windows(workspace)
    registered = windows.get(stage_key)
    if registered is None or date.fromisoformat(registered) < window_end_exclusive:
        windows = {**windows, stage_key: window_end_exclusive.isoformat()}
    return _resolve_stage(workspace, as_of, active_stage_plan(workspace, as_of=as_of), windows)


def _resolve_stage(workspace: Workspace, as_of: date, diagnostic: Mapping | None,
                   window_ends: Mapping[str, str]) -> dict | None:
    if diagnostic:
        phase = diagnostic["current_phase"]
        key = "/".join(str(value) for value in (
            diagnostic["session_id"], diagnostic.get("stage_plan_revision", 1),
            phase["index"], phase["start"],
        ))
        return {**diagnostic, "source_kind": "diagnostic", "stage_key": key}
    # Continuation windows apply here only; submit and input preparation keep reading the
    # planned window through load_initial_stage_for_adapter so their snapshots stay stable.
    initial = load_initial_stage_with_windows(
        workspace, as_of=as_of, window_ends=window_ends)
    if initial is None:
        return None
    phase = initial["current_phase"]
    key = "/".join(("self_report", initial["plan_id"], str(initial["revision"]),
                    str(phase["index"])))
    return {**initial, "stage_key": key}


def continuing_stage(workspace: Workspace, day: date) -> dict | None:
    """Latest continuation chain whose window ended on or before day, or None.

    Only the chain whose plans were adopted last counts: once the user adopts another
    plan the old stage must not come back (WP1 N3).
    """
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if type(day) is not date:
        raise ContractError("expected date", "day")
    chains = continuation_chains(workspace)
    if not chains or active_learning_stage(workspace, as_of=day) is not None:
        return None
    last_plan = last_adopted_plan_id(stage_root(workspace))
    ended = [chain for chain in chains.values()
             if last_plan in chain_plan_ids(chain)
             and date.fromisoformat(chain[-1]["window_end_exclusive"]) <= day]
    if not ended:
        return None
    chain = max(ended, key=lambda rows: rows[-1]["window_end_exclusive"])
    return {"root_key": chain[0]["stage_key"],
            "window_end_exclusive": chain[-1]["window_end_exclusive"]}


def load_initial_stage_for_adapter(workspace: Workspace, as_of: date) -> dict | None:
    from .storage import load_initial_stage

    return load_initial_stage(workspace, as_of=as_of)
