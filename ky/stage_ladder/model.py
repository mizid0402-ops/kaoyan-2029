"""M85 ladder models and validation (contracts/stage_ladder.md).

Public ports: load_ladder, validate_ladder, validate_ladder_records,
load_month_manifest and validate_month_manifest.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from ky.models import ContractError, load_yaml_text
from ky.requirement_graph import RequirementGraph, trace


@dataclass(frozen=True)
class RepresentativeQuestion:
    target_id: str
    solution_id: str


@dataclass(frozen=True)
class StageStep:
    requirement_id: str
    representative_questions: tuple[RepresentativeQuestion, ...]


@dataclass(frozen=True)
class StageDefinition:
    id: str
    label: str
    basis: str
    inference_note: str | None
    previous_stage_id: str | None
    required_steps: tuple[StageStep, ...]


@dataclass(frozen=True)
class StageLadder:
    schema_version: int
    kind: str
    subject_id: str
    graph_id: str
    graph_revision: int
    ladder_id: str
    revision: int
    stages: tuple[StageDefinition, ...]


@dataclass(frozen=True)
class VetoRequest:
    reason: str


@dataclass(frozen=True)
class SubjectRevisionInput:
    subject_id: str
    ladder_path: Path
    graph_path: Path
    evidence_path: Path
    current_stage_id: str
    veto: VetoRequest | None = None


@dataclass(frozen=True)
class MonthManifest:
    schema_version: int
    kind: str
    as_of: date
    subjects: tuple[SubjectRevisionInput, ...]


def _fields(raw: object, keys: tuple[str, ...], path: str) -> Mapping[Any, Any]:
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", path)
    prefix = f"{path}." if path else ""
    for key in raw:
        if key not in keys:
            raise ContractError("unknown field", f"{prefix}{key}")
    for key in keys:
        if key not in raw:
            raise ContractError("required field is missing", f"{prefix}{key}")
    return raw


def _text(raw: object, path: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ContractError("expected non-empty text", path)
    return raw


def _integer(raw: object, path: str) -> int:
    if type(raw) is not int or raw < 1:
        raise ContractError("expected an integer >= 1", path)
    return raw


def _list(raw: object, path: str) -> list[Any]:
    if not isinstance(raw, list) or not raw:
        raise ContractError("expected a non-empty list", path)
    return raw


def _questions(
    raw: object, path: str, requirement: str, graph: RequirementGraph,
) -> tuple[RepresentativeQuestion, ...]:
    questions = []
    seen: set[tuple[str, str]] = set()
    targets = {item.id: item for item in graph.targets}
    for index, item in enumerate(_list(raw, path)):
        q_path = f"{path}[{index}]"
        question = _fields(item, ("target_id", "solution_id"), q_path)
        target_id = _text(question["target_id"], f"{q_path}.target_id")
        solution_id = _text(question["solution_id"], f"{q_path}.solution_id")
        pair = (target_id, solution_id)
        if pair in seen:
            raise ContractError("duplicate representative question", q_path)
        seen.add(pair)
        if target_id not in targets:
            raise ContractError(f"unknown target: {target_id!r}", f"{q_path}.target_id")
        solutions = {row.solution_id: row for row in trace(graph, target_id)}
        if solution_id not in solutions:
            raise ContractError(f"unknown solution: {solution_id!r}", f"{q_path}.solution_id")
        if requirement not in solutions[solution_id].to_learn:
            raise ContractError("solution does not reach requirement", q_path)
        questions.append(RepresentativeQuestion(target_id, solution_id))
    return tuple(questions)


def _steps(raw: object, path: str, graph: RequirementGraph) -> tuple[StageStep, ...]:
    steps = []
    seen: set[str] = set()
    requirements = {row.id for row in graph.requirements}
    for index, item in enumerate(_list(raw, path)):
        step_path = f"{path}[{index}]"
        step = _fields(item, ("requirement_id", "representative_questions"), step_path)
        requirement = _text(step["requirement_id"], f"{step_path}.requirement_id")
        if requirement not in requirements:
            raise ContractError(f"unknown requirement: {requirement!r}",
                                f"{step_path}.requirement_id")
        if requirement in seen:
            raise ContractError("duplicate requirement", f"{step_path}.requirement_id")
        seen.add(requirement)
        questions = _questions(step["representative_questions"],
                               f"{step_path}.representative_questions", requirement, graph)
        steps.append(StageStep(requirement, questions))
    return tuple(steps)


def _stages(raw: object, graph: RequirementGraph) -> tuple[StageDefinition, ...]:
    stages = []
    stage_ids: set[str] = set()
    previous_requirements: set[str] = set()
    for index, item in enumerate(_list(raw, "stages")):
        path = f"stages[{index}]"
        stage = _fields(item, ("id", "label", "basis", "inference_note",
                               "previous_stage_id", "required_steps"), path)
        identifier = _text(stage["id"], f"{path}.id")
        if identifier in stage_ids:
            raise ContractError(f"duplicate id: {identifier!r}", f"{path}.id")
        stage_ids.add(identifier)
        basis = stage["basis"]
        if basis not in ("foundational", "inferred"):
            raise ContractError("expected foundational or inferred", f"{path}.basis")
        note = stage["inference_note"]
        if basis == "foundational" and note is not None:
            raise ContractError("expected null for foundational stage", f"{path}.inference_note")
        if basis == "inferred":
            note = _text(note, f"{path}.inference_note")
        previous = stage["previous_stage_id"]
        expected_previous = None if not stages else stages[-1].id
        if previous != expected_previous:
            raise ContractError("does not match previous stage", f"{path}.previous_stage_id")
        steps = _steps(stage["required_steps"], f"{path}.required_steps", graph)
        step_ids = {step.requirement_id for step in steps}
        if stages and not previous_requirements.issubset(step_ids):
            raise ContractError("stage must include all previous requirements",
                                f"{path}.required_steps")
        previous_requirements = step_ids
        stages.append(StageDefinition(identifier, _text(stage["label"], f"{path}.label"),
                                       basis, note, previous, steps))
    return tuple(stages)


def validate_ladder(
    raw: object, *, graph: RequirementGraph, source: str = "<stage_ladder>",
) -> StageLadder:
    """Validate ladder records against one requirement graph."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if not isinstance(source, str) or not source.strip():
        raise ContractError("expected non-empty text", "source")
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", source)
    row = _fields(raw, ("schema_version", "kind", "subject_id", "graph_id",
                        "graph_revision", "ladder_id", "revision", "stages"), "")
    version = row["schema_version"]
    if type(version) is not int or version != 1:
        raise ContractError("expected schema version 1", "schema_version")
    if row["kind"] != "stage_ladder":
        raise ContractError("expected 'stage_ladder'", "kind")
    for key, expected in (("subject_id", graph.subject_id), ("graph_id", graph.graph_id)):
        if _text(row[key], key) != expected:
            raise ContractError(f"expected {expected!r}", key)
    revision = _integer(row["graph_revision"], "graph_revision")
    if revision != graph.revision:
        raise ContractError(f"expected graph revision {graph.revision}", "graph_revision")
    return StageLadder(version, "stage_ladder", row["subject_id"], row["graph_id"], revision,
                       _text(row["ladder_id"], "ladder_id"), _integer(row["revision"], "revision"),
                       _stages(row["stages"], graph))


def validate_ladder_records(ladder: StageLadder, graph: RequirementGraph) -> StageLadder:
    """Recheck immutable ladder records when supplied by Python callers."""
    if not isinstance(ladder, StageLadder):
        raise ContractError("expected a StageLadder", "ladder")
    if not isinstance(ladder.stages, tuple):
        raise ContractError("expected a tuple", "stages")
    for stage_index, stage in enumerate(ladder.stages):
        stage_path = f"stages[{stage_index}]"
        if not isinstance(stage, StageDefinition):
            raise ContractError("expected a StageDefinition", stage_path)
        if not isinstance(stage.required_steps, tuple):
            raise ContractError("expected a tuple", f"{stage_path}.required_steps")
        for step_index, step in enumerate(stage.required_steps):
            step_path = f"{stage_path}.required_steps[{step_index}]"
            if not isinstance(step, StageStep):
                raise ContractError("expected a StageStep", step_path)
            if not isinstance(step.representative_questions, tuple):
                raise ContractError("expected a tuple", f"{step_path}.representative_questions")
            if any(not isinstance(item, RepresentativeQuestion)
                   for item in step.representative_questions):
                raise ContractError("expected a RepresentativeQuestion",
                                    f"{step_path}.representative_questions")
    raw = {
        "schema_version": ladder.schema_version, "kind": ladder.kind,
        "subject_id": ladder.subject_id, "graph_id": ladder.graph_id,
        "graph_revision": ladder.graph_revision, "ladder_id": ladder.ladder_id,
        "revision": ladder.revision,
        "stages": [{"id": stage.id, "label": stage.label, "basis": stage.basis,
                    "inference_note": stage.inference_note,
                    "previous_stage_id": stage.previous_stage_id,
                    "required_steps": [{"requirement_id": step.requirement_id,
                                        "representative_questions": [
                                            {"target_id": q.target_id, "solution_id": q.solution_id}
                                            for q in step.representative_questions]}
                                        for step in stage.required_steps]}
                   for stage in ladder.stages],
    }
    return validate_ladder(raw, graph=graph)


def load_ladder(path: Path, *, graph: RequirementGraph) -> StageLadder:
    """Load strict UTF-8 ladder YAML."""
    if not isinstance(path, Path):
        raise ContractError("expected a Path", "path")
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    source = path.as_posix()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read ladder YAML: {exc}", source) from exc
    try:
        raw = load_yaml_text(text, source=source)
    except ContractError:
        raise
    except ValueError as exc:
        raise ContractError(f"invalid ladder YAML: {exc}", source) from exc
    return validate_ladder(raw, graph=graph, source=source)


def _iso_date(raw: object, path: str) -> date:
    if not isinstance(raw, str) or len(raw) != 10:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", path)
    try:
        value = date.fromisoformat(raw)
    except ValueError as exc:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", path) from exc
    if value.isoformat() != raw:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", path)
    return value


def validate_month_manifest(
    raw: object, *, base_dir: Path | None = None, source: str = "<stage_month>",
) -> MonthManifest:
    """Validate a multi-subject month manifest and resolve its file paths."""
    if not isinstance(source, str) or not source.strip():
        raise ContractError("expected non-empty text", "source")
    if base_dir is not None and not isinstance(base_dir, Path):
        raise ContractError("expected a Path or None", "base_dir")
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", source)
    row = _fields(raw, ("schema_version", "kind", "as_of", "subjects"), "")
    if type(row["schema_version"]) is not int or row["schema_version"] != 1:
        raise ContractError("expected schema version 1", "schema_version")
    if row["kind"] != "stage_month":
        raise ContractError("expected 'stage_month'", "kind")
    subjects = []
    seen: set[str] = set()
    for index, raw_subject in enumerate(_list(row["subjects"], "subjects")):
        path = f"subjects[{index}]"
        subject = _fields(raw_subject, ("subject_id", "graph", "ladder", "evidence",
                                        "current_stage_id", "veto_reason"), path)
        subject_id = _text(subject["subject_id"], f"{path}.subject_id")
        if subject_id in seen:
            raise ContractError("duplicate subject", f"{path}.subject_id")
        seen.add(subject_id)
        paths = []
        for name in ("ladder", "graph", "evidence"):
            value = Path(_text(subject[name], f"{path}.{name}"))
            paths.append(value if value.is_absolute() or base_dir is None else base_dir / value)
        reason = subject["veto_reason"]
        veto = None if reason is None else VetoRequest(_text(reason, f"{path}.veto_reason"))
        subjects.append(SubjectRevisionInput(subject_id, paths[0], paths[1], paths[2],
                                             _text(subject["current_stage_id"],
                                                   f"{path}.current_stage_id"), veto))
    return MonthManifest(1, "stage_month", _iso_date(row["as_of"], "as_of"), tuple(subjects))


def load_month_manifest(path: Path) -> MonthManifest:
    """Load and validate a strict UTF-8 month manifest."""
    if not isinstance(path, Path):
        raise ContractError("expected a Path", "path")
    source = path.as_posix()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read month manifest: {exc}", source) from exc
    try:
        raw = load_yaml_text(text, source=source)
    except ContractError:
        raise
    except ValueError as exc:
        raise ContractError(f"invalid month manifest YAML: {exc}", source) from exc
    return validate_month_manifest(raw, base_dir=path.parent, source=source)
