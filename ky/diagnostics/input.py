"""M35 input assembly (``contracts/diagnostics.md`` section 4).

Public interfaces: :func:`learnable_points`, :func:`diagnostic_input_data`,
:func:`build_diagnostic_input`, and :func:`load_current_input`.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Sequence

from ky.diagnostics.common import get_session, parse_date
from ky.diagnostics.storage import diagnostics_root, write_session
from ky.knowledge.hierarchy import learnable_tree
from ky.knowledge.knowledge_point import load_knowledge_points
from ky.models import ContractError
from ky.file_io.canonical_json import canonical_json_bytes
from ky.review.check_questions import (
    candidate_check_questions_loaded,
    load_check_question_sources,
)
from ky.file_io.atomic import replace_bytes
from ky.workspace import Workspace


def _subject_outlines(workspace: Workspace, subjects: Sequence[str]):
    outlines = {}
    for subject in subjects:
        tree_path = workspace.require(f"reference.knowledge_trees.{subject}")
        try:
            tree = load_knowledge_points(tree_path)
            grammar = workspace.subject_profiles[subject].tree_grammar
            if grammar is None:
                raise ContractError("tree grammar is not registered", f"subjects.{subject}")
            view = learnable_tree(tree, grammar)
        except (ValueError, KeyError) as exc:
            raise ContractError(str(exc), f"reference.knowledge_trees.{subject}") from exc
        outlines[subject] = view
    return outlines


def learnable_points(workspace: Workspace, subjects: Sequence[str]) -> dict[str, list[dict]]:
    outlines = _subject_outlines(workspace, subjects)
    return {
        subject: [
            {"id": point_id, "title": point.title}
            for point_id, point in sorted(view.points_by_id.items())
            if point_id not in view.trackers
        ]
        for subject, view in outlines.items()
    }


def _question_sources(
    workspace: Workspace,
    points: Mapping[str, Sequence[Mapping[str, str]]],
    outlines: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    subjects = tuple(sorted(points))
    sources = load_check_question_sources(workspace, subjects)
    inputs: list[dict[str, Any]] = []
    source_map: dict[str, dict[str, Any]] = {}
    for subject in sorted(points):
        for point in points[subject]:
            candidates = candidate_check_questions_loaded(
                subject, point["id"], sources["indexes"][subject],
                sources["per_question"], outline=outlines[subject],
                ancestor_fallback=True, include_details=True,
            )["candidates"]
            chain = []
            current = point["id"]
            while current is not None:
                record = outlines[subject].points_by_id[current]
                chain.append({"id": current, "title": record.title})
                current = outlines[subject].parents[current]
            package = {
                "schema_version": 1, "kind": "adapted_questions_input",
                "knowledge_point": {"id": point["id"], "title": point["title"],
                                    "tree_path": list(reversed(chain))},
                "syllabus": _point_syllabus(outlines[subject], point["id"]),
                "basis": "past_questions" if candidates else "syllabus",
                "candidates": candidates,
            }
            inputs.append(dict(package))
            for candidate in package["candidates"]:
                qid = candidate["question_id"]
                entry = source_map.setdefault(qid, {**candidate, "knowledge_point_ids": []})
                if point["id"] not in entry["knowledge_point_ids"]:
                    entry["knowledge_point_ids"].append(point["id"])
    if not source_map:
        raise ContractError("no registered real-question candidates for selected subjects",
                            "reference.exam_indexes")
    return inputs, source_map


def _point_syllabus(outline: Any, point_id: str) -> list[dict[str, str]]:
    found = [point_id]
    pending = list(outline.children.get(point_id, ()))
    while pending:
        current = pending.pop(0)
        found.append(current)
        pending.extend(outline.children.get(current, ()))
    return [{"id": item_id, "title": outline.points_by_id[item_id].title}
            for item_id in found]


def diagnostic_input_data(
    workspace: Workspace, session: Mapping[str, Any], as_of: date,
) -> tuple[dict[str, Any], str, dict[str, dict[str, Any]]]:
    """Assemble input from registered tree and M24/M31 real-question ports."""
    outlines = _subject_outlines(workspace, session["subjects"])
    points = {
        subject: [
            {"id": point_id, "title": point.title}
            for point_id, point in sorted(view.points_by_id.items())
            if point_id not in view.trackers
        ]
        for subject, view in outlines.items()
    }
    adapted_inputs, source_map = _question_sources(workspace, points, outlines)
    previous_result = None
    if session.get("previous_session_id"):
        previous = get_session(workspace, session["previous_session_id"])[1]
        from ky.diagnostics.result import current_result

        previous_result = current_result(workspace, previous)
    learning = {"schema_version": 1, "as_of": as_of.isoformat(), "notes": []}
    if workspace.learning_notes is not None:
        from ky.learning_notes import learning_context

        learning = dict(learning_context(workspace, as_of=as_of))
    package = {
        "schema_version": 1, "kind": "diagnostic_input",
        "session_id": session["session_id"], "as_of": as_of.isoformat(),
        "diagnostic_kind": session["kind"], "question_count": session["question_count"],
        "exam_task": session["exam_task"], "target_date": session["target_date"],
        "phase": {"start": session["phase_start"], "end": session["phase_end"],
                  "available_minutes": session["available_minutes"]},
        "self_study_text": session["self_study_text"], "subjects": points,
        "subject_features": {
            subject: list(workspace.subject_profiles[subject].features)
            for subject in session["subjects"]
        },
        "adapted_question_inputs": adapted_inputs,
        "learning_context": learning, "previous_result": previous_result,
    }
    question_sources = {
        subject: workspace.subject_profiles[subject].question_source
        for subject in session["subjects"]
    }
    if any(source != "full_exam" for source in question_sources.values()):
        package["subject_question_sources"] = question_sources
    digest = hashlib.sha256(canonical_json_bytes(package)).hexdigest()
    return package, digest, source_map


def _staging_target(workspace: Workspace, target: Path, category: str) -> None:
    staging = workspace.write_target("staging")
    category_root = staging / category
    try:
        resolved_staging = staging.resolve(strict=False)
        resolved_category = category_root.resolve(strict=False)
        resolved_category.relative_to(resolved_staging)
        target.resolve(strict=False).relative_to(resolved_category)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ContractError("target resolves outside staging category", target.as_posix()) from exc


def build_diagnostic_input(
    workspace: Workspace, session_id: str, *, as_of: date | str,
) -> tuple[Path, str]:
    """Build and write a canonical AI input package for one diagnostic session."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    day = parse_date(as_of, "as_of")
    root, session = get_session(workspace, session_id)
    if session["status"] not in ("created", "input_ready"):
        raise ContractError("input can only be built before paper submission", "status")
    package, digest, _ = diagnostic_input_data(workspace, session, day)
    staging = workspace.write_target("staging")
    target = staging / "inputs" / f"diagnostics--{session_id}--{digest[:12]}.json"
    _staging_target(workspace, target, "inputs")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        replace_bytes(target, canonical_json_bytes(package))
    except OSError as exc:
        raise ContractError(f"cannot write diagnostic input: {exc}", target.as_posix()) from exc
    session.update(status="input_ready", input_path=target.relative_to(staging).as_posix(),
                   input_hash=digest)
    write_session(root / f"session--{session_id}.yaml", session)
    return target, digest


def load_current_input(
    workspace: Workspace, session: Mapping[str, Any],
) -> tuple[dict[str, Any], str, dict[str, dict[str, Any]]]:
    """Load the saved package and reject stale source inputs."""
    staging = workspace.write_target("staging")
    path = staging / session["input_path"]
    try:
        package = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot read diagnostic input: {exc}", path.as_posix()) from exc
    digest = hashlib.sha256(canonical_json_bytes(package)).hexdigest()
    if digest != session.get("input_hash"):
        raise ContractError("diagnostic input changed", path.as_posix())
    regenerated, regenerated_hash, sources = diagnostic_input_data(
        workspace, session, parse_date(package.get("as_of"), "as_of"),
    )
    if regenerated_hash != digest or regenerated != package:
        raise ContractError("diagnostic sources changed; rebuild input", path.as_posix())
    return package, digest, sources
