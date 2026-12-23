"""M81 requirement graph ports (contracts/requirement_graph.md).

Exports load_graph, validate_graph, trace, coverage_gaps and their frozen records.
"""

from .gaps import CoverageGaps, coverage_gaps
from .model import Edge, Requirement, RequirementGraph, Solution, Target, TargetSource
from .model import load_graph, validate_graph
from .trace import SolutionTrace, trace

__all__ = [
    "CoverageGaps",
    "Edge",
    "Requirement",
    "RequirementGraph",
    "Solution",
    "SolutionTrace",
    "Target",
    "TargetSource",
    "coverage_gaps",
    "load_graph",
    "trace",
    "validate_graph",
]
