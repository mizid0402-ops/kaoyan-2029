"""M81 models and validation (contracts/requirement_graph.md).

Public ports: load_graph, validate_graph and the frozen graph records.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

from ky.knowledge import LearnableTree
from ky.models import ContractError, load_yaml_text


@dataclass(frozen=True)
class Edge:
    requirement: str
    why: str


@dataclass(frozen=True)
class Requirement:
    id: str
    knowledge_point_id: str
    action: str
    condition: str
    hints: str
    pass_anchor: str
    prerequisites: tuple[Edge, ...]


@dataclass(frozen=True)
class TargetSource:
    question_ref: str
    step: int


@dataclass(frozen=True)
class Solution:
    id: str
    requires: tuple[Edge, ...]


@dataclass(frozen=True)
class Target:
    id: str
    source: TargetSource
    task: str
    verification: str
    solutions: tuple[Solution, ...]


@dataclass(frozen=True)
class RequirementGraph:
    schema_version: int
    kind: str
    subject_id: str
    graph_id: str
    revision: int
    requirements: tuple[Requirement, ...]
    targets: tuple[Target, ...]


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


def _list(raw: object, path: str, *, nonempty: bool = True) -> list[Any]:
    if not isinstance(raw, list):
        raise ContractError("expected a list", path)
    if nonempty and not raw:
        raise ContractError("expected at least one entry", path)
    return raw


def _text(raw: object, path: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ContractError("expected non-empty text", path)
    return raw


def _positive_int(raw: object, path: str) -> int:
    if type(raw) is not int or raw < 1:
        raise ContractError("expected an integer >= 1", path)
    return raw


def _choice(raw: object, options: tuple[str, ...], path: str) -> str:
    if not isinstance(raw, str) or raw not in options:
        raise ContractError(f"expected one of {', '.join(options)}", path)
    return raw


def _unique(value: str, seen: set[str], path: str) -> None:
    if value in seen:
        raise ContractError(f"duplicate id: {value!r}", path)
    seen.add(value)


def _edges(raw: object, path: str, *, nonempty: bool = True) -> tuple[Edge, ...]:
    edges = []
    seen: set[str] = set()
    for index, item in enumerate(_list(raw, path, nonempty=nonempty)):
        edge_path = f"{path}[{index}]"
        row = _fields(item, ("requirement", "why"), edge_path)
        ref_path = f"{edge_path}.requirement"
        ref = _text(row["requirement"], ref_path)
        _unique(ref, seen, ref_path)
        edges.append(Edge(ref, _text(row["why"], f"{edge_path}.why")))
    return tuple(edges)


def _requirement(raw: object, path: str, tree: LearnableTree) -> Requirement:
    row = _fields(raw, (
        "id", "knowledge_point_id", "action", "condition", "hints", "pass_anchor", "prerequisites",
    ), path)
    point_path = f"{path}.knowledge_point_id"
    point = _text(row["knowledge_point_id"], point_path)
    if point not in tree.points_by_id or point in tree.trackers:
        raise ContractError(f"not a learnable knowledge point: {point!r}", point_path)
    return Requirement(
        id=_text(row["id"], f"{path}.id"),
        knowledge_point_id=point,
        action=_text(row["action"], f"{path}.action"),
        condition=_text(row["condition"], f"{path}.condition"),
        hints=_choice(row["hints"], ("none", "allowed"), f"{path}.hints"),
        pass_anchor=_text(row["pass_anchor"], f"{path}.pass_anchor"),
        prerequisites=_edges(row["prerequisites"], f"{path}.prerequisites", nonempty=False),
    )


def _solutions(raw: object, path: str) -> tuple[Solution, ...]:
    solutions = []
    seen: set[str] = set()
    for index, item in enumerate(_list(raw, path)):
        solution_path = f"{path}[{index}]"
        row = _fields(item, ("id", "requires"), solution_path)
        solution_id = _text(row["id"], f"{solution_path}.id")
        _unique(solution_id, seen, f"{solution_path}.id")
        requires = _edges(row["requires"], f"{solution_path}.requires")
        solutions.append(Solution(solution_id, requires))
    return tuple(solutions)


def _target(raw: object, path: str) -> Target:
    row = _fields(raw, ("id", "source", "task", "verification", "solutions"), path)
    source = _fields(row["source"], ("question_ref", "step"), f"{path}.source")
    return Target(
        id=_text(row["id"], f"{path}.id"),
        source=TargetSource(
            question_ref=_text(source["question_ref"], f"{path}.source.question_ref"),
            step=_positive_int(source["step"], f"{path}.source.step"),
        ),
        task=_text(row["task"], f"{path}.task"),
        verification=_choice(
            row["verification"], ("unchecked", "checked"), f"{path}.verification",
        ),
        solutions=_solutions(row["solutions"], f"{path}.solutions"),
    )


def _check_refs(edges: tuple[Edge, ...], ids: set[str], path: str) -> None:
    for index, edge in enumerate(edges):
        if edge.requirement not in ids:
            raise ContractError(
                f"unknown requirement: {edge.requirement!r}", f"{path}[{index}].requirement",
            )


def _check_cycle(requirements: tuple[Requirement, ...]) -> None:
    dependencies = {
        row.id: tuple(edge.requirement for edge in row.prerequisites) for row in requirements
    }
    try:
        TopologicalSorter(dependencies).prepare()
    except CycleError as exc:
        # graphlib reports prerequisite-to-dependent; show the declared edge direction.
        cycle = tuple(reversed(exc.args[1]))
        index = next(i for i, row in enumerate(requirements) if row.id == cycle[0])
        edge = dependencies[cycle[0]].index(cycle[1])
        path = f"requirements[{index}].prerequisites[{edge}].requirement"
        raise ContractError(f"prerequisite cycle: {' -> '.join(cycle)}", path) from exc


def _check_graph_links(graph: RequirementGraph) -> None:
    ids: set[str] = set()
    for index, row in enumerate(graph.requirements):
        _unique(row.id, ids, f"requirements[{index}].id")
    seen = ids.copy()
    for index, row in enumerate(graph.targets):
        _unique(row.id, seen, f"targets[{index}].id")
    for index, row in enumerate(graph.requirements):
        _check_refs(row.prerequisites, ids, f"requirements[{index}].prerequisites")
    for index, row in enumerate(graph.targets):
        for alt, solution in enumerate(row.solutions):
            _check_refs(solution.requires, ids, f"targets[{index}].solutions[{alt}].requires")
    _check_cycle(graph.requirements)


def validate_graph(
    raw: object, *, subject_id: str, tree: LearnableTree, source: str = "<graph>",
) -> RequirementGraph:
    """Validate one parsed graph against the caller's subject and effective tree."""
    _text(subject_id, "subject_id")
    if not isinstance(tree, LearnableTree):
        raise ContractError("expected a LearnableTree", "tree")
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", source)
    row = _fields(raw, (
        "schema_version", "kind", "subject_id", "graph_id", "revision", "requirements", "targets",
    ), "")
    version = row["schema_version"]
    if type(version) is not int or version != 1:
        raise ContractError("expected schema version 1", "schema_version")
    kind = _choice(row["kind"], ("requirement_graph",), "kind")
    if _text(row["subject_id"], "subject_id") != subject_id:
        raise ContractError(f"expected subject {subject_id!r}", "subject_id")
    graph = RequirementGraph(
        schema_version=version,
        kind=kind,
        subject_id=subject_id,
        graph_id=_text(row["graph_id"], "graph_id"),
        revision=_positive_int(row["revision"], "revision"),
        requirements=tuple(
            _requirement(item, f"requirements[{index}]", tree)
            for index, item in enumerate(_list(row["requirements"], "requirements"))
        ),
        targets=tuple(
            _target(item, f"targets[{index}]")
            for index, item in enumerate(_list(row["targets"], "targets"))
        ),
    )
    _check_graph_links(graph)
    return graph


def load_graph(path: Path, *, subject_id: str, tree: LearnableTree) -> RequirementGraph:
    """Read and validate one strict UTF-8 YAML file."""
    if not isinstance(path, Path):
        raise ContractError("expected a Path", "path")
    source = path.as_posix()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read graph YAML: {exc}", source) from exc
    raw = load_yaml_text(text, source=source)
    return validate_graph(raw, subject_id=subject_id, tree=tree, source=source)
