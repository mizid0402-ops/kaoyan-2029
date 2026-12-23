"""goal_store stage decisions and state replay; see ``contracts/goal_store.md``.

Public interfaces: load_subject_state and prepare_stage_decision.
"""

from __future__ import annotations

from pathlib import Path

from ky.models import ContractError, load_yaml_text
from ky.requirement_graph import RequirementGraph
from ky.stage_ladder import StageLadder, validate_ladder_records
from ky.learner_profile import load_step_evidence
from ky.unit_landing import UnitKey, file_item, open_units, prepare_unit

from .layout import _decision_directory, validate_store_root
from .model import (
    GoalSubjectState, StageDecisionEvent, stage_decision_bytes, stage_decision_from_mapping,
    validate_stage_decision_event,
)


def _read_decision(path: Path, *, graph, ladder) -> tuple[StageDecisionEvent, bytes]:
    try:
        data = path.read_bytes()
        text = data.decode("utf-8")
    except FileNotFoundError as exc:
        raise ContractError("decision file disappeared", path.as_posix()) from exc
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read decision YAML: {exc}", path.as_posix()) from exc
    raw = load_yaml_text(text, source=path.as_posix())
    event = stage_decision_from_mapping(raw, graph=graph, ladder=ladder, source=path.as_posix())
    return event, data


def _decision_rows(store_root: Path, subject_id: str, *, graph, ladder):
    directory = _decision_directory(store_root, subject_id)
    if not directory.is_dir():
        return ()
    rows = []
    for path in directory.glob("*.yaml"):
        if path.is_file():
            rows.append(_read_decision(path, graph=graph, ladder=ladder))
    return tuple(sorted(rows, key=lambda row: (row[0].effective_on, row[0].decision_id)))


def _decisions(
    store_root: Path, subject_id: str, *, graph, ladder,
) -> tuple[StageDecisionEvent, ...]:
    return tuple(event for event, _ in
                 _decision_rows(store_root, subject_id, graph=graph, ladder=ladder))


def _check_chain(decisions: tuple[StageDecisionEvent, ...]) -> None:
    if not decisions:
        raise ContractError("missing initial stage decision", "decisions")
    if decisions[0].decision_kind != "init":
        raise ContractError("first decision must be init", "decisions[0].decision_kind")
    for index, (previous, current) in enumerate(zip(decisions, decisions[1:], strict=False), 1):
        if current.decision_kind == "init":
            raise ContractError("only the first decision may be init",
                                f"decisions[{index}].decision_kind")
        if current.from_stage_id != previous.to_stage_id:
            raise ContractError("decision chain is not continuous",
                                f"decisions[{index}].from_stage_id")
        if current.effective_on < previous.effective_on:
            raise ContractError("decision date is before previous decision",
                                f"decisions[{index}].effective_on")


def load_subject_state(
    store_root: Path, *, subject_id: str, graph, ladder, profile_root: Path | None = None,
) -> GoalSubjectState:
    """Load and replay all decisions and the optional M82 evidence log."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if not isinstance(ladder, StageLadder):
        raise ContractError("expected a StageLadder", "ladder")
    if profile_root is not None and not isinstance(profile_root, Path):
        raise ContractError("expected a Path or None", "profile_root")
    validate_ladder_records(ladder, graph)
    if subject_id != graph.subject_id:
        raise ContractError("does not match graph", "subject_id")
    decisions = _decisions(store_root, subject_id, graph=graph, ladder=ladder)
    _check_chain(decisions)
    resolved_profile = profile_root if profile_root is not None else store_root
    evidence = load_step_evidence(resolved_profile, graph=graph)
    latest = decisions[-1]
    active = latest.remediation_requirement_ids if latest.decision_kind == "remediate" else ()
    return GoalSubjectState(subject_id, latest.to_stage_id, active, decisions, evidence)


def prepare_stage_decision(
    store_root: Path, event: StageDecisionEvent, *, graph, ladder, landing_root: Path | None = None,
) -> UnitKey:
    """Validate and prepare a one-time stage-decision landing unit."""
    validate_store_root(store_root)
    if landing_root is not None and not isinstance(landing_root, Path):
        raise ContractError("expected a Path or None", "landing_root")
    validate_stage_decision_event(event, graph=graph, ladder=ladder)
    unit = UnitKey("goal", (event.subject_id, "decision", event.decision_id))
    root = landing_root if landing_root is not None else store_root / "landings"
    for other in open_units(root):
        if (other.namespace == "goal" and len(other.parts) >= 2
                and other.parts[0] == event.subject_id and other.parts[1] == "decision"
                and other != unit):
            raise ContractError("resume unfinished decision unit first: " + other.as_text(),
                                "landing_root")
    rows = _decision_rows(store_root, event.subject_id, graph=graph, ladder=ladder)
    existing = tuple(item for item, _ in rows)
    target = _decision_directory(store_root, event.subject_id) / f"{event.decision_id}.yaml"
    data = stage_decision_bytes(event)
    existing_bytes = next((saved for saved_event, saved in rows
                           if saved_event.decision_id == event.decision_id), None)
    same_event_exists = existing_bytes == data
    if existing_bytes is not None and not same_event_exists:
        raise ContractError("decision id already has different content", "event.decision_id")
    if target.exists() and existing_bytes is None:
        raise ContractError("decision path already exists", target.as_posix())
    if event.decision_kind == "init":
        if existing and not same_event_exists:
            raise ContractError("initial stage decision already exists", "event.decision_id")
    elif not same_event_exists:
        if not existing:
            raise ContractError("missing initial stage decision", "decisions")
        if event.effective_on < existing[-1].effective_on:
            raise ContractError("decision date is before previous decision", "event.effective_on")
        candidate = tuple(sorted((*existing, event),
                                 key=lambda item: (item.effective_on, item.decision_id)))
        _check_chain(candidate)
    item = file_item("store", str(target.relative_to(store_root)), data, previous=None)
    prepare_unit(root, unit, [item], {"file": _file_target(store_root)})
    return unit


def _file_target(store_root: Path):
    from ky.unit_landing import FileTarget

    def resolve(target):
        name = target.get("name")
        if not isinstance(name, str) or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ContractError("invalid target path", "target.name")
        root = store_root.resolve()
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise ContractError("target is outside store root", "target.name")
        return path

    return FileTarget(resolve)
