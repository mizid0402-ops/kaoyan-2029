"""M36 one-day trial preview; see contracts/daily_learning_content.md.

Public ports: build_daily_preview_input, save_daily_preview and load_daily_preview.
Preview files stay in staging and never become formal daily content or stage progress.
"""

import re
from datetime import date
from pathlib import Path
from uuid import uuid4

from ky.models import ContractError
from ky.file_io.atomic import replace_bytes
from ky.workspace import Workspace

from .common import check_day, child_path, object_fields, text
from .input import _daily_input_snapshot
from .storage import json_bytes, read_json, write_once
from .validation import validate_preview_tasks


def _preview_snapshot(workspace: Workspace, day: date) -> tuple[dict, dict[str, str]]:
    source, source_texts, _view = _daily_input_snapshot(
        workspace, day, preview=True,
    )
    context = {
        "budget": source["budget"],
        "stage_confirmed": source["stage_key"] is not None,
        "knowledge_points": source["knowledge_points"],
        "materials": source["materials"],
        "learning_context": source["learning_context"],
        "blockers": source["blockers"],
    }
    return context, source_texts


def build_daily_preview_input(workspace: Workspace, day: date) -> dict:
    """Prepare fresh budget, knowledge and registered-source context for a trial."""
    check_day(workspace, day)
    context, _source_texts = _preview_snapshot(workspace, day)
    identifier = uuid4().hex
    package = {
        "schema_version": 1, "kind": "daily_learning_preview_input",
        "input_id": identifier, "date": day.isoformat(), "context": context,
    }
    staging = child_path(workspace.write_target("staging"), "daily_learning_content")
    path = child_path(staging, f"preview-input--{identifier}.json")
    write_once(path, package)
    return {**package, "path": path.as_posix()}


def save_daily_preview(workspace: Workspace, proposal: str | Path) -> dict:
    """Validate and replace only the date's pending staging preview."""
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
    raw = object_fields(read_json(path), {
        "schema_version", "kind", "input_id", "date", "tasks",
    }, "proposal")
    if (type(raw["schema_version"]) is not int or raw["schema_version"] != 1
            or raw["kind"] != "daily_learning_preview_proposal"):
        raise ContractError("invalid preview proposal identity", "proposal.kind")
    identifier = text(raw["input_id"], "input_id")
    if not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise ContractError("invalid input identity", "input_id")
    try:
        day = date.fromisoformat(text(raw["date"], "date"))
    except ValueError as exc:
        raise ContractError("expected ISO date", "date") from exc
    if day.isoformat() != raw["date"]:
        raise ContractError("expected ISO date", "date")
    package_path = child_path(staging, f"preview-input--{identifier}.json")
    package = object_fields(read_json(package_path), {
        "schema_version", "kind", "input_id", "date", "context",
    }, "input")
    if (package["schema_version"] != 1 or package["kind"] != "daily_learning_preview_input"
            or package["input_id"] != identifier or package["date"] != raw["date"]):
        raise ContractError("proposal does not match preview input", "input_id")
    context, source_texts = _preview_snapshot(workspace, day)
    if context != package["context"]:
        raise ContractError("preview input changed; prepare a new preview input", "input_id")
    validate_preview_tasks(raw["tasks"], context, source_texts)
    result = {
        "schema_version": 1, "kind": "daily_learning_preview",
        "status": "pending_confirmation", "date": day.isoformat(),
        "input_id": identifier, "tasks": _add_display_names(raw["tasks"], context),
    }
    target = child_path(staging, f"preview--{day.isoformat()}.json")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        replace_bytes(target, json_bytes(result))
    except OSError as exc:
        raise ContractError(f"cannot publish preview: {exc}", target.as_posix()) from exc
    return result


def _add_display_names(tasks: list[dict], context: dict) -> list[dict]:
    points = {row["knowledge_point_id"]: row["title"] for row in context["knowledge_points"]}
    materials = {row["resource_id"]: row["title"] for row in context["materials"]}
    result = []
    for task in tasks:
        row = dict(task)
        row["knowledge_point_names"] = [
            points[identifier] for identifier in task["knowledge_point_ids"]
        ]
        row["citations"] = [
            {**citation, "source_title": materials[citation["resource_id"]]}
            for citation in task["citations"]
        ]
        result.append(row)
    return result


def load_daily_preview(workspace: Workspace, day: date) -> dict | None:
    """Read the date's pending preview without creating or applying state."""
    check_day(workspace, day)
    staging = child_path(workspace.write_target("staging"), "daily_learning_content")
    path = child_path(staging, f"preview--{day.isoformat()}.json")
    if not path.exists():
        return None
    result = object_fields(read_json(path), {
        "schema_version", "kind", "status", "date", "input_id", "tasks",
    }, path.as_posix())
    input_id = result["input_id"]
    if (type(result["schema_version"]) is not int or result["schema_version"] != 1
            or result["kind"] != "daily_learning_preview"
            or result["status"] != "pending_confirmation"
            or result["date"] != day.isoformat()
            or not isinstance(input_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", input_id)):
        raise ContractError("invalid saved preview identity", path.as_posix())
    validate_preview_tasks(
        result["tasks"], {}, {}, with_display_names=True, validate_context=False,
    )
    return result
