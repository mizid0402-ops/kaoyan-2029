"""M36 staged teaching-content submission; see contracts/daily_learning_content.md.

Public ports: read_daily_submission, submit_daily_content and proposal_tasks. Input identity
and context are validated before immutable publication; identical submission can be retried.
"""

import re
from datetime import date
from pathlib import Path

from ky.models import ContractError
from ky.workspace import Workspace

from .common import child_path, object_fields, text
from .input import _daily_input_snapshot
from .storage import content_root, load_daily_content, read_json, write_once
from .validation import validate_tasks


def submit_daily_content(workspace: Workspace, proposal: str | Path) -> dict:
    """Accept only the current staged proposal, without changing learning state."""
    root = content_root(workspace, writing=True)
    staging = child_path(workspace.write_target("staging"), "daily_learning_content")
    if not isinstance(proposal, (str, Path)):
        raise ContractError("expected staged path", "proposal")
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
            or raw["kind"] != "daily_learning_content_proposal"):
        raise ContractError("invalid proposal identity", "proposal.kind")
    identifier = text(raw["input_id"], "input_id")
    if not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise ContractError("invalid input identity", "input_id")
    try:
        day = date.fromisoformat(text(raw["date"], "date"))
    except ValueError as exc:
        raise ContractError("expected ISO date", "date") from exc
    if day.isoformat() != raw["date"]:
        raise ContractError("expected ISO date", "date")
    package = object_fields(read_json(child_path(staging, f"input--{identifier}.json")), {
        "schema_version", "kind", "input_id", "date", "context",
    }, "input")
    if (package["input_id"] != identifier or package["date"] != raw["date"]
            or package["kind"] != "daily_learning_input" or package["schema_version"] != 1):
        raise ContractError("proposal does not match input", "input_id")
    existing = load_daily_content(workspace, day)
    if existing is not None:
        if (existing["input_id"] == identifier
                and proposal_tasks(existing["tasks"]) == raw["tasks"]):
            return existing
        raise ContractError("daily content already exists", "date")
    context, source_texts, _view = _daily_input_snapshot(workspace, day)
    if context != package["context"]:
        raise ContractError("input changed; prepare a new daily input", "input_id")
    tasks = validate_tasks(workspace, raw["tasks"], package["context"], source_texts, day=day)
    result = {**raw, "kind": "daily_learning_content", "stage_key": context["stage_key"],
              "tasks": _add_display_names(tasks, context)}
    if context.get("stage_source_kind") == "self_report":
        result["source_kind"] = "self_report"
    write_once(child_path(root, day.isoformat() + ".json"), result)
    return result


def read_daily_submission(
    workspace: Workspace, input_id: str,
) -> tuple[dict, list[dict], Path] | None:
    """Return the original staged context, proposal tasks and path for a possible replay."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if not isinstance(input_id, str) or not re.fullmatch(r"[0-9a-f]{32}", input_id):
        raise ContractError("invalid input identity", "input_id")
    staging = child_path(workspace.write_target("staging"), "daily_learning_content")
    input_path = child_path(staging, f"input--{input_id}.json")
    proposal_path = child_path(staging, f"proposal--{input_id}.json")
    if not input_path.exists() or not proposal_path.exists():
        return None
    package = object_fields(read_json(input_path), {
        "schema_version", "kind", "input_id", "date", "context",
    }, input_path.as_posix())
    proposal = object_fields(read_json(proposal_path), {
        "schema_version", "kind", "input_id", "date", "tasks",
    }, proposal_path.as_posix())
    if (package["kind"] != "daily_learning_input" or package["input_id"] != input_id
            or type(package["schema_version"]) is not int or package["schema_version"] != 1
            or not isinstance(package["context"], dict)):
        raise ContractError("invalid staged daily input", input_path.as_posix())
    if (proposal["kind"] != "daily_learning_content_proposal" or proposal["input_id"] != input_id
            or type(proposal["schema_version"]) is not int or proposal["schema_version"] != 1
            or proposal["date"] != package["date"] or not isinstance(proposal["tasks"], list)):
        raise ContractError("invalid staged daily proposal", proposal_path.as_posix())
    return package["context"], proposal["tasks"], proposal_path


def _add_display_names(tasks: list[dict], context: dict) -> list[dict]:
    points = {row["knowledge_point_id"]: row["title"] for row in context["knowledge_points"]}
    materials = {row["resource_id"]: row["title"] for row in context["materials"]}
    enriched = []
    for task in tasks:
        row = dict(task)
        row["knowledge_point_names"] = [points[identifier]
                                        for identifier in task["knowledge_point_ids"]]
        row["citations"] = [
            {**citation, "source_title": materials[citation["resource_id"]]}
            for citation in task["citations"]
        ]
        enriched.append(row)
    return enriched


def proposal_tasks(tasks: list[dict]) -> list[dict]:
    """Reverse publication metadata for retries and keep operations (P2-3)."""
    restored = []
    for task in tasks:
        row = {key: value for key, value in task.items() if key != "knowledge_point_names"}
        row["citations"] = [
            {key: value for key, value in citation.items() if key != "source_title"}
            for citation in task["citations"]
        ]
        if "lesson_blocks" in task and "reissue_of" not in task:
            row["lesson_blocks"] = {
                "schema_version": task["lesson_blocks"]["schema_version"],
                "entries": [{"id": entry["id"], "payload": entry["payload"]}
                            for entry in task["lesson_blocks"]["entries"]],
            }
        restored.append(row)
    return restored
