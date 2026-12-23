"""M83 records and metadata (contracts/training_selection.md).

Public ports: RequirementMeta, SelectedItem, BatchSelection, DiagnosticProbe,
PassGap, PracticeSpec, validate_metadata and load_metadata.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ky.models import ContractError, load_yaml_text
from ky.requirement_graph import RequirementGraph


@dataclass(frozen=True)
class RequirementMeta:
    frequency: float = 0.0
    estimated_minutes: int = 15


@dataclass(frozen=True)
class SelectedItem:
    requirement_id: str
    knowledge_point_id: str
    action: str
    condition: str
    pass_anchor: str
    kind: str
    state: str
    unlocked_targets: tuple[str, ...]
    serving_solutions: tuple[tuple[str, str], ...]
    ready_prerequisites: tuple[str, ...]
    why_ready: str
    frequency: float
    estimated_minutes: int


@dataclass(frozen=True)
class BatchSelection:
    subject_id: str
    graph_id: str
    graph_revision: int
    as_of: date | None
    selected_targets: tuple[str, ...]
    items: tuple[SelectedItem, ...]
    total_minutes: int
    skipped_over_budget: tuple[str, ...]


@dataclass(frozen=True)
class DiagnosticProbe:
    requirement_id: str
    knowledge_point_id: str
    action: str
    condition: str
    pass_anchor: str
    state: str
    why: str


@dataclass(frozen=True)
class PassGap:
    remaining_passes: int
    needs_target_context: bool
    hints_allowed: bool
    required_variant_relation: str
    avoid_variant_ids: tuple[str, ...]
    avoid_dates: tuple[date, ...]


@dataclass(frozen=True)
class PracticeSpec:
    subject_id: str
    graph_id: str
    graph_revision: int
    as_of: date | None
    requirement_id: str
    target_id: str | None
    mode: str
    focus_requirement_id: str
    focus_knowledge_point_id: str
    focus_action: str
    focus_condition: str
    focus_pass_anchor: str
    focus_state: str
    verified_prerequisites: tuple[str, ...]
    probes: tuple[DiagnosticProbe, ...]
    pass_gap: PassGap
    reason: str


def _positive_int(raw: object, path: str) -> int:
    if type(raw) is not int or raw < 1:
        raise ContractError("expected an integer >= 1", path)
    return raw


def _frequency(raw: object, path: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ContractError("expected a finite number >= 0", path)
    try:
        value = float(raw)
    except OverflowError as exc:
        raise ContractError("expected a finite number >= 0", path) from exc
    if not math.isfinite(value) or value < 0:
        raise ContractError("expected a finite number >= 0", path)
    return value


def _fields(raw: object, keys: tuple[str, ...], path: str) -> Mapping:
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", path)
    prefix = f"{path}." if path else ""
    for key in raw:
        if key not in keys:
            raise ContractError("unknown field", f"{prefix}{key}")
    return raw


def _meta(frequency: object, minutes: object, path: str) -> RequirementMeta:
    return RequirementMeta(_frequency(frequency, f"{path}.frequency"),
                           _positive_int(minutes, f"{path}.estimated_minutes"))


def _checked_metadata(
    metadata: Mapping[str, RequirementMeta] | None, graph: RequirementGraph,
) -> dict[str, RequirementMeta]:
    if metadata is None:
        return {}
    if not isinstance(metadata, Mapping):
        raise ContractError("expected a mapping", "metadata")
    known = {item.id for item in graph.requirements}
    result = {}
    for key, value in metadata.items():
        path = f"metadata.{key}"
        if key not in known:
            raise ContractError("unknown requirement", path)
        if not isinstance(value, RequirementMeta):
            raise ContractError("expected a RequirementMeta", path)
        result[key] = _meta(value.frequency, value.estimated_minutes, path)
    return result


def validate_metadata(
    raw: object, *, graph: RequirementGraph, source: str = "<metadata>",
) -> dict[str, RequirementMeta]:
    """Validate metadata bound to exactly one graph revision."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if not isinstance(source, str) or not source.strip():
        raise ContractError("expected non-empty text", "source")
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", source)
    keys = ("schema_version", "kind", "subject_id", "graph_id", "graph_revision",
            "requirements")
    row = _fields(raw, keys, "")
    for key in keys:
        if key not in row:
            raise ContractError("required field is missing", key)
    if type(row["schema_version"]) is not int or row["schema_version"] != 1:
        raise ContractError("expected schema version 1", "schema_version")
    if row["kind"] != "training_metadata":
        raise ContractError("expected training_metadata", "kind")
    for key, expected in (("subject_id", graph.subject_id), ("graph_id", graph.graph_id)):
        if row[key] != expected:
            raise ContractError(f"expected {expected!r}", key)
    revision = row["graph_revision"]
    if type(revision) is not int or revision != graph.revision:
        raise ContractError(f"expected graph revision {graph.revision!r}", "graph_revision")
    requirements = row["requirements"]
    if not isinstance(requirements, Mapping):
        raise ContractError("expected a mapping", "requirements")
    known = {item.id for item in graph.requirements}
    result = {}
    for key, value in requirements.items():
        path = f"requirements.{key}"
        if key not in known:
            raise ContractError("unknown requirement", path)
        entry = _fields(value, ("frequency", "estimated_minutes"), path)
        result[key] = _meta(entry.get("frequency", 0.0), entry.get("estimated_minutes", 15),
                            path)
    return result


def load_metadata(path: Path, *, graph: RequirementGraph) -> dict[str, RequirementMeta]:
    """Read strict UTF-8 YAML, rejecting duplicate keys before validation."""
    if not isinstance(path, Path):
        raise ContractError("expected a Path", "path")
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    source = path.as_posix()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read metadata YAML: {exc}", source) from exc
    try:
        raw = load_yaml_text(text, source=source)
    except ContractError:
        raise
    except ValueError as exc:
        raise ContractError(f"invalid metadata YAML: {exc}", source) from exc
    return validate_metadata(raw, graph=graph, source=source)
