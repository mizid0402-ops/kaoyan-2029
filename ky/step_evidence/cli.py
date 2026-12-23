"""M82 read-only CLI (contracts/step_evidence.md): step_evidence_main."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

from ky.knowledge import LearnableTree, learnable_tree, load_knowledge_points
from ky.models import ContractError
from ky.requirement_graph import load_graph
from ky.workspace import Workspace, find_workspace, load_workspace

from . import FrontierReport, load_log, locate_frontier


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky step-evidence")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    frontier = commands.add_parser("frontier")
    for command in (check, frontier):
        command.add_argument("--subject", required=True)
        command.add_argument("--graph", type=Path, required=True)
        command.add_argument("--evidence", type=Path, required=True)
        command.add_argument("--workspace")
    frontier.add_argument("--target", nargs="+", action="extend")
    frontier.add_argument("--as-of")
    frontier.add_argument("--json", action="store_true")
    return parser


def _as_of(raw: str | None) -> date | None:
    if raw is None:
        return None
    try:
        value = date.fromisoformat(raw)
        if len(raw) != 10 or value.isoformat() != raw:
            raise ValueError(raw)
        return value
    except ValueError as exc:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", "as_of") from exc


def _load_tree(workspace: Workspace, subject: str) -> LearnableTree:
    key = f"reference.knowledge_trees.{subject}"
    path = workspace.require(key)
    grammar = workspace.subject_profiles[subject].tree_grammar
    try:
        return learnable_tree(load_knowledge_points(path), grammar)
    except ValueError as exc:
        raise ContractError(str(exc), key) from exc


def _print_frontier(report: FrontierReport) -> None:
    for target in report.targets:
        print(f"{target.target_id}:")
        for solution in target.solutions:
            print(f"  {solution.solution_id}:")
            print(f"    to_learn: {', '.join(solution.to_learn) or '-'}")
            print(f"    entries: {', '.join(solution.entries) or '-'}")


def step_evidence_main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        workspace = load_workspace(find_workspace(explicit=args.workspace))
        tree = _load_tree(workspace, args.subject)
        graph = load_graph(args.graph, subject_id=args.subject, tree=tree)
        log = load_log(args.evidence, graph=graph)
        if args.command == "check":
            print(f"attempts: {len(log.attempts)}")
        else:
            report = locate_frontier(graph, log, target_ids=args.target, as_of=_as_of(args.as_of))
            if args.json:
                print(json.dumps(asdict(report), ensure_ascii=False, default=date.isoformat))
                return 0
            _print_frontier(report)
    except ContractError as exc:
        print(str(exc) if exc.path else f"workspace: {exc.message}", file=sys.stderr)
        return 2
    return 0
