"""learner_profile persistence ports (contracts/learner_profile.md).

Public ports: load_step_evidence, record_step_attempts, append_profile_context,
load_profile_facts. M82 owns evidence validation and M64 owns resumable writes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, replace
from datetime import date
import hashlib
import json
from pathlib import Path
import tempfile

import yaml

from ky.models import ContractError, load_yaml_text
from ky.requirement_graph import Requirement, RequirementGraph, Target, TargetSource
from ky.step_evidence import AttemptEvidence, StepEvidenceLog, validate_log, validate_records
from ky.unit_landing import FileTarget, LandingResult, UnitKey, file_item, prepare_unit, resume_unit

from .model import (
    ProfileContextFact, RecordAttemptsResult, SubjectFacts, _day, _fact_from_mapping,
    _identifier, _validate_fact,
)


def _root(profile_root: Path) -> Path:
    if not isinstance(profile_root, Path):
        raise ContractError("expected a Path", "profile_root")
    return profile_root


def _graph(graph: RequirementGraph) -> RequirementGraph:
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    _identifier(graph.subject_id, "graph.subject_id")
    _identifier(graph.graph_id, "graph.graph_id")
    if type(graph.revision) is not int or graph.revision < 1:
        raise ContractError("expected an integer >= 1", "graph.revision")
    return graph


def _write_options(root: Path, landing_root: Path | None, dry_run: bool) -> Path:
    _root(root)
    if landing_root is not None and not isinstance(landing_root, Path):
        raise ContractError("expected a Path or None", "landing_root")
    if type(dry_run) is not bool:
        raise ContractError("expected a boolean", "dry_run")
    return landing_root if landing_root is not None else root / "landings"


def _path(root: Path, subject: str, category: str, filename: str) -> Path:
    directory = root / "subjects" / subject / category
    target = directory / filename
    try:
        if not directory.resolve().is_relative_to(root.resolve()):
            raise ContractError("directory is outside profile_root", directory.as_posix())
        if not target.resolve().is_relative_to(directory.resolve()):
            raise ContractError("file is outside its directory", target.as_posix())
    except (OSError, RuntimeError) as exc:
        raise ContractError(f"cannot resolve profile path: {exc}", target.as_posix()) from exc
    return target


def _evidence_path(root: Path, graph: RequirementGraph) -> Path:
    return _path(root, graph.subject_id, "evidence", f"{graph.graph_id}@r{graph.revision}.yaml")


def _read(path: Path, *, missing: bool = False) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError as exc:
        if missing:
            return None
        raise ContractError("file does not exist", path.as_posix()) from exc
    except OSError as exc:
        raise ContractError(f"cannot read profile YAML: {exc}", path.as_posix()) from exc


def _parse(data: bytes, path: Path) -> object:
    try:
        return load_yaml_text(data.decode("utf-8"), source=path.as_posix())
    except (UnicodeError, ValueError) as exc:
        if isinstance(exc, ContractError):
            raise
        raise ContractError(f"invalid profile YAML: {exc}", path.as_posix()) from exc


def _empty_log(graph: RequirementGraph) -> StepEvidenceLog:
    return StepEvidenceLog(1, "step_evidence", graph.subject_id, graph.graph_id, graph.revision, ())


def _current(path: Path, graph: RequirementGraph) -> tuple[bytes | None, StepEvidenceLog]:
    previous = _read(path, missing=True)
    if previous is None:
        return None, _empty_log(graph)
    return previous, validate_log(_parse(previous, path), graph=graph, source=path.as_posix())


def _yaml_bytes(record: object) -> bytes:
    return yaml.safe_dump(record, allow_unicode=True, sort_keys=False).encode("utf-8")


def _evidence_bytes(log: StepEvidenceLog) -> bytes:
    raw = asdict(log)
    raw["attempts"] = [dict(asdict(row), date=row.date.isoformat()) for row in log.attempts]
    return _yaml_bytes(raw)


def _targets(root: Path) -> dict[str, FileTarget]:
    def resolve(target: Mapping) -> Path:
        name = target.get("name")
        if not isinstance(name, str) or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ContractError("invalid target path", "target.name")
        resolved = (root / name).resolve()
        if not resolved.is_relative_to(root.resolve()):
            raise ContractError("target is outside profile_root", "target.name")
        return resolved

    return {"file": FileTarget(resolve)}


def _land(root, landing_root, unit, path, data, previous, dry_run) -> LandingResult:
    targets = _targets(root)
    item = file_item("profile", path.relative_to(root).as_posix(), data, previous=previous)
    try:
        # A preview must not reserve a persistent unit against an outdated before-state (F2).
        if dry_run:
            with tempfile.TemporaryDirectory() as temporary:
                prepare_unit(Path(temporary), unit, [item], targets)
                return resume_unit(Path(temporary), unit, targets, dry_run=True)
        prepare_unit(landing_root, unit, [item], targets)
        return resume_unit(landing_root, unit, targets, dry_run=False)
    except OSError as exc:
        raise ContractError(f"cannot land profile file: {exc}", path.as_posix()) from exc


def load_step_evidence(profile_root: Path, *, graph: RequirementGraph) -> StepEvidenceLog:
    """Load a graph-bound M82 log, or return its empty initial record."""
    _root(profile_root)
    _graph(graph)
    return _current(_evidence_path(profile_root, graph), graph)[1]


def _attempts(attempts: Sequence[AttemptEvidence], graph: RequirementGraph) -> tuple:
    if not isinstance(attempts, Sequence) or isinstance(attempts, (str, bytes)) or not attempts:
        raise ContractError("expected a non-empty sequence", "attempts")
    rows = tuple(attempts)
    # M82 checks types, dates and duplicate IDs before any storage is read.
    checked = validate_records(replace(_empty_log(graph), attempts=rows), graph)
    return checked.attempts


def _merge(current: StepEvidenceLog, attempts: tuple, path: Path) -> tuple:
    by_id = {row.id: row for row in current.attempts}
    added, existing, rows = [], [], list(current.attempts)
    for row in attempts:
        if row.id not in by_id:
            added.append(row.id)
            rows.append(row)
        elif by_id[row.id] == row:
            existing.append(row.id)
        else:
            raise ContractError(
                "attempt ID already has different content",
                f"{path.as_posix()}.attempts[{row.id}].id",
            )
    return tuple(added), tuple(existing), replace(current, attempts=tuple(rows))


def record_step_attempts(
    profile_root: Path, *, graph: RequirementGraph, attempts: Sequence[AttemptEvidence],
    landing_root: Path | None = None, dry_run: bool = False,
) -> RecordAttemptsResult:
    """Append immutable-ID attempts through one resumable M64 file replacement."""
    landing_root = _write_options(profile_root, landing_root, dry_run)
    _graph(graph)
    attempts = _attempts(attempts, graph)
    path = _evidence_path(profile_root, graph)
    previous, current = _current(path, graph)
    added, existing, candidate = _merge(current, attempts, path)
    candidate = validate_records(candidate, graph)
    # M64 segments exclude @. Keep @r in filenames and use .r in the unit segment.
    batch = json.dumps(
        added or existing, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(batch).hexdigest()[:16]
    unit = UnitKey("learner_profile", (
        graph.subject_id, "evidence", f"{graph.graph_id}.r{graph.revision}",
        f"b-{digest}",
    ))
    done = True
    if added or dry_run:
        result = _land(profile_root, landing_root, unit, path, _evidence_bytes(candidate),
                       previous, dry_run)
        done = result.done
    return RecordAttemptsResult(graph.subject_id, graph.graph_id, graph.revision, added,
                                existing, unit, done, dry_run, candidate)


def _load_context(path: Path, subject_id: str) -> ProfileContextFact:
    fact = _fact_from_mapping(_parse(_read(path), path), path.as_posix())
    if fact.subject_id != subject_id:
        raise ContractError("subject does not match directory", f"{path}.subject_id")
    if path.stem != fact.fact_id:
        raise ContractError("fact ID does not match filename", f"{path}.fact_id")
    return fact


def append_profile_context(
    profile_root: Path, fact: ProfileContextFact, *, landing_root: Path | None = None,
    dry_run: bool = False,
) -> LandingResult:
    """Publish an explicit context fact once, accepting identical retries."""
    landing_root = _write_options(profile_root, landing_root, dry_run)
    _validate_fact(fact)
    path = _path(profile_root, fact.subject_id, "context", f"{fact.fact_id}.yaml")
    unit = UnitKey("learner_profile", (fact.subject_id, "context", fact.fact_id))
    previous = _read(path, missing=True)
    if previous is not None:
        current = _fact_from_mapping(_parse(previous, path), path.as_posix())
        if current != fact:
            raise ContractError("fact ID already has different content", path.as_posix())
        return LandingResult(unit, (), True)
    payload = dict(asdict(fact), recorded_on=fact.recorded_on.isoformat())
    return _land(profile_root, landing_root, unit, path, _yaml_bytes(payload), None, dry_run)


def _unbound_log(path: Path, subject_id: str) -> StepEvidenceLog:
    raw = _parse(_read(path), path)
    if not isinstance(raw, Mapping) or not isinstance(raw.get("attempts"), list):
        raise ContractError("expected an M82 evidence mapping with attempts", path.as_posix())
    graph_id = _identifier(raw.get("graph_id"), f"{path}.graph_id")
    revision = raw.get("graph_revision")
    if type(revision) is not int or revision < 1:
        raise ContractError("expected an integer >= 1", f"{path}.graph_revision")
    if path.name != f"{graph_id}@r{revision}.yaml":
        raise ContractError("graph binding does not match filename", path.as_posix())
    # Without a supplied graph, M82 still validates the original record shape.
    # Reference membership can only be checked when the caller supplies that graph.
    requirement_ids: set[str] = set()
    target_ids: set[str] = set()
    for row in raw["attempts"]:
        if isinstance(row, Mapping):
            requirement = row.get("requirement_id")
            if isinstance(requirement, str):
                requirement_ids.add(requirement)
            target = row.get("target_id")
            if isinstance(target, str):
                target_ids.add(target)
    requirements = tuple(
        Requirement(item, "", "", "", "", "", ()) for item in requirement_ids
    )
    targets = tuple(Target(item, TargetSource("", 1), "", "", ()) for item in target_ids)
    graph = RequirementGraph(1, "requirement_graph", subject_id, graph_id, revision,
                             requirements, targets)
    return validate_log(raw, graph=graph, source=path.as_posix())


def load_profile_facts(
    profile_root: Path, *, subject_id: str, as_of: date, graph: RequirementGraph | None = None,
) -> SubjectFacts:
    """Read dated facts with stable file order and an inclusive date cutoff."""
    _root(profile_root)
    _identifier(subject_id, "subject_id")
    _day(as_of, "as_of")
    if graph is not None:
        _graph(graph)
        if graph.subject_id != subject_id:
            raise ContractError("subject does not match subject_id", "graph.subject_id")
    context_dir = _path(profile_root, subject_id, "context", "placeholder.yaml").parent
    contexts = [_load_context(path, subject_id) for path in sorted(context_dir.glob("*.yaml"))]
    contexts = tuple(sorted((fact for fact in contexts if fact.recorded_on <= as_of),
                            key=lambda fact: (fact.recorded_on, fact.fact_id)))
    if graph is not None:
        logs = (load_step_evidence(profile_root, graph=graph),)
    else:
        evidence_dir = _path(profile_root, subject_id, "evidence", "placeholder.yaml").parent
        logs = tuple(_unbound_log(path, subject_id) for path in sorted(evidence_dir.glob("*.yaml")))
    logs = tuple(replace(log, attempts=tuple(row for row in log.attempts if row.date <= as_of))
                 for log in logs)
    return SubjectFacts(subject_id, as_of, logs, contexts)
