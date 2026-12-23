"""M36 append-only revisions of saved teaching content (contracts/daily_learning_content.md).

Public ports: build_daily_revision_input and submit_daily_revision. A revision
preserves the original day file and only changes the active read pointer.
"""

import re
from datetime import date
from pathlib import Path
from uuid import uuid4

from ky.models import ContractError
from ky.workspace import Workspace

from .common import check_day, child_path, object_fields, text
from .input import _daily_input_snapshot, freeze_new_layouts
from .port import _add_display_names, proposal_tasks
from .storage import publish_content_revision, read_json, write_once
from .validation import validate_tasks


def build_daily_revision_input(workspace: Workspace, day: date) -> dict:
    """Capture the current day, fresh context and revision-aware remaining quantity."""
    check_day(workspace, day)
    context, _source_texts, view = _daily_input_snapshot(
        workspace, day, exclude_current_content=True,
    )
    current = view.get("daily_content")
    if current is None:
        raise ContractError("no saved daily content to revise", "date")
    revision = current.get("revision", 0)
    if type(revision) is not int or revision < 0:
        raise ContractError("invalid current revision", "revision")
    identifier = uuid4().hex
    package = {
        "schema_version": 1, "kind": "daily_learning_revision_input",
        "input_id": identifier, "date": day.isoformat(),
        "base_revision": revision, "current_content": current, "context": context,
    }
    staging = child_path(workspace.write_target("staging"), "daily_learning_content")
    path = child_path(staging, f"revision-input--{identifier}.json")
    freeze_new_layouts(workspace, context)
    write_once(path, package)
    return {**package, "path": path.as_posix()}


def submit_daily_revision(workspace: Workspace, proposal: str | Path, *,
                          confirmed: bool) -> dict:
    """Validate a confirmed revision and activate its append-only saved version."""
    if confirmed is not True:
        raise ContractError("explicit confirmation is required", "confirmed")
    path = _proposal_path(workspace, proposal)
    raw = object_fields(read_json(path), {
        "schema_version", "kind", "input_id", "date", "base_revision", "tasks",
    }, "proposal")
    package = _load_revision_input(workspace, raw, path)
    day = date.fromisoformat(package["date"])
    context, source_texts, view = _daily_input_snapshot(
        workspace, day, exclude_current_content=True,
    )
    current = view.get("daily_content")
    current_revision = current.get("revision", 0) if current else -1
    if _is_completed_retry(raw, current, package, current_revision):
        return current
    if current is None or current_revision != package["base_revision"]:
        raise ContractError("daily content revision changed; prepare a new input", "base_revision")
    if current != package["current_content"] or context != package["context"]:
        raise ContractError("daily revision input changed; prepare a new input", "input_id")
    tasks = validate_tasks(workspace, raw["tasks"], package["context"], source_texts, day=day)
    result = {
        "schema_version": 1, "kind": "daily_learning_content",
        "input_id": raw["input_id"], "date": day.isoformat(),
        "stage_key": context["stage_key"],
        "tasks": _add_display_names(tasks, context),
    }
    if context.get("stage_source_kind") == "self_report":
        result["source_kind"] = "self_report"
    return publish_content_revision(
        workspace, day, package["base_revision"], result,
    )


def _proposal_path(workspace: Workspace, proposal: str | Path) -> Path:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if not isinstance(proposal, (str, Path)):
        raise ContractError("expected staged path", "proposal")
    staging = child_path(workspace.write_target("staging"), "daily_learning_content")
    candidate = Path(proposal)
    path = candidate if candidate.is_absolute() else workspace.root / candidate
    try:
        path.resolve().relative_to(staging.resolve())
    except (ValueError, OSError, RuntimeError) as exc:
        raise ContractError("proposal must be inside daily content staging", "proposal") from exc
    return path


def _load_revision_input(workspace: Workspace, proposal: dict, path: Path) -> dict:
    if (type(proposal["schema_version"]) is not int or proposal["schema_version"] != 1
            or proposal["kind"] != "daily_learning_revision_proposal"):
        raise ContractError("invalid revision proposal identity", "proposal.kind")
    identifier = text(proposal["input_id"], "input_id")
    if not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise ContractError("invalid input identity", "input_id")
    if path.name != f"revision-proposal--{identifier}.json":
        raise ContractError("proposal filename does not match input_id", "input_id")
    try:
        day = date.fromisoformat(text(proposal["date"], "date"))
    except ValueError as exc:
        raise ContractError("expected ISO date", "date") from exc
    if day.isoformat() != proposal["date"]:
        raise ContractError("expected ISO date", "date")
    base_revision = proposal["base_revision"]
    if type(base_revision) is not int or base_revision < 0:
        raise ContractError("expected non-negative base revision", "base_revision")
    input_path = child_path(path.parent, f"revision-input--{identifier}.json")
    package = object_fields(read_json(input_path), {
        "schema_version", "kind", "input_id", "date", "base_revision",
        "current_content", "context",
    }, "input")
    if (type(package["schema_version"]) is not int or package["schema_version"] != 1
            or package["kind"] != "daily_learning_revision_input"
            or package["input_id"] != identifier or package["date"] != day.isoformat()
            or package["base_revision"] != base_revision):
        raise ContractError("proposal does not match revision input", "input_id")
    return package


def _is_completed_retry(proposal: dict, current: dict | None,
                        package: dict, current_revision: int) -> bool:
    if current is None or current_revision != package["base_revision"] + 1:
        return False
    return (current["input_id"] == proposal["input_id"]
            and proposal_tasks(current["tasks"]) == proposal["tasks"])
