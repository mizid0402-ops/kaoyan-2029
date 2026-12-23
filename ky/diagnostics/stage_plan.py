"""M35 stage-plan port; see ``contracts/diagnostics.md`` section 6.

Exports confirmed plan submission and date-scoped active-plan lookup.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from ky.diagnostics.common import get_session, integer, parse_date, text
from ky.diagnostics.result import current_result
from ky.diagnostics.input import learnable_points
from ky.diagnostics.storage import diagnostics_root, read_mapping, replace_yaml, write_once
from ky.models import ContractError
from ky.workspace import Workspace
from ky.diagnostics.common import ensure_staged_path
from ky.diagnostics.storage import read_yaml_artifact


def _response(value: object, session: Mapping[str, Any]) -> dict[str, Any] | None:
    if value is None and not session["self_study_text"].strip():
        return None
    fields = {"session_id", "decision", "reason", "evidence_quote"}
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ContractError("invalid diagnostic_response", "stage_plan.diagnostic_response")
    if value["session_id"] != session["session_id"]:
        raise ContractError("response session id mismatch", "stage_plan.diagnostic_response")
    if value["decision"] not in ("adjust", "retain", "clarify"):
        raise ContractError("invalid response decision", "stage_plan.diagnostic_response.decision")
    text(value["reason"], "stage_plan.diagnostic_response.reason")
    quote = value["evidence_quote"]
    if not isinstance(quote, str):
        raise ContractError("evidence_quote must be text", "stage_plan.diagnostic_response.evidence_quote")
    if session["self_study_text"].strip() and (
            not quote or quote not in session["self_study_text"]):
        raise ContractError("evidence quote is not from original self-study text",
                            "stage_plan.diagnostic_response.evidence_quote")
    if not session["self_study_text"].strip() and quote:
        raise ContractError("quote must be empty when no self-study text was supplied",
                            "stage_plan.diagnostic_response.evidence_quote")
    return dict(value)


def _content_item(item: object, field: str, subjects: set[str], points: set[str],
                  features: Mapping[str, set[str]]) -> tuple[dict[str, Any], int]:
    fields = {"subject_id", "knowledge_point_ids", "activity", "quantity", "unit",
              "estimated_minutes"}
    if not isinstance(item, Mapping) or set(item) != fields:
        raise ContractError("invalid content fields", field)
    subject = item["subject_id"]
    if subject not in subjects:
        raise ContractError("subject is not in session", f"{field}.subject_id")
    ids = item["knowledge_point_ids"]
    if not isinstance(ids, list) or not ids or any(point not in points for point in ids):
        raise ContractError("unknown or missing knowledge points", f"{field}.knowledge_point_ids")
    text(item["activity"], f"{field}.activity")
    integer(item["quantity"], f"{field}.quantity", minimum=1)
    unit = text(item["unit"], f"{field}.unit")
    if unit == "new_words" and "vocabulary" not in features.get(subject, set()):
        raise ContractError("new_words requires vocabulary feature", f"{field}.unit")
    minutes = integer(item["estimated_minutes"], f"{field}.estimated_minutes")
    return dict(item), minutes


def _phase(phase: object, index: int, *, session: Mapping[str, Any], subjects: set[str],
           points: set[str], features: Mapping[str, set[str]],
           prior_end: date | None) -> tuple[dict[str, Any], date, int]:
    field = f"stage_plan.phases[{index}]"
    required = {"index", "start", "end_exclusive", "content", "review_minutes"}
    if not isinstance(phase, Mapping) or set(phase) != required:
        raise ContractError("invalid phase fields", field)
    if type(phase["index"]) is not int or phase["index"] != index:
        raise ContractError("phase index must be consecutive", f"{field}.index")
    start = parse_date(phase["start"], f"{field}.start")
    end = parse_date(phase["end_exclusive"], f"{field}.end_exclusive")
    if end <= start or start < parse_date(session["phase_start"], "phase_start"):
        raise ContractError("phase dates outside session horizon", field)
    if end > parse_date(session["phase_end"], "phase_end"):
        raise ContractError("phase ends after session phase_end", f"{field}.end_exclusive")
    if prior_end is not None and start != prior_end:
        raise ContractError("phase intervals must be consecutive", f"{field}.start")
    content = phase["content"]
    if not isinstance(content, list) or not content:
        raise ContractError("content must be non-empty", f"{field}.content")
    rows, minutes = [], 0
    for item_index, item in enumerate(content):
        row, estimate = _content_item(
            item, f"{field}.content[{item_index}]", subjects, points, features,
        )
        rows.append(row)
        minutes += estimate
    quotas = phase["review_minutes"]
    if not isinstance(quotas, Mapping) or any(subject not in subjects for subject in quotas):
        raise ContractError("review_minutes has an unknown subject", f"{field}.review_minutes")
    for subject, value in quotas.items():
        integer(value, f"{field}.review_minutes.{subject}")
    return {**dict(phase), "content": rows}, end, minutes


def validate_stage_plan(value: object, session: Mapping[str, Any],
                        result: Mapping[str, Any], workspace: Workspace) -> dict[str, Any]:
    fields = {"schema_version", "kind", "session_id", "result_revision", "effective_from",
              "next_diagnostic_on", "available_minutes", "diagnostic_response",
              "overall_route", "phases"}
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ContractError("stage plan has invalid fields", "stage_plan")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ContractError("schema_version must be integer 1", "stage_plan.schema_version")
    if value["kind"] != "diagnostic_stage_plan" or value["session_id"] != session["session_id"]:
        raise ContractError("stage plan does not match session", "stage_plan.session_id")
    if value["result_revision"] != session["current_result_revision"]:
        raise ContractError("stage plan result revision is stale", "stage_plan.result_revision")
    effective = parse_date(value["effective_from"], "stage_plan.effective_from")
    next_test = parse_date(value["next_diagnostic_on"], "stage_plan.next_diagnostic_on")
    if effective != parse_date(session["phase_start"], "phase_start"):
        raise ContractError("effective_from must match phase_start", "stage_plan.effective_from")
    if not parse_date(session["created_on"], "created_on") < next_test <= parse_date(
            session["target_date"], "target_date"):
        raise ContractError("next diagnostic date outside session horizon",
                            "stage_plan.next_diagnostic_on")
    budget = integer(value["available_minutes"], "stage_plan.available_minutes")
    if budget != session["available_minutes"]:
        raise ContractError("available_minutes does not match session",
                            "stage_plan.available_minutes")
    response = _response(value["diagnostic_response"], session)
    text(value["overall_route"], "stage_plan.overall_route")
    phases = value["phases"]
    if not isinstance(phases, list) or not phases:
        raise ContractError("phases must be non-empty", "stage_plan.phases")
    point_map = learnable_points(workspace, session["subjects"])
    points = {point["id"] for values in point_map.values() for point in values}
    subjects = set(session["subjects"])
    features = {subject: set(workspace.subject_profiles[subject].features) for subject in subjects}
    normalized, last_end, minutes = [], None, 0
    for index, phase in enumerate(phases):
        row, last_end, estimate = _phase(
            phase, index, session=session, subjects=subjects, points=points,
            features=features, prior_end=last_end,
        )
        for item_index, item in enumerate(row["content"]):
            subject_points = {point["id"] for point in point_map[item["subject_id"]]}
            if any(point not in subject_points for point in item["knowledge_point_ids"]):
                raise ContractError("knowledge point does not belong to subject",
                                    f"stage_plan.phases[{index}].content[{item_index}].knowledge_point_ids")
        normalized.append(row)
        days = (parse_date(row["end_exclusive"], "end_exclusive")
                - parse_date(row["start"], "start")).days
        minutes += estimate + sum(row["review_minutes"].values()) * days
    if normalized[0]["start"] != effective.isoformat():
        raise ContractError("first phase must begin on effective_from", "stage_plan.phases[0].start")
    if minutes > budget:
        raise ContractError("stage plan exceeds available minute budget", "stage_plan.phases")
    return {**dict(value), "diagnostic_response": response, "phases": normalized}


def submit_stage_plan(workspace: Workspace, session_id: str, staged_path: str | Path,
                      *, confirmed: bool,
                      expected_plan: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Persist a validated plan as active only with explicit caller confirmation."""
    if type(confirmed) is not bool or not confirmed:
        raise ContractError("explicit confirmed=True is required", "confirmed")
    if expected_plan is not None and not isinstance(expected_plan, Mapping):
        raise ContractError("expected a previewed plan mapping", "expected_plan")
    root, session = get_session(workspace, session_id)
    if session["status"] != "result_ready":
        raise ContractError("stage plan requires result_ready session", "status")
    staged = ensure_staged_path(staged_path, workspace, "diagnostics", session_id)
    result = current_result(workspace, session)
    if result is None:
        raise ContractError("session has no result", "result_revision")
    plan = validate_stage_plan(read_yaml_artifact(staged), session, result, workspace)
    if expected_plan is not None and plan != expected_plan:
        raise ContractError("阶段方案已变化，请刷新后重新确认", "expected_plan")
    plan_root = root / "stage_plans"
    try:
        plan_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ContractError(f"cannot prepare stage-plan storage: {exc}",
                            plan_root.as_posix()) from exc
    revision, destination = _find_or_publish_plan(plan_root, plan)
    _append_active_index(root, plan, revision, destination)
    return {**plan, "path": destination.as_posix()}


def _find_or_publish_plan(plan_root: Path, plan: Mapping[str, Any]) -> tuple[int, Path]:
    published = [(int(path.stem.removeprefix("stage-plan--r")), path)
                 for path in plan_root.glob("stage-plan--r*.yaml")]
    latest_revision = 0
    if published:
        latest_revision, latest_path = max(published, key=lambda row: row[0])
        existing = read_mapping(latest_path)
        existing.pop("stage_plan_revision", None)
        # Reusing an older plan would leave a later confirmation active.
        if existing == dict(plan):
            return latest_revision, latest_path
    revision = latest_revision + 1
    plan_with_revision = {**dict(plan), "stage_plan_revision": revision}
    destination = plan_root / f"stage-plan--r{revision}.yaml"
    payload = yaml.safe_dump(plan_with_revision, allow_unicode=True, sort_keys=False).encode("utf-8")
    write_once(destination, payload)
    return revision, destination


def _append_active_index(root: Path, plan: Mapping[str, Any], revision: int,
                         destination: Path) -> None:
    index_path = root / "active_stage_plans.yaml"
    history = read_mapping(index_path).get("history", []) if index_path.exists() else []
    history = list(history)
    entry = {"revision": revision, "path": destination.relative_to(root).as_posix(),
             "effective_from": plan["effective_from"], "session_id": plan["session_id"]}
    if entry not in history:
        history.append(entry)
    replace_yaml(index_path, {"schema_version": 1, "history": history})


def active_stage_plan(workspace: Workspace, *, as_of: date | str) -> dict[str, Any] | None:
    """Return the confirmed plan phase covering the requested day, if any."""
    day = parse_date(as_of, "as_of")
    root = diagnostics_root(workspace)
    if root is None or not (root / "active_stage_plans.yaml").is_file():
        return None
    history = read_mapping(root / "active_stage_plans.yaml").get("history")
    if not isinstance(history, list):
        raise ContractError("invalid active stage plan history", "active_stage_plans.history")
    matches = []
    for row in history:
        plan = read_mapping(root / row["path"])
        phase = next((phase for phase in plan["phases"]
                      if parse_date(phase["start"], "phase.start") <= day
                      < parse_date(phase["end_exclusive"], "phase.end_exclusive")), None)
        if phase is not None:
            matches.append((row, plan, phase))
    if not matches:
        return None
    row, plan, phase = max(matches, key=lambda item: (item[0]["effective_from"],
                                                       item[0]["revision"]))
    return {**plan, "current_phase": dict(phase)}
