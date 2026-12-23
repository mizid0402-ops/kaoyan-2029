"""M35 result port; see ``contracts/diagnostics.md`` section 5.

Exports result validation, revision submission, and current-result recovery reads.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from ky.diagnostics.common import ensure_staged_path, get_session, integer, parse_date, text
from ky.diagnostics.paper import read_submitted_paper
from ky.diagnostics.storage import (
    diagnostics_root, read_mapping, read_yaml_artifact, write_once, write_session,
)
from ky.models import ContractError
from ky.workspace import Workspace

ASSESSMENTS = {
    "demonstrated", "needs_review", "needs_foundation", "untested",
    "insufficient_evidence",
}


def _validate_item(row: object, index: int, questions: Mapping[str, Mapping[str, Any]],
                   answers: Mapping[str, Any]) -> dict[str, Any]:
    field = f"result.items[{index}]"
    if not isinstance(row, Mapping):
        raise ContractError("expected mapping", field)
    qid = text(row.get("question_id"), f"{field}.question_id")
    if qid not in questions:
        raise ContractError("unknown or repeated question", f"{field}.question_id")
    status = row.get("status")
    if status not in ("graded", "unanswered", "excluded"):
        raise ContractError("invalid item status", f"{field}.status")
    score = row.get("score")
    answer = answers.get(qid)
    expected_keys = {"question_id", "status", "score", "max_score"}
    if status == "graded":
        expected_keys.add("rationale")
        maximum = row.get("max_score")
        if not isinstance(answer, str) or not answer:
            raise ContractError("graded question must have an answer", f"{field}.status")
        if (isinstance(maximum, bool) or not isinstance(maximum, (int, float))
                or maximum <= 0 or isinstance(score, bool)
                or not isinstance(score, (int, float)) or not 0 <= score <= maximum):
            raise ContractError("score must be within positive max_score", f"{field}.score")
        text(row.get("rationale"), f"{field}.rationale")
    else:
        if score is not None or row.get("max_score") is not None:
            raise ContractError("unanswered/excluded score and max_score must be null",
                                f"{field}.score")
        if status == "unanswered":
            if answer not in (None, ""):
                raise ContractError("answered question cannot be unanswered", f"{field}.status")
        else:
            expected_keys.update({"excluded_reason", "exclusion_evidence"})
            text(row.get("excluded_reason"), f"{field}.excluded_reason")
            text(row.get("exclusion_evidence"), f"{field}.exclusion_evidence")
    if set(row) != expected_keys:
        raise ContractError("result item has invalid fields", field)
    return dict(row)


def _validate_findings(value: object, questions: Mapping[str, Mapping[str, Any]],
                       statuses: Mapping[str, str]) -> list[dict]:
    if not isinstance(value, list):
        raise ContractError("knowledge_findings must be a list", "result.knowledge_findings")
    point_ids = {point for item in questions.values() for point in item["knowledge_point_ids"]}
    evidence_map = {point: {qid for qid, item in questions.items()
                            if point in item["knowledge_point_ids"]}
                    for point in point_ids}
    found: dict[str, dict] = {}
    for index, row in enumerate(value):
        field = f"result.knowledge_findings[{index}]"
        required = {"knowledge_point_id", "assessment", "evidence_question_ids", "rationale"}
        if not isinstance(row, Mapping) or set(row) != required:
            raise ContractError("invalid knowledge finding", field)
        point = text(row["knowledge_point_id"], f"{field}.knowledge_point_id")
        if point not in point_ids or point in found:
            raise ContractError("unknown or duplicate knowledge point", f"{field}.knowledge_point_id")
        if row["assessment"] not in ASSESSMENTS:
            raise ContractError("invalid assessment", f"{field}.assessment")
        evidence = row["evidence_question_ids"]
        if not isinstance(evidence, list) or any(qid not in evidence_map[point] for qid in evidence):
            raise ContractError("evidence does not cover this knowledge point",
                                f"{field}.evidence_question_ids")
        assessment = row["assessment"]
        if assessment == "untested" and evidence:
            raise ContractError("untested must have no evidence", f"{field}.evidence_question_ids")
        if assessment != "untested" and not evidence:
            raise ContractError("finding requires evidence", f"{field}.evidence_question_ids")
        graded_evidence = any(statuses[qid] == "graded" for qid in evidence)
        if assessment in {"demonstrated", "needs_review", "needs_foundation"} and not graded_evidence:
            raise ContractError("assessment requires graded evidence",
                                f"{field}.evidence_question_ids")
        if not graded_evidence and assessment not in {"untested", "insufficient_evidence"}:
            raise ContractError("ungraded evidence only supports untested or insufficient_evidence",
                                f"{field}.assessment")
        text(row["rationale"], f"{field}.rationale")
        found[point] = dict(row)
    if set(found) != point_ids:
        raise ContractError("result must include each tested knowledge point",
                            "result.knowledge_findings")
    return list(found.values())


def validate_result(value: object, session: Mapping[str, Any], paper: Mapping[str, Any],
                    answers: Mapping[str, Any], revision: int) -> dict[str, Any]:
    fields = {"schema_version", "kind", "session_id", "result_revision", "paper_ref",
              "graded_on", "items", "knowledge_findings"}
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ContractError("diagnostic result has invalid fields", "result")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ContractError("schema_version must be integer 1", "result.schema_version")
    if (value["kind"] != "diagnostic_result"
            or value["session_id"] != session["session_id"]):
        raise ContractError("result does not match session", "result.session_id")
    if value["result_revision"] != revision:
        raise ContractError("result revision does not match command", "result.result_revision")
    if value["paper_ref"] != session["paper_path"]:
        raise ContractError("result does not refer to submitted paper", "result.paper_ref")
    parse_date(value["graded_on"], "result.graded_on")
    questions = {item["question_id"]: item for item in paper["questions"]}
    rows = value["items"]
    if not isinstance(rows, list) or len(rows) != len(questions):
        raise ContractError("result must account for every paper question", "result.items")
    normalized = [_validate_item(row, index, questions, answers.get("answers", {}))
                  for index, row in enumerate(rows)]
    if len({row["question_id"] for row in normalized}) != len(questions):
        raise ContractError("duplicate or missing result question", "result.items")
    statuses = {row["question_id"]: row["status"] for row in normalized}
    findings = _validate_findings(value["knowledge_findings"], questions, statuses)
    return {**dict(value), "items": normalized, "knowledge_findings": findings}


def current_result(workspace: Workspace, session: Mapping[str, Any]) -> dict[str, Any] | None:
    revision = session.get("current_result_revision")
    if revision is None:
        return None
    root = diagnostics_root(workspace)
    if root is None:
        raise ContractError("state.diagnostics is not registered", "state.diagnostics")
    path = root / session["session_id"] / "results" / f"result--r{revision}.yaml"
    result = read_mapping(path)
    if result.get("result_revision") != revision:
        raise ContractError("result revision mismatch", path.as_posix())
    return result


def submit_result(workspace: Workspace, session_id: str, staged_path: str | Path,
                  *, revision: int):
    """Validate one explicit AI result revision and preserve earlier revisions."""
    revision = integer(revision, "revision", minimum=1)
    root, session = get_session(workspace, session_id)
    if session["status"] not in ("answers_ready", "result_ready"):
        raise ContractError("result requires answers_ready session", "status")
    current = session.get("current_result_revision") or 0
    if revision > current + 1:
        raise ContractError("revision must be the next consecutive integer", "revision")
    staged = ensure_staged_path(staged_path, workspace, "diagnostics", session_id)
    paper = read_submitted_paper(workspace, session)
    answers = read_mapping(root / session["answers_path"])
    result = validate_result(read_yaml_artifact(staged), session, paper, answers, revision)
    target = root / session_id / "results" / f"result--r{revision}.yaml"
    payload = yaml.safe_dump(result, allow_unicode=True, sort_keys=False).encode("utf-8")
    if revision <= current:
        existing = read_mapping(target)
        if existing != result:
            raise ContractError("result revision already exists with different content", "revision")
        from ky.diagnostics.port import public_session

        return public_session(session)
    write_once(target, payload)
    revisions = list(session.get("result_revisions", []))
    revisions.append(revision)
    session.update(status="result_ready", result_revisions=revisions,
                   current_result_revision=revision,
                   result_path=target.relative_to(root).as_posix())
    write_session(root / f"session--{session_id}.yaml", session)
    from ky.diagnostics.port import public_session

    return public_session(session)
