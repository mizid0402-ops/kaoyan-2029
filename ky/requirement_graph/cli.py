"""M81 read-only CLI (contracts/requirement_graph.md): req_graph_main."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from ky.knowledge import LearnableTree, learnable_tree, load_knowledge_points
from ky.models import ContractError
from ky.workspace import Workspace, find_workspace, load_workspace

from . import CoverageGaps, SolutionTrace, coverage_gaps, load_graph, trace


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky req-graph")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    walk = commands.add_parser("trace")
    gaps = commands.add_parser("gaps")
    for command in (check, walk, gaps):
        command.add_argument("--subject", required=True)
        command.add_argument("--graph", type=Path, required=True)
        command.add_argument("--workspace")
    walk.add_argument("--target", required=True)
    walk.add_argument("--verified", nargs="+", action="extend", default=[])
    walk.add_argument("--json", action="store_true")
    gaps.add_argument("--json", action="store_true")
    return parser


def _load_tree(workspace: Workspace, subject: str) -> tuple[LearnableTree, dict[str, str]]:
    key = f"reference.knowledge_trees.{subject}"
    path = workspace.require(key)
    grammar = workspace.subject_profiles[subject].tree_grammar
    points = load_knowledge_points(path)
    try:
        tree = learnable_tree(points, grammar)
    except ValueError as exc:
        raise ContractError(str(exc), key) from exc
    titles = {point.knowledge_point_id: point.title for point in points}
    return tree, titles


def _print_trace(target: str, solutions: tuple[SolutionTrace, ...], as_json: bool) -> None:
    if as_json:
        print(json.dumps({"target": target, "solutions": [asdict(row) for row in solutions]},
                         ensure_ascii=False))
        return
    for row in solutions:
        print(f"{row.solution_id}:")
        print(f"  to_learn: {', '.join(row.to_learn) or '-'}")
        print(f"  entries: {', '.join(row.entries) or '-'}")


def _print_gaps(
    subject: str, graph_id: str, gaps: CoverageGaps, titles: dict[str, str], as_json: bool,
) -> None:
    if as_json:
        payload = {
            "subject_id": subject,
            "graph_id": graph_id,
            "total_leaves": gaps.total_leaves,
            "covered_count": len(gaps.covered_leaves),
            "uncovered_count": len(gaps.uncovered_leaves),
            "covered_leaves": list(gaps.covered_leaves),
            "uncovered_leaves": [
                {"knowledge_point_id": leaf, "title": titles.get(leaf, "")}
                for leaf in gaps.uncovered_leaves
            ],
        }
        print(json.dumps(payload, ensure_ascii=False))
        return
    pct = (len(gaps.covered_leaves) / gaps.total_leaves * 100.0) if gaps.total_leaves else 0.0
    print(f"可学叶子: {gaps.total_leaves}，已覆盖: {len(gaps.covered_leaves)} ({pct:.1f}%)，"
          f"未覆盖: {len(gaps.uncovered_leaves)}")
    for leaf in gaps.uncovered_leaves:
        print(f"- {leaf}: {titles.get(leaf, '')}")


def req_graph_main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        workspace = load_workspace(find_workspace(explicit=args.workspace))
        tree, titles = _load_tree(workspace, args.subject)
        graph = load_graph(args.graph, subject_id=args.subject, tree=tree)
        if args.command == "check":
            print(f"要求数: {len(graph.requirements)}，目标数: {len(graph.targets)}")
        elif args.command == "gaps":
            _print_gaps(args.subject, graph.graph_id, coverage_gaps(graph, tree=tree),
                        titles, args.json)
        else:
            solutions = trace(graph, args.target, verified=args.verified)
            _print_trace(args.target, solutions, args.json)
    except ContractError as exc:
        print(str(exc) if exc.path else f"workspace: {exc.message}", file=sys.stderr)
        return 2
    return 0
