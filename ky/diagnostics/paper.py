"""M35 paper and answer port; see ``contracts/diagnostics.md`` sections 4–5.

Exports staged paper submission, submitted-paper reads, and verbatim answer capture.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from ky.diagnostics.common import ensure_staged_path, get_session, text
from ky.diagnostics.input import load_current_input
from ky.diagnostics.storage import read_yaml_artifact, write_once, write_session
from ky.models import ContractError
from ky.workspace import Workspace


_PAPER_FIELDS = {"schema_version", "kind", "session_id", "input_hash", "questions"}
_QUESTION_FIELDS = {
    "question_id", "subject_id", "knowledge_point_ids", "source_question_id",
    "source_location", "stem", "answer", "explanation", "rubric", "difficulty",
}


def _validate_question(
    item: object, index: int, sources: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    field = f"paper.questions[{index}]"
    if not isinstance(item, Mapping) or set(item) != _QUESTION_FIELDS:
        raise ContractError("question has invalid fields", field)
    question_id = text(item["question_id"], f"{field}.question_id")
    source_id = text(item["source_question_id"], f"{field}.source_question_id")
    source = sources.get(source_id)
    if source is None:
        raise ContractError("source question is not in diagnostic input",
                            f"{field}.source_question_id")
    if item["subject_id"] != source["subject_id"]:
        raise ContractError("subject does not match source question", f"{field}.subject_id")
    points = item["knowledge_point_ids"]
    if (not isinstance(points, list) or not points
            or any(point not in source["knowledge_point_ids"] for point in points)):
        raise ContractError("knowledge points do not match source mappings",
                            f"{field}.knowledge_point_ids")
    location = item["source_location"]
    expected = {"exam_year": source["exam_year"],
                "page": source["locator"].get("page"), "locator": source["locator"]}
    if location != expected:
        raise ContractError("source location does not match registry", f"{field}.source_location")
    for key in ("stem", "answer", "explanation", "rubric"):
        text(item[key], f"{field}.{key}")
    if item["difficulty"] not in ("basic", "intermediate", "advanced"):
        raise ContractError("invalid difficulty", f"{field}.difficulty")
    return dict(item)


def validate_paper(
    value: object, session: Mapping[str, Any], digest: str,
    sources: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != _PAPER_FIELDS:
        raise ContractError("diagnostic paper has invalid fields", "paper")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ContractError("schema_version must be integer 1", "paper.schema_version")
    if value["kind"] != "diagnostic_paper" or value["session_id"] != session["session_id"]:
        raise ContractError("paper does not match session", "paper.session_id")
    if value["input_hash"] != digest:
        raise ContractError("paper input_hash is stale", "paper.input_hash")
    questions = value["questions"]
    if not isinstance(questions, list) or len(questions) != session["question_count"]:
        raise ContractError("paper question count does not match session", "paper.questions")
    normalized = [_validate_question(item, index, sources)
                  for index, item in enumerate(questions)]
    ids = [item["question_id"] for item in normalized]
    if len(ids) != len(set(ids)):
        raise ContractError("duplicate question id", "paper.questions")
    return {**dict(value), "questions": normalized}


def submit_paper(workspace: Workspace, session_id: str, staged_path: str | Path):
    """Validate a source-grounded staged paper and transition to paper_ready."""
    root, session = get_session(workspace, session_id)
    if session["status"] != "input_ready":
        raise ContractError("paper requires input_ready session", "status")
    path = ensure_staged_path(staged_path, workspace, "diagnostics", session_id)
    _, digest, sources = load_current_input(workspace, session)
    paper = validate_paper(read_yaml_artifact(path), session, digest, sources)
    target = root / session_id / "paper.yaml"
    payload = yaml.safe_dump(paper, allow_unicode=True, sort_keys=False).encode("utf-8")
    write_once(target, payload)
    session.update(status="paper_ready", paper_path=target.relative_to(root).as_posix())
    write_session(root / f"session--{session_id}.yaml", session)
    from ky.diagnostics.port import public_session

    return public_session(session)


def read_submitted_paper(workspace: Workspace, session: Mapping[str, Any]) -> dict[str, Any]:
    root, _ = get_session(workspace, session["session_id"])
    from ky.diagnostics.storage import read_mapping

    return read_mapping(root / session["paper_path"])


def record_answers(
    workspace: Workspace, session_id: str, answers: Mapping[str, str], *,
    recorded_on: str,
):
    """Save answer strings without trimming, rewriting, or grading them."""
    if not isinstance(answers, Mapping):
        raise ContractError("answers must be a mapping", "answers")
    normalized = {
        text(key, "answers.question_id"): text(value, f"answers.{key}", allow_empty=True)
        for key, value in answers.items()
    }
    from ky.diagnostics.common import parse_date

    day = parse_date(recorded_on, "recorded_on")
    root, session = get_session(workspace, session_id)
    if session["status"] != "paper_ready":
        raise ContractError("answers require paper_ready session", "status")
    paper = read_submitted_paper(workspace, session)
    question_ids = {item["question_id"] for item in paper["questions"]}
    if set(normalized) - question_ids:
        raise ContractError("answer references an unknown question", "answers")
    answer_file = root / session_id / "answers.yaml"
    content = {"schema_version": 1, "session_id": session_id,
               "recorded_on": day.isoformat(), "answers": normalized}
    payload = yaml.safe_dump(content, allow_unicode=True, sort_keys=False).encode("utf-8")
    write_once(answer_file, payload)
    session.update(status="answers_ready", answers_path=answer_file.relative_to(root).as_posix(),
                   recorded_on=day.isoformat())
    write_session(root / f"session--{session_id}.yaml", session)
    from ky.diagnostics.port import public_session

    return public_session(session)
