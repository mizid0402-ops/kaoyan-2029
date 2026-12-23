"""M37 append-only stage plan storage; see contracts/initial_stage.md."""

import json
import os
import tempfile
from collections.abc import Mapping
from datetime import date
from pathlib import Path

from ky.models import ContractError
from ky.file_io.atomic import replace_bytes
from ky.workspace import Workspace


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ContractError(f"cannot read JSON: {exc}", path.as_posix()) from exc
    if not isinstance(value, dict):
        raise ContractError("expected JSON object", path.as_posix())
    return value


def write_once(path: Path, payload: bytes) -> None:
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=".initial-stage-", dir=path.parent)
        temporary = Path(name)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
        if temporary.read_bytes() != payload:
            raise ContractError("temporary write verification failed", path.as_posix())
        os.link(temporary, path)
    except OSError as exc:
        raise ContractError(f"cannot publish stage plan: {exc}", path.as_posix()) from exc
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as exc:
                raise ContractError(f"cannot clean temporary file: {exc}",
                                    temporary.as_posix()) from exc


def stage_root(workspace: Workspace, *, writing: bool = False) -> Path | None:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if workspace.initial_stage is None:
        if writing:
            raise ContractError("not registered", "state.initial_stage")
        return None
    return workspace.write_target("state.initial_stage")


def _active_history(root: Path) -> list[dict]:
    path = root / "active.json"
    if not path.exists():
        return []
    value = read_json(path)
    if value.get("schema_version") != 1 or not isinstance(value.get("history"), list):
        raise ContractError("invalid active index", path.as_posix())
    return value["history"]


def load_initial_stage(workspace: Workspace, *, as_of: date) -> dict | None:
    return load_initial_stage_with_windows(workspace, as_of=as_of, window_ends={})


def load_initial_stage_with_windows(workspace: Workspace, *, as_of: date,
                                    window_ends: Mapping[str, str]) -> dict | None:
    """Like load_initial_stage, but a phase window ends at the later of its planned end
    and window_ends[stage_key] (M37 continuation records; only the phase is widened)."""
    if type(as_of) is not date:
        raise ContractError("expected date", "as_of")
    root = stage_root(workspace)
    if root is None:
        return None
    if root.exists() and not root.is_dir():
        raise ContractError("expected initial-stage directory", root.as_posix())
    if not root.is_dir():
        return None
    candidates = []
    for history_index, row in enumerate(_active_history(root)):
        plan = read_json(root / row["path"])
        for phase in plan["phases"]:
            phase = _widened_phase(plan, row["revision"], phase, window_ends)
            if date.fromisoformat(phase["start"]) <= as_of < date.fromisoformat(
                    phase["end_exclusive"]):
                candidates.append((history_index, row["revision"], plan, phase))
    if not candidates:
        return None
    _history_index, revision, plan, phase = max(candidates, key=lambda row: row[0])
    return {**plan, "revision": revision, "current_phase": dict(phase)}


def _widened_phase(plan: dict, revision: int, phase: dict,
                   window_ends: Mapping[str, str]) -> dict:
    if not window_ends:
        return phase
    key ="/".join(("self_report", plan["plan_id"], str(revision), str(phase["index"])))
    extended = window_ends.get(key)
    if extended is None or date.fromisoformat(extended) <= date.fromisoformat(
            phase["end_exclusive"]):
        return phase
    return {**phase, "end_exclusive": extended}


def last_adopted_plan_id(root: Path) -> str | None:
    """plan_id of the newest entry in active.json (append order), or None when empty."""
    history = _active_history(root)
    return history[-1]["plan_id"] if history else None


def publish_revision(root: Path, plan_id: str, plan: dict) -> tuple[int, Path]:
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ContractError(f"cannot prepare initial-stage storage: {exc}",
                            root.as_posix()) from exc
    revisions = []
    for path in root.glob(f"plan--{plan_id}--r*.json"):
        try:
            revisions.append((int(path.stem.rsplit("--r", 1)[1]), path))
        except ValueError as exc:
            raise ContractError("invalid revision filename", path.as_posix()) from exc
    latest = max(revisions, default=(0, None), key=lambda row: row[0])
    if latest[1] is not None:
        existing = read_json(latest[1])
        comparable = {key: value for key, value in existing.items() if key != "revision"}
        if comparable == plan:
            return latest[0], latest[1]
    revision = latest[0] + 1
    destination = root / f"plan--{plan_id}--r{revision}.json"
    write_once(destination, json_bytes({**plan, "revision": revision}))
    return revision, destination


def activate_revision(root: Path, plan_id: str, revision: int, path: Path,
                      effective_from: str) -> None:
    history = _active_history(root)
    entry = {"plan_id": plan_id, "revision": revision,
             "path": path.name, "effective_from": effective_from}
    if entry not in history:
        history.append(entry)
    path = root / "active.json"
    try:
        replace_bytes(path, json_bytes({"schema_version": 1, "history": history}))
    except OSError as exc:
        raise ContractError(f"cannot update active stage index: {exc}",
                            path.as_posix()) from exc
