"""M81 knowledge-tree coverage gaps (contracts/requirement_graph.md).

Public ports: CoverageGaps, coverage_gaps.
"""

from __future__ import annotations

from dataclasses import dataclass

from ky.knowledge import LearnableTree
from ky.models import ContractError

from .model import RequirementGraph


@dataclass(frozen=True)
class CoverageGaps:
    total_leaves: int
    covered_leaves: tuple[str, ...]
    uncovered_leaves: tuple[str, ...]


def coverage_gaps(graph: RequirementGraph, *, tree: LearnableTree) -> CoverageGaps:
    """Partition learnable leaf knowledge points into covered and uncovered by graph."""
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    if not isinstance(tree, LearnableTree):
        raise ContractError("expected a LearnableTree", "tree")
    covered_ids = {row.knowledge_point_id for row in graph.requirements}
    covered = tuple(leaf for leaf in tree.leaves if leaf in covered_ids)
    uncovered = tuple(leaf for leaf in tree.leaves if leaf not in covered_ids)
    return CoverageGaps(len(tree.leaves), covered, uncovered)
